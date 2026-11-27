"""Native Swift binary builder, LaunchAgent autostart manager, and Menu Bar controller."""

from __future__ import annotations

import os
import plistlib
import select
import shutil
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Any

from . import __bundle_id__
from .config import AppConfig, DEFAULT_CONFIG_PATH, render_example_toml

AGENT_LABEL = __bundle_id__
MENUBAR_LABEL = f"{__bundle_id__}.menubar"


def _native_src_dir() -> Path:
    pkg_native = Path(__file__).resolve().parent / "native"
    if pkg_native.is_dir():
        return pkg_native
    return Path(__file__).resolve().parent.parent / "ble_helper"


def app_bin_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "MacMonitor" / "bin"


def ensure_native_binary(swift_filename: str, bin_name: str, frameworks: list[str]) -> Path:
    """Locate prebuilt native helper or compile it with swiftc into Application Support."""
    pkg_root = Path(__file__).resolve().parent.parent
    candidates = [
        pkg_root / "bin" / bin_name,
        app_bin_dir() / bin_name,
        Path("/opt/homebrew/opt/macmonitor/libexec/bin") / bin_name,
        Path("/opt/homebrew/opt/macmon/libexec/bin") / bin_name,
        Path("/usr/local/opt/macmonitor/libexec/bin") / bin_name,
    ]

    src_candidates = [
        Path(__file__).resolve().parent / "native" / swift_filename,
        pkg_root / "ble_helper" / swift_filename,
        pkg_root / "menubar" / swift_filename,
    ]
    src = next((p for p in src_candidates if p.is_file()), None)

    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            if src is None or c.stat().st_mtime >= src.stat().st_mtime:
                return c

    if src is None:
        raise FileNotFoundError(f"Missing Swift source {swift_filename}")

    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("swiftc not found; install Xcode Command Line Tools (xcode-select --install)")

    target = app_bin_dir() / bin_name
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [swiftc, "-O"]
    for fw in frameworks:
        cmd.extend(["-framework", fw])
    cmd.extend([str(src), "-o", str(target)])

    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed compiling {bin_name}: {res.stderr.strip()}")
    os.chmod(target, 0o755)
    return target


def ensure_menubar_binary() -> Path:
    return ensure_native_binary("MacMonitorMenuBar.swift", "macmonitor-menubar", ["AppKit", "Foundation"])


def resolve_cli_command() -> list[str]:
    """Return the command list to invoke macmonitor CLI from LaunchAgents or Menu Bar."""
    which_bin = shutil.which("macmonitor") or str(Path.home() / ".local" / "bin" / "macmonitor")
    if Path(which_bin).is_file() and os.access(which_bin, os.X_OK):
        return [which_bin]
    return [sys.executable, "-m", "macmonitor.main"]


def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def agent_plist_path() -> Path:
    return launch_agents_dir() / f"{AGENT_LABEL}.plist"


def menubar_plist_path() -> Path:
    return launch_agents_dir() / f"{MENUBAR_LABEL}.plist"


def write_launchagent_plists(cfg: AppConfig, include_menubar: bool = True) -> tuple[Path, Path | None]:
    """Generate LaunchAgent plists for automatic startup on macOS login."""
    la_dir = launch_agents_dir()
    la_dir.mkdir(parents=True, exist_ok=True)
    log_dir = Path(cfg.logging.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    if not DEFAULT_CONFIG_PATH.is_file():
        DEFAULT_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_CONFIG_PATH.write_text(render_example_toml(cfg), encoding="utf-8")

    pkg_parent = str(Path(__file__).resolve().parent.parent)
    env_vars = {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + str(Path.home() / ".local" / "bin"),
        "PYTHONPATH": pkg_parent,
    }

    cli_cmd = [sys.executable, "-m", "macmonitor.main", "run", "--daemon"]
    agent_plist: dict[str, Any] = {
        "Label": AGENT_LABEL,
        "ProgramArguments": cli_cmd,
        "EnvironmentVariables": env_vars,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "ThrottleInterval": 5,
        "StandardOutPath": str(log_dir / "launchagent.stdout.log"),
        "StandardErrorPath": str(log_dir / "launchagent.stderr.log"),
    }
    ap = agent_plist_path()
    with ap.open("wb") as fh:
        plistlib.dump(agent_plist, fh)

    mp: Path | None = None
    if include_menubar:
        menubar_bin = ensure_menubar_binary()
        cli_exec = resolve_cli_command()
        mb_args = [
            str(menubar_bin),
            "--status-file",
            str(Path(cfg.run_dir) / "status.json"),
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

        mb_plist: dict[str, Any] = {
            "Label": MENUBAR_LABEL,
            "ProgramArguments": mb_args,
            "EnvironmentVariables": env_vars,
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ProcessType": "Interactive",
            "ThrottleInterval": 5,
            "StandardOutPath": str(log_dir / "menubar.stdout.log"),
            "StandardErrorPath": str(log_dir / "menubar.stderr.log"),
        }
        mp = menubar_plist_path()
        with mp.open("wb") as fh:
            plistlib.dump(mb_plist, fh)

    return ap, mp


def _launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def bootstrap_plist(plist_path: Path) -> bool:
    domain = _launchctl_domain()
    subprocess.run(["launchctl", "bootout", domain, str(plist_path)], capture_output=True, check=False)
    res = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], capture_output=True, text=True, check=False)
    return res.returncode == 0


def bootout_plist(plist_path: Path) -> None:
    if plist_path.is_file():
        subprocess.run(
            ["launchctl", "bootout", _launchctl_domain(), str(plist_path)],
            capture_output=True,
            check=False,
        )


def is_label_loaded(label: str) -> bool:
    res = subprocess.run(
        ["launchctl", "print", f"{_launchctl_domain()}/{label}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def enable_autostart(cfg: AppConfig, with_menubar: bool = True) -> dict[str, Any]:
    ap, mp = write_launchagent_plists(cfg, include_menubar=with_menubar)
    agent_ok = bootstrap_plist(ap)
    menu_ok = bootstrap_plist(mp) if mp else False
    return {
        "autostart_enabled": True,
        "agent_plist": str(ap),
        "agent_loaded": agent_ok or is_label_loaded(AGENT_LABEL),
        "menubar_plist": str(mp) if mp else None,
        "menubar_loaded": menu_ok or (is_label_loaded(MENUBAR_LABEL) if mp else False),
    }


def disable_autostart() -> dict[str, Any]:
    ap = agent_plist_path()
    mp = menubar_plist_path()
    bootout_plist(ap)
    bootout_plist(mp)
    ap.unlink(missing_ok=True)
    mp.unlink(missing_ok=True)
    return {
        "autostart_enabled": False,
        "agent_loaded": is_label_loaded(AGENT_LABEL),
        "menubar_loaded": is_label_loaded(MENUBAR_LABEL),
    }


def autostart_status() -> dict[str, Any]:
    ap = agent_plist_path()
    mp = menubar_plist_path()
    return {
        "agent_plist_installed": ap.is_file(),
        "agent_loaded": is_label_loaded(AGENT_LABEL),
        "menubar_plist_installed": mp.is_file(),
        "menubar_loaded": is_label_loaded(MENUBAR_LABEL),
    }


def provision_usb_esp32(pairing_key_hex: str, explicit_port: str | None = None) -> tuple[bool, str]:
    """Send SETKEY <hex> over USB Serial to a connected ESP32 without resetting termios improperly."""
    ports: list[Path] = []
    if explicit_port:
        ports = [Path(explicit_port)]
    else:
        ports = sorted(Path("/dev").glob("cu.usbserial*")) + sorted(Path("/dev").glob("cu.wchusbserial*"))

    if not ports or not ports[0].exists():
        return False, "No ESP32 USB serial port (/dev/cu.usbserial*) found."

    port = ports[0]
    fd = os.open(str(port), os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] &= ~(
            termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP
            | termios.INLCR | termios.IGNCR | termios.ICRNL | termios.IXON
        )
        attrs[1] &= ~termios.OPOST
        attrs[2] = (attrs[2] & ~(termios.CSIZE | termios.PARENB)) | termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        time.sleep(0.25)
        os.write(fd, f"\nSETKEY {pairing_key_hex}\n".encode("ascii"))
        end = time.time() + 1.5
        buf = b""
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                buf += os.read(fd, 4096)
                if b"OK: Pairing key saved" in buf:
                    return True, f"Provisioned ESP32 on {port}"
        text = buf.decode("utf-8", "replace").strip()
        return ("OK:" in text), f"Sent SETKEY to {port}: {text or 'no response'}"
    finally:
        os.close(fd)
