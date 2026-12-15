"""An entity document must carry the two fields the read path requires.

After the projection split, the search read path needs each row to carry:

* ``doc_id``        — the materialized result set stores row identities and fetches page
                      documents BY ID, so a row without it is a row no page can render.
* ``document_kind`` — the route maps a row back to its projection through
                      ``PROJECTION_FOR_KIND[kind]``; a row it cannot route is dropped
                      from the page fetch.

The asset and segment indexers were updated for this. THIS one was not: it computed
``doc_id`` for the OpenSearch ``_id`` and never wrote it into the body, and wrote no
``document_kind``. Live evidence from a real deployment: four entity documents, all with
``doc_id: null`` and ``document_kind: null``.

Nothing caught it because no entity channel was declared in the seeded profile, so the
projection was written but never read.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from workers.index_entities import search_gateway as gw


@pytest.fixture
def client(monkeypatch) -> MagicMock:
    fake = MagicMock()
    monkeypatch.setattr(gw, "_get_client", lambda: fake)
    return fake


def _doc(**overrides) -> dict:
    base = {
        "tenant_id": "tnt_0123456789abcdef",
        "entity_id": "entity-abc",
        "name": "Ingrid Solveig",
        "aliases": ["Solveig"],
        "entity_type_id": "person",
    }
    base.update(overrides)
    return base


def _indexed_body(client: MagicMock) -> dict:
    return client.index.call_args.kwargs["body"]


class TestTheReadPathFields:
    def test_doc_id_is_written_into_the_body_not_only_used_as_the_id(self, client):
        gw.index_entity(_doc(), doc_seq=1)
        body = _indexed_body(client)
        assert body["doc_id"] == "tnt_0123456789abcdef:entity-abc"
        # And still the _id, so a re-index replaces rather than duplicates.
        assert client.index.call_args.kwargs["id"] == "tnt_0123456789abcdef:entity-abc"

    def test_document_kind_is_written(self, client):
        gw.index_entity(_doc(), doc_seq=1)
        assert _indexed_body(client)["document_kind"] == "entity"

    def test_no_latest_version_flag_is_written(self, client):
        gw.index_entity(_doc(), doc_seq=1)
        assert "is_latest_version" not in _indexed_body(client)

    def test_the_original_document_survives_untouched(self, client):
        gw.index_entity(_doc(), doc_seq=1)
        body = _indexed_body(client)
        assert body["name"] == "Ingrid Solveig"
        assert body["aliases"] == ["Solveig"]
        assert body["entity_type_id"] == "person"

    def test_the_kind_matches_the_search_domain_spelling(self):
        """This worker cannot import `search`, so the constant is duplicated. A divergence
        is a row the read path cannot route back to its projection."""
        assert gw.DOCUMENT_KIND_ENTITY == "entity"
