"""Authentication, Keychain pairing key management, and command rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .config import SecurityConfig


class AuthError(RuntimeError):
    """Raised on pairing key or authentication failure."""


def generate_pairing_key() -> str:
    """Generate a fresh 256-bit (64 hex char) pairing secret."""
    return secrets.token_hex(32)


def _keychain_get(service: str, account: str) -> str | None:
    try:
        res = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode == 0:
            val = res.stdout.strip()
            if len(val) == 64:
                return val
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _keychain_set(service: str, account: str, secret_hex: str) -> bool:
    try:
        res = subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-s",
                service,
                "-a",
                account,
                "-w",
                secret_hex,
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def load_or_create_pairing_key(
    cfg: SecurityConfig,
    *,
    allow_create: bool = True,
    use_keychain: bool = True,
) -> tuple[bytes, str]:
    """Load the 32-byte pairing key from Keychain (or 0600 fallback file), or create one."""
    env_key = os.environ.get("MACMONITOR_PAIRING_KEY", "").strip()
    if env_key:
        try:
            raw = bytes.fromhex(env_key)
            if len(raw) == 32:
                return raw, "env"
        except ValueError as exc:
            raise AuthError("MACMONITOR_PAIRING_KEY must be 64 hex characters") from exc

    if use_keychain:
        kc_hex = _keychain_get(cfg.keychain_service, cfg.keychain_account)
        if kc_hex:
            return bytes.fromhex(kc_hex), "keychain"

    key_path = Path(cfg.fallback_key_file)
    if key_path.is_file():
        hex_val = key_path.read_text(encoding="utf-8").strip()
        try:
            raw = bytes.fromhex(hex_val)
            if len(raw) == 32:
                return raw, f"file:{key_path}"
        except ValueError as exc:
            raise AuthError(f"Corrupted pairing key in {key_path}") from exc

    if not allow_create:
        raise AuthError("No pairing key found; run 'macmonitor pair-init'")

    new_hex = generate_pairing_key()
    if use_keychain and _keychain_set(cfg.keychain_service, cfg.keychain_account, new_hex):
        return bytes.fromhex(new_hex), "keychain"

    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(new_hex + "\n", encoding="utf-8")
    os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)
    return bytes.fromhex(new_hex), f"file:{key_path}"


def rotate_pairing_key(cfg: SecurityConfig, use_keychain: bool = True) -> tuple[str, str]:
    """Generate and persist a brand-new 256-bit pairing key."""
    new_hex = generate_pairing_key()
    if use_keychain and _keychain_set(cfg.keychain_service, cfg.keychain_account, new_hex):
        return new_hex, "keychain"
    key_path = Path(cfg.fallback_key_file)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(new_hex + "\n", encoding="utf-8")
    os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)
    return new_hex, f"file:{key_path}"


AUTH_DOMAIN_TAG = "MacMonitor-v2"


def compute_auth_hmac(
    pairing_key: bytes, nonce: bytes, client_id: str = AUTH_DOMAIN_TAG
) -> str:
    """Compute HMAC-SHA256 hex digest over nonce || domain/client context."""
    msg = nonce + client_id.encode("utf-8")
    return hmac.new(pairing_key, msg, hashlib.sha256).hexdigest()


def verify_auth_hmac(
    pairing_key: bytes,
    nonce: bytes,
    candidate_hex: str,
    client_id: str = AUTH_DOMAIN_TAG,
) -> bool:
    """Constant-time verification of client challenge response."""
    if not isinstance(candidate_hex, str) or len(candidate_hex) != 64:
        return False
    expected = compute_auth_hmac(pairing_key, nonce, client_id)
    return hmac.compare_digest(expected.lower(), candidate_hex.lower())


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter for BLE commands."""

    def __init__(self, max_events: int, window_sec: float) -> None:
        self.max_events = max(1, int(max_events))
        self.window_sec = max(0.5, float(window_sec))
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        bucket = self._buckets.setdefault(key, deque())
        cutoff = ts - self.window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_events:
            return False
        bucket.append(ts)
        return True

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._buckets.clear()
        else:
            self._buckets.pop(key, None)


@dataclass
class ClientSession:
    client_id: str
    nonce: bytes
    issued_at: float
    authenticated: bool = False
    failures: int = 0
    locked_until: float = 0.0
    last_seen: float = field(default_factory=time.monotonic)


class AuthManager:
    """Manages per-central challenges, lockout protection, and command gating."""

    def __init__(self, pairing_key: bytes, cfg: SecurityConfig) -> None:
        self._pairing_key = pairing_key
        self.cfg = cfg
        self.sessions: dict[str, ClientSession] = {}
        self.rate_limiter = SlidingWindowRateLimiter(
            max_events=cfg.max_commands_per_window,
            window_sec=cfg.command_window_sec,
        )

    def issue_challenge(self, client_id: str, now: float | None = None) -> bytes:
        ts = time.monotonic() if now is None else now
        prev = self.sessions.get(client_id)
        if prev and ts < prev.locked_until:
            raise AuthError("Client temporarily locked out due to repeated auth failures")
        if (
            prev
            and not prev.authenticated
            and prev.failures == 0
            and (ts - prev.issued_at) < 5.0
        ):
            prev.last_seen = ts
            return prev.nonce
        nonce = os.urandom(16)
        failures = prev.failures if prev else 0
        locked_until = prev.locked_until if prev else 0.0
        self.sessions[client_id] = ClientSession(
            client_id=client_id,
            nonce=nonce,
            issued_at=ts,
            authenticated=not self.cfg.require_auth,
            failures=failures,
            locked_until=locked_until,
            last_seen=ts,
        )
        return nonce

    def verify_response(
        self, client_id: str, response_hex: str, now: float | None = None
    ) -> bool:
        ts = time.monotonic() if now is None else now
        session = self.sessions.get(client_id)
        if session is None:
            return False
        if ts < session.locked_until:
            return False
        if (ts - session.issued_at) > 30.0:
            session.failures += 1
            return False

        if verify_auth_hmac(self._pairing_key, session.nonce, response_hex, AUTH_DOMAIN_TAG):
            session.authenticated = True
            session.failures = 0
            session.locked_until = 0.0
            session.last_seen = ts
            return True

        session.authenticated = False
        session.failures += 1
        if session.failures >= self.cfg.max_auth_failures:
            session.locked_until = ts + self.cfg.auth_lockout_sec
        return False

    def is_authenticated(self, client_id: str) -> bool:
        if not self.cfg.require_auth:
            return True
        session = self.sessions.get(client_id)
        return bool(session and session.authenticated)

    def authorize_command(self, client_id: str, now: float | None = None) -> tuple[bool, str]:
        ts = time.monotonic() if now is None else now
        if self.cfg.require_auth and not self.is_authenticated(client_id):
            return False, "unauthenticated"
        if not self.rate_limiter.allow(client_id, now=ts):
            return False, "rate_limited"
        if client_id in self.sessions:
            self.sessions[client_id].last_seen = ts
        return True, "ok"

    def drop_session(self, client_id: str) -> None:
        self.sessions.pop(client_id, None)
        self.rate_limiter.reset(client_id)
