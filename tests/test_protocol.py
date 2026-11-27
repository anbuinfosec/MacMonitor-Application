import unittest
from macmonitor.protocol import (
    PROTOCOL_VERSION,
    MessageType,
    PacketReassembler,
    ProtocolError,
    build_core_telemetry_payload,
    build_processes_payload,
    crc16_ccitt,
    decode_frame,
    encode_message,
)


class TestProtocol(unittest.TestCase):
    def test_crc16_ccitt_known_vector(self) -> None:
        self.assertEqual(crc16_ccitt(b"123456789"), 0x29B1)

    def test_single_frame_roundtrip(self) -> None:
        payload = {"cmd": "ping"}
        frames = encode_message(MessageType.COMMAND, 42, payload, mtu=185)
        self.assertEqual(len(frames), 1)
        parsed = decode_frame(frames[0])
        self.assertEqual(parsed.version, PROTOCOL_VERSION)
        self.assertEqual(parsed.msg_type, MessageType.COMMAND)
        self.assertEqual(parsed.sequence, 42)
        self.assertEqual(parsed.frag_index, 0)
        self.assertEqual(parsed.frag_total, 1)
        self.assertEqual(parsed.payload, b'{"cmd":"ping"}')

    def test_mtu_chunking_and_out_of_order_reassembly(self) -> None:
        big_payload = {"data": "A" * 240, "n": 123}
        frames = encode_message(MessageType.TELEMETRY_CORE, 7, big_payload, mtu=40)
        self.assertGreater(len(frames), 5)
        for f in frames:
            self.assertLessEqual(len(f), 37)

        reasm = PacketReassembler(timeout_sec=5.0)
        # Feed out-of-order (reverse)
        result = None
        for f in reversed(frames):
            res = reasm.feed(f, now=100.0)
            if res is not None:
                result = res
        self.assertIsNotNone(result)
        parsed, raw = result  # type: ignore[misc]
        self.assertEqual(parsed.sequence, 7)
        self.assertIn(b'"n":123', raw)

    def test_corrupted_crc_rejected(self) -> None:
        frame = bytearray(encode_message(MessageType.HEARTBEAT_PING, 1, b"{}", mtu=185)[0])
        frame[-1] ^= 0xFF
        with self.assertRaises(ProtocolError):
            decode_frame(bytes(frame))

    def test_bad_magic_and_short_frame_rejected(self) -> None:
        with self.assertRaises(ProtocolError):
            decode_frame(b"XX\x02\x01\x00\x01\x00\x01\x00\x00\x00\x00")
        with self.assertRaises(ProtocolError):
            decode_frame(b"MM\x02")

    def test_stale_fragment_timeout(self) -> None:
        frames = encode_message(MessageType.TELEMETRY_PROCS, 99, {"x": "Z" * 80}, mtu=30)
        self.assertGreater(len(frames), 2)
        reasm = PacketReassembler(timeout_sec=1.0)
        self.assertIsNone(reasm.feed(frames[0], now=10.0))
        self.assertEqual(reasm.prune_expired(now=12.0), 1)

    def test_compact_payload_builders_preserve_nulls(self) -> None:
        snap = {
            "timestamp": 1795810000,
            "cpu": {"usage": 25.4, "load_1m": 1.5, "freq_mhz": None},
            "ram": {"used_gb": 12.1, "total_gb": 16.0, "usage_pct": 75.6, "swap_used_gb": 0.0},
            "battery": {"percentage": 88, "charging": True, "ac_connected": True, "time_remaining_min": 25},
            "network": {"download_kbps": 120.5, "upload_kbps": 32.0, "interface": "en0", "wifi_connected": True, "local_ip": "192.168.1.50"},
            "storage": {"used_gb": 420.0, "available_gb": 580.0, "total_gb": 1000.0, "usage_pct": 42.0},
            "gpu": {"usage": None, "power_mw": None},
            "temperature": {"celsius": None, "thermal_pressure": "nominal", "warning": False},
            "vpn": {"connected": True, "wireguard": True, "tunnel_name": "utun3"},
            "system": {"macos": "27.2.1", "hostname": "MacBook", "uptime_sec": 3600},
            "processes": [{"name": "WindowServer", "cpu_pct": 21.0, "mem_mb": 120.0}],
        }
        core = build_core_telemetry_payload(snap, 10)
        self.assertIsNone(core["gpu"]["u"])
        self.assertIsNone(core["tmp"]["c"])
        self.assertEqual(core["vpn"]["wg"], True)
        procs = build_processes_payload(snap, 10)
        self.assertEqual(procs["procs"][0]["n"], "WindowServer")


if __name__ == "__main__":
    unittest.main()
