"""Unified macOS telemetry collector orchestrator."""

from __future__ import annotations

import platform
import re
import socket
import subprocess
import time
from typing import Any

from .battery import BatteryCollector
from .config import TelemetryConfig
from .cpu import CpuCollector
from .gpu import GpuCollector
from .memory import MemoryCollector
from .network import NetworkCollector
from .processes import ProcessCollector
from .storage import StorageCollector
from .temperature import TemperatureCollector
from .vpn import VpnCollector


def _read_boot_time() -> int | None:
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "kern.boottime"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
        )
        m = re.search(r"sec\s*=\s*(\d+)", out)
        return int(m.group(1)) if m else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _read_macos_version() -> str:
    ver = platform.mac_ver()[0]
    if ver:
        return ver
    try:
        return subprocess.check_output(
            ["sw_vers", "-productVersion"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class TelemetryCollector:
    """Aggregates all macOS metric collectors with fault isolation."""

    def __init__(self, cfg: TelemetryConfig | None = None) -> None:
        self.cfg = cfg or TelemetryConfig()
        self.cpu = CpuCollector()
        self.memory = MemoryCollector()
        self.battery = BatteryCollector()
        self.storage = StorageCollector(self.cfg.disk_path)
        self.network = NetworkCollector()
        self.temperature = TemperatureCollector(
            enable_hid=self.cfg.enable_hid_temperature,
            enable_powermetrics=self.cfg.enable_privileged_powermetrics,
        )
        self.gpu = GpuCollector(
            enable_ioreg=self.cfg.enable_gpu_ioreg,
            enable_powermetrics=self.cfg.enable_privileged_powermetrics,
        )
        self.vpn = VpnCollector()
        self.processes = ProcessCollector(limit=self.cfg.top_processes_count)

        self._hostname = socket.gethostname().split(".")[0][:32]
        self._macos_version = _read_macos_version()
        self._boot_time = _read_boot_time()

    def collect_system(self, now: int | None = None) -> dict[str, Any]:
        ts = int(time.time()) if now is None else now
        uptime_sec = max(0, ts - self._boot_time) if self._boot_time else None
        return {
            "macos": self._macos_version,
            "hostname": self._hostname,
            "uptime_sec": uptime_sec,
            "boot_time": self._boot_time,
        }

    def collect_all(self, include_processes: bool = True) -> dict[str, Any]:
        now = int(time.time())

        def _safe(fn: Any, default: Any) -> Any:
            try:
                return fn()
            except Exception:
                return default

        snapshot: dict[str, Any] = {
            "version": 2,
            "timestamp": now,
            "cpu": _safe(self.cpu.collect, {"usage": None}),
            "ram": _safe(self.memory.collect, {"used_gb": None, "total_gb": None, "usage_pct": None}),
            "battery": _safe(self.battery.collect, {"percentage": None, "charging": None}),
            "storage": _safe(self.storage.collect, {"used_gb": None, "total_gb": None}),
            "network": _safe(self.network.collect, {"download_kbps": None, "upload_kbps": None}),
            "temperature": _safe(self.temperature.collect, {"celsius": None, "thermal_pressure": "unknown"}),
            "gpu": _safe(self.gpu.collect, {"usage": None}),
            "vpn": _safe(self.vpn.collect, {"connected": None}),
            "system": self.collect_system(now=now),
        }
        if include_processes:
            snapshot["processes"] = _safe(self.processes.collect, [])
        return snapshot
