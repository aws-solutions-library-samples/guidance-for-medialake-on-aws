"""ULID generation — pure Python, no dependencies, no AWS imports.

The platform's resource identities (see :mod:`shared_utilities.resource_ids`)
are ULIDs: stable under rename *and* lexicographically time-sortable, so a
catalog can page by creation order without a secondary index.

Crockford base32, 26 characters: 10 chars of millisecond timestamp followed by
16 chars of randomness. Monotonic within a millisecond so two resources created
in the same millisecond still sort by creation order.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime

# Crockford base32 — excludes I, L, O, U to avoid transcription ambiguity.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ENCODED_TIME_LEN = 10
_ENCODED_RANDOM_LEN = 16
ULID_LENGTH = _ENCODED_TIME_LEN + _ENCODED_RANDOM_LEN

_RANDOM_BITS = _ENCODED_RANDOM_LEN * 5  # 80 bits
_MAX_RANDOM = (1 << _RANDOM_BITS) - 1

_lock = threading.Lock()
_last_ms = -1
_last_random = 0


def _encode(value: int, length: int) -> str:
    """Encode ``value`` as ``length`` Crockford base32 characters."""
    chars = [""] * length
    for i in range(length - 1, -1, -1):
        chars[i] = _ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


def new_ulid(*, timestamp_ms: int | None = None) -> str:
    """Generate a new ULID.

    Monotonic: when called twice in the same millisecond the random component is
    incremented rather than redrawn, so the second ULID always sorts after the
    first. Falls forward to the next millisecond if the 80-bit random space for
    the current millisecond is exhausted (practically unreachable).
    """
    global _last_ms, _last_random

    now_ms = timestamp_ms if timestamp_ms is not None else int(datetime.now(UTC).timestamp() * 1000)

    with _lock:
        if now_ms == _last_ms:
            if _last_random >= _MAX_RANDOM:
                now_ms += 1
                randomness = int.from_bytes(os.urandom(10), "big")
            else:
                randomness = _last_random + 1
        else:
            randomness = int.from_bytes(os.urandom(10), "big")
        _last_ms = now_ms
        _last_random = randomness

    return _encode(now_ms, _ENCODED_TIME_LEN) + _encode(randomness, _ENCODED_RANDOM_LEN)


def is_valid_ulid(value: str) -> bool:
    """Whether ``value`` is a syntactically valid ULID."""
    if not isinstance(value, str) or len(value) != ULID_LENGTH:
        return False
    return all(char in _ALPHABET for char in value.upper())


def ulid_timestamp_ms(value: str) -> int:
    """Extract the millisecond timestamp encoded in a ULID.

    Raises :class:`ValueError` when ``value`` is not a valid ULID.
    """
    if not is_valid_ulid(value):
        raise ValueError(f"'{value}' is not a valid ULID")
    result = 0
    for char in value.upper()[:_ENCODED_TIME_LEN]:
        result = (result << 5) | _ALPHABET.index(char)
    return result
