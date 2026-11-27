"""BLE GATT peripheral server, session management, and command routing for MacMonitor v2."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import __version__
from .authentication import AuthError, AuthManager
from .collector import TelemetryCollector
from .config import AppConfig
from .protocol import (
    CHAR_AUTH_UUID,
    CHAR_COMMANDS_UUID,
    CHAR_DEVICE_INFO_UUID,
    CHAR_STATUS_UUID,
    CHAR_TELEMETRY_UUID,
    PROTOCOL_VERSION,
    MessageType,
    PacketReassembler,
    ProtocolError,
    build_core_telemetry_payload,
    build_processes_payload,
    encode_message,
)


ALLOWED_COMMANDS = {
    "ping",
    "set_interval",
    "request_snapshot",
    "page_sync",
    "disconnect",
}


@dataclass
class CentralConnection:
    central_id: str
    mtu: int = 185
    subscribed_telemetry: bool = False
    subscribed_status: bool = False
    connected_at: float = field(default_factory=time.monotonic)
    last_activity: float = field(default_factory=time.monotonic)
    active_page: int = 1


class BLETransportBackend:
    """Abstract transport interface for BLE GATT peripheral operations."""

    async def start(
        self,
        device_name: str,
        device_info_json: bytes,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        raise NotImplementedError

    async def notify(
        self, char_uuid: str, payload: bytes, central_id: str | None = None
    ) -> None:
        raise NotImplementedError

    async def set_device_info(self, payload: bytes) -> None:
        raise NotImplementedError

    async def stop(self) -> None:
        raise NotImplementedError


def default_swift_helper_paths() -> list[Path]:
    pkg_dir = Path(__file__).resolve().parent.parent
    return [
        pkg_dir / "bin" / "macmonitor-ble-helper",
        pkg_dir / "ble_helper" / "macmonitor-ble-helper",
        Path.home() / "Library" / "Application Support" / "MacMonitor" / "macmonitor-ble-helper",
        Path("/opt/homebrew/libexec/macmonitor-ble-helper"),
    ]


def ensure_swift_helper_compiled(logger: logging.Logger, explicit_path: str = "") -> Path:
    """Locate or compile MacMonitorBLEHelper.swift into an executable binary."""
    if explicit_path:
        p = Path(explicit_path)
        if p.is_file():
            return p

    for candidate in default_swift_helper_paths():
        if candidate.is_file():
            return candidate

    pkg_dir = Path(__file__).resolve().parent.parent
    native_src = Path(__file__).resolve().parent / "native" / "MacMonitorBLEHelper.swift"
    src = native_src if native_src.is_file() else (pkg_dir / "ble_helper" / "MacMonitorBLEHelper.swift")
    out = Path.home() / "Library" / "Application Support" / "MacMonitor" / "bin" / "macmonitor-ble-helper"
    if not src.is_file():
        raise FileNotFoundError(f"BLE helper source missing: {src}")
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("swiftc compiler not found; cannot build CoreBluetooth helper")

    out.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Compiling CoreBluetooth GATT peripheral helper to %s", out)
    res = subprocess.run(
        [swiftc, "-O", "-framework", "CoreBluetooth", "-framework", "Foundation", str(src), "-o", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"swiftc build failed: {res.stderr.strip()}")
    return out


class SwiftHelperBackend(BLETransportBackend):
    """Runs native Swift CBPeripheralManager helper subprocess over JSON-lines."""

    def __init__(self, logger: logging.Logger, helper_path: str = "") -> None:
        self.logger = logger
        self.helper_path = helper_path
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    async def start(
        self,
        device_name: str,
        device_info_json: bytes,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        self._on_event = on_event
        binary = ensure_swift_helper_compiled(self.logger, self.helper_path)
        self._proc = await asyncio.create_subprocess_exec(
            str(binary),
            "--name",
            device_name,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await self.set_device_info(device_info_json)
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            raw = await self._proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                self.logger.debug("Malformed BLE helper output: %s", line)
                continue
            if self._on_event is not None:
                await self._on_event(evt)

    async def _send_cmd(self, obj: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin or self._proc.returncode is not None:
            return
        line = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def notify(
        self, char_uuid: str, payload: bytes, central_id: str | None = None
    ) -> None:
        msg: dict[str, Any] = {
            "cmd": "notify",
            "char": char_uuid,
            "data_b64": base64.b64encode(payload).decode("ascii"),
        }
        if central_id:
            msg["central"] = central_id
        await self._send_cmd(msg)

    async def set_device_info(self, payload: bytes) -> None:
        await self._send_cmd(
            {
                "cmd": "set_device_info",
                "data_b64": base64.b64encode(payload).decode("ascii"),
            }
        )

    async def stop(self) -> None:
        if self._proc and self._proc.returncode is None:
            try:
                await self._send_cmd({"cmd": "stop"})
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, OSError):
                self._proc.terminate()
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()


class MockBLEBackend(BLETransportBackend):
    """In-memory BLE peripheral backend for deterministic automated testing."""

    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.device_name = ""
        self.device_info = b""
        self.notifications: list[tuple[str, bytes, str | None]] = []
        self._on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    async def start(
        self,
        device_name: str,
        device_info_json: bytes,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        self.started = True
        self.device_name = device_name
        self.device_info = device_info_json
        self._on_event = on_event
        await on_event({"event": "state", "state": "poweredOn"})
        await on_event({"event": "advertising", "name": device_name})

    async def notify(
        self, char_uuid: str, payload: bytes, central_id: str | None = None
    ) -> None:
        self.notifications.append((char_uuid, payload, central_id))

    async def set_device_info(self, payload: bytes) -> None:
        self.device_info = payload

    async def stop(self) -> None:
        self.stopped = True

    async def simulate_event(self, evt: dict[str, Any]) -> None:
        if self._on_event is not None:
            await self._on_event(evt)


class MacMonitorBLEServer:
    """High-level BLE GATT server orchestrating auth, commands, and telemetry streaming."""

    def __init__(
        self,
        cfg: AppConfig,
        collector: TelemetryCollector,
        auth_manager: AuthManager,
        logger: logging.Logger,
        backend: BLETransportBackend | None = None,
    ) -> None:
        self.cfg = cfg
        self.collector = collector
        self.auth = auth_manager
        self.logger = logger
        if backend is not None:
            self.backend = backend
        elif cfg.ble.backend == "mock":
            self.backend = MockBLEBackend()
        else:
            self.backend = SwiftHelperBackend(logger, cfg.ble.swift_helper_path)

        self.centrals: dict[str, CentralConnection] = {}
        self._reassemblers: dict[str, PacketReassembler] = {}
        self._seq = 1
        self._running = False
        self._ble_state = "unknown"
        self._advertising = False
        self._last_procs_sent = 0.0
        self._last_menu_sample = 0.0
        self._latest_summary: dict[str, Any] = {}
        self._status_file = Path(cfg.run_dir) / "status.json"

    def _next_seq(self) -> int:
        seq = self._seq
        self._seq = (self._seq + 1) & 0xFFFF
        if self._seq == 0:
            self._seq = 1
        return seq

    def build_device_info(self) -> bytes:
        sys_info = self.collector.collect_system()
        info = {
            "app": "MacMonitor",
            "ver": __version__,
            "proto": PROTOCOL_VERSION,
            "host": sys_info.get("hostname"),
            "os": sys_info.get("macos"),
            "auth": self.cfg.security.require_auth,
            "mtu": self.cfg.ble.default_mtu,
        }
        return json.dumps(info, separators=(",", ":")).encode("utf-8")

    def _update_summary_from_snapshot(self, snap: dict[str, Any]) -> None:
        self._latest_summary = {
            "cpu": snap.get("cpu", {}).get("usage"),
            "gpu": snap.get("gpu", {}).get("usage"),
            "ram_pct": snap.get("ram", {}).get("usage_pct"),
            "ram_used_gb": snap.get("ram", {}).get("used_gb"),
            "ram_total_gb": snap.get("ram", {}).get("total_gb"),
            "battery_pct": snap.get("battery", {}).get("percentage"),
            "charging": snap.get("battery", {}).get("charging"),
            "temp_c": snap.get("temperature", {}).get("celsius"),
            "dl_kbps": snap.get("network", {}).get("download_kbps"),
            "ul_kbps": snap.get("network", {}).get("upload_kbps"),
            "vpn": snap.get("vpn", {}).get("connected"),
            "hostname": snap.get("system", {}).get("hostname"),
        }
        self._last_menu_sample = time.monotonic()

    def _write_runtime_status(self) -> None:
        try:
            self._status_file.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "running": self._running,
                "ble_state": self._ble_state,
                "advertising": self._advertising,
                "interval_sec": self.cfg.telemetry.interval_sec,
                "telemetry": self._latest_summary,
                "centrals": [
                    {
                        "id": c.central_id,
                        "mtu": c.mtu,
                        "authenticated": self.auth.is_authenticated(c.central_id),
                        "subscribed_telemetry": c.subscribed_telemetry,
                        "subscribed_status": c.subscribed_status,
                        "active_page": c.active_page,
                        "last_activity": c.last_activity,
                    }
                    for c in self.centrals.values()
                ],
                "updated_at": time.time(),
            }
            self._status_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    async def _send_framed(
        self,
        char_uuid: str,
        msg_type: MessageType,
        payload: dict[str, Any] | bytes,
        central_id: str | None = None,
    ) -> None:
        mtu = self.cfg.ble.default_mtu
        if central_id and central_id in self.centrals:
            mtu = max(23, min(512, self.centrals[central_id].mtu))
        elif self.centrals:
            mtu = min(c.mtu for c in self.centrals.values())
        frames = encode_message(msg_type, self._next_seq(), payload, mtu=mtu)
        for frame in frames:
            await self.backend.notify(char_uuid, frame, central_id=central_id)

    async def handle_backend_event(self, evt: dict[str, Any]) -> None:
        etype = evt.get("event")
        if etype == "state":
            self._ble_state = str(evt.get("state", "unknown"))
            self.logger.info("CoreBluetooth peripheral state: %s", self._ble_state)
            self._write_runtime_status()
            return

        if etype == "advertising":
            self._advertising = True
            self.logger.info("Advertising MacMonitor BLE service as %s", evt.get("name"))
            self._write_runtime_status()
            return

        if etype == "error":
            self.logger.error("BLE helper error: %s", evt.get("message"))
            return

        central_id = str(evt.get("central", ""))
        if not central_id:
            return

        conn = self.centrals.get(central_id)
        if conn is None:
            conn = CentralConnection(central_id=central_id, mtu=self.cfg.ble.default_mtu)
            self.centrals[central_id] = conn
            self._reassemblers[central_id] = PacketReassembler()

        max_upd = evt.get("max_update_len")
        if isinstance(max_upd, int) and max_upd >= 20:
            conn.mtu = min(512, max_upd + 3)
        conn.last_activity = time.monotonic()

        char_uuid = str(evt.get("char", "")).lower()

        if etype == "subscribed":
            if "8f6a0002" in char_uuid:
                conn.subscribed_telemetry = True
                self.logger.info("Central %s subscribed to Telemetry (MTU=%d)", central_id, conn.mtu)
            elif "8f6a0006" in char_uuid:
                conn.subscribed_status = True
                self.logger.info("Central %s subscribed to Status", central_id)
                await self._issue_and_send_challenge(central_id)
            self._write_runtime_status()
            return

        if etype == "unsubscribed":
            if "8f6a0002" in char_uuid:
                conn.subscribed_telemetry = False
            elif "8f6a0006" in char_uuid:
                conn.subscribed_status = False
            if not conn.subscribed_telemetry and not conn.subscribed_status:
                self.centrals.pop(central_id, None)
                self._reassemblers.pop(central_id, None)
                self.auth.drop_session(central_id)
                self.logger.info("Central %s disconnected/unsubscribed", central_id)
            self._write_runtime_status()
            return

        if etype == "write":
            b64 = evt.get("data_b64", "")
            try:
                raw_bytes = base64.b64decode(b64)
            except Exception:
                self.logger.warning("Invalid base64 payload from %s", central_id)
                return
            await self.process_incoming_bytes(central_id, char_uuid, raw_bytes)

    async def _issue_and_send_challenge(self, central_id: str) -> None:
        try:
            nonce = self.auth.issue_challenge(central_id)
        except AuthError as exc:
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.AUTH_RESULT,
                {"ok": False, "err": str(exc)},
                central_id=central_id,
            )
            return

        await self._send_framed(
            CHAR_STATUS_UUID,
            MessageType.AUTH_CHALLENGE,
            {
                "v": PROTOCOL_VERSION,
                "nonce": nonce.hex(),
                "auth_req": self.cfg.security.require_auth,
            },
            central_id=central_id,
        )

    async def process_incoming_bytes(
        self, central_id: str, char_uuid: str, raw_bytes: bytes
    ) -> None:
        reasm = self._reassemblers.setdefault(central_id, PacketReassembler())
        try:
            res = reasm.feed(raw_bytes)
        except ProtocolError as exc:
            self.logger.warning("Dropped malformed frame from %s: %s", central_id, exc)
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.ERROR_EVENT,
                {"err": "invalid_frame"},
                central_id=central_id,
            )
            return

        if res is None:
            return
        frame, full_payload = res

        try:
            msg = json.loads(full_payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.logger.warning("Non-JSON payload from %s", central_id)
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.ERROR_EVENT,
                {"err": "invalid_json"},
                central_id=central_id,
            )
            return

        if not isinstance(msg, dict):
            return

        if CHAR_AUTH_UUID.lower() in char_uuid or frame.msg_type in (
            MessageType.AUTH_HELLO,
            MessageType.AUTH_RESPONSE,
        ):
            await self._handle_auth_message(central_id, frame.msg_type, msg)
            return

        if CHAR_COMMANDS_UUID.lower() in char_uuid or frame.msg_type in (
            MessageType.COMMAND,
            MessageType.HEARTBEAT_PING,
        ):
            await self._handle_command_message(central_id, frame.msg_type, msg)

    async def _handle_auth_message(
        self, central_id: str, msg_type: MessageType, msg: dict[str, Any]
    ) -> None:
        if msg_type == MessageType.AUTH_HELLO:
            proto = msg.get("v")
            if proto != PROTOCOL_VERSION:
                await self._send_framed(
                    CHAR_STATUS_UUID,
                    MessageType.AUTH_RESULT,
                    {"ok": False, "err": f"unsupported_version:{proto}"},
                    central_id=central_id,
                )
                return
            await self._issue_and_send_challenge(central_id)
            return

        if msg_type == MessageType.AUTH_RESPONSE:
            resp_hex = str(msg.get("hmac", ""))
            ok = self.auth.verify_response(central_id, resp_hex)
            if ok:
                if central_id in self.centrals:
                    self.centrals[central_id].subscribed_status = True
                    self.centrals[central_id].subscribed_telemetry = True
                self.logger.info("Central %s authenticated successfully", central_id)
                await self._send_framed(
                    CHAR_STATUS_UUID,
                    MessageType.AUTH_RESULT,
                    {
                        "ok": True,
                        "v": PROTOCOL_VERSION,
                        "interval": self.cfg.telemetry.interval_sec,
                    },
                    central_id=central_id,
                )
            else:
                self.logger.warning("Authentication failed for central %s", central_id)
                await self._send_framed(
                    CHAR_STATUS_UUID,
                    MessageType.AUTH_RESULT,
                    {"ok": False, "err": "auth_failed"},
                    central_id=central_id,
                )
            self._write_runtime_status()

    async def _handle_command_message(
        self, central_id: str, msg_type: MessageType, msg: dict[str, Any]
    ) -> None:
        allowed, reason = self.auth.authorize_command(central_id)
        if not allowed:
            self.logger.warning(
                "Rejected control message from %s (%s)", central_id, reason
            )
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.ERROR_EVENT,
                {"err": reason},
                central_id=central_id,
            )
            return

        if msg_type == MessageType.HEARTBEAT_PING or msg.get("cmd") == "ping":
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.HEARTBEAT_PONG,
                {"ts": int(time.time())},
                central_id=central_id,
            )
            return

        cmd = msg.get("cmd")
        if cmd not in ALLOWED_COMMANDS:
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.ERROR_EVENT,
                {"err": "unknown_command"},
                central_id=central_id,
            )
            return

        if cmd == "set_interval":
            val = msg.get("interval_sec")
            if not isinstance(val, (int, float)) or not (0.5 <= float(val) <= 30.0):
                await self._send_framed(
                    CHAR_STATUS_UUID,
                    MessageType.ERROR_EVENT,
                    {"err": "invalid_interval"},
                    central_id=central_id,
                )
                return
            self.cfg.telemetry.interval_sec = float(val)
            await self._send_framed(
                CHAR_STATUS_UUID,
                MessageType.COMMAND_ACK,
                {"cmd": "set_interval", "interval": self.cfg.telemetry.interval_sec},
                central_id=central_id,
            )
            self._write_runtime_status()
            return

        if cmd == "page_sync":
            page = msg.get("page")
            if isinstance(page, int) and 1 <= page <= 8:
                if central_id in self.centrals:
                    self.centrals[central_id].active_page = page
                await self._send_framed(
                    CHAR_STATUS_UUID,
                    MessageType.COMMAND_ACK,
                    {"cmd": "page_sync", "page": page},
                    central_id=central_id,
                )
                if page in (2, 6):
                    await self.push_processes_snapshot(target_central=central_id)
            return

        if cmd == "request_snapshot":
            await self.push_telemetry_tick(force_processes=True, target_central=central_id)
            return

        if cmd == "disconnect":
            self.centrals.pop(central_id, None)
            self._reassemblers.pop(central_id, None)
            self.auth.drop_session(central_id)
            self._write_runtime_status()

    async def push_processes_snapshot(self, target_central: str | None = None) -> None:
        snap = self.collector.collect_all(include_processes=True)
        payload = build_processes_payload(snap, self._seq)
        recipients = (
            [self.centrals[target_central]]
            if target_central and target_central in self.centrals
            else list(self.centrals.values())
        )
        for conn in recipients:
            if conn.subscribed_telemetry and self.auth.is_authenticated(conn.central_id):
                await self._send_framed(
                    CHAR_TELEMETRY_UUID,
                    MessageType.TELEMETRY_PROCS,
                    payload,
                    central_id=conn.central_id,
                )

    async def push_telemetry_tick(
        self, force_processes: bool = False, target_central: str | None = None
    ) -> None:
        now = time.monotonic()
        need_procs = force_processes or (
            (now - self._last_procs_sent) >= self.cfg.telemetry.process_interval_sec
        )
        snap = self.collector.collect_all(include_processes=need_procs)
        self._update_summary_from_snapshot(snap)
        core_payload = build_core_telemetry_payload(snap, self._seq)

        recipients = (
            [self.centrals[target_central]]
            if target_central and target_central in self.centrals
            else list(self.centrals.values())
        )
        for conn in recipients:
            if not (conn.subscribed_telemetry and self.auth.is_authenticated(conn.central_id)):
                continue
            await self._send_framed(
                CHAR_TELEMETRY_UUID,
                MessageType.TELEMETRY_CORE,
                core_payload,
                central_id=conn.central_id,
            )
            if need_procs:
                procs_payload = build_processes_payload(snap, self._seq)
                await self._send_framed(
                    CHAR_TELEMETRY_UUID,
                    MessageType.TELEMETRY_PROCS,
                    procs_payload,
                    central_id=conn.central_id,
                )

        if need_procs:
            self._last_procs_sent = now

    async def run_forever(self) -> None:
        self._running = True
        self._write_runtime_status()
        await self.backend.start(
            self.cfg.ble.device_name,
            self.build_device_info(),
            self.handle_backend_event,
        )
        self.logger.info("MacMonitor BLE server loop started")
        try:
            while self._running:
                await asyncio.sleep(self.cfg.telemetry.interval_sec)
                # Evict stale sessions if timeout exceeded without unsubscribe event
                now = time.monotonic()
                stale = [
                    cid
                    for cid, c in self.centrals.items()
                    if (now - c.last_activity) > (self.cfg.ble.connection_timeout_sec * 4)
                ]
                for cid in stale:
                    self.logger.info("Pruning stale central %s", cid)
                    self.centrals.pop(cid, None)
                    self._reassemblers.pop(cid, None)
                    self.auth.drop_session(cid)
                if any(
                    c.subscribed_telemetry and self.auth.is_authenticated(c.central_id)
                    for c in self.centrals.values()
                ):
                    await self.push_telemetry_tick()
                elif (now - self._last_menu_sample) >= 2.0:
                    snap = self.collector.collect_all(include_processes=False)
                    self._update_summary_from_snapshot(snap)
                self._write_runtime_status()
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()

    async def stop(self) -> None:
        was_running = self._running
        self._running = False
        self._advertising = False
        self._write_runtime_status()
        await self.backend.stop()
        if was_running:
            self.logger.info("MacMonitor BLE server stopped gracefully")
