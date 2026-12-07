"""Opaque cursors for entity browse (``GET /entities`` without ``q``).

Signed and bound to the tenant, principal and filters that produced them
(``infra.cursors``), so a cursor cannot be forged, replayed by another caller, or
reused with a different filter set.
"""

from __future__ import annotations

from typing import Any

from infra.cursors import CursorError, decode_cursor, encode_cursor

__all__ = ["CursorError", "browse_binding", "decode_browse_cursor", "encode_browse_cursor"]


def browse_binding(tenant_id: str, principal_id: str, params: dict[str, Any]) -> dict[str, Any]:
    filters = {k: v for k, v in sorted(params.items()) if k not in ("cursor", "pageSize")}
    return {"r": "browse", "t": tenant_id, "u": principal_id, "f": filters}


def encode_browse_cursor(search_after: list[Any] | None, *, binding: dict[str, Any]) -> str | None:
    return encode_cursor(search_after, binding=binding)


def decode_browse_cursor(cursor: str | None, *, binding: dict[str, Any]) -> list[Any] | None:
    """The ``search_after`` tuple, ``None`` for no cursor; ``CursorError`` if invalid."""
    return decode_cursor(cursor, binding=binding)
