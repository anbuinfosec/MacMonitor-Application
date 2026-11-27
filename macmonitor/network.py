"""Network throughput, active interface, Wi-Fi state, and local IP collector."""

from __future__ import annotations

import re
import subprocess
import time
from typing import Any

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None


def parse_default_route_interface(output: str) -> str | None:
    m = re.search(r"interface:\s*(\S+)", output)
    return m.group(1) if m else None


def parse_netstat_ibn(output: str) -> dict[str, tuple[int, int]]:
    """Parse `netstat -ibn` into {iface: (ibytes, obytes)} summing link-layer rows."""
    counters: dict[str, tuple[int, int]] = {}
    lines = output.splitlines()
    if not lines:
        return counters
    headers = lines[0].split()
    try:
        ib_idx = headers.index("Ibytes")
        ob_idx = headers.index("Obytes")
    except ValueError:
        return counters

    for line in lines[1:]:
        parts = line.split()
        if len(parts) <= max(ib_idx, ob_idx):
            continue
        iface = parts[0].rstrip("*")
        if "<Link#" not in parts[2]:
            continue
        try:
            ib = int(parts[ib_idx])
            ob = int(parts[ob_idx])
        except ValueError:
            continue
        prev_i, prev_o = counters.get(iface, (0, 0))
        counters[iface] = (max(prev_i, ib), max(prev_o, ob))
    return counters


class NetworkCollector:
    """Collects download/upload kbps, active interface, Wi-Fi status, and local IP."""

    def __init__(self) -> None:
        self._prev_ts: float | None = None
        self._prev_bytes: tuple[int, int] | None = None
        self._prev_iface: str | None = None
        self._wifi_iface: str | None = None

    def _detect_wifi_interface(self) -> str:
        if self._wifi_iface:
            return self._wifi_iface
        try:
            out = subprocess.check_output(
                ["networksetup", "-listallhardwareports"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            m = re.search(r"Hardware Port:\s*(?:Wi-Fi|AirPort)\s*\nDevice:\s*(\S+)", out)
            if m:
                self._wifi_iface = m.group(1)
                return self._wifi_iface
        except (OSError, subprocess.SubprocessError):
            pass
        self._wifi_iface = "en0"
        return self._wifi_iface

    @staticmethod
    def _detect_default_interface() -> str | None:
        try:
            out = subprocess.check_output(
                ["route", "-n", "get", "default"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            )
            return parse_default_route_interface(out)
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def _read_iface_ip_and_status(iface: str) -> tuple[str | None, bool]:
        try:
            out = subprocess.check_output(
                ["ifconfig", iface], stderr=subprocess.DEVNULL, text=True, timeout=1.5
            )
            ip_m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", out)
            active = "status: active" in out
            return (ip_m.group(1) if ip_m else None), active
        except (OSError, subprocess.SubprocessError):
            return None, False

    def _read_counters(self) -> dict[str, tuple[int, int]]:
        if psutil is not None:
            try:
                pernic = psutil.net_io_counters(pernic=True)
                return {k: (int(v.bytes_recv), int(v.bytes_sent)) for k, v in pernic.items()}
            except Exception:
                pass
        try:
            out = subprocess.check_output(
                ["netstat", "-ibn"], stderr=subprocess.DEVNULL, text=True, timeout=2.0
            )
            return parse_netstat_ibn(out)
        except (OSError, subprocess.SubprocessError):
            return {}

    def collect(self) -> dict[str, Any]:
        now = time.monotonic()
        active_iface = self._detect_default_interface()
        wifi_iface = self._detect_wifi_interface()

        wifi_ip, wifi_active = self._read_iface_ip_and_status(wifi_iface)
        local_ip: str | None = None
        if active_iface:
            local_ip, _ = self._read_iface_ip_and_status(active_iface)
        if not local_ip:
            local_ip = wifi_ip

        counters = self._read_counters()
        target_iface = active_iface if active_iface in counters else None
        if target_iface is None:
            # Sum non-loopback interfaces if default route iface wasn't found
            rx_total = sum(v[0] for k, v in counters.items() if k != "lo0")
            tx_total = sum(v[1] for k, v in counters.items() if k != "lo0")
            curr_bytes = (rx_total, tx_total)
        else:
            curr_bytes = counters[target_iface]

        dl_kbps: float = 0.0
        ul_kbps: float = 0.0
        if (
            self._prev_ts is not None
            and self._prev_bytes is not None
            and self._prev_iface == target_iface
        ):
            dt = max(0.05, now - self._prev_ts)
            drx = max(0, curr_bytes[0] - self._prev_bytes[0])
            dtx = max(0, curr_bytes[1] - self._prev_bytes[1])
            dl_kbps = round((drx * 8.0) / 1000.0 / dt, 1)
            ul_kbps = round((dtx * 8.0) / 1000.0 / dt, 1)

        self._prev_ts = now
        self._prev_bytes = curr_bytes
        self._prev_iface = target_iface

        return {
            "download_kbps": dl_kbps,
            "upload_kbps": ul_kbps,
            "interface": active_iface or (wifi_iface if wifi_active else None),
            "wifi_connected": wifi_active,
            "local_ip": local_ip,
        }
