"""The purge verifier counts a purging entity's documents in the tenant's entities index."""

from __future__ import annotations

from unittest.mock import MagicMock

from workers.projection_verifier import handler as verifier

_TENANT = "tnt_0123456789abcdef"


def test_counts_entity_documents_through_the_tenant_read_alias(monkeypatch):
    client = MagicMock()
    client.count.return_value = {"count": 1}
    monkeypatch.setattr(verifier, "_client", lambda: client)

    assert verifier.search_documents(_TENANT, "e-1") == 1

    call = client.count.call_args.kwargs
    assert call["index"] == f"entities_{_TENANT}_read"
    # Only the entity's own document: relationship documents share the index.
    assert call["body"]["query"]["bool"]["filter"] == [
        {"term": {"tenant_id": _TENANT}},
        {"term": {"document_kind": "entity"}},
    ]
    assert call["body"]["query"]["bool"]["must"] == [{"term": {"entity_id": "e-1"}}]
