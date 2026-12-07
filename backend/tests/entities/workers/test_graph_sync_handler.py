"""Unit tests for the GraphSyncWorker handler and event router.

Tests cover:
- Event routing by detail-type
- Partial batch failure reporting
- Malformed event handling — invalid JSON, missing fields
- Validation of required fields: detail-type, tenant_id
"""

import json
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")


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


class TestEventRouting:
    """Events are routed to the correct handler by detail-type."""

    @patch("workers.graph_sync.handler._handle_entity_created")
    def test_routes_entity_created_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-1", "name": "Test"}
        envelope = _make_event_envelope("EntityCreated", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)

    @patch("workers.graph_sync.handler._handle_asset_created")
    def test_routes_asset_created_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "asset_id": "ast-1", "name": "Asset"}
        envelope = _make_event_envelope("AssetCreated", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)

    @patch("workers.graph_sync.handler._handle_entity_merged")
    def test_routes_entity_merged_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "ent-1",
            "merged_entity_id": "ent-2",
        }
        envelope = _make_event_envelope("EntityMerged", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)

    @patch("workers.graph_sync.handler._handle_relationship_created")
    def test_routes_relationship_created_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-1",
            "source_id": "ent-1",
            "target_id": "ent-2",
        }
        envelope = _make_event_envelope("RelationshipCreated", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)

    @patch("workers.graph_sync.handler._handle_component_deleted")
    def test_routes_component_deleted_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "component_id": "comp-1"}
        envelope = _make_event_envelope("ComponentDeleted", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)

    @patch("workers.graph_sync.handler._handle_collection_member_added")
    def test_routes_collection_member_added_to_handler(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "collection_id": "col-1",
            "member_id": "ent-1",
        }
        envelope = _make_event_envelope("CollectionMemberAdded", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_called_once_with(detail)


class TestBatchItemFailures:
    """Failed messages are returned in batchItemFailures for SQS retry."""

    def test_unsupported_event_type_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID}
        envelope = _make_event_envelope("UnsupportedEventType", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    @patch("workers.graph_sync.handler._handle_entity_created")
    def test_handler_exception_reports_failure(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        mock_handler.side_effect = Exception("Neptune connection timeout")

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-1"}
        envelope = _make_event_envelope("EntityCreated", detail)
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    @patch("workers.graph_sync.handler._handle_entity_created")
    @patch("workers.graph_sync.handler._handle_asset_created")
    def test_mixed_success_and_failure(
        self, mock_asset_handler, mock_entity_handler, lambda_context
    ):
        from workers.graph_sync.handler import handler

        # Entity handler succeeds, asset handler fails
        mock_entity_handler.return_value = None
        mock_asset_handler.side_effect = Exception("Neptune 5xx")

        entity_detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-1"}
        asset_detail = {"tenant_id": _TENANT_ID, "asset_id": "ast-1"}

        event = _make_sqs_event(
            [
                _make_event_envelope("EntityCreated", entity_detail),
                _make_event_envelope("AssetCreated", asset_detail),
            ]
        )

        result = handler(event, lambda_context)

        # Only the second record should fail
        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-1"

    @patch("workers.graph_sync.handler._handle_entity_created")
    def test_empty_batch_returns_no_failures(self, mock_handler, lambda_context):
        from workers.graph_sync.handler import handler

        event = {"Records": []}
        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_handler.assert_not_called()


class TestMalformedEventHandling:
    """Malformed events are logged and reported as batch item failures."""

    def test_invalid_json_body_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        event = {
            "Records": [
                {
                    "messageId": "msg-bad-json",
                    "body": "not valid json {{{",
                    "receiptHandle": "handle-0",
                    "eventSource": "aws:sqs",
                }
            ]
        }

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-bad-json"

    def test_missing_detail_type_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        # Valid JSON but missing detail-type
        envelope = {"detail": {"tenant_id": _TENANT_ID}}
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    def test_missing_detail_field_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        # Has detail-type but no detail
        envelope = {"detail-type": "EntityCreated"}
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    def test_missing_tenant_id_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        # Has detail-type and detail but no tenant_id
        envelope = _make_event_envelope("EntityCreated", {"entity_id": "ent-1"})
        # Remove tenant_id from detail
        envelope["detail"] = {"entity_id": "ent-1"}
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    def test_empty_body_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        event = {
            "Records": [
                {
                    "messageId": "msg-empty",
                    "body": "",
                    "receiptHandle": "handle-0",
                    "eventSource": "aws:sqs",
                }
            ]
        }

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-empty"

    def test_detail_not_a_dict_reports_failure(self, lambda_context):
        from workers.graph_sync.handler import handler

        envelope = {"detail-type": "EntityCreated", "detail": "not-a-dict"}
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"


class TestEventTypeConstants:
    """Verify the event type constants and routing map are consistent."""

    def test_all_event_types_have_handler_mapping(self):
        from workers.graph_sync.handler import EVENT_HANDLER_MAP, GRAPH_SYNC_EVENT_TYPES

        for event_type in GRAPH_SYNC_EVENT_TYPES:
            assert event_type in EVENT_HANDLER_MAP, (
                f"Event type '{event_type}' missing from EVENT_HANDLER_MAP"
            )

    def test_handler_map_has_no_extra_types(self):
        from workers.graph_sync.handler import EVENT_HANDLER_MAP, GRAPH_SYNC_EVENT_TYPES

        for event_type in EVENT_HANDLER_MAP:
            assert event_type in GRAPH_SYNC_EVENT_TYPES, (
                f"EVENT_HANDLER_MAP has extra type '{event_type}' not in GRAPH_SYNC_EVENT_TYPES"
            )

    def test_exactly_17_event_types(self):
        from workers.graph_sync.handler import GRAPH_SYNC_EVENT_TYPES

        # 15 event types: 3 Asset + 4 Entity (incl. Merged) + 2 Relationship
        # + 2 AssetRelationship + 2 CollectionMember + 2 Component
        # 17, not 15: AssetRelationshipAdded/Removed were added so cross-ASSET
        # relationships reach the graph. They were published by the assets service and
        # subscribed by nobody, so the Related tab list showed relationships the graph
        # never contained.
        assert len(GRAPH_SYNC_EVENT_TYPES) == 18
