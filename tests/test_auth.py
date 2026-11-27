import tempfile
import unittest
from pathlib import Path

from macmonitor.authentication import (
    AUTH_DOMAIN_TAG,
    AuthError,
    AuthManager,
    SlidingWindowRateLimiter,
    compute_auth_hmac,
    generate_pairing_key,
    load_or_create_pairing_key,
    verify_auth_hmac,
)
from macmonitor.config import SecurityConfig


class TestAuthentication(unittest.TestCase):
    def test_key_generation_and_fallback_file_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            key_file = Path(td) / "pairing.key"
            cfg = SecurityConfig(fallback_key_file=str(key_file))
            raw, src = load_or_create_pairing_key(cfg, allow_create=True, use_keychain=False)
            self.assertEqual(len(raw), 32)
            self.assertTrue(src.startswith("file:"))
            mode = key_file.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

            raw2, _ = load_or_create_pairing_key(cfg, allow_create=False, use_keychain=False)
            self.assertEqual(raw, raw2)

    def test_hmac_challenge_response_and_lockout(self) -> None:
        key = bytes.fromhex(generate_pairing_key())
        cfg = SecurityConfig(require_auth=True, max_auth_failures=3, auth_lockout_sec=30.0)
        mgr = AuthManager(key, cfg)

        nonce = mgr.issue_challenge("esp-1", now=100.0)
        self.assertFalse(mgr.is_authenticated("esp-1"))
        ok_cmd, reason = mgr.authorize_command("esp-1", now=100.5)
        self.assertFalse(ok_cmd)
        self.assertEqual(reason, "unauthenticated")

        good_hmac = compute_auth_hmac(key, nonce, AUTH_DOMAIN_TAG)
        self.assertTrue(verify_auth_hmac(key, nonce, good_hmac))
        self.assertFalse(verify_auth_hmac(key, nonce, "0" * 64))

        # Trigger 3 bad attempts -> lockout
        for _ in range(3):
            self.assertFalse(mgr.verify_response("esp-1", "a" * 64, now=101.0))

        with self.assertRaises(AuthError):
            mgr.issue_challenge("esp-1", now=105.0)

        # Fresh client succeeds
        nonce2 = mgr.issue_challenge("esp-2", now=105.0)
        good2 = compute_auth_hmac(key, nonce2, AUTH_DOMAIN_TAG)
        self.assertTrue(mgr.verify_response("esp-2", good2, now=106.0))
        self.assertTrue(mgr.is_authenticated("esp-2"))
        self.assertEqual(mgr.authorize_command("esp-2", now=106.5), (True, "ok"))

    def test_rate_limiter_sliding_window(self) -> None:
        rl = SlidingWindowRateLimiter(max_events=3, window_sec=5.0)
        self.assertTrue(rl.allow("c1", now=10.0))
        self.assertTrue(rl.allow("c1", now=11.0))
        self.assertTrue(rl.allow("c1", now=12.0))
        self.assertFalse(rl.allow("c1", now=13.0))
        self.assertTrue(rl.allow("c1", now=15.1))


if __name__ == "__main__":
    unittest.main()
