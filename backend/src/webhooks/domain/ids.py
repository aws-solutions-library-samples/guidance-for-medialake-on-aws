"""Identifiers — endpoint ids, delivery ids, pre-minted execution names, dedupe keys."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets

__all__ = [
    "DELIVERY_ID_PREFIX",
    "ENDPOINT_ID_PATTERN",
    "ENDPOINT_ID_PREFIX",
    "SINGLE_USE_DEDUPE_KEY",
    "dedupe_key",
    "execution_name",
    "is_endpoint_id",
    "new_delivery_id",
    "new_endpoint_id",
]

ENDPOINT_ID_PREFIX = "whk_"
DELIVERY_ID_PREFIX = "dlv_"
#: 160 bits of CSPRNG output, base32 lower-case without padding = 32 chars.
ENDPOINT_ID_PATTERN = re.compile(r"^whk_[a-z2-7]{32}$")

#: The one dedupe key every delivery to a single-use endpoint shares.
SINGLE_USE_DEDUPE_KEY = "single-use"

#: Step Functions execution names are at most 80 characters.
_MAX_EXECUTION_NAME = 80
#: Idempotency keys longer than this are hashed in anyway; this only bounds input.
MAX_IDEMPOTENCY_KEY_CHARS = 256


def _b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode("ascii").rstrip("=").lower()


def new_endpoint_id() -> str:
    return ENDPOINT_ID_PREFIX + _b32(secrets.token_bytes(20))


def is_endpoint_id(value: str) -> bool:
    """Cheap shape check so garbage paths never reach a table read."""
    return bool(ENDPOINT_ID_PATTERN.match(value or ""))


def new_delivery_id() -> str:
    return DELIVERY_ID_PREFIX + _b32(secrets.token_bytes(15))


def dedupe_key(
    *,
    idempotency_key: str | None,
    sender_delivery_id: str | None,
    body_sha256: str,
) -> str:
    """The key a repeat delivery of the same request collides on.

    Preference: the caller's ``Idempotency-Key``, then a sender-assigned delivery id
    the signature covers (Standard Webhooks ``webhook-id``, fal request id, TwelveLabs
    body ``id``), then the body hash. The body hash is the weakest — two genuinely
    distinct requests with identical bodies collapse into one — which is why it is last.
    """
    if idempotency_key:
        basis = "idem:" + idempotency_key[:MAX_IDEMPOTENCY_KEY_CHARS]
    elif sender_delivery_id:
        basis = "sender:" + sender_delivery_id[:MAX_IDEMPOTENCY_KEY_CHARS]
    else:
        basis = "body:" + body_sha256
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def execution_name(pipeline_id: str, endpoint_id: str, key: str) -> str:
    """The execution name a webhook-triggered run starts under.

    Deterministic in (endpoint, dedupe key), so a sender retry maps to the same name and
    Step Functions refuses a second start. Same ``{pipelineId}-{16 hex}`` shape the
    trigger worker mints for every other producer.
    """
    digest = hashlib.sha256(f"{endpoint_id}:{key}".encode()).hexdigest()[:16]
    name = f"{pipeline_id}-{digest}"
    if len(name) > _MAX_EXECUTION_NAME:
        raise ValueError("pipeline id too long for an execution name")
    return name
