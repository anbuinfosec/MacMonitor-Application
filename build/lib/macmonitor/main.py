"""MacMonitor v1.0.0 CLI, Menu Bar launcher, and LaunchAgent autostart manager."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __bundle_id__, __version__
from .authentication import AuthManager, load_or_create_pairing_key, rotate_pairing_key
from .ble_server import MacMonitorBLEServer, ensure_swift_helper_compiled
from .collector import TelemetryCollector
from .config import DEFAULT_CONFIG_PATH, load_config, render_example_toml
from .logger import setup_logger
from .service_manager import (
    AGENT_LABEL,
    MENUBAR_LABEL,
    agent_plist_path,
    autostart_status,
    bootout_plist,
    bootstrap_plist,
    disable_autostart,
    enable_autostart,
    ensure_menubar_binary,
    is_label_loaded,
    menubar_plist_path,
    provision_usb_esp32,
    resolve_cli_command,
    write_launchagent_plists,
)


def _pid_file(run_dir: str) -> Path:
    return Path(run_dir) / "macmonitor.pid"


def _menu_pid_file(run_dir: str) -> Path:
    return Path(run_dir) / "menubar.pid"


def _status_file(run_dir: str) -> Path:
    return Path(run_dir) / "status.json"


def _read_pid_path(p: Path) -> int | None:
    if not p.is_file():
        return None
    try:
        pid = int(p.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
        return pid
    except (ValueError, OSError):
        p.unlink(missing_ok=True)
        return None


def _read_pid(run_dir: str) -> int | None:
    return _read_pid_path(_pid_file(run_dir))


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logger(cfg.logging, console=not args.daemon)
    run_dir = Path(cfg.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    pid_path = _pid_file(cfg.run_dir)
    pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")

    pairing_key, source = load_or_create_pairing_key(cfg.security, allow_create=True)
    logger.info("Loaded pairing key from %s", source)

    collector = TelemetryCollector(cfg.telemetry)
    auth_mgr = AuthManager(pairing_key, cfg.security)
    server = MacMonitorBLEServer(cfg, collector, auth_mgr, logger)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _shutdown(_sig: int, _frame: Any) -> None:
        logger.info("Received signal %s; shutting down", _sig)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        loop.run_until_complete(server.run_forever())
    finally:
        loop.close()
        pid_path.unlink(missing_ok=True)
    return 0


def _cmd_start(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    existing = _read_pid(cfg.run_dir)
    if existing:
        print(f"MacMonitor is already running (PID {existing}).")
        if getattr(args, "menu", False):
            _launch_menubar_background(cfg)
        return 0

    plist_path = agent_plist_path()
    if not args.no_launchctl:
        if not plist_path.is_file():
            write_launchagent_plists(cfg, include_menubar=True)
        if bootstrap_plist(plist_path):
            if getattr(args, "menu", True) and menubar_plist_path().is_file():
                bootstrap_plist(menubar_plist_path())
            time.sleep(0.5)
            pid = _read_pid(cfg.run_dir)
            print(f"Started MacMonitor via LaunchAgent (auto-starts at login, PID {pid or 'active'}).")
            return 0

    log_dir = Path(cfg.logging.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "macmonitor.main", "run", "--daemon"]
    if args.config:
        cmd.extend(["--config", args.config])
    with (log_dir / "stdout.log").open("ab") as out_fh:
        proc = subprocess.Popen(
            cmd,
            stdout=out_fh,
            stderr=out_fh,
            start_new_session=True,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)},
        )
    time.sleep(0.5)
    print(f"MacMonitor started in background (PID {proc.pid}).")
    if getattr(args, "menu", False):
        _launch_menubar_background(cfg)
    return 0


def _cmd_stop(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    bootout_plist(agent_plist_path())
    pid = _read_pid(cfg.run_dir)
    if not pid:
        print("MacMonitor is not running.")
        return 0
    os.kill(pid, signal.SIGTERM)
    for _ in range(20):
        time.sleep(0.15)
        try:
            os.kill(pid, 0)
        except OSError:
            print(f"Stopped MacMonitor (PID {pid}).")
            return 0
    os.kill(pid, signal.SIGKILL)
    print(f"Force-stopped MacMonitor (PID {pid}).")
    return 0


def _cmd_restart(args: argparse.Namespace) -> int:
    _cmd_stop(args)
    time.sleep(0.3)
    return _cmd_start(args)


def _launch_menubar_background(cfg: AppConfig) -> int:
    if is_label_loaded(MENUBAR_LABEL):
        print("MacMonitor Menu Bar is already active via LaunchAgent.")
        return 0
    existing = _read_pid_path(_menu_pid_file(cfg.run_dir))
    if existing:
        print(f"MacMonitor Menu Bar is already running (PID {existing}).")
        return 0

    mb_bin = ensure_menubar_binary()
    log_dir = Path(cfg.logging.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    cli_exec = resolve_cli_command()

    mb_args = [
        str(mb_bin),
        "--status-file",
        str(_status_file(cfg.run_dir)),
        "--log-file",
        str(log_dir / "macmonitor.log"),
        "--config-file",
        str(DEFAULT_CONFIG_PATH),
        "--python",
        sys.executable,
        "--pythonpath",
        pkg_parent,
    ]
    if len(cli_exec) == 1:
        mb_args.extend(["--cli", cli_exec[0]])

    with (log_dir / "menubar.stdout.log").open("ab") as fh:
        proc = subprocess.Popen(mb_args, stdout=fh, stderr=fh, start_new_session=True)

    Path(cfg.run_dir).mkdir(parents=True, exist_ok=True)
    _menu_pid_file(cfg.run_dir).write_text(f"{proc.pid}\n", encoding="utf-8")
    print(f"Started MacMonitor Menu Bar app (PID {proc.pid}).")
    return 0


def _cmd_menu(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.stop:
        bootout_plist(menubar_plist_path())
        mpid = _read_pid_path(_menu_pid_file(cfg.run_dir))
        if mpid:
            os.kill(mpid, signal.SIGTERM)
            _menu_pid_file(cfg.run_dir).unlink(missing_ok=True)
        subprocess.run(["pkill", "-f", "macmonitor-menubar"], capture_output=True, check=False)
        print("Stopped MacMonitor Menu Bar app.")
        return 0
    return _launch_menubar_background(cfg)


def _cmd_autostart(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.action == "enable":
        load_or_create_pairing_key(cfg.security, allow_create=True)
        res = enable_autostart(cfg, with_menubar=not args.no_menu)
        print(json.dumps(res, indent=2))
        return 0
    if args.action == "disable":
        res = disable_autostart()
        print(json.dumps(res, indent=2))
        return 0
    print(json.dumps(autostart_status(), indent=2))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    pid = _read_pid(cfg.run_dir)
    st_path = _status_file(cfg.run_dir)
    status_data: dict[str, Any] = {}
    if st_path.is_file():
        try:
            status_data = json.loads(st_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    auto = autostart_status()
    out = {
        "version": __version__,
        "running": pid is not None or auto["agent_loaded"],
        "pid": pid,
        "ble_state": status_data.get("ble_state", "unknown"),
        "advertising": status_data.get("advertising", False),
        "connected_centrals": len(status_data.get("centrals", [])),
        "autostart": auto,
    }
    print(json.dumps(out, indent=2))
    return 0 if out["running"] else 1


def _cmd_devices(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    st_path = _status_file(cfg.run_dir)
    if not st_path.is_file():
        print("No active BLE device status found. Is MacMonitor running?")
        return 0
    data = json.loads(st_path.read_text(encoding="utf-8"))
    centrals = data.get("centrals", [])
    if not centrals:
        print("No ESP32 / BLE centrals currently connected.")
        return 0
    print(json.dumps(centrals, indent=2))
    return 0


def _cmd_logs(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    log_file = Path(cfg.logging.log_dir) / "macmonitor.log"
    if not log_file.is_file():
        print(f"No log file yet at {log_file}")
        return 0
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = lines[-args.lines :]
    print("\n".join(tail))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logger(cfg.logging, console=False)
    checks: dict[str, Any] = {
        "version": __version__,
        "python": sys.version.split()[0],
        "config_path": str(DEFAULT_CONFIG_PATH),
        "config_exists": DEFAULT_CONFIG_PATH.is_file(),
        "autostart": autostart_status(),
    }

    try:
        import psutil  # type: ignore

        checks["psutil"] = f"installed ({psutil.__version__})"
    except ImportError:
        checks["psutil"] = "not installed (using native macOS Mach/sysctl fallback)"

    try:
        helper_bin = ensure_swift_helper_compiled(logger, cfg.ble.swift_helper_path)
        checks["ble_helper"] = f"ready ({helper_bin})"
    except Exception as exc:
        checks["ble_helper"] = f"error: {exc}"

    try:
        mb_bin = ensure_menubar_binary()
        checks["menubar_app"] = f"ready ({mb_bin})"
    except Exception as exc:
        checks["menubar_app"] = f"error: {exc}"

    try:
        _, src = load_or_create_pairing_key(cfg.security, allow_create=False)
        checks["pairing_key"] = f"present ({src})"
    except Exception:
        checks["pairing_key"] = "missing (run 'macmonitor pair-init')"

    collector = TelemetryCollector(cfg.telemetry)
    snap = collector.collect_all(include_processes=True)
    checks["telemetry_sample"] = {
        "cpu_usage": snap["cpu"].get("usage"),
        "ram_usage_pct": snap["ram"].get("usage_pct"),
        "battery_pct": snap["battery"].get("percentage"),
        "gpu_usage": snap["gpu"].get("usage"),
        "temp_c": snap["temperature"].get("celsius"),
        "thermal_pressure": snap["temperature"].get("thermal_pressure"),
        "vpn_connected": snap["vpn"].get("connected"),
        "process_count": len(snap.get("processes", [])),
    }

    print(json.dumps(checks, indent=2))
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.init:
        target = Path(args.config) if args.config else DEFAULT_CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_example_toml(cfg), encoding="utf-8")
        print(f"Wrote configuration to {target}")
        return 0
    print(render_example_toml(cfg))
    return 0


def _cmd_pair_init(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.rotate:
        key_hex, source = rotate_pairing_key(cfg.security, use_keychain=not args.no_keychain)
    else:
        raw, source = load_or_create_pairing_key(
            cfg.security, allow_create=True, use_keychain=not args.no_keychain
        )
        key_hex = raw.hex()
    if args.raw:
        print(key_hex)
        return 0
    print(f"Pairing key stored in: {source}")
    print(f"ESP32 SETKEY (hex): {key_hex}")
    return 0


def _cmd_pair_esp32(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    raw, _ = load_or_create_pairing_key(cfg.security, allow_create=True)
    ok, msg = provision_usb_esp32(raw.hex(), explicit_port=args.port)
    print(msg)
    return 0 if ok else 1


def _cmd_snapshot(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    collector = TelemetryCollector(cfg.telemetry)
    snap = collector.collect_all(include_processes=True)
    print(json.dumps(snap, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="macmonitor",
        description="MacMonitor v1.0.0 — macOS Telemetry, Menu Bar & BLE Agent",
    )
    parser.add_argument("--config", help="Path to config.toml", default=None)
    parser.add_argument("--version", action="version", version=f"MacMonitor {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run BLE agent in foreground")
    p_run.add_argument("--daemon", action="store_true", help=argparse.SUPPRESS)
    p_run.set_defaults(func=_cmd_run)

    p_start = sub.add_parser("start", help="Start background service (and register LaunchAgent)")
    p_start.add_argument("--no-launchctl", action="store_true", help="Run detached process without LaunchAgent")
    p_start.add_argument("--no-menu", dest="menu", action="store_false", help="Do not launch Menu Bar icon")
    p_start.set_defaults(func=_cmd_start, menu=True)

    p_stop = sub.add_parser("stop", help="Stop background service")
    p_stop.set_defaults(func=_cmd_stop)

    p_restart = sub.add_parser("restart", help="Restart background service")
    p_restart.add_argument("--no-launchctl", action="store_true")
    p_restart.add_argument("--no-menu", dest="menu", action="store_false")
    p_restart.set_defaults(func=_cmd_restart, menu=True)

    p_menu = sub.add_parser("menu", help="Start or stop native macOS Menu Bar app")
    p_menu.add_argument("--stop", action="store_true", help="Stop Menu Bar app")
    p_menu.set_defaults(func=_cmd_menu)

    p_auto = sub.add_parser("autostart", help="Manage automatic startup at macOS login")
    p_auto.add_argument("action", choices=["enable", "disable", "status"], nargs="?", default="status")
    p_auto.add_argument("--no-menu", action="store_true", help="Exclude Menu Bar app from autostart")
    p_auto.set_defaults(func=_cmd_autostart)

    p_status = sub.add_parser("status", help="Show service, autostart, and BLE status")
    p_status.set_defaults(func=_cmd_status)

    p_dev = sub.add_parser("devices", help="List connected BLE centrals")
    p_dev.set_defaults(func=_cmd_devices)

    p_logs = sub.add_parser("logs", help="Show recent agent logs")
    p_logs.add_argument("-n", "--lines", type=int, default=50)
    p_logs.set_defaults(func=_cmd_logs)

    p_doc = sub.add_parser("doctor", help="Run system, BLE, Menu Bar, and telemetry diagnostics")
    p_doc.set_defaults(func=_cmd_doctor)

    p_cfg = sub.add_parser("config", help="Display or initialize configuration")
    p_cfg.add_argument("--init", action="store_true", help="Write default config.toml")
    p_cfg.set_defaults(func=_cmd_config)

    p_pair = sub.add_parser("pair-init", help="Generate or show pairing key for ESP32")
    p_pair.add_argument("--rotate", action="store_true", help="Rotate existing pairing key")
    p_pair.add_argument("--raw", action="store_true", help="Output only the 64-char hex key")
    p_pair.add_argument("--no-keychain", action="store_true", help="Store in ~/.config/macmonitor/pairing.key")
    p_pair.set_defaults(func=_cmd_pair_init)

    p_usb = sub.add_parser("pair-esp32", help="Auto-provision USB-connected ESP32 with pairing key")
    p_usb.add_argument("--port", default=None, help="Explicit serial port (e.g. /dev/cu.usbserial-110)")
    p_usb.set_defaults(func=_cmd_pair_esp32)

    p_snap = sub.add_parser("snapshot", help="Print one JSON telemetry snapshot")
    p_snap.set_defaults(func=_cmd_snapshot)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
