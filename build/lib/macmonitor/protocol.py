"""BLE GATT UUIDs, binary-framed chunking protocol, CRC16-CCITT, and reassembly."""

from __future__ import annotations

import json
import struct
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Any


SERVICE_UUID = "8f6a0001-9c4d-4a2e-8b3f-0d6a5c7e1000"
CHAR_TELEMETRY_UUID = "8f6a0002-9c4d-4a2e-8b3f-0d6a5c7e1000"
CHAR_COMMANDS_UUID = "8f6a0003-9c4d-4a2e-8b3f-0d6a5c7e1000"
CHAR_DEVICE_INFO_UUID = "8f6a0004-9c4d-4a2e-8b3f-0d6a5c7e1000"
CHAR_AUTH_UUID = "8f6a0005-9c4d-4a2e-8b3f-0d6a5c7e1000"
CHAR_STATUS_UUID = "8f6a0006-9c4d-4a2e-8b3f-0d6a5c7e1000"

PROTOCOL_MAGIC = b"MM"
PROTOCOL_VERSION = 2
HEADER_FORMAT = ">2sBBHBBH"  # magic(2), version(1), msg_type(1), seq(2), frag_idx(1), frag_tot(1), payload_len(2)
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)  # 10 bytes
CRC_SIZE = 2
FRAME_OVERHEAD = HEADER_SIZE + CRC_SIZE  # 12 bytes
MAX_PAYLOAD_SIZE = 4096
MAX_FRAGMENTS = 64


class MessageType(IntEnum):
    TELEMETRY_CORE = 0x01
    TELEMETRY_PROCS = 0x02
    TELEMETRY_FULL = 0x03
    COMMAND = 0x10
    COMMAND_ACK = 0x11
    AUTH_HELLO = 0x20
    AUTH_CHALLENGE = 0x21
    AUTH_RESPONSE = 0x22
    AUTH_RESULT = 0x23
    HEARTBEAT_PING = 0x30
    HEARTBEAT_PONG = 0x31
    STATUS_EVENT = 0x40
    ERROR_EVENT = 0x7F


class ProtocolError(ValueError):
    """Raised when a protocol frame fails validation or reassembly."""


def crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    """Compute CRC-16/CCITT-FALSE over the supplied bytes."""
    crc = init
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


@dataclass(frozen=True)
class ParsedFrame:
    version: int
    msg_type: MessageType
    sequence: int
    frag_index: int
    frag_total: int
    payload: bytes
    crc: int


def encode_message(
    msg_type: MessageType | int,
    sequence: int,
    payload: bytes | dict[str, Any] | str,
    mtu: int = 185,
    version: int = PROTOCOL_VERSION,
) -> list[bytes]:
    """Encode and MTU-fragment a logical message into binary-framed BLE chunks."""
    if isinstance(payload, dict):
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    elif isinstance(payload, str):
        raw = payload.encode("utf-8")
    else:
        raw = bytes(payload)

    if len(raw) > MAX_PAYLOAD_SIZE:
        raise ProtocolError(f"Payload exceeds maximum size ({len(raw)} > {MAX_PAYLOAD_SIZE})")

    att_payload_cap = max(20, int(mtu) - 3)
    max_chunk_data = max(1, att_payload_cap - FRAME_OVERHEAD)

    chunks_data = (
        [raw[i : i + max_chunk_data] for i in range(0, len(raw), max_chunk_data)]
        if raw
        else [b""]
    )
    frag_total = len(chunks_data)
    if frag_total > MAX_FRAGMENTS:
        raise ProtocolError(f"Too many fragments ({frag_total} > {MAX_FRAGMENTS})")

    seq16 = int(sequence) & 0xFFFF
    mtype = int(msg_type) & 0xFF
    frames: list[bytes] = []
    for idx, piece in enumerate(chunks_data):
        header = struct.pack(
            HEADER_FORMAT,
            PROTOCOL_MAGIC,
            version & 0xFF,
            mtype,
            seq16,
            idx & 0xFF,
            frag_total & 0xFF,
            len(piece) & 0xFFFF,
        )
        body = header + piece
        crc = crc16_ccitt(body)
        frames.append(body + struct.pack(">H", crc))
    return frames


def decode_frame(frame: bytes) -> ParsedFrame:
    """Validate header, length, and CRC16 of a single BLE frame."""
    if len(frame) < FRAME_OVERHEAD:
        raise ProtocolError(f"Frame too short: {len(frame)} bytes")

    magic, version, mtype_val, seq, frag_idx, frag_tot, payload_len = struct.unpack(
        HEADER_FORMAT, frame[:HEADER_SIZE]
    )
    if magic != PROTOCOL_MAGIC:
        raise ProtocolError(f"Invalid magic header: {magic!r}")
    if version != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version: {version}")
    if frag_tot == 0 or frag_tot > MAX_FRAGMENTS or frag_idx >= frag_tot:
        raise ProtocolError(f"Invalid fragment bounds: {frag_idx}/{frag_tot}")

    expected_len = FRAME_OVERHEAD + payload_len
    if len(frame) != expected_len:
        raise ProtocolError(
            f"Frame length mismatch: got {len(frame)}, expected {expected_len}"
        )

    try:
        msg_type = MessageType(mtype_val)
    except ValueError as exc:
        raise ProtocolError(f"Unknown message type: 0x{mtype_val:02x}") from exc

    body = frame[: HEADER_SIZE + payload_len]
    (rx_crc,) = struct.unpack(">H", frame[HEADER_SIZE + payload_len :])
    calc_crc = crc16_ccitt(body)
    if rx_crc != calc_crc:
        raise ProtocolError(
            f"CRC mismatch: got 0x{rx_crc:04x}, calculated 0x{calc_crc:04x}"
        )

    payload = frame[HEADER_SIZE : HEADER_SIZE + payload_len]
    return ParsedFrame(
        version=version,
        msg_type=msg_type,
        sequence=seq,
        frag_index=frag_idx,
        frag_total=frag_tot,
        payload=payload,
        crc=rx_crc,
    )


@dataclass
class _AssemblyBucket:
    msg_type: MessageType
    frag_total: int
    created_at: float
    fragments: dict[int, bytes]


class PacketReassembler:
    """Bounded, timeout-evicting fragment reassembler keyed by (msg_type, sequence)."""

    def __init__(self, timeout_sec: float = 4.0, max_inflight: int = 16) -> None:
        self.timeout_sec = timeout_sec
        self.max_inflight = max_inflight
        self._buckets: dict[tuple[int, int], _AssemblyBucket] = {}

    def prune_expired(self, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        expired = [
            key
            for key, bucket in self._buckets.items()
            if (ts - bucket.created_at) > self.timeout_sec
        ]
        for key in expired:
            del self._buckets[key]
        return len(expired)

    def feed(self, raw_frame: bytes, now: float | None = None) -> tuple[ParsedFrame, bytes] | None:
        """Feed one raw BLE frame. Returns (last_frame, full_payload) when complete."""
        ts = time.monotonic() if now is None else now
        self.prune_expired(ts)

        parsed = decode_frame(raw_frame)
        if parsed.frag_total == 1:
            return parsed, parsed.payload

        key = (int(parsed.msg_type), parsed.sequence)
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self.max_inflight:
                oldest_key = min(self._buckets, key=lambda k: self._buckets[k].created_at)
                del self._buckets[oldest_key]
            bucket = _AssemblyBucket(
                msg_type=parsed.msg_type,
                frag_total=parsed.frag_total,
                created_at=ts,
                fragments={},
            )
            self._buckets[key] = bucket
        elif bucket.frag_total != parsed.frag_total:
            del self._buckets[key]
            raise ProtocolError("Fragment total mismatch for in-flight sequence")

        bucket.fragments[parsed.frag_index] = parsed.payload
        if len(bucket.fragments) < bucket.frag_total:
            return None

        assembled = b"".join(bucket.fragments[i] for i in range(bucket.frag_total))
        del self._buckets[key]
        if len(assembled) > MAX_PAYLOAD_SIZE:
            raise ProtocolError("Reassembled payload exceeds MAX_PAYLOAD_SIZE")
        return parsed, assembled


def build_core_telemetry_payload(snapshot: dict[str, Any], sequence: int) -> dict[str, Any]:
    """Convert a full telemetry snapshot into compact wire JSON for TELEMETRY_CORE."""
    cpu = snapshot.get("cpu", {})
    ram = snapshot.get("ram", {})
    batt = snapshot.get("battery", {})
    net = snapshot.get("network", {})
    stor = snapshot.get("storage", {})
    gpu = snapshot.get("gpu", {})
    temp = snapshot.get("temperature", {})
    vpn = snapshot.get("vpn", {})
    sys_info = snapshot.get("system", {})

    return {
        "v": PROTOCOL_VERSION,
        "seq": sequence,
        "ts": snapshot.get("timestamp"),
        "cpu": {
            "u": cpu.get("usage"),
            "l1": cpu.get("load_1m"),
            "fq": cpu.get("freq_mhz"),
        },
        "ram": {
            "u": ram.get("used_gb"),
            "t": ram.get("total_gb"),
            "p": ram.get("usage_pct"),
            "sw": ram.get("swap_used_gb"),
        },
        "bat": {
            "p": batt.get("percentage"),
            "c": batt.get("charging"),
            "ac": batt.get("ac_connected"),
            "rem": batt.get("time_remaining_min"),
        },
        "net": {
            "rx": net.get("download_kbps"),
            "tx": net.get("upload_kbps"),
            "if": net.get("interface"),
            "wf": net.get("wifi_connected"),
            "ip": net.get("local_ip"),
        },
        "dsk": {
            "u": stor.get("used_gb"),
            "a": stor.get("available_gb"),
            "t": stor.get("total_gb"),
            "p": stor.get("usage_pct"),
        },
        "gpu": {
            "u": gpu.get("usage"),
            "pw": gpu.get("power_mw"),
        },
        "tmp": {
            "c": temp.get("celsius"),
            "pr": temp.get("thermal_pressure"),
            "w": temp.get("warning"),
        },
        "vpn": {
            "c": vpn.get("connected"),
            "wg": vpn.get("wireguard"),
            "if": vpn.get("tunnel_name"),
        },
        "sys": {
            "os": sys_info.get("macos"),
            "hn": sys_info.get("hostname"),
            "up": sys_info.get("uptime_sec"),
        },
    }


def build_processes_payload(snapshot: dict[str, Any], sequence: int) -> dict[str, Any]:
    """Convert top processes list into compact wire JSON for TELEMETRY_PROCS."""
    procs = snapshot.get("processes", [])
    compact = []
    for p in procs[:5]:
        name = str(p.get("name", "?"))[:22]
        compact.append(
            {
                "n": name,
                "c": p.get("cpu_pct"),
                "m": p.get("mem_mb"),
            }
        )
    return {
        "v": PROTOCOL_VERSION,
        "seq": sequence,
        "procs": compact,
    }
