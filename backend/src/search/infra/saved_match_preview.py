"""The count behind ``POST /search/saved-matches/preview``.

The compiled rule runs as a count query against the read alias of the rule's target kind, through
``shared_utilities.content_indexes`` so the tenant and document-kind clauses and the lifecycle
exclusions apply as they do for the backfill scan. Nothing is returned but the number, so a
preview cannot be used to read a document.
"""

from __future__ import annotations

from typing import Any

from infra.content_kinds import kind_of

from shared_utilities import content_indexes


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def count(tenant_id: str, target: str, query: dict[str, Any], client: Any | None = None) -> int:
    """Documents of ``target`` in the tenant that ``query`` (a compiled rule) matches."""
    family, kind = kind_of(target)
    return content_indexes.count(
        client if client is not None else _client(),
        family,
        kind,
        tenant=tenant_id,
        query=query,
        lifecycle=True,
    )
