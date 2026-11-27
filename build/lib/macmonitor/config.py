"""Configuration management for MacMonitor v2."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


DEFAULT_CONFIG_DIR = Path.home() / ".config" / "macmonitor"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.toml"
DEFAULT_LOG_DIR = Path.home() / "Library" / "Logs" / "MacMonitor"
DEFAULT_RUN_DIR = Path.home() / "Library" / "Application Support" / "MacMonitor"


@dataclass
class TelemetryConfig:
    interval_sec: float = 1.0
    process_interval_sec: float = 2.0
    top_processes_count: int = 5
    enable_privileged_powermetrics: bool = False
    enable_hid_temperature: bool = True
    enable_gpu_ioreg: bool = True
    disk_path: str = "/"


@dataclass
class BLEConfig:
    device_name: str = "MacMonitor-Host"
    service_uuid: str = "8f6a0001-9c4d-4a2e-8b3f-0d6a5c7e1000"
    default_mtu: int = 185
    heartbeat_interval_sec: float = 5.0
    connection_timeout_sec: float = 15.0
    backend: str = "auto"  # "auto" | "swift_helper" | "pyobjc" | "bless" | "mock"
    swift_helper_path: str = ""


@dataclass
class SecurityConfig:
    require_auth: bool = True
    keychain_service: str = "dev.anbuinfosec.macmonitor"
    keychain_account: str = "pairing_key"
    fallback_key_file: str = str(DEFAULT_CONFIG_DIR / "pairing.key")
    max_commands_per_window: int = 12
    command_window_sec: float = 5.0
    max_auth_failures: int = 5
    auth_lockout_sec: float = 60.0


@dataclass
class LoggingConfig:
    level: str = "INFO"
    log_dir: str = str(DEFAULT_LOG_DIR)
    max_bytes: int = 5 * 1024 * 1024
    backup_count: int = 5


@dataclass
class AppConfig:
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    ble: BLEConfig = field(default_factory=BLEConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    run_dir: str = str(DEFAULT_RUN_DIR)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _merge_dataclass(instance: Any, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if hasattr(instance, key) and value is not None:
            setattr(instance, key, value)


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load configuration from TOML file, falling back to safe defaults."""
    cfg = AppConfig()
    target = Path(path) if path else Path(
        os.environ.get("MACMONITOR_CONFIG", str(DEFAULT_CONFIG_PATH))
    )
    if target.is_file():
        with target.open("rb") as fh:
            raw = tomllib.load(fh)
        if isinstance(raw.get("telemetry"), dict):
            _merge_dataclass(cfg.telemetry, raw["telemetry"])
        if isinstance(raw.get("ble"), dict):
            _merge_dataclass(cfg.ble, raw["ble"])
        if isinstance(raw.get("security"), dict):
            _merge_dataclass(cfg.security, raw["security"])
        if isinstance(raw.get("logging"), dict):
            _merge_dataclass(cfg.logging, raw["logging"])
        if isinstance(raw.get("run_dir"), str):
            cfg.run_dir = raw["run_dir"]

    # Clamp critical operational bounds
    cfg.telemetry.interval_sec = max(0.5, min(30.0, float(cfg.telemetry.interval_sec)))
    cfg.telemetry.process_interval_sec = max(
        1.0, min(60.0, float(cfg.telemetry.process_interval_sec))
    )
    cfg.telemetry.top_processes_count = max(1, min(10, int(cfg.telemetry.top_processes_count)))
    cfg.ble.default_mtu = max(23, min(512, int(cfg.ble.default_mtu)))
    return cfg


def render_example_toml(cfg: AppConfig | None = None) -> str:
    """Render configuration as a clean TOML string."""
    c = cfg or AppConfig()
    return (
        "# MacMonitor v2 Configuration\n"
        f'run_dir = "{c.run_dir}"\n\n'
        "[telemetry]\n"
        f"interval_sec = {c.telemetry.interval_sec}\n"
        f"process_interval_sec = {c.telemetry.process_interval_sec}\n"
        f"top_processes_count = {c.telemetry.top_processes_count}\n"
        f"enable_privileged_powermetrics = {str(c.telemetry.enable_privileged_powermetrics).lower()}\n"
        f"enable_hid_temperature = {str(c.telemetry.enable_hid_temperature).lower()}\n"
        f"enable_gpu_ioreg = {str(c.telemetry.enable_gpu_ioreg).lower()}\n"
        f'disk_path = "{c.telemetry.disk_path}"\n\n'
        "[ble]\n"
        f'device_name = "{c.ble.device_name}"\n'
        f'service_uuid = "{c.ble.service_uuid}"\n'
        f"default_mtu = {c.ble.default_mtu}\n"
        f"heartbeat_interval_sec = {c.ble.heartbeat_interval_sec}\n"
        f"connection_timeout_sec = {c.ble.connection_timeout_sec}\n"
        f'backend = "{c.ble.backend}"\n'
        f'swift_helper_path = "{c.ble.swift_helper_path}"\n\n'
        "[security]\n"
        f"require_auth = {str(c.security.require_auth).lower()}\n"
        f'keychain_service = "{c.security.keychain_service}"\n'
        f'keychain_account = "{c.security.keychain_account}"\n'
        f'fallback_key_file = "{c.security.fallback_key_file}"\n'
        f"max_commands_per_window = {c.security.max_commands_per_window}\n"
        f"command_window_sec = {c.security.command_window_sec}\n"
        f"max_auth_failures = {c.security.max_auth_failures}\n"
        f"auth_lockout_sec = {c.security.auth_lockout_sec}\n\n"
        "[logging]\n"
        f'level = "{c.logging.level}"\n'
        f'log_dir = "{c.logging.log_dir}"\n'
        f"max_bytes = {c.logging.max_bytes}\n"
        f"backup_count = {c.logging.backup_count}\n"
    )
