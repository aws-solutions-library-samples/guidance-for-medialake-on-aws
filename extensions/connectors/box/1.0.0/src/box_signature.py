"""Box webhook (v2) signature check, a pure function.

Per Box's webhook documentation: the signature is the base64 of
``HMAC-SHA256(key, body_bytes + BOX-DELIVERY-TIMESTAMP_bytes)``. Box sends one
signature per configured key (``BOX-SIGNATURE-PRIMARY`` signed with the primary key,
``BOX-SIGNATURE-SECONDARY`` with the secondary key) so keys can be rotated. A delivery
is valid when either header verifies against its own key. Deliveries whose timestamp is
more than 10 minutes old are refused (replay protection). Comparison is timing-safe.

No logging and no exceptions: any malformed input answers ``False``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime

MAX_AGE_SECONDS = 600
# shortcut: a delivery stamped up to 10 minutes in the future is also accepted, to
# tolerate clock skew between Box and the receiver; tighten if skew is never seen.
MAX_FUTURE_SECONDS = 600


def compute_signature(key: str, body: bytes, timestamp: str) -> str:
    """Base64 HMAC-SHA256 of ``body`` then ``timestamp`` bytes (UTF-8) under ``key``."""
    mac = hmac.new(key.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(body)
    mac.update(timestamp.encode("utf-8"))
    return base64.b64encode(mac.digest()).decode("ascii")


def _parse_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def verify_webhook_signature(
    body: bytes,
    headers: Mapping[str, str],
    primary_key: str | None,
    secondary_key: str | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    """True when the delivery is authentic and fresh.

    ``headers`` may use any header-name case. ``now`` is injectable for tests.
    """
    h = {str(k).lower(): v for k, v in headers.items()}
    timestamp = h.get("box-delivery-timestamp")
    if not timestamp or h.get("box-signature-version") != "1":
        return False
    if h.get("box-signature-algorithm") != "HmacSHA256":
        return False
    sent = _parse_timestamp(timestamp)
    if sent is None:
        return False
    age = ((now or datetime.now(UTC)) - sent).total_seconds()
    if age > MAX_AGE_SECONDS or age < -MAX_FUTURE_SECONDS:
        return False

    ok = False
    # Evaluate every pair without short-circuiting so timing does not reveal which matched.
    for key, header in (
        (primary_key, "box-signature-primary"),
        (secondary_key, "box-signature-secondary"),
    ):
        received = h.get(header)
        if not key or not received:
            continue
        expected = compute_signature(key, body, timestamp)
        if hmac.compare_digest(expected.encode("ascii"), received.encode("utf-8", "replace")):
            ok = True
    return ok
