"""致知 PBKDF2 password hashing compatible with existing persisted values."""

from __future__ import annotations

import hashlib
import hmac
import secrets

PBKDF2_ITERATIONS = 600_000
PBKDF2_ALGORITHM = "sha256"
MAX_PASSWORD_LENGTH = 1024
MAX_VERIFY_ITERATIONS = 2_000_000


def hash_password(password: str) -> str:
    """Hash one plaintext password with a random 128-bit salt."""

    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError("Password exceeds maximum allowed length.")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        bytes.fromhex(salt),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_{PBKDF2_ALGORITHM}${PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Return whether plaintext matches one persisted 致知 hash."""

    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        scheme, iterations_text, salt, digest = stored_hash.split("$", 3)
        if scheme != f"pbkdf2_{PBKDF2_ALGORITHM}":
            return False
        iterations = int(iterations_text)
        if iterations < 1 or iterations > MAX_VERIFY_ITERATIONS:
            return False
        candidate = hashlib.pbkdf2_hmac(
            PBKDF2_ALGORITHM,
            password.encode("utf-8"),
            bytes.fromhex(salt),
            iterations,
        ).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, digest)
