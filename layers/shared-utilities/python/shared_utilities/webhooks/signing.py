"""Webhook signing primitives — HMAC, Standard Webhooks, timestamp tolerance.

Pure functions over bytes. No AWS, no I/O. Shared by inbound verification (the
webhooks ingress) and outbound signing (the follow-up webhook delivery channel), so a
signature Media Lake emits is checked by the same code that checks one it receives.

Everything that compares a secret-derived value uses :func:`constant_time_equals`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from enum import StrEnum

__all__ = [
    "DEFAULT_TOLERANCE_SECONDS",
    "STANDARD_WEBHOOKS_SECRET_PREFIX",
    "Encoding",
    "SignatureError",
    "check_timestamp",
    "constant_time_equals",
    "decode_standard_secret",
    "encode_digest",
    "hmac_sha256",
    "parse_rfc3339",
    "sign_standard_webhook",
    "verify_standard_webhook",
]

#: Five minutes either way — what fal, TwelveLabs and the Standard Webhooks spec all
#: recommend. A replay outside this window is refused even with a valid signature.
DEFAULT_TOLERANCE_SECONDS = 300

#: Standard Webhooks secrets are ``whsec_`` + base64 of the raw key bytes.
STANDARD_WEBHOOKS_SECRET_PREFIX = "whsec_"


class SignatureError(ValueError):
    """A signature or timestamp failed a check.

    ``code`` is a stable, non-sensitive reason for the delivery log and metrics. It is
    never returned to the sender verbatim beyond the generic 401.
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


class Encoding(StrEnum):
    """How a digest is written into a header."""

    HEX = "hex"
    BASE64 = "base64"


def constant_time_equals(left: str | bytes, right: str | bytes) -> bool:
    """Compare two values without leaking where they first differ."""
    left_bytes = left.encode("utf-8") if isinstance(left, str) else left
    right_bytes = right.encode("utf-8") if isinstance(right, str) else right
    return hmac.compare_digest(left_bytes, right_bytes)


def hmac_sha256(secret: str | bytes, message: bytes) -> bytes:
    """Raw HMAC-SHA256 of ``message`` keyed by ``secret``."""
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    return hmac.new(key, message, hashlib.sha256).digest()


def encode_digest(digest: bytes, encoding: Encoding | str) -> str:
    """Render a digest the way a sender writes it into a header."""
    if Encoding(encoding) is Encoding.HEX:
        return digest.hex()
    return base64.b64encode(digest).decode("ascii")


#: RFC 3339 ``date-time`` as senders write it in a header (Box: ``2016-07-11T10:10:33-07:00``).
_RFC3339 = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.\d{1,9})?"
    r"(?:([Zz])|([+-])(\d{2}):?(\d{2}))$"
)


def parse_rfc3339(value: str) -> int:
    """Epoch seconds of an RFC 3339 timestamp (fraction dropped).

    Raises:
        ValueError: when it is not a valid RFC 3339 ``date-time`` with a zone.
    """
    match = _RFC3339.match(value.strip()) if len(value) <= 64 else None
    if match is None:
        raise ValueError("not an RFC 3339 timestamp")
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    offset = timedelta(0)
    if match.group(8):
        offset = timedelta(hours=int(match.group(9)), minutes=int(match.group(10)))
        if match.group(8) == "-":
            offset = -offset
    moment = datetime(year, month, day, hour, minute, second, tzinfo=timezone(offset))
    return int(moment.timestamp())


def check_timestamp(
    timestamp: str | int,
    *,
    now: int,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    rfc3339: bool = False,
) -> int:
    """Return the timestamp as epoch seconds if it is within tolerance of ``now``.

    ``rfc3339`` reads an RFC 3339 ``date-time`` instead of integer epoch seconds.

    Raises:
        SignatureError: ``timestamp_invalid`` when it is not an integer (or, with
            ``rfc3339``, not an RFC 3339 timestamp), ``timestamp_out_of_tolerance`` when
            it is too old or too far in the future.
    """
    try:
        value = parse_rfc3339(str(timestamp)) if rfc3339 else int(str(timestamp).strip())
    except (TypeError, ValueError, OverflowError):
        raise SignatureError("timestamp_invalid", "timestamp is not valid") from None
    if abs(now - value) > tolerance_seconds:
        raise SignatureError(
            "timestamp_out_of_tolerance",
            f"timestamp is more than {tolerance_seconds}s from now",
        )
    return value


def decode_standard_secret(secret: str) -> bytes:
    """Key bytes of a Standard Webhooks secret (``whsec_<base64>``).

    A secret without the prefix is accepted as base64 too, since some senders show the
    bare value.
    """
    raw = secret.removeprefix(STANDARD_WEBHOOKS_SECRET_PREFIX)
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise SignatureError("secret_invalid", "secret is not valid base64") from None


def _standard_signed_content(msg_id: str, timestamp: int, body: bytes) -> bytes:
    return f"{msg_id}.{timestamp}.".encode() + body


def sign_standard_webhook(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    """The ``webhook-signature`` header value (``v1,<base64>``) for one message."""
    digest = hmac_sha256(
        decode_standard_secret(secret), _standard_signed_content(msg_id, timestamp, body)
    )
    return f"v1,{encode_digest(digest, Encoding.BASE64)}"


def verify_standard_webhook(
    secrets: Iterable[str],
    *,
    msg_id: str,
    timestamp: str,
    signature_header: str,
    body: bytes,
    now: int,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> None:
    """Verify a Standard Webhooks delivery against any of ``secrets``.

    The header may carry several space-separated signatures (a sender rotating keys);
    one valid ``v1`` signature under one secret is enough. Unknown versions are
    ignored rather than refused, as the spec requires.

    Raises:
        SignatureError: on a missing field, a timestamp outside tolerance, or no match.
    """
    if not msg_id or not timestamp or not signature_header:
        raise SignatureError("signature_missing", "webhook-id, -timestamp and -signature required")
    ts = check_timestamp(timestamp, now=now, tolerance_seconds=tolerance_seconds)

    presented = []
    for part in signature_header.split():
        version, _, value = part.partition(",")
        if version == "v1" and value:
            presented.append(value)
    if not presented:
        raise SignatureError("signature_missing", "no v1 signature in header")

    content = _standard_signed_content(msg_id, ts, body)
    for secret in secrets:
        if not secret:
            continue
        expected = encode_digest(hmac_sha256(decode_standard_secret(secret), content), "base64")
        if any(constant_time_equals(expected, value) for value in presented):
            return
    raise SignatureError("signature_mismatch")
