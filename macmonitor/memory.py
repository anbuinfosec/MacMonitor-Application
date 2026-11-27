"""Memory & swap telemetry collector for macOS (psutil + Mach vm_stat64 fallback)."""

from __future__ import annotations

import ctypes
import re
import subprocess
from ctypes import POINTER, Structure, byref, c_int, c_uint, c_uint32, c_uint64, c_void_p
from typing import Any

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

_LIBC = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
_HOST_VM_INFO64 = 4
_HOST_VM_INFO64_COUNT = 38


class _VmStatistics64(Structure):
    _fields_ = [
        ("free_count", c_uint32),
        ("active_count", c_uint32),
        ("inactive_count", c_uint32),
        ("wire_count", c_uint32),
        ("zero_fill_count", c_uint64),
        ("reactivations", c_uint64),
        ("pageins", c_uint64),
        ("pageouts", c_uint64),
        ("faults", c_uint64),
        ("cow_faults", c_uint64),
        ("lookups", c_uint64),
        ("hits", c_uint64),
        ("purges", c_uint64),
        ("purgeable_count", c_uint32),
        ("speculative_count", c_uint32),
        ("decompressions", c_uint64),
        ("compressions", c_uint64),
        ("swapins", c_uint64),
        ("swapouts", c_uint64),
        ("compressor_page_count", c_uint32),
        ("throttled_count", c_uint32),
        ("external_page_count", c_uint32),
        ("internal_page_count", c_uint32),
        ("total_uncompressed_pages_in_compressor", c_uint64),
    ]


_LIBC.mach_host_self.restype = c_uint
_LIBC.host_page_size.argtypes = [c_uint, POINTER(ctypes.c_size_t)]
_LIBC.host_page_size.restype = c_int
_LIBC.host_statistics64.argtypes = [c_uint, c_int, c_void_p, POINTER(c_uint)]
_LIBC.host_statistics64.restype = c_int

_SWAP_RE = re.compile(
    r"total\s*=\s*([0-9.]+)([KMGTP]?)\s+used\s*=\s*([0-9.]+)([KMGTP]?)\s+free\s*=\s*([0-9.]+)([KMGTP]?)",
    re.IGNORECASE,
)


def _scale_to_gb(val: float, unit: str) -> float:
    unit = unit.upper()
    if unit == "K":
        return val / (1024.0 * 1024.0)
    if unit == "M":
        return val / 1024.0
    if unit == "G":
        return val
    if unit == "T":
        return val * 1024.0
    return val / (1024.0 ** 3)


def _read_hw_memsize() -> int | None:
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "hw.memsize"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
        ).strip()
        return int(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _read_swap_gb() -> tuple[float | None, float | None]:
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "vm.swapusage"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
        ).strip()
        m = _SWAP_RE.search(out)
        if not m:
            return None, None
        total_gb = round(_scale_to_gb(float(m.group(1)), m.group(2)), 2)
        used_gb = round(_scale_to_gb(float(m.group(3)), m.group(4)), 2)
        return used_gb, total_gb
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None


class MemoryCollector:
    """Collects physical RAM and swap usage."""

    def collect(self) -> dict[str, Any]:
        if psutil is not None:
            vm = psutil.virtual_memory()
            sw = psutil.swap_memory()
            gb = 1024.0 ** 3
            total_gb = round(vm.total / gb, 2)
            avail_gb = round(vm.available / gb, 2)
            used_gb = round((vm.total - vm.available) / gb, 2)
            return {
                "total_gb": total_gb,
                "used_gb": used_gb,
                "available_gb": avail_gb,
                "usage_pct": round(float(vm.percent), 1),
                "swap_used_gb": round(sw.used / gb, 2),
                "swap_total_gb": round(sw.total / gb, 2),
            }

        total_bytes = _read_hw_memsize()
        page_size = ctypes.c_size_t(0)
        _LIBC.host_page_size(_LIBC.mach_host_self(), byref(page_size))
        psize = page_size.value or 16384

        vm = _VmStatistics64()
        count = c_uint(_HOST_VM_INFO64_COUNT)
        kr = _LIBC.host_statistics64(
            _LIBC.mach_host_self(), _HOST_VM_INFO64, byref(vm), byref(count)
        )
        if kr != 0 or not total_bytes:
            return {
                "total_gb": None,
                "used_gb": None,
                "available_gb": None,
                "usage_pct": None,
                "swap_used_gb": None,
                "swap_total_gb": None,
            }

        # Match Apple Activity Monitor / psutil macOS available calculation:
        # available ~= (free + inactive) * page_size (speculative is subset of free in modern XNU)
        free_bytes = int(vm.free_count) * psize
        inactive_bytes = int(vm.inactive_count) * psize
        avail_bytes = min(total_bytes, free_bytes + inactive_bytes)
        used_bytes = max(0, total_bytes - avail_bytes)

        gb = 1024.0 ** 3
        swap_used_gb, swap_total_gb = _read_swap_gb()
        return {
            "total_gb": round(total_bytes / gb, 2),
            "used_gb": round(used_bytes / gb, 2),
            "available_gb": round(avail_bytes / gb, 2),
            "usage_pct": round((used_bytes / total_bytes) * 100.0, 1),
            "swap_used_gb": swap_used_gb,
            "swap_total_gb": swap_total_gb,
        }
