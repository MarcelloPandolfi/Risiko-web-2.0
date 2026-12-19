"""Pure-Python RFC 6238 TOTP and backup recovery code utilities (stdlib only)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from django.contrib.auth.hashers import check_password, make_password

DEFAULT_STEP = 30
DEFAULT_DIGITS = 6
DEFAULT_ISSUER = 'Risk Web 2.0'
DEFAULT_BACKUP_CODE_COUNT = 8


def generate_secret(num_bytes: int = 20) -> str:
    """Generate a Base32-encoded TOTP shared secret (default 160-bit)."""
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode('ascii').rstrip('=')


def format_secret_for_display(secret: str) -> str:
    """Format a Base32 secret into 4-character groups for manual entry."""
    clean = secret.strip().replace(' ', '').upper()
    return ' '.join(clean[i:i + 4] for i in range(0, len(clean), 4))


def _decode_base32_secret(secret: str) -> bytes:
    normalized = secret.strip().replace(' ', '').upper()
    if not normalized:
        raise ValueError('TOTP secret must not be empty.')
    padding = '=' * ((8 - len(normalized) % 8) % 8)
    return base64.b32decode(normalized + padding, casefold=True)


def generate_hotp(secret: str, counter: int, digits: int = DEFAULT_DIGITS) -> str:
    """Compute an RFC 4226 HOTP value using HMAC-SHA1."""
    if counter < 0:
        raise ValueError('Counter must be non-negative.')
    key = _decode_base32_secret(secret)
    msg = struct.pack('>Q', counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = (
        ((digest[offset] & 0x7F) << 24)
        | ((digest[offset + 1] & 0xFF) << 16)
        | ((digest[offset + 2] & 0xFF) << 8)
        | (digest[offset + 3] & 0xFF)
    )
    otp = binary % (10 ** digits)
    return str(otp).zfill(digits)


def generate_totp(
    secret: str,
    for_time: float | int | None = None,
    step: int = DEFAULT_STEP,
    digits: int = DEFAULT_DIGITS,
) -> str:
    """Compute an RFC 6238 TOTP code (6-digit, 30s step, HMAC-SHA1 by default)."""
    timestamp = time.time() if for_time is None else float(for_time)
    counter = int(timestamp // step)
    return generate_hotp(secret, counter, digits=digits)


def verify_totp_with_counter(
    secret: str,
    code: str,
    for_time: float | int | None = None,
    step: int = DEFAULT_STEP,
    digits: int = DEFAULT_DIGITS,
    valid_window: int = 1,
) -> tuple[bool, int | None]:
    """Verify a TOTP code within +/- valid_window time steps and return (is_valid, matched_counter)."""
    if not secret or not code:
        return False, None
    cleaned = code.strip().replace(' ', '').replace('-', '')
    if len(cleaned) != digits or not cleaned.isdigit():
        return False, None
    timestamp = time.time() if for_time is None else float(for_time)
    base_counter = int(timestamp // step)
    try:
        for offset in range(-valid_window, valid_window + 1):
            counter = base_counter + offset
            if counter < 0:
                continue
            expected = generate_hotp(secret, counter, digits=digits)
            if hmac.compare_digest(expected, cleaned):
                return True, counter
    except (ValueError, TypeError):
        return False, None
    return False, None


def verify_totp(
    secret: str,
    code: str,
    for_time: float | int | None = None,
    step: int = DEFAULT_STEP,
    digits: int = DEFAULT_DIGITS,
    valid_window: int = 1,
) -> bool:
    """Verify a TOTP code within +/- valid_window time steps using constant-time comparison."""
    is_valid, _ = verify_totp_with_counter(
        secret=secret,
        code=code,
        for_time=for_time,
        step=step,
        digits=digits,
        valid_window=valid_window,
    )
    return is_valid


def get_provisioning_uri(
    secret: str,
    account_name: str,
    issuer: str = DEFAULT_ISSUER,
    digits: int = DEFAULT_DIGITS,
    period: int = DEFAULT_STEP,
) -> str:
    """Build an otpauth://totp/ provisioning URI compatible with Authenticator apps."""
    clean_secret = secret.strip().replace(' ', '').upper()
    label = f'{quote(issuer)}:{quote(account_name)}'
    return (
        f'otpauth://totp/{label}'
        f'?secret={quote(clean_secret)}'
        f'&issuer={quote(issuer)}'
        f'&algorithm=SHA1'
        f'&digits={digits}'
        f'&period={period}'
    )


def normalize_backup_code(code: str) -> str:
    """Normalize a backup recovery code for hashing/comparison."""
    return code.strip().replace('-', '').replace(' ', '').upper()


def hash_backup_code(code: str) -> str:
    """Return a salted Django password hash of a normalized backup recovery code."""
    normalized = normalize_backup_code(code)
    return make_password(normalized)


def _legacy_sha256_backup_hash(normalized: str) -> str:
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def generate_backup_codes(count: int = DEFAULT_BACKUP_CODE_COUNT) -> tuple[list[str], list[str]]:
    """Generate human-readable backup recovery codes (XXXX-XXXX) and their hashes."""
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # unambiguous characters
    plaintext_codes: list[str] = []
    hashed_codes: list[str] = []
    seen: set[str] = set()
    while len(plaintext_codes) < count:
        part1 = ''.join(secrets.choice(alphabet) for _ in range(4))
        part2 = ''.join(secrets.choice(alphabet) for _ in range(4))
        code = f'{part1}-{part2}'
        if code in seen:
            continue
        seen.add(code)
        plaintext_codes.append(code)
        hashed_codes.append(hash_backup_code(code))
    return plaintext_codes, hashed_codes


def verify_backup_code_hash(code: str, stored_hashes: list[str]) -> int | None:
    """Return index of matching hash in stored_hashes, or None if no match."""
    if not code or not stored_hashes:
        return None
    normalized = normalize_backup_code(code)
    legacy_candidate: str | None = None
    for idx, stored in enumerate(stored_hashes):
        if not isinstance(stored, str) or not stored:
            continue
        if '$' in stored:
            if check_password(normalized, stored):
                return idx
        elif len(stored) == 64:
            if legacy_candidate is None:
                legacy_candidate = _legacy_sha256_backup_hash(normalized)
            if hmac.compare_digest(stored, legacy_candidate):
                return idx
    return None
