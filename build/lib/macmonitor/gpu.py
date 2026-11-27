"""GPU telemetry collector for macOS via IORegistry IOAccelerator (no sudo required)."""

from __future__ import annotations

import re
import subprocess
from typing import Any


def parse_ioaccelerator_stats(output: str) -> dict[str, Any]:
    """Parse `ioreg -l -w0 -c IOAccelerator` PerformanceStatistics block."""
    usage: float | None = None
    renderer_pct: float | None = None
    tiler_pct: float | None = None
    mem_used_mb: float | None = None

    for line in output.splitlines():
        if '"PerformanceStatistics"' not in line:
            continue
        dev_m = re.search(r'"Device Utilization %"\s*=\s*(\d+)', line)
        ren_m = re.search(r'"Renderer Utilization %"\s*=\s*(\d+)', line)
        til_m = re.search(r'"Tiler Utilization %"\s*=\s*(\d+)', line)
        mem_m = re.search(r'"In use system memory"\s*=\s*(\d+)', line)
        if dev_m:
            usage = float(int(dev_m.group(1)))
        if ren_m:
            renderer_pct = float(int(ren_m.group(1)))
        if til_m:
            tiler_pct = float(int(til_m.group(1)))
        if mem_m:
            mem_used_mb = round(int(mem_m.group(1)) / (1024.0 * 1024.0), 1)
        if usage is not None:
            break

    return {
        "usage": usage,
        "renderer_pct": renderer_pct,
        "tiler_pct": tiler_pct,
        "memory_used_mb": mem_used_mb,
        "power_mw": None,
    }


def parse_powermetrics_gpu_mw(output: str) -> float | None:
    """Parse optional privileged `powermetrics --samplers gpu_power` output."""
    m = re.search(r"GPU\s+Power:\s*([0-9.]+)\s*mW", output, re.IGNORECASE)
    if m:
        return round(float(m.group(1)), 1)
    m_w = re.search(r"GPU\s+Power:\s*([0-9.]+)\s*W", output, re.IGNORECASE)
    if m_w:
        return round(float(m_w.group(1)) * 1000.0, 1)
    return None


class GpuCollector:
    """Collects Apple Silicon GPU utilization from IOAccelerator without elevated privileges."""

    def __init__(self, enable_ioreg: bool = True, enable_powermetrics: bool = False) -> None:
        self.enable_ioreg = enable_ioreg
        self.enable_powermetrics = enable_powermetrics

    def collect(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "usage": None,
            "renderer_pct": None,
            "tiler_pct": None,
            "memory_used_mb": None,
            "power_mw": None,
        }
        if self.enable_ioreg:
            try:
                out = subprocess.check_output(
                    ["ioreg", "-l", "-w0", "-c", "IOAccelerator"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=2.0,
                )
                result = parse_ioaccelerator_stats(out)
            except (OSError, subprocess.SubprocessError):
                pass

        if self.enable_powermetrics:
            # Never prompt for password; only succeeds if NOPASSWD sudoers rule exists.
            try:
                pm_out = subprocess.check_output(
                    ["sudo", "-n", "powermetrics", "--samplers", "gpu_power", "-i", "200", "-n", "1"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=2.5,
                )
                result["power_mw"] = parse_powermetrics_gpu_mw(pm_out)
            except (OSError, subprocess.SubprocessError):
                pass

        return result
