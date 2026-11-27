# Changelog

## [1.0.0] - 2026-11-27

### Added
- Native macOS **LaunchAgent auto-start** (`macmonitor autostart enable|disable|status`) for both the BLE background daemon and Menu Bar app.
- Native Swift `AppKit` **macOS Menu Bar application** (`MacMonitorMenuBar.swift`) with live CPU % badge, telemetry readout, 1-click pairing key copy, USB ESP32 provisioning, and service controls.
- Native Swift `CoreBluetooth` GATT peripheral helper (`MacMonitorBLEHelper.swift`).
- Apple Silicon unprivileged collectors (`Mach`, `IOAccelerator`, `IOHIDEventSystem`, `AppleSmartBattery`, `scutil`/`utun` VPN, sanitized `ps`).
- PyPI (`pyproject.toml`, `setup.py`, `MANIFEST.in`) and Homebrew (`Formula/macmonitor.rb`, `Formula/macmon.rb`) distribution support with `macmonitor` and `macmon` CLI entrypoints.
