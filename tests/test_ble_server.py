import asyncio
import base64
import json
import logging
import unittest

from macmonitor.authentication import AUTH_DOMAIN_TAG, AuthManager, compute_auth_hmac, generate_pairing_key
from macmonitor.ble_server import MacMonitorBLEServer, MockBLEBackend
from macmonitor.collector import TelemetryCollector
from macmonitor.config import AppConfig
from macmonitor.protocol import (
    CHAR_AUTH_UUID,
    CHAR_COMMANDS_UUID,
    CHAR_STATUS_UUID,
    CHAR_TELEMETRY_UUID,
    MessageType,
    PacketReassembler,
    encode_message,
)


class TestBLEServer(unittest.IsolatedAsyncioTestCase):
    async def test_auth_command_and_telemetry_flow(self) -> None:
        cfg = AppConfig()
        cfg.ble.backend = "mock"
        cfg.security.require_auth = True
        cfg.security.max_commands_per_window = 3
        cfg.security.command_window_sec = 5.0

        key = bytes.fromhex(generate_pairing_key())
        auth = AuthManager(key, cfg.security)
        collector = TelemetryCollector(cfg.telemetry)
        backend = MockBLEBackend()
        logger = logging.getLogger("test_ble")

        server = MacMonitorBLEServer(cfg, collector, auth, logger, backend=backend)
        await backend.start(cfg.ble.device_name, server.build_device_info(), server.handle_backend_event)

        central_id = "11111111-2222-3333-4444-555555555555"

        # Subscribe to status -> should receive AUTH_CHALLENGE
        await backend.simulate_event(
            {"event": "subscribed", "central": central_id, "char": CHAR_STATUS_UUID, "max_update_len": 182}
        )
        await backend.simulate_event(
            {"event": "subscribed", "central": central_id, "char": CHAR_TELEMETRY_UUID, "max_update_len": 182}
        )

        reasm = PacketReassembler()
        challenge_msg = None
        for char_uuid, raw, _ in backend.notifications:
            if char_uuid == CHAR_STATUS_UUID:
                res = reasm.feed(raw)
                if res and res[0].msg_type == MessageType.AUTH_CHALLENGE:
                    challenge_msg = json.loads(res[1].decode("utf-8"))
        self.assertIsNotNone(challenge_msg)
        nonce = bytes.fromhex(challenge_msg["nonce"])  # type: ignore[index]

        # Unauthenticated command must be rejected
        backend.notifications.clear()
        unauth_cmd = encode_message(MessageType.COMMAND, 1, {"cmd": "ping"}, mtu=185)[0]
        await backend.simulate_event(
            {
                "event": "write",
                "central": central_id,
                "char": CHAR_COMMANDS_UUID,
                "data_b64": base64.b64encode(unauth_cmd).decode("ascii"),
            }
        )
        err_res = reasm.feed(backend.notifications[-1][1])
        self.assertIsNotNone(err_res)
        self.assertEqual(err_res[0].msg_type, MessageType.ERROR_EVENT)  # type: ignore[index]

        # Telemetry push before auth must send 0 notifications
        backend.notifications.clear()
        await server.push_telemetry_tick()
        self.assertEqual(len(backend.notifications), 0)

        # Authenticate via HMAC-SHA256
        hmac_hex = compute_auth_hmac(key, nonce, AUTH_DOMAIN_TAG)
        auth_resp = encode_message(MessageType.AUTH_RESPONSE, 2, {"hmac": hmac_hex}, mtu=185)[0]
        await backend.simulate_event(
            {
                "event": "write",
                "central": central_id,
                "char": CHAR_AUTH_UUID,
                "data_b64": base64.b64encode(auth_resp).decode("ascii"),
            }
        )
        ok_res = reasm.feed(backend.notifications[-1][1])
        self.assertIsNotNone(ok_res)
        self.assertEqual(ok_res[0].msg_type, MessageType.AUTH_RESULT)  # type: ignore[index]
        self.assertTrue(json.loads(ok_res[1].decode())["ok"])  # type: ignore[index]

        # Telemetry push after auth delivers TELEMETRY_CORE + TELEMETRY_PROCS
        backend.notifications.clear()
        await server.push_telemetry_tick(force_processes=True)
        self.assertGreaterEqual(len(backend.notifications), 2)

        # Valid command + rate limit check (max 3 in window)
        for i in range(4):
            cmd_f = encode_message(MessageType.COMMAND, 10 + i, {"cmd": "page_sync", "page": 2}, mtu=185)[0]
            await backend.simulate_event(
                {
                    "event": "write",
                    "central": central_id,
                    "char": CHAR_COMMANDS_UUID,
                    "data_b64": base64.b64encode(cmd_f).decode("ascii"),
                }
            )
        last_res = reasm.feed(backend.notifications[-1][1])
        self.assertIsNotNone(last_res)
        self.assertEqual(last_res[0].msg_type, MessageType.ERROR_EVENT)  # type: ignore[index]
        self.assertEqual(json.loads(last_res[1].decode())["err"], "rate_limited")  # type: ignore[index]

        await server.stop()
        self.assertTrue(backend.stopped)


if __name__ == "__main__":
    unittest.main()
