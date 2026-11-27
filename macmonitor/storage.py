"""Storage telemetry collector for macOS APFS volumes."""

from __future__ import annotations

import os
from typing import Any


class StorageCollector:
    """Collects total, used, and available storage on the target mount path."""

    def __init__(self, path: str = "/") -> None:
        self.path = path

    def collect(self) -> dict[str, Any]:
        try:
            st = os.statvfs(self.path)
            block_size = st.f_frsize or st.f_bsize
            total_bytes = st.f_blocks * block_size
            avail_bytes = st.f_bavail * block_size
            used_bytes = max(0, total_bytes - avail_bytes)
            gb = 1024.0 ** 3
            usage_pct = round((used_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else None
            return {
                "path": self.path,
                "total_gb": round(total_bytes / gb, 1),
                "used_gb": round(used_bytes / gb, 1),
                "available_gb": round(avail_bytes / gb, 1),
                "usage_pct": usage_pct,
            }
        except OSError:
            return {
                "path": self.path,
                "total_gb": None,
                "used_gb": None,
                "available_gb": None,
                "usage_pct": None,
            }
