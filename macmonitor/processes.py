"""Top running processes collector (sanitized names only, zero command-line arguments)."""

from __future__ import annotations

import os
import subprocess
from typing import Any

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None


def _sanitize_name(raw_name: str) -> str:
    base = os.path.basename(raw_name.strip())
    clean = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in base)
    return (clean or "unknown")[:24]


def parse_ps_output(output: str, limit: int = 5) -> list[dict[str, Any]]:
    """Parse `ps -Aceo pcpu,rss,comm -r` output without leaking arguments."""
    items: list[dict[str, Any]] = []
    lines = output.splitlines()
    for line in lines[1:]:
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            cpu_pct = round(float(parts[0]), 1)
            rss_kb = int(parts[1])
        except ValueError:
            continue
        name = _sanitize_name(parts[2])
        items.append(
            {
                "name": name,
                "cpu_pct": cpu_pct,
                "mem_mb": round(rss_kb / 1024.0, 1),
            }
        )
        if len(items) >= limit:
            break
    return items


class ProcessCollector:
    """Collects top N processes sorted by CPU usage without exposing argv or sensitive paths."""

    def __init__(self, limit: int = 5) -> None:
        self.limit = max(1, int(limit))
        if psutil is not None:
            try:
                for p in psutil.process_iter(["name"]):
                    p.cpu_percent(interval=None)
            except Exception:
                pass

    def collect(self) -> list[dict[str, Any]]:
        if psutil is not None:
            rows: list[dict[str, Any]] = []
            try:
                for proc in psutil.process_iter(["name", "cpu_percent", "memory_info"]):
                    info = proc.info
                    mem_info = info.get("memory_info")
                    rss_mb = round(mem_info.rss / (1024.0 * 1024.0), 1) if mem_info else 0.0
                    cpu_val = round(float(info.get("cpu_percent") or 0.0), 1)
                    rows.append(
                        {
                            "name": _sanitize_name(str(info.get("name") or "unknown")),
                            "cpu_pct": cpu_val,
                            "mem_mb": rss_mb,
                        }
                    )
                rows.sort(key=lambda r: (r["cpu_pct"], r["mem_mb"]), reverse=True)
                return rows[: self.limit]
            except Exception:
                pass

        try:
            out = subprocess.check_output(
                ["ps", "-Aceo", "pcpu,rss,comm", "-r"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            return parse_ps_output(out, limit=self.limit)
        except (OSError, subprocess.SubprocessError):
            return []
