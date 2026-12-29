"""Password encoding and validation for individual ASP accounts."""
import hashlib
import hmac
import re
import secrets

ITERATIONS = 600_000
PARTNER_ID = re.compile(r"[a-z][a-z0-9_-]{2,39}\Z")


def hash_password(password: str) -> str:
    if not 12 <= len(password) <= 128:
        raise ValueError("Use a password between 12 and 128 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256\u0024{ITERATIONS}\u0024{salt.hex()}\u0024{digest.hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    # Unknown and disabled accounts still pay the KDF cost.
    try:
        scheme, rounds, salt, expected = (encoded or "").split("$")
        rounds = int(rounds)
        if scheme != "pbkdf2_sha256" or rounds != ITERATIONS or len(salt) != 32 or len(expected) != 64:
            raise ValueError()
        salt, expected = bytes.fromhex(salt), bytes.fromhex(expected)
    except (ValueError, TypeError):
        salt, expected, rounds = bytes(16), bytes(32), ITERATIONS
        encoded = None
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    return hmac.compare_digest(actual, expected) and bool(encoded)
