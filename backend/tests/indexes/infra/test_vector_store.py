"""Unit tests for the vector-store backend adapters.

The property that matters most is **conservation**: whatever the caller handed in
must reach a backend exactly once. A dropped batch is the worst outcome available
here, because it stores a partial set that a later reader cannot distinguish from
a complete one — semantic search simply misses those clips forever, with no error
anywhere.

The second focus is the OpenSearch bulk path. A ``_bulk`` response reports
per-item failures with a **200** overall status, so a naive adapter counts a
partially rejected batch as fully written.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from domain.vectors import VectorRecord
from infra import vector_store
from infra.vector_store import (
    OPENSEARCH_VECTOR_FIELD,
    VectorStoreError,
    delete_asset_vectors,
    delete_vector_keys,
    put_vectors,
)


class FakeS3Vectors:
    """Recording stub for the ``s3vectors`` client."""

    def __init__(self, list_pages: list[dict[str, Any]] | None = None) -> None:
        self.put_calls: list[dict[str, Any]] = []
        self.delete_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []
        self._list_pages = list_pages or [{"vectors": []}]

    def put_vectors(self, **kwargs: Any) -> dict[str, Any]:
        self.put_calls.append(kwargs)
        return {}

    def delete_vectors(self, **kwargs: Any) -> dict[str, Any]:
        self.delete_calls.append(kwargs)
        return {}

    def list_vectors(self, **kwargs: Any) -> dict[str, Any]:
        self.list_calls.append(kwargs)
        index = len(self.list_calls) - 1
        return self._list_pages[min(index, len(self._list_pages) - 1)]

    def get_vectors(self, **kwargs: Any) -> dict[str, Any]:
        self.get_calls = [*getattr(self, "get_calls", []), kwargs]
        stored = {v["key"]: v for page in self._list_pages for v in page.get("vectors", [])}
        return {"vectors": [stored[k] for k in kwargs["keys"] if k in stored]}


class FakeOpenSearch:
    """Recording stub for the OpenSearch client."""

    def __init__(
        self,
        responses: list[dict[str, Any]] | None = None,
        *,
        exists: bool = True,
        vector_field_type: str | None = "knn_vector",
        vector_dimension: int | None = None,
        existing: int = 7,
    ) -> None:
        self.bulk_calls: list[str] = []
        self.bulk_timeouts: list[int | None] = []
        self.delete_by_query_calls: list[dict[str, Any]] = []
        self.count_calls: list[dict[str, Any]] = []
        self._existing = existing
        self._responses = responses or [{"errors": False, "items": []}]
        self._exists = exists
        self._vector_field_type = vector_field_type
        self._vector_dimension = vector_dimension
        self.indices = self._Indices(self)

    class _Indices:
        def __init__(self, parent: FakeOpenSearch) -> None:
            self._parent = parent

        def exists(self, index: str) -> bool:  # noqa: ARG002
            return self._parent._exists

        def get_mapping(self, index: str) -> dict[str, Any]:
            field: dict[str, Any] = {}
            if self._parent._vector_field_type:
                field["type"] = self._parent._vector_field_type
            if self._parent._vector_dimension is not None:
                field["dimension"] = self._parent._vector_dimension
            return {index: {"mappings": {"properties": {"embedding": field}}}}

    def bulk(
        self,
        body: str,
        refresh: bool = False,  # noqa: ARG002
        request_timeout: int | None = None,
    ) -> dict[str, Any]:
        self.bulk_calls.append(body)
        self.bulk_timeouts.append(request_timeout)
        index = len(self.bulk_calls) - 1
        return self._responses[min(index, len(self._responses) - 1)]

    def delete_by_query(self, **kwargs: Any) -> dict[str, Any]:
        self.delete_by_query_calls.append(kwargs)
        return {"deleted": 7}

    def count(self, **kwargs: Any) -> dict[str, Any]:
        self.count_calls.append(kwargs)
        return {"count": self._existing}


@pytest.fixture(autouse=True)
def _reset_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
    vector_store._s3v_client = None
    yield
    vector_store._s3v_client = None


def _target(kind: str, name: str, *, role: str = "read_write", index_id: str = "vidx-1") -> Any:
    """Build a resolved route target addressing ``name`` on ``kind``.

    Every entry point takes one of these rather than a
    ``(storage_backend, physical_index_name)`` pair, which is what makes it
    impossible to hand the dispatch a backend string that disagrees with the name
    it is paired with.

    ``read_target`` and ``write_target`` are the same name here because that is the
    steady state. The tests that care about them differing set them explicitly —
    a cutover is exactly when they diverge.
    """
    from domain.vector_route import RouteTarget

    return RouteTarget(
        index_id=index_id,
        target_kind=kind,
        read_target=name,
        write_target=name,
        role=role,
    )


def _records(count: int, dim: int = 4) -> list[VectorRecord]:
    return [
        VectorRecord(
            key=f"a-1#rep:r#seg:{i * 1000}-{(i + 1) * 1000}",
            vector=[0.1] * dim,
            metadata={"asset_id": "a-1", "start_ms": i * 1000},
            non_filterable_metadata={"embedded_at": "2026-02-06T12:00:00Z"},
        )
        for i in range(count)
    ]


# ---------------------------------------------------------------------------
# S3 Vectors
# ---------------------------------------------------------------------------


class TestS3VectorsPut:
    def test_writes_float32_data_and_merges_metadata(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeS3Vectors()
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        written = put_vectors(
            target=_target("s3_vector_index", "t-1-vector-sidx-1"),
            records=_records(1),
        )

        assert written == 1
        call = client.put_calls[0]
        assert call["vectorBucketName"] == "test-vector-bucket"
        assert call["indexName"] == "t-1-vector-sidx-1"
        vector = call["vectors"][0]
        assert vector["data"] == {"float32": [0.1] * 4}
        # S3 Vectors takes ONE metadata map; filterability comes from the index's
        # non-filterable key list, not the request.
        assert vector["metadata"]["asset_id"] == "a-1"
        assert vector["metadata"]["embedded_at"] == "2026-02-06T12:00:00Z"

    def test_batches_at_the_api_cap_conserving_every_record(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeS3Vectors()
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)
        records = _records(1201)

        written = put_vectors(
            target=_target("s3_vector_index", "idx"),
            records=records,
        )

        assert written == 1201
        assert [len(c["vectors"]) for c in client.put_calls] == [500, 500, 201]
        sent = [v["key"] for c in client.put_calls for v in c["vectors"]]
        assert sent == [r.key for r in records]

    def test_missing_bucket_is_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("S3_VECTOR_BUCKET_NAME", raising=False)
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: FakeS3Vectors())
        with pytest.raises(VectorStoreError, match="S3_VECTOR_BUCKET_NAME"):
            put_vectors(target=_target("s3_vector_index", "idx"), records=_records(1))


class TestS3VectorsDelete:
    def test_deletes_only_the_asset_own_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Prefix matching on the deterministic key is what makes deletion work
        without depending on metadata being present or correct."""
        client = FakeS3Vectors(
            [
                {
                    "vectors": [
                        {"key": "a-1"},
                        {"key": "a-1#rep:r#seg:0-1000"},
                        # Same prefix characters but a DIFFERENT asset — must not
                        # be swept up.
                        {"key": "a-10#rep:r#seg:0-1000"},
                        {"key": "b-2"},
                    ]
                }
            ]
        )
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("s3_vector_index", "idx"), asset_id="a-1")

        assert deleted == 2
        assert client.delete_calls[0]["keys"] == ["a-1", "a-1#rep:r#seg:0-1000"]

    def test_follows_pagination(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeS3Vectors(
            [
                {"vectors": [{"key": "a-1#rep:r#seg:0-1000"}], "nextToken": "t1"},
                {"vectors": [{"key": "a-1#rep:r#seg:1000-2000"}]},
            ]
        )
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("s3_vector_index", "idx"), asset_id="a-1")

        assert deleted == 2
        assert len(client.list_calls) == 2
        assert client.list_calls[1]["nextToken"] == "t1"

    def test_no_matches_issues_no_delete(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeS3Vectors([{"vectors": [{"key": "other"}]}])
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("s3_vector_index", "idx"), asset_id="a-1")

        assert deleted == 0
        assert client.delete_calls == []


class TestDeleteVectorKeys:
    """The keyed delete takes back chosen vectors of one asset, the caller's tenant's only."""

    def test_s3_deletes_only_the_named_keys_of_the_tenant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeS3Vectors(
            [
                {
                    "vectors": [
                        {"key": "a-1#seg:0-2000#opt:speaker", "metadata": {"tenant_id": "t-1"}},
                        {"key": "a-1#seg:2000-4000#opt:speaker", "metadata": {"tenant_id": "t-2"}},
                        {"key": "a-1#seg:4000-6000#opt:speaker", "metadata": {"tenant_id": "t-1"}},
                    ]
                }
            ]
        )
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        deleted = delete_vector_keys(
            target=_target("s3_vector_index", "idx"),
            asset_id="a-1",
            keys=[
                "a-1#seg:0-2000#opt:speaker",
                "a-1#seg:2000-4000#opt:speaker",
                "a-1#seg:9000-9999#opt:speaker",
                "a-1#seg:0-2000#opt:speaker",
            ],
            tenant_id="t-1",
        )

        assert deleted == 1
        assert client.delete_calls[0]["keys"] == ["a-1#seg:0-2000#opt:speaker"]
        assert client.get_calls[0]["returnMetadata"] is True

    def test_nothing_owned_issues_no_delete(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeS3Vectors([{"vectors": []}])
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)
        deleted = delete_vector_keys(
            target=_target("s3_vector_index", "idx"),
            asset_id="a-1",
            keys=["a-1#seg:0-1#opt:speaker"],
            tenant_id="t-1",
        )
        assert deleted == 0 and client.delete_calls == []

    @pytest.mark.parametrize(
        ("keys", "message"),
        [(["a-10#seg:0-1"], "does not belong"), ([f"a-1#seg:{i}" for i in range(101)], "at most")],
    )
    def test_refuses_keys_of_another_asset_and_too_many(
        self, keys: list[str], message: str
    ) -> None:
        with pytest.raises(VectorStoreError, match=message):
            delete_vector_keys(
                target=_target("s3_vector_index", "idx"), asset_id="a-1", keys=keys, tenant_id="t"
            )

    def test_opensearch_deletes_by_id_and_tenant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)
        deleted = delete_vector_keys(
            target=_target("opensearch_alias", "idx"),
            asset_id="a-1",
            keys=["a-1#seg:0-1"],
            tenant_id="t-1",
        )
        assert deleted == 7
        assert client.delete_by_query_calls[0]["body"] == {
            "query": {
                "bool": {
                    "filter": [{"ids": {"values": ["a-1#seg:0-1"]}}, {"term": {"tenant_id": "t-1"}}]
                }
            }
        }


# ---------------------------------------------------------------------------
# OpenSearch KNN
# ---------------------------------------------------------------------------


class TestOpenSearchPut:
    def test_upserts_by_deterministic_id_into_the_knn_field(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        written = put_vectors(
            target=_target("opensearch_alias", "t-1-vector-1"), records=_records(1)
        )

        assert written == 1
        lines = [json.loads(line) for line in client.bulk_calls[0].strip().split("\n")]
        action, document = lines
        # _id is the deterministic key, so a re-embed replaces rather than appends.
        assert action["index"]["_id"] == "a-1#rep:r#seg:0-1000"
        assert action["index"]["_index"] == "t-1-vector-1"
        # Field name must match the mapping the create worker writes, or the
        # document lands as a plain float array that KNN never searches.
        assert OPENSEARCH_VECTOR_FIELD == "embedding"
        assert document["embedding"] == [0.1] * 4
        assert document["asset_id"] == "a-1"
        assert document["embedded_at"] == "2026-02-06T12:00:00Z"

    def test_partial_bulk_failure_is_not_counted_as_written(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A _bulk response reports item errors with a 200 overall status."""
        client = FakeOpenSearch(
            [
                {
                    "errors": True,
                    "items": [
                        {"index": {"status": 201}},
                        {"index": {"error": {"type": "mapper_parsing_exception", "reason": "bad"}}},
                    ],
                }
            ]
        )
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="mapper_parsing_exception"):
            put_vectors(target=_target("opensearch_alias", "idx"), records=_records(2))

    def test_batches_large_sets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        written = put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1100))

        assert written == 1100
        # Two action/document lines per record, so line count proves conservation.
        total_lines = sum(len(b.strip().split("\n")) for b in client.bulk_calls)
        assert total_lines == 1100 * 2


class TestOpenSearchDelete:
    def test_deletes_by_asset_term(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("opensearch_alias", "idx"), asset_id="a-1")

        assert deleted == 7
        call = client.delete_by_query_calls[0]
        assert call["body"] == {"query": {"term": {"asset_id": "a-1"}}}
        # conflicts=proceed so a concurrent re-embed does not fail the cleanup.
        assert call["conflicts"] == "proceed"

    def test_the_delete_gets_a_realistic_time_budget(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """opensearch-py's default is 10s, too short for ``_delete_by_query`` under load.

        ``_delete_by_query`` with ``refresh=True`` exceeds 10s whenever several
        embedding stores land concurrently on a small domain; the unhandled
        ``ConnectionTimeout`` surfaces as a 502 to the store-embeddings node while
        the query keeps running server-side, so every retry stacks more load. 25s
        is the real ceiling — API Gateway cuts the request at ~29s.
        """
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        delete_asset_vectors(target=_target("opensearch_alias", "idx"), asset_id="a-1")

        assert client.delete_by_query_calls[0]["request_timeout"] == 25

    def test_an_asset_with_nothing_indexed_skips_the_delete(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every first-time store clears an asset that has no vectors yet.

        ``_delete_by_query`` with ``refresh=True`` refreshes the whole index even when it
        matches nothing; under concurrent ingest on a small domain that refresh can fail
        a store with a 502 for an asset that has no vectors. The count costs a search,
        not a refresh."""
        client = FakeOpenSearch(existing=0)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("opensearch_alias", "idx"), asset_id="a-1")

        assert deleted == 0
        assert client.delete_by_query_calls == []
        assert client.count_calls[0]["index"] == "idx"
        assert client.count_calls[0]["body"] == {"query": {"term": {"asset_id": "a-1"}}}
        assert client.count_calls[0]["request_timeout"] == 25

    def test_an_asset_with_vectors_is_still_cleared_with_the_same_query(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeOpenSearch(existing=3)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        delete_asset_vectors(target=_target("opensearch_alias", "idx"), asset_id="a-1")

        assert client.count_calls[0]["body"] == client.delete_by_query_calls[0]["body"]
        assert client.delete_by_query_calls[0]["refresh"] is True

    def test_the_bulk_write_gets_the_same_budget(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1))

        assert client.bulk_timeouts == [25]


# ---------------------------------------------------------------------------
# Dispatch guards
# ---------------------------------------------------------------------------


class TestDispatchGuards:
    def test_unknown_target_kind_is_refused(self) -> None:
        """``RouteTarget`` validates ``target_kind``, so this cannot be constructed.

        Asserted at the model rather than at the dispatch on purpose: rejecting an
        unknown kind when the route is *declared* is strictly better than rejecting
        it when vectors are already in flight. The dispatch keeps its own
        ``unsupported`` branch as a backstop for a kind added to the enum and not to
        the dispatch, which this test cannot reach.
        """
        with pytest.raises(ValueError, match="unknown target_kind"):
            _target("pinecone", "idx")

    def test_unprovisioned_index_is_refused(self) -> None:
        """A writable target with no write address is refused.

        Constructed with ``model_construct`` because it is **unreachable through
        normal validation**: ``RouteTarget._addresses_match_role`` already rejects a
        ``read_write`` target with no ``write_target``, which is where this should be
        caught. The check here is the backstop for a target that skipped validation —
        a record hydrated from a row written before the validator existed, say — and
        this test exists to say that out loud rather than to imply the model does not
        cover it.
        """
        from domain.vector_route import RouteTarget

        unvalidated = RouteTarget.model_construct(
            index_id="vidx-1",
            target_kind="s3_vector_index",
            read_target="idx",
            write_target="",
            role="read_write",
            weight=1.0,
        )
        with pytest.raises(VectorStoreError, match="not finished provisioning"):
            put_vectors(target=unvalidated, records=_records(1))

    def test_a_read_only_target_refuses_writes(self) -> None:
        """The demoted half of an in-flight cutover must not accept writes.

        Accepting them looks fine and loses them the moment the target is dropped
        from the route — which is the exact failure a staged cutover exists to
        avoid, and the reason ``role`` reaches this far down.
        """
        with pytest.raises(VectorStoreError, match="cannot be written to"):
            put_vectors(
                target=_target("opensearch_alias", "idx", role="read_only"),
                records=_records(1),
            )

    def test_writes_address_the_write_target(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """During a cutover the two addresses differ, and writes follow the write one."""
        from domain.vector_route import RouteTarget

        client = FakeS3Vectors()
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        put_vectors(
            target=RouteTarget(
                index_id="vidx-1",
                target_kind="s3_vector_index",
                read_target="vec-s3-0001",
                write_target="vec-s3-0002",
            ),
            records=_records(1),
        )

        assert client.put_calls[0]["indexName"] == "vec-s3-0002"

    def test_deletes_address_the_read_target(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Deletes follow the READ target, which is the opposite of writes.

        During a cutover the read target is the index still answering queries, so it
        holds the vectors a delete is meant to remove. Deleting only from the write
        target would leave the old ones matching — a re-embed would then return both
        the new clips and the stale ones it was supposed to replace.
        """
        from domain.vector_route import RouteTarget

        client = FakeS3Vectors(list_pages=[{"vectors": [{"key": "a-1#seg:0-1000"}]}])
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: client)

        delete_asset_vectors(
            target=RouteTarget(
                index_id="vidx-1",
                target_kind="s3_vector_index",
                read_target="vec-s3-0001",
                write_target="vec-s3-0002",
            ),
            asset_id="a-1",
        )

        assert client.delete_calls[0]["indexName"] == "vec-s3-0001"

    def test_a_concrete_opensearch_index_target_is_supported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``opensearch_index`` bypasses the alias — migration and forensics need it.

        Grouped with ``opensearch_alias`` in the dispatch rather than given its own
        branch, because the client call is identical; what differs is only whether
        the name resolves through an alias.
        """
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        written = put_vectors(
            target=_target("opensearch_index", "vec-osm-0001-r001"), records=_records(1)
        )

        assert written == 1

    def test_delete_requires_an_asset_id(self) -> None:
        """Never defaulted: an empty asset id with a permissive default would be a
        whole-index wipe."""
        with pytest.raises(VectorStoreError, match="asset_id is required"):
            delete_asset_vectors(target=_target("s3_vector_index", "idx"), asset_id="")


class TestOpenSearchKnnMappingGuard:
    """Refuse to write to an OpenSearch index that is not actually KNN-searchable.

    This guards the worst outcome in the feature: a write that **succeeds** and
    produces vectors nothing can find. OpenSearch auto-creates a missing index from
    the first document, so a float array lands as ``type: float`` rather than
    ``knn_vector`` — every write reports success, the index fills, and KNN search
    matches nothing, with no error at any point.

    An index auto-created by a first write takes exactly that path.
    """

    def test_refuses_when_the_index_does_not_exist(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch(exists=False)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="does not exist"):
            put_vectors(
                target=_target("opensearch_alias", "default-sys-vector-text"),
                records=_records(1),
            )
        # Nothing was written — the point of failing before the bulk call.
        assert client.bulk_calls == []

    def test_explains_why_auto_creation_is_not_acceptable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeOpenSearch(exists=False)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError) as exc:
            put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1))
        message = str(exc.value)
        assert "knn" in message.lower()
        assert "never match" in message

    def test_refuses_when_the_vector_field_is_not_a_knn_vector(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The silent-corruption case: index exists, mapping is wrong."""
        client = FakeOpenSearch(vector_field_type="float")
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="no knn_vector mapping"):
            put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1))
        assert client.bulk_calls == []

    def test_reports_the_type_it_actually_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch(vector_field_type="float")
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="'float'"):
            put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1))

    def test_refuses_when_the_vector_field_is_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch(vector_field_type=None)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="absent"):
            put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1))

    def test_writes_when_the_mapping_is_correct(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeOpenSearch()
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        written = put_vectors(target=_target("opensearch_alias", "idx"), records=_records(2))

        assert written == 2
        assert len(client.bulk_calls) == 1

    def test_refuses_a_width_the_index_is_not_mapped_for(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A mapped width that disagrees with the records is caught before the bulk.

        The write would fail anyway — a ``knn_vector`` field rejects the wrong width
        — but as a per-item bulk error that names neither the index nor the two
        widths. Catching it here makes the message actionable, and says the thing an
        operator needs to hear: geometry is creation-time-only, so the remedy is a
        new revision, not a retry.
        """
        client = FakeOpenSearch(vector_dimension=512)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        with pytest.raises(VectorStoreError, match="mapped at dimension 512"):
            put_vectors(
                target=_target("opensearch_alias", "vec-osm-0001-r001"),
                records=_records(1, dim=384),
            )
        assert client.bulk_calls == []

    def test_accepts_a_width_that_matches_the_mapping(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeOpenSearch(vector_dimension=4)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        assert put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1)) == 1

    def test_an_unmapped_dimension_does_not_block_the_write(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A mapping with no ``dimension`` must not be treated as a mismatch.

        The check is a guard against a KNOWN wrong width, not a requirement that the
        width be discoverable. Failing closed here would refuse writes to any index
        whose mapping response omits the field, which is a worse failure than the one
        being prevented.
        """
        client = FakeOpenSearch(vector_dimension=None)
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        assert put_vectors(target=_target("opensearch_alias", "idx"), records=_records(1)) == 1

    def test_the_guard_does_not_apply_to_s3_vectors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """S3 Vectors indexes are typed at creation; there is no mapping to drift."""
        s3v = FakeS3Vectors()
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: s3v)

        written = put_vectors(target=_target("s3_vector_index", "idx"), records=_records(1))

        assert written == 1

    def test_deletion_is_not_blocked_by_a_bad_mapping(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cleanup must still work on an index whose mapping is wrong — otherwise a
        mis-provisioned index can never be emptied."""
        client = FakeOpenSearch(vector_field_type="float")
        monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)

        deleted = delete_asset_vectors(target=_target("opensearch_alias", "idx"), asset_id="a-1")

        assert deleted == 7


# ---------------------------------------------------------------------------
# Query (phase 3 — the read half)
# ---------------------------------------------------------------------------


class FakeSearchOpenSearch(FakeOpenSearch):
    """Adds ``search`` to the OpenSearch stub, recording the k-NN body."""

    def __init__(self, hits: list[dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.search_calls: list[dict[str, Any]] = []
        self._hits = hits if hits is not None else []

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.search_calls.append({"index": index, "body": body})
        return {"hits": {"hits": self._hits}}


def _os_hit(key: str, score: float, **source: Any) -> dict[str, Any]:
    base = {
        "tenant_id": "t-1",
        "asset_id": "a-1",
        "segment_id": "seg-1",
        "representation_id": "rep-1",
        "start_ms": 0,
        "end_ms": 6000,
        "embedding_representation": "visual",
        "modality": "video",
        "embedding_granularity": "segment",
    }
    base.update(source)
    return {"_id": key, "_score": score, "_source": base}


def _install_search(monkeypatch: pytest.MonkeyPatch, client: Any) -> None:
    monkeypatch.setattr(vector_store, "_get_opensearch_client", lambda: client)


class TestOpenSearchQuery:
    def test_it_returns_hits_ordered_by_score(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeSearchOpenSearch(
            [_os_hit("k-low", 0.11), _os_hit("k-high", 0.98), _os_hit("k-mid", 0.55)]
        )
        _install_search(monkeypatch, client)

        hits = vector_store.query_vectors(
            targets=[_target("opensearch_alias", "vec-osm-0001-read")],
            vector=[0.1, 0.2, 0.3, 0.4],
            k=10,
            tenant_id="t-1",
        )

        assert [h.key for h in hits] == ["k-high", "k-mid", "k-low"]
        assert [h.score for h in hits] == [0.98, 0.55, 0.11]

    def test_it_filters_by_tenant_inside_the_knn_query(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A POST-filter would let another tenant's vectors eat the k budget.

        The caller would then get fewer — possibly zero — of its own rows while the
        call still reported success. That is a cross-tenant leak in the RANKING even
        though no foreign document is ever returned, so the term has to be inside
        the k-NN clause.
        """
        client = FakeSearchOpenSearch([])
        _install_search(monkeypatch, client)

        vector_store.query_vectors(
            targets=[_target("opensearch_alias", "vec-osm-0001-read")],
            vector=[0.1, 0.2],
            k=5,
            tenant_id="t-9",
        )

        body = client.search_calls[0]["body"]
        knn = body["query"]["knn"][vector_store.OPENSEARCH_VECTOR_FIELD]
        assert knn["filter"] == {"bool": {"filter": [{"term": {"tenant_id": "t-9"}}]}}
        # Not a top-level post_filter, and not a bool wrapper around the knn clause.
        assert "post_filter" not in body

    def test_it_excludes_the_vector_from_the_response(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """k=100 would otherwise return 100 x 512 floats the caller never reads."""
        client = FakeSearchOpenSearch([])
        _install_search(monkeypatch, client)

        vector_store.query_vectors(
            targets=[_target("opensearch_alias", "idx")],
            vector=[0.1],
            k=100,
            tenant_id="t-1",
        )

        body = client.search_calls[0]["body"]
        assert body["_source"]["excludes"] == [vector_store.OPENSEARCH_VECTOR_FIELD]

    def test_it_addresses_the_read_target_not_the_write_target(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """During a cutover these differ, and a query must follow reads."""
        from domain.vector_route import RouteTarget

        client = FakeSearchOpenSearch([])
        _install_search(monkeypatch, client)

        vector_store.query_vectors(
            targets=[
                RouteTarget(
                    index_id="vidx-1",
                    target_kind="opensearch_alias",
                    read_target="vec-osm-0001-read",
                    write_target="vec-osm-0002-write",
                )
            ],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
        )

        assert client.search_calls[0]["index"] == "vec-osm-0001-read"

    def test_it_restricts_to_asset_ids_when_given(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = FakeSearchOpenSearch([])
        _install_search(monkeypatch, client)

        vector_store.query_vectors(
            targets=[_target("opensearch_alias", "idx")],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
            asset_ids=["a-1", "a-2"],
        )

        filters = client.search_calls[0]["body"]["query"]["knn"][
            vector_store.OPENSEARCH_VECTOR_FIELD
        ]["filter"]["bool"]["filter"]
        assert {"terms": {"asset_id": ["a-1", "a-2"]}} in filters

    def test_it_preserves_an_absent_end_ms_as_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unknown duration and a zero-length clip are different facts.

        The temporal normalizer omits ``end_ms`` for the former, so coercing it to 0
        here would invent a clip that ends where it starts.
        """
        client = FakeSearchOpenSearch([_os_hit("k", 0.5, end_ms=None)])
        _install_search(monkeypatch, client)

        hits = vector_store.query_vectors(
            targets=[_target("opensearch_alias", "idx")],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
        )

        assert hits[0].end_ms is None
        assert hits[0].end_seconds is None
        assert hits[0].start_seconds == 0.0

    def test_it_reads_the_canonical_taxonomy_field_not_the_providers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stored field is ``embedding_representation``, not ``embedding_option``.

        Marengo's wire vocabulary says ``transcription`` where the taxonomy says
        ``text``, and the two are normalized at the WRITE boundary — so ``embedding_option`` is not a field on the document at all. An
        earlier version of this reader looked for it and returned an empty string
        for every hit, while the vector KEY plainly carried ``#opt:transcription``.
        That is the shape of the bug: the value exists, is visibly correct in the
        id, and is silently absent from the projection a caller reads.

        The index mapping is the authority here, so this asserts against it rather
        than against a literal.
        """
        from infra.vector_mappings import knn_index_body

        client = FakeSearchOpenSearch(
            [
                {
                    "_id": "k",
                    "_score": 0.5,
                    "_source": {
                        "asset_id": "a-1",
                        "embedding_representation": "text",
                        "modality": "video",
                        "embedding_granularity": "segment",
                        # Present but ignored: if the reader preferred this, the
                        # provider's word would leak into every consumer.
                        "embedding_option": "transcription",
                    },
                }
            ]
        )
        _install_search(monkeypatch, client)

        hits = vector_store.query_vectors(
            targets=[_target("opensearch_alias", "idx")],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
        )

        assert hits[0].representation == "text"
        assert hits[0].modality == "video"
        assert hits[0].granularity == "segment"
        assert not hasattr(hits[0], "embedding_option")

        # And the field really is the one the index declares.
        declaration = {
            "ordinal": 1,
            "slug": "video-text-segment",
            "modality": "video",
            "representation": "text",
            "granularity": "segment",
            "geometry": {"dimension": 512, "similarity_metric": "cosine"},
            "revision": 1,
        }
        mapped = knn_index_body(declaration, space_type="cosinesimil")["mappings"]["properties"]
        assert "embedding_representation" in mapped
        assert "embedding_option" not in mapped


class TestFanOut:
    def test_single_strategy_queries_only_the_first_target(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeSearchOpenSearch([_os_hit("k", 0.5)])
        _install_search(monkeypatch, client)

        vector_store.query_vectors(
            targets=[
                _target("opensearch_alias", "first", index_id="vidx-1"),
                _target("opensearch_alias", "second", index_id="vidx-2"),
            ],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
            strategy="single",
        )

        assert [c["index"] for c in client.search_calls] == ["first"]

    def test_fan_out_merges_on_max_score_not_rank(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """MAX is exact here, not an approximation.

        The sibling indexes share one joint cosine space, so their scores are
        directly comparable and the max is what a single combined index would
        return. RRF would be strictly worse: it throws away the comparable scores
        it exists to compensate for.
        """
        calls: list[str] = []

        class MultiIndex(FakeSearchOpenSearch):
            def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
                calls.append(index)
                if index == "visual":
                    return {"hits": {"hits": [_os_hit("shared", 0.42), _os_hit("only-v", 0.9)]}}
                return {"hits": {"hits": [_os_hit("shared", 0.77)]}}

        _install_search(monkeypatch, MultiIndex())

        hits = vector_store.query_vectors(
            targets=[
                _target("opensearch_alias", "visual", index_id="vidx-v"),
                _target("opensearch_alias", "audio", index_id="vidx-a"),
            ],
            vector=[0.1],
            k=10,
            tenant_id="t-1",
            strategy="fan_out_max",
        )

        assert calls == ["visual", "audio"]
        by_key = {h.key: h.score for h in hits}
        # 0.77 from the audio index wins over 0.42 for the same key.
        assert by_key["shared"] == 0.77
        assert by_key["only-v"] == 0.9
        assert [h.key for h in hits] == ["only-v", "shared"]

    def test_a_targets_weight_scales_its_contribution(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """So an experimental encoder can join a fan-out without dominating it."""
        from domain.vector_route import RouteTarget

        class MultiIndex(FakeSearchOpenSearch):
            def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
                return {"hits": {"hits": [_os_hit(f"k-{index}", 0.8)]}}

        _install_search(monkeypatch, MultiIndex())

        hits = vector_store.query_vectors(
            targets=[
                RouteTarget(
                    index_id="vidx-1",
                    target_kind="opensearch_alias",
                    read_target="full",
                    write_target="full",
                ),
                RouteTarget(
                    index_id="vidx-2",
                    target_kind="opensearch_alias",
                    read_target="half",
                    write_target="half",
                    weight=0.5,
                ),
            ],
            vector=[0.1],
            k=10,
            tenant_id="t-1",
            strategy="fan_out_max",
        )

        by_key = {h.key: h.score for h in hits}
        assert by_key["k-full"] == 0.8
        assert by_key["k-half"] == pytest.approx(0.4)

    def test_fan_out_respects_k_after_merging(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """k is the caller's budget for the RESULT, not per target."""

        class MultiIndex(FakeSearchOpenSearch):
            def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
                return {"hits": {"hits": [_os_hit(f"{index}-1", 0.9), _os_hit(f"{index}-2", 0.8)]}}

        _install_search(monkeypatch, MultiIndex())

        hits = vector_store.query_vectors(
            targets=[
                _target("opensearch_alias", "a", index_id="vidx-a"),
                _target("opensearch_alias", "b", index_id="vidx-b"),
            ],
            vector=[0.1],
            k=3,
            tenant_id="t-1",
            strategy="fan_out_max",
        )

        assert len(hits) == 3


class TestS3VectorsQuery:
    def test_it_converts_distance_to_similarity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """S3 Vectors reports distance (lower is nearer); OpenSearch reports
        similarity. Mixing the conventions in one field would invert the ranking on
        any fan-out that spans both backends."""

        class FakeQueryable(FakeS3Vectors):
            def query_vectors(self, **kwargs: Any) -> dict[str, Any]:
                self.list_calls.append(kwargs)
                return {
                    "vectors": [
                        {"key": "near", "distance": 0.1, "metadata": {"asset_id": "a-1"}},
                        {"key": "far", "distance": 0.9, "metadata": {"asset_id": "a-2"}},
                    ]
                }

        fake = FakeQueryable()
        monkeypatch.setattr(vector_store, "_get_s3v_client", lambda: fake)

        hits = vector_store.query_vectors(
            targets=[_target("s3_vector_index", "vec-s3-0002")],
            vector=[0.1, 0.2],
            k=5,
            tenant_id="t-1",
        )

        assert [h.key for h in hits] == ["near", "far"]
        assert hits[0].score == pytest.approx(0.9)
        assert hits[1].score == pytest.approx(0.1)


class TestQueryRefusals:
    def test_no_targets_is_refused_rather_than_returning_nothing(self) -> None:
        """An empty result set is indistinguishable from "nothing matched"."""
        with pytest.raises(VectorStoreError, match="at least one route target"):
            vector_store.query_vectors(targets=[], vector=[0.1], k=5, tenant_id="t-1")

    def test_an_empty_query_vector_is_refused(self) -> None:
        with pytest.raises(VectorStoreError, match="non-empty query vector"):
            vector_store.query_vectors(
                targets=[_target("opensearch_alias", "idx")], vector=[], k=5, tenant_id="t-1"
            )

    def test_an_unscoped_query_is_refused(self) -> None:
        """No tenant means no tenant filter, which is a cross-tenant read."""
        with pytest.raises(VectorStoreError, match="tenant_id"):
            vector_store.query_vectors(
                targets=[_target("opensearch_alias", "idx")], vector=[0.1], k=5, tenant_id=""
            )

    def test_a_non_positive_k_is_refused(self) -> None:
        with pytest.raises(VectorStoreError, match="k must be positive"):
            vector_store.query_vectors(
                targets=[_target("opensearch_alias", "idx")], vector=[0.1], k=0, tenant_id="t-1"
            )

    def test_a_target_with_no_read_address_is_refused(self) -> None:
        """Defense in depth, and deliberately reached via ``model_construct``.

        ``RouteTarget`` already refuses a ``read_write`` target with no
        ``read_target`` at construction, so this state cannot arise through the
        normal path — which is why the test has to bypass validation to reach the
        store's own guard. The guard still earns its place: a target can also be
        rehydrated straight from a stored item, and the whole point of addressing
        ``read_target`` is that an unprovisioned index must fail loudly instead of
        querying whatever ``write_target`` happens to name.
        """
        from domain.vector_route import RouteTarget

        target = RouteTarget.model_construct(
            index_id="vidx-1",
            target_kind="opensearch_alias",
            read_target="",
            write_target="w",
            role="read_write",
            weight=1.0,
        )
        with pytest.raises(VectorStoreError, match="has no read_target"):
            vector_store.query_vectors(
                targets=[target],
                vector=[0.1],
                k=5,
                tenant_id="t-1",
            )

    def test_an_unknown_target_kind_is_refused(self) -> None:
        from domain.vector_route import RouteTarget

        target = RouteTarget.model_construct(
            index_id="vidx-1",
            target_kind="neptune_graph",
            read_target="x",
            write_target="x",
            role="read_write",
            weight=1.0,
        )
        with pytest.raises(VectorStoreError, match="unsupported route target kind"):
            vector_store.query_vectors(targets=[target], vector=[0.1], k=5, tenant_id="t-1")
