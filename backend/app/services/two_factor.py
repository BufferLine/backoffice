"""Two-factor authentication with an authenticator app (Google Authenticator, 1Password, ...).

TOTP (RFC 6238): HMAC-SHA1 over the 30-second time step, 6 digits, the de facto settings every
authenticator app uses. A code is accepted one step early or late (clock drift) and only once
(users.totp_last_step). Ten recovery codes, stored as hashes, each work once instead of a code.
"""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote, urlencode

import qrcode
import qrcode.image.svg

from app.models.user import User

STEP = 30
DIGITS = 6
WINDOW = 1  # steps either side
ISSUER = "Backoffice"
RECOVERY_CODES = 10
# Wrong codes in a row (after the right password) before codes are refused for a while: the
# per-IP rate limit alone lets many addresses guess a 6-digit code (RFC 6238 section 5.2).
MAX_FAILURES = 10
LOCK = timedelta(minutes=15)
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i


def new_secret() -> str:
    """160 random bits, base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def code_at(secret: str, step: int, digits: int = DIGITS, digest=hashlib.sha1) -> str:
    mac = hmac.new(_key(secret), struct.pack(">Q", step), digest).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** digits).zfill(digits)


def current_step(now: Optional[float] = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def matching_step(secret: str, code: str, now: Optional[float] = None) -> Optional[int]:
    """The time step whose code this is (within the window), else None."""
    code = re.sub(r"\s", "", code or "")
    if not re.fullmatch(r"\d{6}", code):
        return None
    step = current_step(now)
    for candidate in range(step - WINDOW, step + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, candidate), code):
            return candidate
    return None


def otpauth_uri(secret: str, email: str, issuer: str = ISSUER) -> str:
    label = quote(f"{issuer}:{email}")
    query = urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": STEP})
    return f"otpauth://totp/{label}?{query}"


def qr_svg(uri: str) -> str:
    image = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    return image.to_string(encoding="unicode")


def _normalize_recovery(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (code or "").lower())


def _hash_recovery(code: str) -> str:
    return hashlib.sha256(_normalize_recovery(code).encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], list[str]]:
    """(codes to show once, hashes to store). Codes look like 'abcde-fghjk' (about 50 bits)."""
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes, [_hash_recovery(c) for c in codes]


def enabled(user: User) -> bool:
    return bool(user.totp_secret and user.totp_enabled_at)


def locked(user: User) -> bool:
    return user.totp_locked_until is not None and user.totp_locked_until > datetime.now(timezone.utc)


def check(user: User, code: str) -> Optional[str]:
    """Accept an authenticator code or an unused recovery code, and record its use.

    Returns "totp" or "recovery", or None if wrong (or a code already used, or codes are refused
    for now: see locked()). A wrong code counts towards the lock. Either way the user row changed:
    the caller locks it first (SELECT ... FOR UPDATE, so two requests can't use one code) and
    commits, also before refusing.
    """
    if not enabled(user) or not code or locked(user):
        return None
    result = None
    step = matching_step(user.totp_secret, code)
    if step is not None:
        if user.totp_last_step is None or step > user.totp_last_step:  # else replayed
            user.totp_last_step = step
            result = "totp"
    else:
        hashes = list(user.totp_recovery_hashes or [])
        hashed = _hash_recovery(code)
        if _normalize_recovery(code) and hashed in hashes:
            hashes.remove(hashed)
            user.totp_recovery_hashes = hashes
            result = "recovery"
    if result:
        user.totp_failures = 0
    else:
        user.totp_failures = (user.totp_failures or 0) + 1
        if user.totp_failures >= MAX_FAILURES:
            user.totp_failures = 0
            user.totp_locked_until = datetime.now(timezone.utc) + LOCK
    return result


def turn_on(user: User, secret: str, step: int) -> list[str]:
    codes, hashes = new_recovery_codes()
    user.totp_secret = secret
    user.totp_enabled_at = datetime.now(timezone.utc)
    user.totp_last_step = step
    user.totp_recovery_hashes = hashes
    return codes


def turn_off(user: User) -> None:
    user.totp_secret = None
    user.totp_enabled_at = None
    user.totp_last_step = None
    user.totp_recovery_hashes = None
    user.totp_failures = 0
    user.totp_locked_until = None
