"""Site password and session secret, stored under the data directory.

The password is stored only as a salted scrypt hash. Files are written with
owner-only permissions.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import defaultdict
from pathlib import Path

_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
MIN_PASSWORD_LENGTH = 12
API_KEY_FILE = "openai-api-key.txt"
CLOUDFLARE_TOKEN_FILE = "cloudflare-token.txt"


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def save_api_key(data_dir: Path, key: str) -> None:
    _write_private(data_dir / API_KEY_FILE, key.strip())


def clean_token(raw: str) -> str:
    """Cloudflare tokens are letters, digits, '-' and '_' only. Drop anything else a paste can add
    (BOM, line breaks, spaces, quotes): one stray character makes Node reject the whole header."""
    return "".join(c for c in raw if c.isascii() and (c.isalnum() or c in "-_"))


def save_cloudflare_token(data_dir: Path, token: str) -> None:
    _write_private(data_dir / CLOUDFLARE_TOKEN_FILE, clean_token(token))


def load_cloudflare_token(data_dir: Path) -> str | None:
    path = data_dir / CLOUDFLARE_TOKEN_FILE
    if not path.exists():
        return None
    return clean_token(path.read_text(encoding="utf-8-sig")) or None


def has_api_key(data_dir: Path) -> bool:
    return bool(os.environ.get("OPENAI_API_KEY")) or (data_dir / API_KEY_FILE).exists()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return json.dumps({"salt": salt.hex(), "hash": digest.hex()})


def verify_password(password: str, stored: str) -> bool:
    record = json.loads(stored)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(record["salt"]), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), record["hash"])


def set_password(data_dir: Path, password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    _write_private(data_dir / "site-password.json", hash_password(password))


def load_password_hash(data_dir: Path) -> str | None:
    path = data_dir / "site-password.json"
    return path.read_text(encoding="utf-8") if path.exists() else None


def session_secret(data_dir: Path) -> str:
    """Secret used to sign session cookies; created on first use."""
    path = data_dir / "session-secret.txt"
    if not path.exists():
        _write_private(path, secrets.token_urlsafe(48))
    return path.read_text(encoding="utf-8").strip()


class LoginThrottle:
    """Slows down password guessing: 5 failures per address locks it for 15 minutes."""

    def __init__(self, max_failures: int = 5, lockout_seconds: int = 900) -> None:
        self._max = max_failures
        self._lockout = lockout_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        recent = [t for t in self._failures[key] if now - t < self._lockout]
        self._failures[key] = recent
        return recent

    def is_locked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key, time.monotonic())) >= self._max

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._failures[key].append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
