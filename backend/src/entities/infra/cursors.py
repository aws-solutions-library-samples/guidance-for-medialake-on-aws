"""Signed, bound cursors for entity list reads.

A cursor carries a ``search_after`` position. It is HMAC-SHA256 signed with the
Entity Service cursor key over that position and a binding (tenant, principal,
entity, filters) that the reader supplies again, so a client cannot forge a position
or replay a cursor under another tenant, principal, entity or filter set.

The key lives in Secrets Manager (``ENTITY_CURSOR_SECRET_ARN``). Rotation keeps the
previous version valid: cursors are verified against ``AWSCURRENT`` and then
``AWSPREVIOUS``, and always signed with ``AWSCURRENT``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Final

__all__ = ["CursorError", "decode_cursor", "encode_cursor"]

_VERSION: Final[int] = 3
_KEY_TTL_SECONDS: Final[int] = 300
_cache: dict[str, tuple[float, list[bytes]]] = {}


class CursorError(ValueError):
    """The cursor is malformed, forged, or bound to another request."""


def _secrets_client() -> Any:
    import boto3

    return boto3.client("secretsmanager")


def _keys() -> list[bytes]:
    """``[current, previous?]`` key bytes, cached briefly per process."""
    arn = os.environ.get("ENTITY_CURSOR_SECRET_ARN", "")
    if not arn:
        raise RuntimeError("ENTITY_CURSOR_SECRET_ARN is not set")
    cached = _cache.get(arn)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    client = _secrets_client()
    keys = [
        client.get_secret_value(SecretId=arn, VersionStage="AWSCURRENT")["SecretString"].encode(
            "utf-8"
        )
    ]
    try:
        previous = client.get_secret_value(SecretId=arn, VersionStage="AWSPREVIOUS")
        keys.append(previous["SecretString"].encode("utf-8"))
    except Exception:  # noqa: BLE001 - no previous version before the first rotation
        pass
    _cache[arn] = (time.monotonic() + _KEY_TTL_SECONDS, keys)
    return keys


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sign(key: bytes, body: dict[str, Any]) -> str:
    digest = hmac.new(key, _canonical(body), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def encode_cursor(position: list[Any] | None, *, binding: dict[str, Any]) -> str | None:
    """A signed cursor for *position*, or ``None`` when there is no next page.

    The binding is signed but not carried: the reader supplies it again on decode,
    so the cursor stays small and does not echo tenant, principal or filters.
    """
    if not position:
        return None
    signature = _sign(_keys()[0], {"v": _VERSION, "a": position, "b": binding})
    token = {"v": _VERSION, "a": position, "s": signature}
    return base64.urlsafe_b64encode(_canonical(token)).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None, *, binding: dict[str, Any]) -> list[Any] | None:
    """The position of a cursor issued for this exact *binding*; ``CursorError`` otherwise.

    A forged position and a cursor replayed under another binding fail the same
    signature check, so the error does not say which one it was.
    """
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        token = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        version, position, signature = token["v"], token["a"], str(token["s"])
    except (ValueError, KeyError, TypeError) as exc:
        raise CursorError("malformed cursor") from exc
    if version != _VERSION:
        raise CursorError("unsupported cursor")
    if not isinstance(position, list) or not position:
        raise CursorError("malformed cursor")
    body = {"v": _VERSION, "a": position, "b": binding}
    if not any(hmac.compare_digest(_sign(key, body), signature) for key in _keys()):
        raise CursorError("cursor is invalid or was issued for a different request")
    return position
