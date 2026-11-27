"""VPN, WireGuard, and utun tunnel detector for macOS."""

from __future__ import annotations

import re
import subprocess
from typing import Any

_SCUTIL_CONNECTED_RE = re.compile(r'^\*\s+\(Connected\)\s+[0-9A-Fa-f-]+\s+\S+\s+"([^"]+)"')
_IFCONFIG_IFACE_RE = re.compile(r"^(utun\d+):\s+flags=([0-9a-fx]+)<([^>]*)>", re.MULTILINE)


def parse_scutil_nc(output: str) -> list[str]:
    """Return active VPN service names reported by `scutil --nc list`."""
    active: list[str] = []
    for line in output.splitlines():
        m = _SCUTIL_CONNECTED_RE.match(line.strip())
        if m:
            active.append(m.group(1))
    return active


def parse_utun_interfaces(ifconfig_output: str) -> list[dict[str, Any]]:
    """Parse `ifconfig` output and extract utun interfaces that have an IPv4 or global IPv6 address."""
    tunnels: list[dict[str, Any]] = []
    blocks = re.split(r"(?=^[a-zA-Z0-9]+:\s+flags=)", ifconfig_output, flags=re.MULTILINE)
    for block in blocks:
        m = _IFCONFIG_IFACE_RE.match(block)
        if not m:
            continue
        iface = m.group(1)
        flags = m.group(3).split(",")
        is_up = "UP" in flags and "RUNNING" in flags
        inet4 = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", block)
        inet6 = re.search(r"\binet6\s+([0-9a-fA-F:]+)(?:%\S+)?\s+prefixlen", block)
        has_routable_v6 = bool(inet6 and not inet6.group(1).lower().startswith("fe80:"))
        if is_up and (inet4 is not None or has_routable_v6):
            tunnels.append(
                {
                    "interface": iface,
                    "ipv4": inet4.group(1) if inet4 else None,
                    "has_ipv6": has_routable_v6,
                }
            )
    return tunnels


def detect_wireguard_processes(ps_output: str) -> bool:
    """Check if wireguard-go or WireGuard helper is running."""
    lower = ps_output.lower()
    return "wireguard-go" in lower or "wireguardnetworkextension" in lower


class VpnCollector:
    """Detects VPN status, WireGuard tunnels, utun interfaces, and active tunnel name."""

    def collect(self) -> dict[str, Any]:
        scutil_tunnels: list[str] = []
        utuns: list[dict[str, Any]] = []
        wireguard = False

        try:
            sc_out = subprocess.check_output(
                ["scutil", "--nc", "list"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
            )
            scutil_tunnels = parse_scutil_nc(sc_out)
        except (OSError, subprocess.SubprocessError):
            pass

        try:
            if_out = subprocess.check_output(
                ["ifconfig"], stderr=subprocess.DEVNULL, text=True, timeout=1.5
            )
            utuns = parse_utun_interfaces(if_out)
        except (OSError, subprocess.SubprocessError):
            pass

        try:
            ps_out = subprocess.check_output(
                ["ps", "-Ac", "-o", "comm="], stderr=subprocess.DEVNULL, text=True, timeout=1.5
            )
            wireguard = detect_wireguard_processes(ps_out)
        except (OSError, subprocess.SubprocessError):
            pass

        for name in scutil_tunnels:
            if "wireguard" in name.lower() or "wg" in name.lower():
                wireguard = True

        connected = bool(scutil_tunnels or utuns)
        tunnel_name: str | None = None
        if scutil_tunnels:
            tunnel_name = scutil_tunnels[0]
        elif utuns:
            tunnel_name = utuns[0]["interface"]

        return {
            "connected": connected,
            "wireguard": wireguard,
            "utun_interfaces": [u["interface"] for u in utuns],
            "tunnel_name": tunnel_name,
        }
