"""Client ID Metadata Documents: validation of a fetched document (pure)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_CIMD_BYTES = 65536


@dataclass(frozen=True)
class ClientMetadata:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]


def validate_cimd(url: str, raw: bytes) -> ClientMetadata:
    """Accept a document only if it names itself, is a public client, and lists redirects.

    Raises ``ValueError`` with a short reason (never echoing the document) otherwise.
    """
    import json

    if len(raw) > MAX_CIMD_BYTES:
        raise ValueError("cimd too large")
    try:
        doc: Any = json.loads(raw)
    except ValueError as e:
        raise ValueError("cimd not json") from e
    if not isinstance(doc, dict):
        raise ValueError("cimd not an object")
    if doc.get("client_id") != url:
        raise ValueError("cimd client_id does not match its url")
    methods = doc.get("token_endpoint_auth_methods_supported")
    if not isinstance(methods, list):
        methods = [doc.get("token_endpoint_auth_method", "none")]
    if "none" not in methods:
        raise ValueError("cimd does not allow a public client")
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise ValueError("cimd has no redirect_uris")
    name = doc.get("client_name")
    return ClientMetadata(
        client_id=url,
        client_name=name if isinstance(name, str) and name else url,
        redirect_uris=tuple(uris),
    )
