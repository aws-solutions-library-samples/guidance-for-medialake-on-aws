"""Unit tests for the EmbeddingWorker (entity vectors in OpenSearch).

Covers the event routing and the guarantees the semantic search depends on:

- Created/Updated: DynamoDB row → Titan V2 embedding (1024 dims, normalized,
  requested explicitly) → OpenSearch ``index`` on ``{tenant}:{entity}``.
- Deleted: vector removed; erasure reaches the vector through this event.
- Merged: loser's vector removed, canonical re-embedded.
- A soft-deleted, merged-away or text-less entity has its vector REMOVED, never
  left stale.
- Failures (Bedrock, OpenSearch, wrong dimension, malformed events) are reported
  as ``batchItemFailures`` so SQS retries.
"""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

_TENANT = "tenant-abc"
_ENTITY = "ent-1"
_MODULE = "workers.update_entity_embedding.handler"


def _sqs_event(*bodies: dict | str) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": body if isinstance(body, str) else json.dumps(body),
            }
            for i, body in enumerate(bodies)
        ]
    }


def _envelope(detail_type: str, **detail) -> dict:
    return {
        "id": "evt-1",
        "source": "media-lake.entities",
        "detail-type": detail_type,
        "detail": {"tenant_id": _TENANT, **detail},
    }


def _bedrock(embedding: list[float] | None = None, *, missing_key: bool = False) -> MagicMock:
    client = MagicMock()
    payload = {} if missing_key else {"embedding": embedding}
    client.invoke_model.return_value = {"body": io.BytesIO(json.dumps(payload).encode())}
    return client


def _vector(dim: int = 1024) -> list[float]:
    return [0.01] * dim


def _table(item: dict | None) -> MagicMock:
    table = MagicMock()
    table.get_item.return_value = {"Item": item} if item is not None else {}
    return table


def _repo(
    metadata: dict | None = None,
    *,
    type_rows: dict[str, list[dict]] | None = None,
) -> MagicMock:
    """The entities domain repository: type catalog rows per partition, assembled metadata.

    By default the ``person`` type has no catalog row, so no own-type description is
    read and the embedded text is name + CORE description + aliases.
    """
    repo = MagicMock()
    rows = type_rows or {}
    repo.list_entity_types.side_effect = lambda partition: rows.get(partition, [])
    repo.get.return_value = {"entity_id": _ENTITY, "metadata": metadata or {}}
    return repo


def _entity(**overrides) -> dict:
    return {
        "entity_id": _ENTITY,
        "tenant_id": _TENANT,
        "entity_type_id": "person",
        "name": "Ada Lovelace",
        "description": "Mathematician",
        "aliases": ["Countess of Lovelace"],
        "lifecycle_state": "active",
        "status": "active",
        **overrides,
    }


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "ml2-test-entities")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "ml2-test-entities")


@pytest.fixture(autouse=True)
def _reset_singletons():
    from workers.update_entity_embedding import handler as h

    h._dynamodb_resource = h._bedrock_client = h._opensearch_client = None
    h._repository = None
    h._NAMESPACE_MEMO.clear()
    yield
    h._dynamodb_resource = h._bedrock_client = h._opensearch_client = None
    h._repository = None
    h._NAMESPACE_MEMO.clear()


@pytest.fixture
def clients():
    """Patch the client getters; returns the ``table``/``bedrock``/``os``/``repo`` setters."""
    state = {
        "table": _table(_entity()),
        "bedrock": _bedrock(_vector()),
        "os": MagicMock(),
        "repo": _repo(),
    }
    with (
        patch(f"{_MODULE}._get_dynamodb_table", side_effect=lambda: state["table"]),
        patch(f"{_MODULE}._get_repository", side_effect=lambda: state["repo"]),
        patch(f"{_MODULE}._get_bedrock_client", side_effect=lambda: state["bedrock"]),
        patch(f"{_MODULE}._get_opensearch_client", side_effect=lambda: state["os"]),
    ):
        yield state


def _run(event: dict) -> dict:
    from workers.update_entity_embedding.handler import handler

    return handler(event, MagicMock())


# ---------------------------------------------------------------------------
# Module contract
# ---------------------------------------------------------------------------


class TestModuleContract:
    def test_model_dimension_and_events(self):
        from workers.update_entity_embedding import handler as h

        assert h.EMBEDDING_MODEL_ID == "amazon.titan-embed-text-v2:0"
        assert h.EMBEDDING_DIMENSIONS == 1024
        assert {
            "EntityCreated",
            "EntityUpdated",
            "EntityRestored",
            "EntityDeleted",
            "EntityTrashed",
            "EntityPurging",
            "EntityPurged",
            "EntityMerged",
            "EntityMetadataUpdated",
            "MetadataAliasUpdated",
        } == h.SUPPORTED_EVENT_TYPES

    def test_dimension_matches_the_index_mapping(self):
        """The worker's width must equal the k-NN index's creation-time dimension."""
        import importlib.util
        import sys
        from pathlib import Path

        infra = Path(__file__).resolve().parents[4] / "infra"
        sys.path.insert(0, str(infra))
        try:
            if importlib.util.find_spec("constants") is None:
                pytest.skip("infra constants not importable here")
            from constants import OpenSearch as OsConst
        finally:
            sys.path.remove(str(infra))
        from workers.update_entity_embedding import handler as h

        mapping = OsConst.ENTITY_VECTORS_TEMPLATE_BODY["template"]["mappings"]
        assert mapping["properties"]["embedding"]["dimension"] == h.EMBEDDING_DIMENSIONS
        assert OsConst.ENTITY_EMBEDDING_MODEL_ID == h.EMBEDDING_MODEL_ID
        assert OsConst.INDEX_ENTITY_VECTORS == h.VECTORS_INDEX


# ---------------------------------------------------------------------------
# Upsert path
# ---------------------------------------------------------------------------


class TestUpsert:
    @pytest.mark.parametrize("detail_type", ["EntityCreated", "EntityUpdated"])
    def test_indexes_the_vector(self, clients, detail_type):
        result = _run(_sqs_event(_envelope(detail_type, entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        # Read, write, then re-read to confirm the row still wants this vector.
        assert clients["table"].get_item.call_count == 2
        for call in clients["table"].get_item.call_args_list:
            assert call.kwargs == {
                "Key": {"PK": f"TENANT#{_TENANT}#ENTITY#{_ENTITY}", "SK": "CORE"},
                "ConsistentRead": True,
            }
        kwargs = clients["os"].index.call_args.kwargs
        assert kwargs["index"] == "entities-vectors-0001"
        assert kwargs["id"] == f"{_TENANT}:{_ENTITY}"
        body = kwargs["body"]
        assert body["tenant_id"] == _TENANT
        assert body["entity_id"] == _ENTITY
        assert body["entity_type_id"] == "person"
        assert body["name"] == "Ada Lovelace"
        assert len(body["embedding"]) == 1024
        assert body["model_id"] == "amazon.titan-embed-text-v2:0"

    def test_requests_dimension_and_normalization_explicitly(self, clients):
        _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        request = json.loads(clients["bedrock"].invoke_model.call_args.kwargs["body"])
        assert request == {
            "inputText": "Ada Lovelace Mathematician Countess of Lovelace",
            "dimensions": 1024,
            "normalize": True,
        }

    def test_vector_body_matches_the_strict_mapping(self, clients):
        """The index is ``dynamic: strict``: an extra field would fail every write."""
        import sys
        from pathlib import Path

        infra = Path(__file__).resolve().parents[4] / "infra"
        sys.path.insert(0, str(infra))
        try:
            from constants import OpenSearch as OsConst
        except ImportError:
            pytest.skip("infra constants not importable here")
        finally:
            sys.path.remove(str(infra))

        _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        body = clients["os"].index.call_args.kwargs["body"]
        mapped = OsConst.ENTITY_VECTORS_TEMPLATE_BODY["template"]["mappings"]["properties"]
        assert set(body) <= set(mapped)


# ---------------------------------------------------------------------------
# Removal paths
# ---------------------------------------------------------------------------


class TestRemoval:
    def test_deleted_event_removes_the_vector_without_embedding(self, clients):
        result = _run(_sqs_event(_envelope("EntityDeleted", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["os"].delete.assert_called_once_with(
            index="entities-vectors-0001", id=f"{_TENANT}:{_ENTITY}", ignore=[404]
        )
        clients["bedrock"].invoke_model.assert_not_called()
        clients["os"].index.assert_not_called()

    def test_merge_removes_the_loser_and_reembeds_the_canonical(self, clients):
        clients["table"] = _table(_entity(entity_id="ent-canonical"))
        result = _run(
            _sqs_event(
                _envelope(
                    "EntityMerged",
                    merged_entity_id="ent-loser",
                    canonical_entity_id="ent-canonical",
                )
            )
        )

        assert result == {"batchItemFailures": []}
        clients["os"].delete.assert_called_once_with(
            index="entities-vectors-0001", id=f"{_TENANT}:ent-loser", ignore=[404]
        )
        assert clients["os"].index.call_args.kwargs["id"] == f"{_TENANT}:ent-canonical"

    @pytest.mark.parametrize(
        "item",
        [
            None,
            _entity(status="deleted"),
            _entity(lifecycle_state="merged"),
            _entity(merged_into="ent-other"),
            _entity(name="", description="", aliases=[]),
        ],
        ids=["missing", "soft-deleted", "merged-state", "merged-into", "no-text"],
    )
    def test_an_unsearchable_entity_loses_its_vector(self, clients, item):
        clients["table"] = _table(item)
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["os"].delete.assert_called_once()
        clients["os"].index.assert_not_called()
        clients["bedrock"].invoke_model.assert_not_called()


class TestUnchangedText:
    """An update that did not change the embedded text must not pay for a Bedrock call."""

    @staticmethod
    def _stored(os_client, fingerprint, **metadata):
        source = {
            "text_hash": fingerprint,
            "entity_type_id": "person",
            "lifecycle_state": "active",
            **metadata,
        }
        os_client.get.return_value = {"found": True, "_source": source}

    def test_same_text_skips_bedrock_and_writes_nothing(self, clients):
        from workers.update_entity_embedding.handler import _build_embedding_input, text_hash

        self._stored(clients["os"], text_hash(_build_embedding_input(_entity())))
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["bedrock"].invoke_model.assert_not_called()
        clients["os"].index.assert_not_called()
        clients["os"].delete.assert_not_called()
        clients["os"].update.assert_not_called()
        kwargs = clients["os"].get.call_args.kwargs
        assert kwargs["id"] == f"{_TENANT}:{_ENTITY}"
        assert kwargs["_source_includes"] == ["text_hash", "entity_type_id", "lifecycle_state"]

    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            ({"entity_type_id": "organization"}, {"entity_type_id": "person"}),
            ({"lifecycle_state": "draft"}, {"lifecycle_state": "active"}),
        ],
        ids=["type-changed", "lifecycle-changed"],
    )
    def test_same_text_with_changed_metadata_updates_without_bedrock(
        self, clients, stored, expected
    ):
        """Search shows ``entity_type_id`` from the vector document, so a type change
        must reach it even when the embedded text did not change (CodeRabbit run 2)."""
        from workers.update_entity_embedding.handler import _build_embedding_input, text_hash

        self._stored(clients["os"], text_hash(_build_embedding_input(_entity())), **stored)
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["bedrock"].invoke_model.assert_not_called()
        clients["os"].index.assert_not_called()
        kwargs = clients["os"].update.call_args.kwargs
        assert kwargs["id"] == f"{_TENANT}:{_ENTITY}"
        assert kwargs["ignore"] == [404]
        doc = kwargs["body"]["doc"]
        assert doc == {"entity_type_id": "person", "lifecycle_state": "active"}
        for key, value in expected.items():
            assert doc[key] == value

    def test_changed_text_reembeds_and_stores_the_new_fingerprint(self, clients):
        from workers.update_entity_embedding.handler import _build_embedding_input, text_hash

        self._stored(clients["os"], text_hash("an older name"))
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["bedrock"].invoke_model.assert_called_once()
        body = clients["os"].index.call_args.kwargs["body"]
        assert body["text_hash"] == text_hash(_build_embedding_input(_entity()))

    @pytest.mark.parametrize(
        "response",
        [{"found": False}, {"found": True, "_source": {}}, None],
        ids=["missing", "no-fingerprint", "not-a-dict"],
    )
    def test_no_stored_fingerprint_embeds(self, clients, response):
        clients["os"].get.return_value = response
        _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        clients["bedrock"].invoke_model.assert_called_once()
        clients["os"].index.assert_called_once()

    def test_a_failed_lookup_embeds_rather_than_skipping(self, clients):
        """Skipping is an optimization; a lookup error must never leave a stale vector."""
        clients["os"].get.side_effect = RuntimeError("timeout")
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["os"].index.assert_called_once()

    def test_an_unsearchable_entity_is_removed_even_if_a_fingerprint_matches(self, clients):
        from workers.update_entity_embedding.handler import _build_embedding_input, text_hash

        self._stored(clients["os"], text_hash(_build_embedding_input(_entity())))
        clients["table"] = _table(_entity(status="deleted"))
        _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))
        clients["os"].delete.assert_called_once()

    def test_fingerprint_covers_model_and_width(self, monkeypatch):
        from workers.update_entity_embedding import handler as h

        before = h.text_hash("Ada")
        monkeypatch.setattr(h, "EMBEDDING_DIMENSIONS", 512)
        assert h.text_hash("Ada") != before
        monkeypatch.setattr(h, "EMBEDDING_DIMENSIONS", 1024)
        monkeypatch.setattr(h, "EMBEDDING_MODEL_ID", "amazon.titan-embed-text-v3:0")
        assert h.text_hash("Ada") != before


class TestConcurrentChanges:
    """The queue is standard and consumed concurrently: the row can change mid-embed."""

    @staticmethod
    def _rows(*items):
        table = MagicMock()
        table.get_item.side_effect = [{"Item": i} if i is not None else {} for i in items]
        return table

    def test_entity_deleted_while_embedding_loses_the_vector_just_written(self, clients):
        """An EntityDeleted (e.g. from erasure) handled during the Bedrock call must win."""
        clients["table"] = self._rows(_entity(), _entity(status="deleted"))
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        assert clients["os"].index.call_count == 1
        clients["os"].delete.assert_called_once_with(
            index="entities-vectors-0001", id=f"{_TENANT}:{_ENTITY}", ignore=[404]
        )

    def test_entity_renamed_while_embedding_is_reembedded_from_the_new_text(self, clients):
        clients["table"] = self._rows(
            _entity(), _entity(name="Augusta Ada King"), _entity(name="Augusta Ada King")
        )
        clients["bedrock"].invoke_model.side_effect = lambda **_: {
            "body": io.BytesIO(json.dumps({"embedding": _vector()}).encode())
        }
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        texts = [
            json.loads(c.kwargs["body"])["inputText"]
            for c in clients["bedrock"].invoke_model.call_args_list
        ]
        assert texts[-1].startswith("Augusta Ada King")
        assert clients["os"].index.call_args.kwargs["body"]["name"] == "Augusta Ada King"
        clients["os"].delete.assert_not_called()

    def test_a_row_that_never_settles_is_retried_by_sqs(self, clients):
        names = [_entity(name=f"name-{i}") for i in range(10)]
        clients["table"] = self._rows(*names)
        clients["bedrock"].invoke_model.side_effect = lambda **_: {
            "body": io.BytesIO(json.dumps({"embedding": _vector()}).encode())
        }
        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
        # Bounded: one Bedrock call per pass, no unbounded loop.
        assert clients["bedrock"].invoke_model.call_count == 3


# ---------------------------------------------------------------------------
# Failures and routing
# ---------------------------------------------------------------------------


class TestFailures:
    def test_wrong_dimension_is_a_failure_and_nothing_is_written(self, clients):
        clients["bedrock"] = _bedrock(_vector(1536))
        result = _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
        clients["os"].index.assert_not_called()

    def test_missing_embedding_key_is_a_failure(self, clients):
        clients["bedrock"] = _bedrock(missing_key=True)
        result = _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    def test_bedrock_error_is_retried(self, clients):
        clients["bedrock"].invoke_model.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "InvokeModel"
        )
        result = _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    def test_opensearch_error_is_retried(self, clients):
        clients["os"].index.side_effect = RuntimeError("cluster unavailable")
        result = _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            {"detail": {"tenant_id": _TENANT, "entity_id": _ENTITY}},
            {"detail-type": "EntityCreated", "detail": {"entity_id": _ENTITY}},
            {"detail-type": "EntityCreated", "detail": {"tenant_id": _TENANT}},
            {"detail-type": "EntityMerged", "detail": {"tenant_id": _TENANT}},
        ],
        ids=["json", "no-type", "no-tenant", "no-entity", "merge-no-ids"],
    )
    def test_malformed_events_fail(self, clients, body):
        result = _run(_sqs_event(body))
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
        clients["os"].index.assert_not_called()

    def test_unrelated_event_types_are_skipped(self, clients):
        result = _run(_sqs_event(_envelope("AssetCreated", entity_id=_ENTITY)))
        assert result == {"batchItemFailures": []}
        clients["os"].index.assert_not_called()
        clients["os"].delete.assert_not_called()

    def test_one_bad_record_does_not_fail_the_batch(self, clients):
        result = _run(
            _sqs_event(
                "not json",
                _envelope("EntityCreated", entity_id=_ENTITY),
            )
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
        assert clients["os"].index.call_count == 1

    def test_empty_batch(self, clients):
        assert _run({"Records": []}) == {"batchItemFailures": []}


class TestEmbeddingText:
    def test_combines_name_description_and_aliases(self):
        from workers.update_entity_embedding.handler import _build_embedding_input

        assert _build_embedding_input(_entity()) == (
            "Ada Lovelace Mathematician Countess of Lovelace"
        )

    def test_name_only_and_falsy_aliases(self):
        from workers.update_entity_embedding.handler import _build_embedding_input

        assert _build_embedding_input({"name": "Ada", "aliases": ["", None, "A."]}) == "Ada A."
        assert _build_embedding_input({}) == ""


_INTERVIEW_ROWS = {
    _TENANT: [],
    "SYSTEM": [{"entity_type_id": "interview", "source_schema_id": "entity.interview"}],
}


def _interview(**overrides) -> dict:
    return _entity(
        entity_type_id="interview",
        name="Nvidia chief on the reinstatement",
        description=None,
        aliases=[],
        **overrides,
    )


class TestOwnTypeDescription:
    """The type's own ``description`` metadata (an interview's or a story's summary) is
    embedded after the CORE description, and a metadata write re-embeds it."""

    def test_embedding_input_includes_the_own_type_description(self, clients):
        clients["table"] = _table(_interview())
        clients["repo"] = _repo(
            {"entity.interview": {"description": "Jensen Huang on the reinstatement."}},
            type_rows=_INTERVIEW_ROWS,
        )

        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        body = json.loads(clients["bedrock"].invoke_model.call_args.kwargs["body"])
        assert body["inputText"] == (
            "Nvidia chief on the reinstatement Jensen Huang on the reinstatement."
        )
        clients["repo"].get.assert_called_with(_TENANT, _ENTITY)

    def test_own_type_description_follows_the_core_description(self):
        from workers.update_entity_embedding.handler import _build_embedding_input

        entity = _entity(own_type_description="Wrote the first program.")
        assert _build_embedding_input(entity) == (
            "Ada Lovelace Mathematician Wrote the first program. Countess of Lovelace"
        )

    def test_another_namespace_or_a_blank_value_adds_nothing(self, clients):
        clients["table"] = _table(_interview())
        clients["repo"] = _repo(
            {"entity.other": {"description": "not ours"}, "entity.interview": {"description": " "}},
            type_rows=_INTERVIEW_ROWS,
        )

        _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        body = json.loads(clients["bedrock"].invoke_model.call_args.kwargs["body"])
        assert body["inputText"] == "Nvidia chief on the reinstatement"

    def test_a_tenant_type_row_shadows_the_system_one(self, clients):
        clients["table"] = _table(_interview())
        clients["repo"] = _repo(
            {
                "entity.interview": {"description": "system summary"},
                "tenant.interview": {"description": "tenant summary"},
            },
            type_rows={
                _TENANT: [{"entity_type_id": "interview", "source_schema_id": "tenant.interview"}],
                "SYSTEM": [{"entity_type_id": "interview", "source_schema_id": "entity.interview"}],
            },
        )

        _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        body = json.loads(clients["bedrock"].invoke_model.call_args.kwargs["body"])
        assert body["inputText"].endswith("tenant summary")

    def test_a_metadata_read_failure_is_retried_not_embedded_without_it(self, clients):
        clients["table"] = _table(_interview())
        clients["repo"] = _repo(type_rows=_INTERVIEW_ROWS)
        clients["repo"].get.side_effect = RuntimeError("dynamodb down")

        result = _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
        clients["bedrock"].invoke_model.assert_not_called()

    def test_an_unsearchable_entity_does_not_read_metadata(self, clients):
        clients["table"] = _table(_interview(status="deleted"))
        clients["repo"] = _repo(type_rows=_INTERVIEW_ROWS)

        _run(_sqs_event(_envelope("EntityUpdated", entity_id=_ENTITY)))

        clients["repo"].get.assert_not_called()
        clients["os"].delete.assert_called_once()


class TestMetadataEvents:
    @pytest.mark.parametrize("detail_type", ["EntityMetadataUpdated", "MetadataAliasUpdated"])
    def test_an_entity_scope_metadata_event_upserts(self, clients, detail_type):
        clients["table"] = _table(_interview())
        clients["repo"] = _repo(
            {"entity.interview": {"description": "A new summary."}}, type_rows=_INTERVIEW_ROWS
        )

        result = _run(_sqs_event(_envelope(detail_type, scope="entity", resource_id=_ENTITY)))

        assert result == {"batchItemFailures": []}
        clients["table"].get_item.assert_called()
        body = json.loads(clients["bedrock"].invoke_model.call_args.kwargs["body"])
        assert body["inputText"].endswith("A new summary.")
        assert clients["os"].index.call_args.kwargs["id"] == f"{_TENANT}:{_ENTITY}"

    def test_entity_id_wins_over_resource_id(self, clients):
        _run(
            _sqs_event(
                _envelope(
                    "EntityMetadataUpdated", scope="entity", entity_id=_ENTITY, resource_id="x"
                )
            )
        )
        assert clients["os"].index.call_args.kwargs["id"] == f"{_TENANT}:{_ENTITY}"

    def test_a_missing_scope_reads_as_entity(self, clients):
        result = _run(_sqs_event(_envelope("EntityMetadataUpdated", resource_id=_ENTITY)))
        assert result == {"batchItemFailures": []}
        clients["os"].index.assert_called_once()

    @pytest.mark.parametrize("scope", ["asset", "collection"])
    @pytest.mark.parametrize("detail_type", ["EntityMetadataUpdated", "MetadataAliasUpdated"])
    def test_a_non_entity_scope_is_ignored(self, clients, detail_type, scope):
        result = _run(_sqs_event(_envelope(detail_type, scope=scope, resource_id="asset-1")))

        assert result == {"batchItemFailures": []}
        clients["table"].get_item.assert_not_called()
        clients["bedrock"].invoke_model.assert_not_called()
        clients["os"].index.assert_not_called()
        clients["os"].delete.assert_not_called()

    def test_an_entity_scope_event_without_an_id_fails(self, clients):
        result = _run(_sqs_event(_envelope("EntityMetadataUpdated", scope="entity")))
        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}

    def test_unchanged_text_skips_bedrock(self, clients):
        """A metadata write that does not change the embedded text costs no model call."""
        from workers.update_entity_embedding.handler import _build_embedding_input, text_hash

        clients["table"] = _table(_interview())
        clients["repo"] = _repo(
            {"entity.interview": {"description": "Same summary."}}, type_rows=_INTERVIEW_ROWS
        )
        text = _build_embedding_input({**_interview(), "own_type_description": "Same summary."})
        clients["os"].get.return_value = {
            "found": True,
            "_source": {
                "text_hash": text_hash(text),
                "entity_type_id": "interview",
                "lifecycle_state": "active",
            },
        }

        result = _run(
            _sqs_event(_envelope("EntityMetadataUpdated", scope="entity", resource_id=_ENTITY))
        )

        assert result == {"batchItemFailures": []}
        clients["bedrock"].invoke_model.assert_not_called()
        clients["os"].index.assert_not_called()
        clients["os"].update.assert_not_called()


class TestDimensionProperty:
    """Only an embedding of exactly the index width is ever written."""

    @settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(dim=st.integers(min_value=1, max_value=2048))
    def test_only_the_index_width_is_written(self, dim):
        os_client = MagicMock()
        with (
            patch(f"{_MODULE}._get_dynamodb_table", return_value=_table(_entity())),
            patch(f"{_MODULE}._get_repository", return_value=_repo()),
            patch(f"{_MODULE}._get_bedrock_client", return_value=_bedrock(_vector(dim))),
            patch(f"{_MODULE}._get_opensearch_client", return_value=os_client),
        ):
            result = _run(_sqs_event(_envelope("EntityCreated", entity_id=_ENTITY)))
        written = os_client.index.call_count == 1
        assert written == (dim == 1024)
        assert (result["batchItemFailures"] == []) == written
