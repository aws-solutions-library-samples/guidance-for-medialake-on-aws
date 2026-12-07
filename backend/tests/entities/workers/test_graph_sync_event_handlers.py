"""Unit tests for GraphSyncWorker event handler implementations.

Tests cover the actual openCypher query generation and execution logic
for each of the 14 event types, EntityMerged edge rewiring, idempotency,
NeptuneClientError handling, and malformed event edge cases.

Requirements tested: 1.1, 1.2, 1.3, 1.4, 1.6, 1.7, 11.1, 11.2, 11.3
"""

import json
from unittest.mock import patch

import pytest
from neptune_client.client import NeptuneClientError


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")


@pytest.fixture
def mock_run_query():
    """Mock _run_query to capture generated openCypher queries.

    Returns one row, because ``merge_edge`` ends in ``RETURN r.id AS edge_id``
    and the edge handlers now treat an EMPTY result set as "no endpoint matched,
    no edge written" and raise. A bare ``{}`` here would make every edge test
    look like the failure case.
    """
    with patch("workers.graph_sync.handler._run_query") as mock:
        mock.return_value = {"results": [{"edge_id": "r-1"}]}
        yield mock


def _make_sqs_event(records: list[dict]) -> dict:
    """Build an SQS event wrapping EventBridge event envelopes."""
    sqs_records = []
    for i, body in enumerate(records):
        sqs_records.append(
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(body) if isinstance(body, dict) else body,
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
        )
    return {"Records": sqs_records}


def _make_event_envelope(detail_type: str, detail: dict) -> dict:
    """Build an EventBridge event envelope."""
    return {
        "id": "evt-12345",
        "source": "media-lake.entities",
        "detail-type": detail_type,
        "detail": detail,
        "time": "2024-01-01T00:00:00Z",
    }


_TENANT_ID = "tenant-abc"


class TestAssetEventHandlers:
    """Asset event types generate correct openCypher queries."""

    def test_asset_created_generates_merge_vertex(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "name": "My Video",
            "asset_type": "video",
            "mime_type": "video/mp4",
        }
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "Asset" in query
        assert "ast-001" in query
        assert _TENANT_ID in query
        assert tenant_id == _TENANT_ID

    def test_asset_created_reads_the_producers_title_field(self, mock_run_query, lambda_context):
        """AssetCreated carries the display name as `title`, not `name`.

        The old handler read only `name`, so the producer emitted the value and
        the consumer discarded it — every Asset vertex stored name: "" and the
        graph modal rendered "Untitled" against real filenames. These rows
        assert the VALUE reaches the query, which is exactly what the
        pre-existing rows (fixture spelt `name`, assertions only on MERGE/id)
        never did.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "title": "Sunset Reel.mp4",
            "asset_type": "video",
        }
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, _ = mock_run_query.call_args[0]
        assert "Sunset Reel.mp4" in query

    def test_asset_updated_generates_merge_vertex(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "name": "Updated Video",
        }
        event = _make_sqs_event([_make_event_envelope("AssetUpdated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "Asset" in query
        assert "ast-001" in query
        assert tenant_id == _TENANT_ID
        # The value itself must reach the query, not just the id.
        assert "Updated Video" in query

    def test_asset_updated_reads_the_producers_title_field(self, mock_run_query, lambda_context):
        """The emitted AssetUpdated event spells the display name `title` too."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "title": "Renamed Reel.mp4",
            "updated_fields": ["title"],
        }
        event = _make_sqs_event([_make_event_envelope("AssetUpdated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, _ = mock_run_query.call_args[0]
        assert "Renamed Reel.mp4" in query

    def test_asset_created_projects_the_title_the_event_actually_carries(
        self, mock_run_query, lambda_context
    ):
        """``AssetCreated`` carries ``title``, not ``name`` (assets/domain/events.py).

        This handler read ``detail.get("name")``, so every Asset vertex ever
        projected stored ``name: ""`` — the graph discarded a field the producer was
        emitting. Found on a dev environment by the Graph Modal, where all six
        linked assets rendered "Untitled" while the asset list showed their real
        filenames.

        The two rows above could not catch it: they put ``name`` in the detail (so
        the wrong key happened to be present) and asserted only that MERGE/Asset/id
        reached the query, never the display name. This row asserts the VALUE.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-002",
            "title": "ana-duarte-portrait.jpg",
            "asset_type": "image",
            "mime_type": "image/jpeg",
        }
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, _ = mock_run_query.call_args[0]
        assert "ana-duarte-portrait.jpg" in query

    def test_asset_created_still_accepts_a_name_carrying_producer(
        self, mock_run_query, lambda_context
    ):
        """The fallback: one hard-coded field name was not traded for another."""
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "asset_id": "ast-003", "name": "legacy.mp4"}
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        handler(event, lambda_context)

        query, _ = mock_run_query.call_args[0]
        assert "legacy.mp4" in query

    def test_asset_updated_projects_the_title_too(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "asset_id": "ast-004", "title": "renamed.jpg"}
        event = _make_sqs_event([_make_event_envelope("AssetUpdated", detail)])

        handler(event, lambda_context)

        query, _ = mock_run_query.call_args[0]
        assert "renamed.jpg" in query

    def test_asset_permanently_deleted_generates_detach_delete(
        self, mock_run_query, lambda_context
    ):
        # The hard-purge event (AssetPermanentlyDeleted) removes the Asset vertex.
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "asset_id": "ast-001"}
        event = _make_sqs_event([_make_event_envelope("AssetPermanentlyDeleted", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DETACH DELETE" in query
        assert "ast-001" in query
        assert tenant_id == _TENANT_ID


class TestEntityEventHandlers:
    """Entity event types generate correct openCypher queries."""

    def test_entity_created_generates_merge_vertex(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Acme Corp",
            "entity_type": "Organization",
            "external_ids": ["ext-1", "ext-2"],
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "Entity" in query
        assert "ent-001" in query
        assert _TENANT_ID in query
        assert tenant_id == _TENANT_ID

    def test_entity_created_encodes_external_ids_as_scalar_not_list(
        self, mock_run_query, lambda_context
    ):
        """A POPULATED external_ids must be a framed delimited scalar, never a list literal.

        Neptune Analytics rejects a list-valued property whether or not it is
        empty. An earlier fix guarded only the empty case, so this — the first entity
        with a real external id — still returned
        ``400 "Unsupported property value provided."``, its vertex was never
        written, and because ``merge_edge`` MATCHes its endpoints, all three of
        its relationships then vanished with no error anywhere.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-ext",
            "name": "Interview 2",
            "entity_type": "interview",
            "external_ids": ["medialake:interview:asset-1:00:01:55", "other:beta"],
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # Pin the call count before reading call_args: it holds only the LAST call,
        # so without this a handler that emitted a second query would make these
        # assertions pass against the wrong one.
        mock_run_query.assert_called_once()
        query, _ = mock_run_query.call_args[0]
        # Framed and delimited, so a CONTAINS test can match a whole member.
        assert "external_ids = '|medialake:interview:asset-1:00:01:55|other:beta|'" in query
        # And emphatically NOT a Cypher list literal.
        assert "external_ids = [" not in query

    def test_a_quote_in_a_name_stays_inside_the_cypher_literal(
        self, mock_run_query, lambda_context
    ):
        """Values are interpolated into openCypher literals, so escaping is load-bearing.

        ``_escape`` replaces backslashes and THEN single quotes — that order matters,
        because doing it the other way would re-escape the backslashes it just
        inserted. The property was true by reading; this pins it, since nothing else
        in the suite did and the failure mode is a malformed query rather than a
        clear error.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-quote",
            "name": "O'Brien",
            "entity_type": "person",
            "external_ids": [],
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, _ = mock_run_query.call_args[0]
        # Escaped, so the literal is not terminated early.
        assert "O\\'Brien" in query
        # A bare quote followed by the rest of the name would mean the literal
        # closed at the apostrophe and `Brien` leaked into the query as syntax.
        assert "'O'Brien'" not in query

    def test_entity_created_omits_empty_external_ids(self, mock_run_query, lambda_context):
        """Regression: an empty external_ids must NOT be written as a
        property — Neptune Analytics rejects an empty-list value
        ("Unsupported property value provided"), which previously 400'd every MERGE."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-empty",
            "name": "No External Ids",
            "entity_type": "Organization",
            "external_ids": [],
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, _ = mock_run_query.call_args[0]
        # The vertex is still MERGEd, but external_ids must be absent entirely
        # (no "external_ids = []" that Neptune would reject).
        assert "MERGE" in query
        assert "external_ids" not in query

    def test_entity_updated_generates_merge_vertex(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Acme Corporation",
        }
        event = _make_sqs_event([_make_event_envelope("EntityUpdated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "Entity" in query
        assert "ent-001" in query
        assert tenant_id == _TENANT_ID

    def test_entity_deleted_generates_detach_delete(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-001"}
        event = _make_sqs_event([_make_event_envelope("EntityDeleted", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DETACH DELETE" in query
        assert "ent-001" in query
        assert tenant_id == _TENANT_ID


class TestRelationshipEventHandlers:
    """Relationship event types generate correct openCypher queries."""

    def test_relationship_created_generates_merge_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-001",
            "source_id": "ent-001",
            "target_id": "ent-002",
            "relationship_type": "RELATED_TO",
            "confidence": 0.95,
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "RELATED_TO" in query
        assert "ent-001" in query
        assert "ent-002" in query
        assert tenant_id == _TENANT_ID

    def test_relationship_created_writes_a_kebab_case_type(self, mock_run_query, lambda_context):
        """A hyphenated relationship type reaches the graph, quoted.

        This is the whole news-persona vocabulary — `has-participant`, `about-topic`,
        `contains-interview`, `affiliated-with` — and none of it used to be written: the
        edge-label check accepted camelCase only, so every one of these raised before a
        query was built. `mentions` is the single type in that vocabulary with no hyphen,
        which is why the graph held exactly the mentions and looked merely sparse rather
        than broken: the people NAMED on air had edges, the people speaking did not.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-hp-1",
            "source_id": "ent-interview",
            "target_id": "ent-person",
            "relationship_type": "has-participant",
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, tenant_id = mock_run_query.call_args[0]
        # Backticked: `[r:has-participant]` is an openCypher parse error, so accepting
        # the id without quoting it would swap a refused write for a syntax error.
        assert "MERGE (a)-[r:`has-participant` {id: 'rel-hp-1'" in query, query
        assert tenant_id == _TENANT_ID

    def test_relationship_created_reports_failure_when_no_endpoint_matched(
        self, mock_run_query, lambda_context
    ):
        """An edge whose endpoint vertex is absent must FAIL, not pass silently.

        ``merge_edge`` is ``MATCH (a) MATCH (b) MERGE (a)-[r]->(b)``: a missing
        endpoint yields zero rows, the MERGE never runs, and Neptune answers 200.
        Reported as success, that turned one rejected vertex into three missing
        relationships with not a single error line — the failure mode that hid an
        entire interview subgraph.
        """
        from workers.graph_sync.handler import handler

        mock_run_query.return_value = {"results": []}

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-orphan",
            "source_id": "ent-missing",
            "target_id": "ent-002",
            "relationship_type": "hasParticipant",
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    def test_asset_relationship_created_reports_failure_when_no_endpoint_matched(
        self, mock_run_query, lambda_context
    ):
        """Same guarantee on the asset→entity edge the pipeline uses first."""
        from workers.graph_sync.handler import handler

        mock_run_query.return_value = {"results": []}

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-orphan-asset",
            "asset_id": "ast-001",
            "entity_id": "ent-missing",
            "relationship_type": "containsInterview",
        }
        event = _make_sqs_event([_make_event_envelope("AssetRelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    def test_relationship_created_writes_the_time_anchor_onto_the_edge(
        self, mock_run_query, lambda_context
    ):
        """The edge's ``start_date``/``end_date`` must reach Neptune.

        ``domain/graph_contract.py`` exposes ``startDate``/``endDate`` per edge and the
        renderer needs them (the dashed time-anchored stroke, and the range column in
        the Graph Modal's list rendering). This handler wrote only ``id``,
        ``confidence`` and ``created_by``, so the read side looked for properties the
        write side never wrote and EVERY real edge reported ``startDate: null`` — the
        feature could not light up on any data. Same shape as the asset title this
        worker used to discard.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-042",
            "source_id": "ent-001",
            "target_id": "ent-002",
            "relationship_type": "shotAt",
            "confidence": 1.0,
            "start_date": "2024-03-04",
            "end_date": "2024-07-19",
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, _ = mock_run_query.call_args[0]
        assert "2024-03-04" in query, "the edge's start_date never reached the query"
        assert "2024-07-19" in query, "the edge's end_date never reached the query"

    def test_relationship_created_leaves_no_empty_anchor_keys(self, mock_run_query, lambda_context):
        """An edge with no anchor must not carry blank date properties.

        The read contract exposes these verbatim, so an empty string would make an
        unanchored edge report itself as time-anchored — which is what paints the
        dashed stroke and fills the range column.
        """
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-043",
            "source_id": "ent-001",
            "target_id": "ent-002",
            "relationship_type": "shotAt",
            "start_date": "   ",
            "end_date": None,
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        query, _ = mock_run_query.call_args[0]
        assert "start_date" not in query
        assert "end_date" not in query

    def test_relationship_deleted_generates_delete_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-001"}
        event = _make_sqs_event([_make_event_envelope("RelationshipDeleted", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DELETE" in query
        assert "rel-001" in query
        assert tenant_id == _TENANT_ID

    def test_asset_relationship_created_generates_merge_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "arel-001",
            "asset_id": "ast-001",
            "entity_id": "ent-001",
            "relationship_type": "ABOUT",
            "confidence": 0.8,
        }
        event = _make_sqs_event([_make_event_envelope("AssetRelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "ABOUT" in query
        assert "ast-001" in query
        assert "ent-001" in query
        assert tenant_id == _TENANT_ID

    def test_asset_relationship_deleted_generates_delete_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "arel-001"}
        event = _make_sqs_event([_make_event_envelope("AssetRelationshipDeleted", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DELETE" in query
        assert "arel-001" in query
        assert tenant_id == _TENANT_ID


class TestCollectionEventHandlers:
    """Collection event types generate correct openCypher queries."""

    def test_collection_member_added_generates_merge_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "collection_id": "col-001",
            "member_id": "ent-001",
            "membership_id": "mem-001",
        }
        event = _make_sqs_event([_make_event_envelope("CollectionMemberAdded", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "CONTAINS" in query
        assert "col-001" in query
        assert "ent-001" in query
        assert tenant_id == _TENANT_ID

    def test_collection_member_removed_generates_delete_edge(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "collection_id": "col-001",
            "member_id": "ent-001",
            "membership_id": "mem-001",
        }
        event = _make_sqs_event([_make_event_envelope("CollectionMemberRemoved", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DELETE" in query
        assert "mem-001" in query
        assert tenant_id == _TENANT_ID


class TestComponentEventHandlers:
    """Component event types generate correct openCypher queries."""

    def test_component_created_generates_merge_vertex(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "component_id": "comp-001",
            "name": "Audio Track",
            "component_type": "audio",
        }
        event = _make_sqs_event([_make_event_envelope("ComponentCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "MERGE" in query
        assert "Component" in query
        assert "comp-001" in query
        assert tenant_id == _TENANT_ID

    def test_component_deleted_generates_detach_delete(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "component_id": "comp-001"}
        event = _make_sqs_event([_make_event_envelope("ComponentDeleted", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_run_query.assert_called_once()
        query, tenant_id = mock_run_query.call_args[0]
        assert "DETACH DELETE" in query
        assert "comp-001" in query
        assert tenant_id == _TENANT_ID


class TestEntityMergedRewiring:
    """EntityMerged atomically rewires edges and deletes merged vertex."""

    def test_entity_merged_executes_rewire_and_delete(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        # The distinct-label discovery queries return one typed label per
        # direction; all other queries return an empty result set.
        def _side(query, tenant_id):
            if "RETURN DISTINCT type(r)" in query:
                return {"results": [{"label": "memberOf"}]}
            return {}

        mock_run_query.side_effect = _side

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "ent-canonical",
            "merged_entity_id": "ent-merged",
        }
        event = _make_sqs_event([_make_event_envelope("EntityMerged", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # 2 distinct-label discovery queries (out + in) + 1 rewire each + 1 delete.
        assert mock_run_query.call_count == 5

        queries = [call[0][0] for call in mock_run_query.call_args_list]
        rewire_queries = [q for q in queries if "CREATE" in q]
        assert len(rewire_queries) == 2
        for q in rewire_queries:
            # The typed label is PRESERVED — not flattened to RELATED_TO.
            assert "memberOf" in q
            assert "RELATED_TO" not in q
            assert "ent-merged" in q
            assert "ent-canonical" in q
            assert _TENANT_ID in q

        # Last call deletes the merged vertex.
        delete_query = queries[-1]
        assert "DETACH DELETE" in delete_query
        assert "ent-merged" in delete_query

    def test_entity_merged_rewire_queries_exclude_self_loops(self, mock_run_query, lambda_context):
        """Verify rewire queries filter out edges that would create self-loops."""
        from workers.graph_sync.handler import handler

        def _side(query, tenant_id):
            if "RETURN DISTINCT type(r)" in query:
                return {"results": [{"label": "memberOf"}]}
            return {}

        mock_run_query.side_effect = _side

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "ent-canonical",
            "merged_entity_id": "ent-merged",
        }
        event = _make_sqs_event([_make_event_envelope("EntityMerged", detail)])

        handler(event, lambda_context)

        rewire_queries = [
            call[0][0] for call in mock_run_query.call_args_list if "CREATE" in call[0][0]
        ]
        assert rewire_queries, "expected at least one rewire query"
        for q in rewire_queries:
            assert "ent-canonical" in q
            assert "<>" in q  # self-loop exclusion guard

    def test_entity_merged_nonexistent_vertex_is_noop(self, mock_run_query, lambda_context):
        """If merged vertex doesn't exist, log warning and no-op."""
        from workers.graph_sync.handler import handler

        # Simulate a 4xx error (vertex not found) from Neptune
        mock_run_query.side_effect = NeptuneClientError(
            "Vertex not found", status_code=404, response_body="Not Found"
        )

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "ent-canonical",
            "merged_entity_id": "ent-nonexistent",
        }
        event = _make_sqs_event([_make_event_envelope("EntityMerged", detail)])

        result = handler(event, lambda_context)

        # Should NOT report a batch item failure — treated as idempotent no-op
        assert result["batchItemFailures"] == []

    def test_entity_merged_5xx_error_reports_failure(self, mock_run_query, lambda_context):
        """5xx errors are reported as batch item failures."""
        from workers.graph_sync.handler import handler

        mock_run_query.side_effect = NeptuneClientError(
            "Internal Server Error", status_code=500, response_body="Server Error"
        )

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "ent-canonical",
            "merged_entity_id": "ent-merged",
        }
        event = _make_sqs_event([_make_event_envelope("EntityMerged", detail)])

        result = handler(event, lambda_context)

        # 5xx should propagate and be reported as failure
        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"


class TestIdempotentMerge:
    """MERGE is idempotent — same event processed N times = same state."""

    def test_same_entity_created_event_produces_same_query(self, mock_run_query, lambda_context):
        """Processing the same event twice generates the same MERGE query."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Acme Corp",
            "entity_type": "Organization",
            "external_ids": ["ext-1"],
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        # Process the event twice
        handler(event, lambda_context)
        first_query = mock_run_query.call_args_list[0][0][0]

        mock_run_query.reset_mock()
        handler(event, lambda_context)
        second_query = mock_run_query.call_args_list[0][0][0]

        # Same event should produce identical query
        assert first_query == second_query

    def test_same_asset_created_event_produces_same_query(self, mock_run_query, lambda_context):
        """Processing the same AssetCreated event twice generates the same MERGE query."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "name": "My Video",
            "asset_type": "video",
            "mime_type": "video/mp4",
        }
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        handler(event, lambda_context)
        first_query = mock_run_query.call_args_list[0][0][0]

        mock_run_query.reset_mock()
        handler(event, lambda_context)
        second_query = mock_run_query.call_args_list[0][0][0]

        assert first_query == second_query

    def test_merge_query_uses_merge_keyword(self, mock_run_query, lambda_context):
        """All create/update events use MERGE (not standalone CREATE) for idempotency."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Test",
            "entity_type": "Person",
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        handler(event, lambda_context)

        query = mock_run_query.call_args[0][0]
        assert "MERGE" in query
        # The query should start with MERGE (not a standalone CREATE statement).
        # ON CREATE SET is part of MERGE syntax and is acceptable.
        assert query.strip().startswith("MERGE")


class TestNeptuneClientErrorHandling:
    """NeptuneClientError is caught and reported as batch failure."""

    def test_neptune_5xx_reports_batch_item_failure(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        mock_run_query.side_effect = NeptuneClientError(
            "Service Unavailable", status_code=503, response_body="Service Unavailable"
        )

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Test",
            "entity_type": "Person",
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    def test_neptune_connection_timeout_reports_batch_item_failure(
        self, mock_run_query, lambda_context
    ):
        from workers.graph_sync.handler import handler

        mock_run_query.side_effect = NeptuneClientError(
            "Connection timeout", status_code=None, response_body=None
        )

        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "name": "Test",
            "asset_type": "video",
            "mime_type": "video/mp4",
        }
        event = _make_sqs_event([_make_event_envelope("AssetCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    def test_partial_batch_failure_only_reports_failed_messages(
        self, mock_run_query, lambda_context
    ):
        """Only the failing message is reported; successful ones are not."""
        from workers.graph_sync.handler import handler

        # First call succeeds, second call fails
        mock_run_query.side_effect = [
            {},  # EntityCreated succeeds
            NeptuneClientError("Server Error", status_code=500, response_body="Error"),
        ]

        entity_detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Test",
            "entity_type": "Person",
        }
        asset_detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "ast-001",
            "name": "Test",
            "asset_type": "video",
            "mime_type": "video/mp4",
        }
        event = _make_sqs_event(
            [
                _make_event_envelope("EntityCreated", entity_detail),
                _make_event_envelope("AssetCreated", asset_detail),
            ]
        )

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-1"


class TestMalformedEventEdgeCases:
    """Additional malformed event edge cases for handler implementations."""

    def test_entity_created_missing_entity_id_reports_failure(self, mock_run_query, lambda_context):
        """Missing entity_id in detail causes a KeyError → batch item failure."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "name": "Test",
            # Missing entity_id
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1

    def test_relationship_created_missing_source_id_reports_failure(
        self, mock_run_query, lambda_context
    ):
        """Missing source_id in RelationshipCreated causes failure."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-001",
            # Missing source_id and target_id
            "relationship_type": "RELATED_TO",
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1

    def test_entity_merged_missing_canonical_id_reports_failure(
        self, mock_run_query, lambda_context
    ):
        """Missing canonical_entity_id in EntityMerged causes failure."""
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "merged_entity_id": "ent-merged",
            # Missing canonical_entity_id
        }
        event = _make_sqs_event([_make_event_envelope("EntityMerged", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1


class TestTenantIsolationInQueries:
    """All generated queries include tenant_id."""

    def test_entity_created_query_includes_tenant_id(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": "ent-001",
            "name": "Test",
            "entity_type": "Person",
        }
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        handler(event, lambda_context)

        query = mock_run_query.call_args[0][0]
        assert _TENANT_ID in query
        assert "tenantId" in query

    def test_delete_vertex_query_includes_tenant_id(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-001"}
        event = _make_sqs_event([_make_event_envelope("EntityDeleted", detail)])

        handler(event, lambda_context)

        query = mock_run_query.call_args[0][0]
        assert _TENANT_ID in query
        assert "tenantId" in query

    def test_merge_edge_query_includes_tenant_id(self, mock_run_query, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-001",
            "source_id": "ent-001",
            "target_id": "ent-002",
            "relationship_type": "RELATED_TO",
        }
        event = _make_sqs_event([_make_event_envelope("RelationshipCreated", detail)])

        handler(event, lambda_context)

        query = mock_run_query.call_args[0][0]
        assert _TENANT_ID in query
        assert "tenantId" in query


class TestMergeRewirePreservesKebabCaseLabels:
    """An entity merge must MOVE every edge, not quietly drop the hyphenated ones.

    ``_handle_entity_merged`` discovers the distinct labels on the merged vertex with
    ``type(r)``, re-validates each one, rewires per label, then ``DETACH DELETE``s the
    vertex. The re-validation used to run against a second, locally-declared pattern
    (``^[A-Za-z][A-Za-z0-9_]*$``) that — like the write-side one it was meant to mirror —
    excluded the hyphen.

    That made this the more damaging of the two copies. On the write side a refused label
    meant the edge was never created; here the label is refused AFTER the edges exist, so
    the rewire skipped them and the following ``DETACH DELETE`` removed them. Merging two
    people would have discarded their participations and topics instead of moving them —
    silently, because a filtered-out label is indistinguishable from a vertex that had no
    such edge.

    Both sites now import one rule from ``neptune_client``, which is the actual fix: two
    copies of a validation pattern is how they drift apart.
    """

    def test_a_hyphenated_label_is_rewired_and_quoted(self):
        from workers.graph_sync.handler import _rewire_query

        outgoing = _rewire_query(
            "ent-dupe", "ent-canon", _TENANT_ID, "has-participant", outgoing=True
        )
        assert "-[r:`has-participant`]->(other)" in outgoing, outgoing
        assert "CREATE (canonical)-[new_r:`has-participant`]->(other)" in outgoing, outgoing

        incoming = _rewire_query("ent-dupe", "ent-canon", _TENANT_ID, "about-topic", outgoing=False)
        assert "MATCH (other)-[r:`about-topic`]->" in incoming, incoming
        assert "CREATE (other)-[new_r:`about-topic`]->(canonical)" in incoming, incoming

    def test_a_bare_label_is_rewired_unchanged(self):
        """The labels that already worked keep emitting the identical query."""
        from workers.graph_sync.handler import _rewire_query

        query = _rewire_query("ent-dupe", "ent-canon", _TENANT_ID, "RELATED_TO", outgoing=True)
        assert "-[r:RELATED_TO]->(other)" in query
        assert "`" not in query

    def test_label_discovery_keeps_hyphenated_labels(self):
        """The read-back filter must not silence the very labels the merge has to move."""
        from unittest.mock import patch

        from workers.graph_sync.handler import _distinct_edge_labels

        stored = {
            "results": [
                {"label": "mentions"},
                {"label": "has-participant"},
                {"label": "about-topic"},
                {"label": "RELATED_TO"},
                # Not an id anything mints — still refused, so the pattern remains the
                # guarantee that nothing unsafe reaches the interpolation.
                {"label": "not a label"},
            ]
        }
        with patch("workers.graph_sync.handler._run_query", return_value=stored):
            labels = _distinct_edge_labels("ent-dupe", _TENANT_ID, outgoing=True)

        assert labels == ["mentions", "has-participant", "about-topic", "RELATED_TO"]


class TestFifoGroupOrder:
    """On the FIFO queue, a failed record stops the rest of ITS group only.

    Lambda deletes every record not reported failed. If record 2 of a group fails
    and record 3 succeeds, record 3 is applied before record 2 is retried: the
    graph sees the group out of order. Other groups in the batch carry on.
    """

    @staticmethod
    def _fifo(records: list[tuple[str, dict]]) -> dict:
        event = _make_sqs_event([body for _group, body in records])
        for sqs_record, (group, _body) in zip(event["Records"], records, strict=True):
            sqs_record["attributes"] = {"MessageGroupId": group}
        return event

    def test_later_records_of_a_failed_group_are_reported_not_applied(
        self, mock_run_query, lambda_context
    ):
        from workers.graph_sync.handler import handler

        def asset(asset_id: str) -> dict:
            return _make_event_envelope(
                "AssetCreated", {"tenant_id": _TENANT_ID, "asset_id": asset_id, "name": asset_id}
            )

        def run(query, _tenant):
            if "ast-bad" in query:
                raise NeptuneClientError("boom")
            return {"results": [{"edge_id": "r-1"}]}

        mock_run_query.side_effect = run
        event = self._fifo(
            [
                ("g-a", asset("ast-bad")),
                ("g-b", asset("ast-b1")),
                ("g-a", asset("ast-a2")),  # behind the failure in g-a
                ("g-b", asset("ast-b2")),
            ]
        )

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == [
            {"itemIdentifier": "msg-0"},
            {"itemIdentifier": "msg-2"},
        ]
        applied = " ".join(c.args[0] for c in mock_run_query.call_args_list)
        assert "ast-a2" not in applied  # never applied ahead of its predecessor
        assert "ast-b1" in applied and "ast-b2" in applied

    def test_a_standard_queue_record_is_never_skipped(self, mock_run_query, lambda_context):
        """No MessageGroupId: only the failed record itself is reported."""
        from workers.graph_sync.handler import handler

        def run(query, _tenant):
            if "ast-bad" in query:
                raise NeptuneClientError("boom")
            return {"results": [{"edge_id": "r-1"}]}

        mock_run_query.side_effect = run
        event = _make_sqs_event(
            [
                _make_event_envelope(
                    "AssetCreated", {"tenant_id": _TENANT_ID, "asset_id": "ast-bad"}
                ),
                _make_event_envelope(
                    "AssetCreated", {"tenant_id": _TENANT_ID, "asset_id": "ast-ok"}
                ),
            ]
        )

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
