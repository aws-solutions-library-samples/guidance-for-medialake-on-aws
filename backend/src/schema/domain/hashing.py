"""One canonical JSON encoding and one content hash for the schema service.

Every hash the service computes over a record or a document — a compiled artifact, the
effective mount table, a capability document, an ETag — has to answer "is this the same
logical content?", so they all need the same encoding: keys sorted, no whitespace, and a
DynamoDB number encoded like a Python one.

The number rule is the one that bit. Every numeric value read back from DynamoDB is a
:class:`~decimal.Decimal`, which ``json.dumps`` refuses outright. ``default=str`` fixes the
crash and breaks the hash: a freshly built document holds ``0`` while a re-read one holds
``Decimal("0")``, and the two would hash differently. Integral Decimals therefore encode as
``int`` and fractional ones as ``float``. Any other non-JSON value (a ``datetime``, an enum
that is not a ``str``) encodes as its ``str``.

Callers keep their own framing on top: an ETag is truncated and quoted, a capability hash
is prefixed with the tenant so two tenants never share one.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

__all__ = ["canonical_hash", "canonical_json"]


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return str(value)


def canonical_json(value: Any) -> str:
    """``value`` as canonical JSON: sorted keys, compact separators, DynamoDB-safe numbers."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_default)


def canonical_hash(value: Any, *, prefix: str = "") -> str:
    """The SHA-256 hex digest of ``prefix`` followed by ``value``'s canonical JSON."""
    return hashlib.sha256(f"{prefix}{canonical_json(value)}".encode()).hexdigest()
