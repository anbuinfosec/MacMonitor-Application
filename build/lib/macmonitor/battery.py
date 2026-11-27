"""Battery and power adapter collector for macOS via IORegistry and pmset."""

from __future__ import annotations

import re
import subprocess
from typing import Any

_PMSET_PCT_RE = re.compile(r"(\d+)%")
_PMSET_REM_RE = re.compile(r"(\d+):(\d+)\s+remaining")


def parse_ioreg_battery(output: str) -> dict[str, Any] | None:
    """Parse AppleSmartBattery ioreg output into structured fields."""
    if not output or "AppleSmartBattery" not in output:
        return None

    def _find_int(key: str) -> int | None:
        m = re.search(rf'"{re.escape(key)}"\s*=\s*(-?\d+)', output)
        return int(m.group(1)) if m else None

    def _find_bool(key: str) -> bool | None:
        m = re.search(rf'"{re.escape(key)}"\s*=\s*(Yes|No|true|false)', output, re.IGNORECASE)
        if not m:
            return None
        return m.group(1).lower() in ("yes", "true")

    pct = _find_int("CurrentCapacity")
    max_cap = _find_int("MaxCapacity")
    if pct is not None and max_cap and max_cap > 0 and max_cap != 100:
        pct = round((pct / max_cap) * 100)

    is_charging = _find_bool("IsCharging")
    ext_connected = _find_bool("ExternalConnected")
    time_rem = _find_int("TimeRemaining")
    if time_rem is not None and (time_rem < 0 or time_rem >= 65535):
        time_rem = None

    if pct is None and is_charging is None and ext_connected is None:
        return None

    return {
        "percentage": pct,
        "charging": is_charging,
        "ac_connected": ext_connected,
        "time_remaining_min": time_rem,
    }


def parse_pmset_battery(output: str) -> dict[str, Any] | None:
    """Parse `pmset -g batt` output as secondary/supplemental source."""
    if not output:
        return None
    ac_connected = "AC Power" in output
    if "InternalBattery" not in output:
        return {
            "percentage": None,
            "charging": None,
            "ac_connected": ac_connected if "Now drawing from" in output else None,
            "time_remaining_min": None,
        }

    pct_m = _PMSET_PCT_RE.search(output)
    pct = int(pct_m.group(1)) if pct_m else None
    lower = output.lower()
    charging = (
        True
        if (re.search(r"\bcharging;", lower) or "finishing charge" in lower) and "not charging" not in lower
        else (False if "discharging" in lower or "charged;" in lower or "not charging" in lower else None)
    )
    rem_m = _PMSET_REM_RE.search(output)
    rem_min = (int(rem_m.group(1)) * 60 + int(rem_m.group(2))) if rem_m else None

    return {
        "percentage": pct,
        "charging": charging,
        "ac_connected": ac_connected,
        "time_remaining_min": rem_min,
    }


class BatteryCollector:
    """Collects battery percentage, charging state, AC adapter, and remaining time."""

    def collect(self) -> dict[str, Any]:
        ioreg_data: dict[str, Any] | None = None
        pmset_data: dict[str, Any] | None = None

        try:
            out = subprocess.check_output(
                ["ioreg", "-rn", "AppleSmartBattery", "-w0"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            ioreg_data = parse_ioreg_battery(out)
        except (OSError, subprocess.SubprocessError):
            pass

        try:
            out = subprocess.check_output(
                ["pmset", "-g", "batt"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            pmset_data = parse_pmset_battery(out)
        except (OSError, subprocess.SubprocessError):
            pass

        if ioreg_data is None and pmset_data is None:
            return {
                "percentage": None,
                "charging": None,
                "ac_connected": None,
                "time_remaining_min": None,
            }

        base = dict(ioreg_data or {})
        supp = pmset_data or {}
        return {
            "percentage": base.get("percentage") if base.get("percentage") is not None else supp.get("percentage"),
            "charging": base.get("charging") if base.get("charging") is not None else supp.get("charging"),
            "ac_connected": base.get("ac_connected") if base.get("ac_connected") is not None else supp.get("ac_connected"),
            "time_remaining_min": (
                base.get("time_remaining_min")
                if base.get("time_remaining_min") is not None
                else supp.get("time_remaining_min")
            ),
        }
