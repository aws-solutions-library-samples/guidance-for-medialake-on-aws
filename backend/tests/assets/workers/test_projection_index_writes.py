"""Each indexer writes its own kind into the tenant's ``assets`` content index.

Assets and timeline segments share one physical index per tenant (``assets_{t}_r00n``) and
are written through their own aliases (``assets_{t}_write``, ``segments_{t}_write``). The
hazards that sharing creates are silent when they break:

1. a segment delete-by-query that is not scoped by kind would remove the asset document,
   which carries the same ``tenant_id`` and ``asset_id``;
2. an asset delete that is not scoped by kind would remove the asset's segments outside
   the segment indexer's control;
3. ``asset_id`` is not a unique sort tiebreak, which is why ``doc_id`` is written into the
   body and used instead.

``content_indexes`` adds the ``tenant_id`` and ``document_kind`` filters to every by-query
call, so these tests pin that both writers go through it.
"""

from __future__ import annotations

import pytest


class _FakeClient:
    """Records calls instead of talking to OpenSearch."""

    def __init__(self, deleted: int = 0):
        self.deleted = deleted
        self.delete_by_query_calls: list[dict] = []
        self.delete_calls: list[dict] = []
        self.indexed: list[dict] = []

    def delete_by_query(self, **kwargs):
        self.delete_by_query_calls.append(kwargs)
        return {"deleted": self.deleted}

    def delete(self, **kwargs):
        self.delete_calls.append(kwargs)

    def index(self, **kwargs):
        self.indexed.append(kwargs)

    def bulk(self, **kwargs):
        self.indexed.append(kwargs)
        return {"errors": False, "items": []}


T = "default"


def _filters(call: dict) -> dict:
    """``{field: value}`` of a scoped query's ``bool.filter`` (the clauses content_indexes adds)."""
    flat: dict = {}
    for clause in call["body"]["query"]["bool"]["filter"]:
        field, value = next(iter(clause["term"].items()))
        flat[field] = value
    return flat


def _caller_query(call: dict) -> dict:
    """The caller's own query, nested under ``bool.must`` by content_indexes."""
    return call["body"]["query"]["bool"]["must"][0]


class TestAssetDeletionIsScopedToTheAssetKind:
    """A delete-by-query on ``asset_id``, through the tenant's ``assets`` write alias."""

    @pytest.fixture
    def gateway(self, monkeypatch):
        from workers.index_assets import search_gateway

        client = _FakeClient(deleted=7)
        monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
        return search_gateway, client

    def test_delete_is_by_query_not_by_id(self, gateway):
        module, client = gateway
        module.delete_asset(T, "a1")
        assert client.delete_by_query_calls
        assert not client.delete_calls

    def test_it_targets_the_tenants_asset_write_alias(self, gateway):
        module, client = gateway
        module.delete_asset(T, "a1")
        assert client.delete_by_query_calls[0]["index"] == "assets_default_write"

    def test_it_is_scoped_to_the_tenant_the_asset_kind_and_the_asset(self, gateway):
        """The asset's segments share the index; they are the segment indexer's to remove,
        off the same META#CORE removal on the assets stream."""
        module, client = gateway
        module.delete_asset(T, "a1")
        call = client.delete_by_query_calls[0]
        assert _filters(call) == {"tenant_id": T, "document_kind": "asset"}
        assert _caller_query(call) == {"term": {"asset_id": "a1"}}

    def test_it_returns_the_number_removed(self, gateway):
        module, _ = gateway
        assert module.delete_asset(T, "a1") == 7

    def test_a_concurrent_reindex_is_not_an_error_and_nothing_forces_a_refresh(self, gateway):
        module, client = gateway
        module.delete_asset(T, "a1")
        assert client.delete_by_query_calls[0]["conflicts"] == "proceed"
        assert "refresh" not in client.delete_by_query_calls[0]

    def test_a_tenant_outside_the_grammar_is_refused(self, gateway):
        from shared_utilities.content_indexes import InvalidTenantError

        module, client = gateway
        with pytest.raises(InvalidTenantError):
            module.delete_asset("t1", "a1")
        assert not client.delete_by_query_calls


class TestSegmentDeletesMustNotTakeTheAssetWithThem:
    """A segment-lane trigger has no mandate over the asset document, which shares the
    physical index and matches the same tenant_id and asset_id."""

    @pytest.fixture
    def gateway(self, monkeypatch):
        from workers.index_segments import search_gateway

        client = _FakeClient(deleted=3)
        monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
        return search_gateway, client

    def test_deleting_an_assets_segments_is_scoped_to_the_segment_kind(self, gateway):
        module, client = gateway
        module.delete_asset_segments(T, "a1")
        call = client.delete_by_query_calls[0]
        assert call["index"] == "segments_default_write"
        assert _filters(call) == {"tenant_id": T, "document_kind": "segment"}

    def test_chunk_cleanup_is_also_kind_scoped(self, gateway):
        """Relying on `namespace` being segment-only would be a guarantee that
        evaporates the moment anything else gains a namespace."""
        module, client = gateway
        module.delete_chunk_documents(T, "a1", "audio.transcript", 60_000, keep_ids={"x"})
        call = client.delete_by_query_calls[0]
        assert call["index"] == "segments_default_write"
        assert _filters(call)["document_kind"] == "segment"
        terms = {
            next(iter(c["term"])): next(iter(c["term"].values()))
            for c in _caller_query(call)["bool"]["must"]
        }
        assert terms == {
            "asset_id": "a1",
            "namespace": "audio.transcript",
            "chunk_start_ms": 60_000,
        }

    def test_chunk_cleanup_keeps_the_units_just_written(self, gateway):
        module, client = gateway
        module.delete_chunk_documents(T, "a1", "audio.transcript", 60_000, keep_ids={"b", "a"})
        must_not = _caller_query(client.delete_by_query_calls[0])["bool"]["must_not"]
        assert must_not == [{"ids": {"values": ["a", "b"]}}]


class TestEachWriterWritesItsOwnKind:
    """Each document goes to its kind's write alias, carrying that kind."""

    def test_an_asset_document_goes_to_the_asset_alias_as_kind_asset(self, monkeypatch):
        from workers.index_assets import search_gateway

        client = _FakeClient()
        monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
        search_gateway.index_asset({"tenant_id": T, "asset_id": "a1"})
        call = client.indexed[0]
        assert call["index"] == "assets_default_write"
        assert call["body"]["document_kind"] == "asset"

    def test_a_document_for_another_kind_is_refused(self, monkeypatch):
        from workers.index_assets import search_gateway

        from shared_utilities.content_indexes import DocumentMismatchError

        client = _FakeClient()
        monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
        # The writer stamps its own kind, so the mismatch can only be a tenant one.
        with pytest.raises(DocumentMismatchError):
            search_gateway.content_indexes.assert_document_matches(
                search_gateway.content_indexes.resolve_write_target("assets", T, "asset"),
                {"tenant_id": T, "document_kind": "segment"},
            )

    def test_segment_documents_go_to_the_segment_alias_as_kind_segment(self, monkeypatch):
        from workers.index_segments import search_gateway

        client = _FakeClient()
        monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
        search_gateway.bulk_index_segments(
            [
                {
                    "tenant_id": T,
                    "asset_id": "a1",
                    "namespace": "n",
                    "chunk_start_ms": 0,
                    "chunk_rev": 1,
                    "segment_id": "s",
                }
            ]
        )
        action, document = client.indexed[0]["body"]
        assert action["index"]["_index"] == "segments_default_write"
        assert document["document_kind"] == "segment"

    def test_neither_writer_carries_an_index_name(self):
        """The target is derived per tenant; a module-level name would be one index for all."""
        from workers.index_assets import search_gateway as asset_gw
        from workers.index_segments import search_gateway as segment_gw

        assert not hasattr(asset_gw, "INDEX_NAME")
        assert not hasattr(segment_gw, "INDEX_NAME")


class TestAssetDocumentsCarryTheUnifiedFields:
    def test_document_kind_is_asset(self):
        from workers.index_assets.models import AssetIndexDocument

        doc = AssetIndexDocument(
            asset_id="a1", tenant_id="t1", title="t", asset_type="video", status="active"
        )
        assert doc.document_kind == "asset"

    def test_the_built_document_carries_doc_id_matching_the_gateway_id(self):
        from workers.index_assets import search_gateway
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document({"tenant_id": "t1", "asset_id": "a1", "title": "x"})
        assert doc["doc_id"] == search_gateway._doc_id("t1", "a1")


class TestBothKindsWriteTheDeclaredAccessDimensions:
    """The access envelope is only worth writing if it is INDEXED.

    Two independent defects met here. Asset documents carried no ``access`` at all,
    while segment documents carried one keyed ``{tenant_id, asset_id, status,
    sensitivity}`` — four names the projection does not declare. Because every
    projection root is ``dynamic: false``, those keys landed in ``_source`` and were
    never indexed: the envelope existed on the document, was unqueryable on every
    dimension, and looked populated to whoever read a hit.

    So a test that only asserted "asset documents have an access field" would have
    passed while the field stayed dead. These assert against the MAPPING instead.
    """

    @staticmethod
    def _mapped_dimensions() -> set[str]:
        import json
        from pathlib import Path

        baseline = Path(__file__).resolve().parents[4] / "contracts" / "indexes"
        kinds = json.loads((baseline / "assets.baseline.json").read_text())["kinds"]
        return set(kinds["asset"]["mappings"]["properties"]["access"]["properties"])

    def test_the_asset_document_carries_an_access_envelope(self):
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document(
            {
                "tenant_id": "t1",
                "asset_id": "a1",
                "projects": ["p1"],
                "collections": ["c1"],
                "sensitivity": "restricted",
            }
        )
        # Assets have no sensitivity level any more, so a stale core attribute is
        # never projected as a classification.
        assert doc["access"] == {"project_ids": ["p1"], "collection_ids": ["c1"]}

    def test_every_key_the_asset_document_writes_is_mapped(self):
        """The regression that matters: an unmapped key is silently unindexed."""
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document(
            {
                "tenant_id": "t1",
                "asset_id": "a1",
                "projects": ["p1"],
                "collections": ["c1"],
                "sensitivity": "restricted",
            }
        )
        assert set(doc["access"]) <= self._mapped_dimensions()

    def test_every_key_the_segment_document_writes_is_mapped(self):
        from domain.access_envelope import build_access_envelope

        envelope = build_access_envelope(projects=["p1"], collections=["c1"])
        assert set(envelope) <= self._mapped_dimensions()

    def test_the_segment_envelope_no_longer_writes_the_undeclared_keys(self):
        """``tenant_id``/``asset_id``/``status`` are top-level mapped fields on the
        document already, so duplicating them inside ``access`` was redundant as well
        as unmapped."""
        from domain.access_envelope import build_access_envelope

        envelope = build_access_envelope(projects=["p1"], collections=["c1"])
        for dead_key in ("tenant_id", "asset_id", "status", "sensitivity"):
            assert dead_key not in envelope

    def test_both_kinds_produce_an_identical_envelope_for_the_same_inputs(self):
        """A segment is never more visible than the asset carrying it, so the two
        envelopes must agree — which is why the builder is shared rather than copied
        into each worker."""
        from domain.access_envelope import build_access_envelope
        from workers.index_assets.logic import _build_index_document

        asset_doc = _build_index_document(
            {
                "tenant_id": "t1",
                "asset_id": "a1",
                "projects": ["p1", "p2"],
                "collections": ["c1"],
                "sensitivity": "internal",
            }
        )
        segment_envelope = build_access_envelope(projects=["p1", "p2"], collections=["c1"])
        assert asset_doc["access"] == segment_envelope

    def test_absent_dimensions_are_omitted_not_written_empty(self):
        """An absent dimension and an explicitly-empty one are different claims, and
        only the former is true when an asset has no projects."""
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document({"tenant_id": "t1", "asset_id": "a1"})
        assert doc["access"] == {}

    def test_the_unimplemented_dimensions_are_never_faked(self):
        """``space_ids``/``policy_version`` are mapped but have no source. Writing a
        placeholder would make an unimplemented dimension look populated."""
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document(
            {
                "tenant_id": "t1",
                "asset_id": "a1",
                "projects": ["p1"],
                "sensitivity": "restricted",
            }
        )
        assert "space_ids" not in doc["access"]
        assert "policy_version" not in doc["access"]
