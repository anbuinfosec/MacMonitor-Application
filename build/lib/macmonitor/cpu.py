"""CPU telemetry collector for macOS (psutil + native Mach/sysctl fallback)."""

from __future__ import annotations

import ctypes
import os
import subprocess
import time
from ctypes import POINTER, Structure, byref, c_int, c_uint, c_uint32, c_uint64, c_void_p
from typing import Any

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

_LIBC = ctypes.CDLL("/usr/lib/libSystem.B.dylib")

_HOST_CPU_LOAD_INFO = 3
_HOST_CPU_LOAD_INFO_COUNT = 4
_PROCESSOR_CPU_LOAD_INFO = 2
_CPU_STATE_USER = 0
_CPU_STATE_SYSTEM = 1
_CPU_STATE_IDLE = 2
_CPU_STATE_NICE = 3


class _HostCpuLoadInfo(Structure):
    _fields_ = [("cpu_ticks", c_uint32 * 4)]


_LIBC.mach_host_self.restype = c_uint
_LIBC.host_statistics64.argtypes = [c_uint, c_int, c_void_p, POINTER(c_uint)]
_LIBC.host_statistics64.restype = c_int
_LIBC.host_processor_info.argtypes = [
    c_uint,
    c_int,
    POINTER(c_uint),
    POINTER(POINTER(c_int)),
    POINTER(c_uint),
]
_LIBC.host_processor_info.restype = c_int
_LIBC.mach_task_self.restype = c_uint
_LIBC.vm_deallocate.argtypes = [c_uint, c_void_p, ctypes.c_size_t]
_LIBC.vm_deallocate.restype = c_int


def _read_sysctl_int(name: str) -> int | None:
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", name], stderr=subprocess.DEVNULL, text=True, timeout=1.5
        ).strip()
        return int(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class CpuCollector:
    """Collects CPU usage, load average, per-core utilization, and frequency."""

    def __init__(self) -> None:
        self._prev_ts: float = time.monotonic()
        self._prev_total_ticks: tuple[int, int, int, int] | None = None
        self._prev_core_ticks: list[tuple[int, int, int, int]] | None = None
        if psutil is not None:
            # Prime psutil non-blocking cpu_percent counters
            try:
                psutil.cpu_percent(interval=None, percpu=True)
            except Exception:
                pass
        else:
            self._prev_total_ticks = self._read_mach_total_ticks()
            self._prev_core_ticks = self._read_mach_core_ticks()

    @staticmethod
    def _read_mach_total_ticks() -> tuple[int, int, int, int] | None:
        info = _HostCpuLoadInfo()
        count = c_uint(_HOST_CPU_LOAD_INFO_COUNT)
        kr = _LIBC.host_statistics64(
            _LIBC.mach_host_self(),
            _HOST_CPU_LOAD_INFO,
            byref(info),
            byref(count),
        )
        if kr != 0:
            return None
        t = info.cpu_ticks
        return (int(t[0]), int(t[1]), int(t[2]), int(t[3]))

    @staticmethod
    def _read_mach_core_ticks() -> list[tuple[int, int, int, int]] | None:
        num_cpus = c_uint(0)
        cpu_info = POINTER(c_int)()
        num_info = c_uint(0)
        kr = _LIBC.host_processor_info(
            _LIBC.mach_host_self(),
            _PROCESSOR_CPU_LOAD_INFO,
            byref(num_cpus),
            byref(cpu_info),
            byref(num_info),
        )
        if kr != 0 or not cpu_info:
            return None
        try:
            cores: list[tuple[int, int, int, int]] = []
            for i in range(num_cpus.value):
                base = i * 4
                cores.append(
                    (
                        int(cpu_info[base + _CPU_STATE_USER]) & 0xFFFFFFFF,
                        int(cpu_info[base + _CPU_STATE_SYSTEM]) & 0xFFFFFFFF,
                        int(cpu_info[base + _CPU_STATE_IDLE]) & 0xFFFFFFFF,
                        int(cpu_info[base + _CPU_STATE_NICE]) & 0xFFFFFFFF,
                    )
                )
            return cores
        finally:
            addr = ctypes.cast(cpu_info, c_void_p)
            _LIBC.vm_deallocate(_LIBC.mach_task_self(), addr, num_info.value * ctypes.sizeof(c_int))

    @staticmethod
    def _delta_pct(prev: tuple[int, int, int, int], curr: tuple[int, int, int, int]) -> float:
        du = (curr[0] - prev[0]) & 0xFFFFFFFF
        ds = (curr[1] - prev[1]) & 0xFFFFFFFF
        di = (curr[2] - prev[2]) & 0xFFFFFFFF
        dn = (curr[3] - prev[3]) & 0xFFFFFFFF
        total = du + ds + di + dn
        if total <= 0:
            return 0.0
        busy = du + ds + dn
        return round(min(100.0, max(0.0, (busy / total) * 100.0)), 1)

    def _get_freq_mhz(self) -> float | None:
        if psutil is not None:
            try:
                freq = psutil.cpu_freq()
                if freq and freq.current and freq.current > 0:
                    return round(float(freq.current), 1)
            except Exception:
                pass
        hz = _read_sysctl_int("hw.cpufrequency")
        if hz and hz > 0:
            return round(hz / 1_000_000.0, 1)
        return None

    def collect(self) -> dict[str, Any]:
        load_1m, load_5m, load_15m = (round(x, 2) for x in os.getloadavg())
        cores = os.cpu_count() or 1
        usage: float | None = None
        per_core: list[float] | None = None

        if psutil is not None:
            if (time.monotonic() - self._prev_ts) < 0.12:
                time.sleep(0.15)
            per_core = [round(float(v), 1) for v in psutil.cpu_percent(interval=None, percpu=True)]
            if per_core:
                usage = round(sum(per_core) / len(per_core), 1)
            else:
                usage = round(float(psutil.cpu_percent(interval=None)), 1)
            self._prev_ts = time.monotonic()
        else:
            if (time.monotonic() - self._prev_ts) < 0.12:
                time.sleep(0.15)
            curr_total = self._read_mach_total_ticks()
            if curr_total is not None:
                if self._prev_total_ticks is None:
                    self._prev_total_ticks = curr_total
                    time.sleep(0.15)
                    curr_total = self._read_mach_total_ticks() or curr_total
                usage = self._delta_pct(self._prev_total_ticks, curr_total)
                self._prev_total_ticks = curr_total

            curr_cores = self._read_mach_core_ticks()
            if curr_cores is not None:
                if self._prev_core_ticks and len(self._prev_core_ticks) == len(curr_cores):
                    per_core = [
                        self._delta_pct(p, c)
                        for p, c in zip(self._prev_core_ticks, curr_cores)
                    ]
                self._prev_core_ticks = curr_cores
            self._prev_ts = time.monotonic()

        return {
            "usage": usage,
            "load_1m": load_1m,
            "load_5m": load_5m,
            "load_15m": load_15m,
            "cores": cores,
            "per_core": per_core,
            "freq_mhz": self._get_freq_mhz(),
        }
