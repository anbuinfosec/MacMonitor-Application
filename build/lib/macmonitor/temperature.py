"""Temperature & thermal pressure collector for macOS (IOHIDEventSystem + pmset)."""

from __future__ import annotations

import ctypes
import re
import subprocess
from ctypes import byref, c_bool, c_char_p, c_double, c_int32, c_int64, c_long, c_uint32, c_void_p
from typing import Any

_K_CF_STRING_ENCODING_UTF8 = 0x08000100
_K_CF_NUMBER_SINT32_TYPE = 3
_K_IOHID_EVENT_TYPE_TEMPERATURE = 15

try:
    _CF = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    _IOKIT = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")

    _CF.CFDictionaryCreate.argtypes = [c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p]
    _CF.CFDictionaryCreate.restype = c_void_p
    _CF.CFNumberCreate.argtypes = [c_void_p, c_long, c_void_p]
    _CF.CFNumberCreate.restype = c_void_p
    _CF.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
    _CF.CFStringCreateWithCString.restype = c_void_p
    _CF.CFArrayGetCount.argtypes = [c_void_p]
    _CF.CFArrayGetCount.restype = c_long
    _CF.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_long]
    _CF.CFArrayGetValueAtIndex.restype = c_void_p
    _CF.CFStringGetCString.argtypes = [c_void_p, c_char_p, c_long, c_uint32]
    _CF.CFStringGetCString.restype = c_bool
    _CF.CFRelease.argtypes = [c_void_p]
    _CF.CFRelease.restype = None

    _IOKIT.IOHIDEventSystemClientCreate.argtypes = [c_void_p]
    _IOKIT.IOHIDEventSystemClientCreate.restype = c_void_p
    _IOKIT.IOHIDEventSystemClientSetMatching.argtypes = [c_void_p, c_void_p]
    _IOKIT.IOHIDEventSystemClientSetMatching.restype = None
    _IOKIT.IOHIDEventSystemClientCopyServices.argtypes = [c_void_p]
    _IOKIT.IOHIDEventSystemClientCopyServices.restype = c_void_p
    _IOKIT.IOHIDServiceClientCopyProperty.argtypes = [c_void_p, c_void_p]
    _IOKIT.IOHIDServiceClientCopyProperty.restype = c_void_p
    _IOKIT.IOHIDServiceClientCopyEvent.argtypes = [c_void_p, c_int64, c_int32, c_int64]
    _IOKIT.IOHIDServiceClientCopyEvent.restype = c_void_p
    _IOKIT.IOHIDEventGetFloatValue.argtypes = [c_void_p, c_int32]
    _IOKIT.IOHIDEventGetFloatValue.restype = c_double
    _HID_AVAILABLE = True
except (OSError, AttributeError):
    _CF = None
    _IOKIT = None
    _HID_AVAILABLE = False


def read_hid_temperatures() -> dict[str, float]:
    """Read Apple Silicon HID temperature sensors without root privileges."""
    readings: dict[str, float] = {}
    if not _HID_AVAILABLE or _CF is None or _IOKIT is None:
        return readings

    alloc = c_void_p(0)
    k1 = _CF.CFStringCreateWithCString(alloc, b"PrimaryUsagePage", _K_CF_STRING_ENCODING_UTF8)
    k2 = _CF.CFStringCreateWithCString(alloc, b"PrimaryUsage", _K_CF_STRING_ENCODING_UTF8)
    v1_raw = c_int32(0xFF00)
    v2_raw = c_int32(5)
    v1 = _CF.CFNumberCreate(alloc, _K_CF_NUMBER_SINT32_TYPE, byref(v1_raw))
    v2 = _CF.CFNumberCreate(alloc, _K_CF_NUMBER_SINT32_TYPE, byref(v2_raw))
    keys = (c_void_p * 2)(k1, k2)
    vals = (c_void_p * 2)(v1, v2)
    matching = _CF.CFDictionaryCreate(alloc, keys, vals, 2, None, None)
    prop_key = _CF.CFStringCreateWithCString(alloc, b"Product", _K_CF_STRING_ENCODING_UTF8)
    client = _IOKIT.IOHIDEventSystemClientCreate(alloc)

    try:
        if not client or not matching:
            return readings
        _IOKIT.IOHIDEventSystemClientSetMatching(client, matching)
        services = _IOKIT.IOHIDEventSystemClientCopyServices(client)
        if not services:
            return readings
        try:
            count = _CF.CFArrayGetCount(services)
            buf = ctypes.create_string_buffer(256)
            for idx in range(count):
                svc = _CF.CFArrayGetValueAtIndex(services, idx)
                if not svc:
                    continue
                prod = _IOKIT.IOHIDServiceClientCopyProperty(svc, prop_key)
                name = f"sensor_{idx}"
                if prod:
                    try:
                        if _CF.CFStringGetCString(prod, buf, 256, _K_CF_STRING_ENCODING_UTF8):
                            decoded = buf.value.decode("utf-8", "ignore").strip()
                            if decoded:
                                name = decoded
                    finally:
                        _CF.CFRelease(prod)

                ev = _IOKIT.IOHIDServiceClientCopyEvent(
                    svc, _K_IOHID_EVENT_TYPE_TEMPERATURE, 0, 0
                )
                if ev:
                    try:
                        temp_c = _IOKIT.IOHIDEventGetFloatValue(
                            ev, _K_IOHID_EVENT_TYPE_TEMPERATURE << 16
                        )
                        if 0.0 < temp_c < 130.0:
                            readings[name] = round(temp_c, 1)
                    finally:
                        _CF.CFRelease(ev)
        finally:
            _CF.CFRelease(services)
    finally:
        for obj in (client, matching, prop_key, k1, k2, v1, v2):
            if obj:
                _CF.CFRelease(obj)

    return readings


def parse_pmset_therm(output: str) -> tuple[str, bool]:
    """Derive thermal pressure and warning flag from `pmset -g therm`."""
    lower = output.lower()
    if "no thermal warning level has been recorded" in lower:
        return "nominal", False
    m = re.search(r"cpu_speed_limit\s*=\s*(\d+)", lower)
    if m:
        limit = int(m.group(1))
        if limit < 50:
            return "critical", True
        if limit < 80:
            return "serious", True
        if limit < 100:
            return "fair", False
    if "thermal warning" in lower and "no thermal" not in lower:
        return "serious", True
    return "nominal", False


class TemperatureCollector:
    """Collects Apple Silicon HID temperatures and macOS thermal pressure."""

    def __init__(self, enable_hid: bool = True, enable_powermetrics: bool = False) -> None:
        self.enable_hid = enable_hid
        self.enable_powermetrics = enable_powermetrics

    def collect(self) -> dict[str, Any]:
        cpu_temp: float | None = None
        gpu_temp: float | None = None
        sensors: dict[str, float] = {}

        if self.enable_hid:
            sensors = read_hid_temperatures()
            die_temps = [
                v
                for k, v in sensors.items()
                if "tdie" in k.lower() or "soc" in k.lower() or "die" in k.lower()
            ]
            if die_temps:
                cpu_temp = round(sum(die_temps) / len(die_temps), 1)
            elif sensors:
                # Fall back to non-battery device sensors if die sensors aren't named tdie
                non_bat = [v for k, v in sensors.items() if "battery" not in k.lower()]
                if non_bat:
                    cpu_temp = round(sum(non_bat) / len(non_bat), 1)

            gpu_candidates = [v for k, v in sensors.items() if "gpu" in k.lower()]
            if gpu_candidates:
                gpu_temp = round(sum(gpu_candidates) / len(gpu_candidates), 1)

        pressure = "nominal"
        warning = False
        try:
            out = subprocess.check_output(
                ["pmset", "-g", "therm"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            )
            pressure, warning = parse_pmset_therm(out)
        except (OSError, subprocess.SubprocessError):
            pass

        if cpu_temp is not None and cpu_temp >= 95.0:
            warning = True
            if pressure == "nominal":
                pressure = "serious"

        return {
            "celsius": cpu_temp,
            "gpu_celsius": gpu_temp,
            "thermal_pressure": pressure,
            "warning": warning,
            "sensor_count": len(sensors),
        }
