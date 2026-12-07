"""Unit tests for the DynamoDB Streams → OpenSearch pipelines search indexer.

The legacy executions search indexer is deleted; the
Execution Stream Dispatcher owns execution-state projection and is tested in
``test_execution_stream_dispatcher.py``.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers — build DynamoDB Streams event records
# ---------------------------------------------------------------------------


def _dynamodb_string(value: str) -> dict:
    return {"S": value}


def _dynamodb_number(value: int | float) -> dict:
    return {"N": str(value)}


def _dynamodb_bool(value: bool) -> dict:
    return {"BOOL": value}


def _pipeline_new_image(
    tenant_id: str = "t-100",
    pipeline_id: str = "p-200",
    name: str = "My Pipeline",
    status: str = "deployed",
) -> dict:
    """Build a DynamoDB NewImage for a pipeline record."""
    return {
        "PK": _dynamodb_string(f"TENANT#{tenant_id}"),
        "SK": _dynamodb_string(f"PIPELINE#{pipeline_id}"),
        "pipeline_id": _dynamodb_string(pipeline_id),
        "tenant_id": _dynamodb_string(tenant_id),
        "name": _dynamodb_string(name),
        "description": _dynamodb_string("A test pipeline"),
        "status": _dynamodb_string(status),
        "active": _dynamodb_bool(True),
        "current_version": _dynamodb_number(1),
    }


def _execution_new_image(
    tenant_id: str = "t-100",
    execution_id: str = "e-300",
    pipeline_id: str = "p-200",
    status: str = "running",
) -> dict:
    """Build a DynamoDB NewImage for an execution record."""
    return {
        "PK": _dynamodb_string(f"TENANT#{tenant_id}"),
        "SK": _dynamodb_string(f"EXEC#{execution_id}"),
        "execution_id": _dynamodb_string(execution_id),
        "tenant_id": _dynamodb_string(tenant_id),
        "pipeline_id": _dynamodb_string(pipeline_id),
        "pipeline_name": _dynamodb_string("My Pipeline"),
        "status": _dynamodb_string(status),
        "start_time": _dynamodb_number(1700000000),
    }


def _make_stream_record(
    event_name: str,
    keys: dict,
    new_image: dict | None = None,
    old_image: dict | None = None,
) -> dict:
    """Build a single DynamoDB Streams record."""
    dynamodb: dict = {"Keys": keys}
    if new_image is not None:
        dynamodb["NewImage"] = new_image
    if old_image is not None:
        dynamodb["OldImage"] = old_image
    return {"eventName": event_name, "dynamodb": dynamodb}


def _make_event(records: list[dict]) -> dict:
    """Wrap records in a DynamoDB Streams event envelope."""
    return {"Records": records}


# ---------------------------------------------------------------------------
# Pipeline Search Indexer Tests
# ---------------------------------------------------------------------------


class TestPipelineSearchIndexer:
    """Tests for workers/pipelines_search_indexer/handler.py."""

    @pytest.fixture(autouse=True)
    def _reset_client_singleton(self):
        """Reset the memoized client so each test's _get_os_client patch applies."""
        import pipelines.workers.pipelines_search_indexer.handler as h

        h._os_client_singleton = None
        yield
        h._os_client_singleton = None

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_insert_indexes_pipeline(self, mock_get_client):
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        new_image = _pipeline_new_image()
        keys = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("PIPELINE#p-200")}
        record = _make_stream_record("INSERT", keys, new_image=new_image)
        event = _make_event([record])

        handler(event, MagicMock())

        mock_client.index.assert_called_once()
        call_kwargs = mock_client.index.call_args
        assert call_kwargs.kwargs["index"] == "ml-pipelines"
        assert call_kwargs.kwargs["id"] == "p-200"
        doc = call_kwargs.kwargs["body"]
        assert doc["pipeline_id"] == "p-200"
        assert doc["tenant_id"] == "t-100"
        assert doc["name"] == "My Pipeline"
        assert doc["status"] == "deployed"
        assert doc["active"] is True

    @patch("boto3.resource")
    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_reindex_action_recreates_index_and_reindexes(
        self, mock_get_client, mock_boto_resource, monkeypatch
    ):
        """{"action": "reindex"} drops+recreates ml-pipelines and re-indexes
        every top-level PIPELINE# row from a DynamoDB scan (drift self-heal,
        parity with the executions indexer)."""
        from pipelines.workers.pipelines_search_indexer.handler import handler

        monkeypatch.setenv("PIPELINES_TABLE", "ml2-dev-pipelines")

        mock_client = MagicMock()
        mock_client.indices.exists.return_value = True
        mock_get_client.return_value = mock_client

        # Scan returns 2 PIPELINE rows + VERSION/DRAFT sub-family rows
        # (which must be skipped — same identity rules as the stream path).
        mock_table = MagicMock()
        mock_table.scan.return_value = {
            "Items": [
                {
                    "SK": "PIPELINE#p-1",
                    "pipeline_id": "p-1",
                    "tenant_id": "t",
                    "name": "A",
                    "status": "deployed",
                },
                {
                    "SK": "PIPELINE#p-1#VERSION#2",
                    "pipeline_id": "p-1",
                },
                {
                    "SK": "PIPELINE#p-1#DRAFT#d-1",
                    "pipeline_id": "p-1",
                },
                {
                    "SK": "PIPELINE#p-2",
                    "pipeline_id": "p-2",
                    "tenant_id": "t",
                    "name": "B",
                    "status": "draft",
                },
            ]
        }
        mock_boto_resource.return_value.Table.return_value = mock_table

        result = handler({"action": "reindex"}, MagicMock())

        mock_client.indices.delete.assert_called_once_with(index="ml-pipelines")
        mock_client.indices.create.assert_called_once()
        assert mock_client.indices.create.call_args.kwargs["index"] == "ml-pipelines"
        # 2 PIPELINE rows indexed; VERSION/DRAFT sub-family rows skipped.
        assert result == {"reindexed": 2}
        assert mock_client.index.call_count == 2
        indexed_ids = {c.kwargs["id"] for c in mock_client.index.call_args_list}
        assert indexed_ids == {"p-1", "p-2"}

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_modify_indexes_pipeline(self, mock_get_client):
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        new_image = _pipeline_new_image(status="PAUSED")
        keys = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("PIPELINE#p-200")}
        record = _make_stream_record("MODIFY", keys, new_image=new_image)

        handler(_make_event([record]), MagicMock())

        mock_client.index.assert_called_once()
        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["status"] == "PAUSED"

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_remove_deletes_pipeline(self, mock_get_client):
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        keys = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("PIPELINE#p-200")}
        record = _make_stream_record("REMOVE", keys)

        handler(_make_event([record]), MagicMock())

        mock_client.delete.assert_called_once_with(index="ml-pipelines", id="p-200", ignore=[404])

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_skips_non_pipeline_records(self, mock_get_client):
        """Records with SK not starting with PIPELINE# should be skipped."""
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        keys = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("VERSION#1")}
        record = _make_stream_record("INSERT", keys, new_image={"some": _dynamodb_string("data")})

        handler(_make_event([record]), MagicMock())

        mock_client.index.assert_not_called()
        mock_client.delete.assert_not_called()

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_handles_error_gracefully(self, mock_get_client):
        """Errors on individual records should not stop processing remaining records."""
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = [Exception("OS down"), None]

        keys1 = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("PIPELINE#p-1")}
        keys2 = {"PK": _dynamodb_string("TENANT#t-100"), "SK": _dynamodb_string("PIPELINE#p-2")}
        r1 = _make_stream_record("INSERT", keys1, new_image=_pipeline_new_image(pipeline_id="p-1"))
        r2 = _make_stream_record("INSERT", keys2, new_image=_pipeline_new_image(pipeline_id="p-2"))

        handler(_make_event([r1, r2]), MagicMock())

        assert mock_client.index.call_count == 2

    @patch("pipelines.workers.pipelines_search_indexer.handler._get_os_client")
    def test_empty_records(self, mock_get_client):
        from pipelines.workers.pipelines_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        handler(_make_event([]), MagicMock())

        mock_client.index.assert_not_called()


# ---------------------------------------------------------------------------
# Trigger projection (the document the LIVE index is built from)
# ---------------------------------------------------------------------------


class TestPipelineTriggerProjection:
    """`_to_pipeline_document` is the only production writer of `ml-pipelines`.

    It maps the raw DynamoDB image, so `configuration` arrives as a JSON STRING
    and its nodes are plain dicts — not `NodeConfig` objects. These tests use that
    shape deliberately; asserting against domain objects would test a code path
    nothing in production takes.
    """

    @staticmethod
    def _image_with_nodes(nodes: list[dict]) -> dict:
        image = _pipeline_new_image()
        image["configuration"] = _dynamodb_string(json.dumps({"nodes": nodes, "edges": []}))
        return image

    def _document_for(self, nodes: list[dict]) -> dict:
        from pipelines.workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        return _to_pipeline_document(_deserialize_image(self._image_with_nodes(nodes)))

    def test_seeded_template_trigger_is_projected(self):
        # Seeded platform templates hard-code category "trigger".
        doc = self._document_for(
            [
                {"node_type": "connector-ingest-trigger", "category": "trigger"},
                {"node_type": "audio-transcribe", "category": "content_analysis"},
            ]
        )
        assert doc["trigger_types"] == ["connector-ingest-trigger"]
        assert doc["trigger_count"] == 1
        assert doc["node_count"] == 2

    def test_canvas_authored_trigger_is_projected(self):
        """The regression this projection existed to get wrong.

        The canvas serializer defaults `category` to "flow", so a canvas-authored
        trigger never said "trigger". Counting by category alone reported
        trigger_count 0 for every pipeline a user built, while seeded templates
        looked correct — which is exactly why it went unnoticed.
        """
        doc = self._document_for(
            [
                {"node_type": "schedule-trigger", "category": "flow"},
                {"node_type": "audio-transcribe", "category": "flow"},
            ]
        )
        assert doc["trigger_types"] == ["schedule-trigger"]
        assert doc["trigger_count"] == 1

    def test_every_known_trigger_node_type_is_recognised(self):
        from domain.trigger_provisioner import TRIGGER_NODE_TYPES

        doc = self._document_for(
            [{"node_type": t, "category": "flow"} for t in sorted(TRIGGER_NODE_TYPES)]
        )
        assert doc["trigger_types"] == sorted(TRIGGER_NODE_TYPES)
        assert doc["trigger_count"] == len(TRIGGER_NODE_TYPES)

    def test_duplicate_triggers_collapse_to_one_kind(self):
        doc = self._document_for(
            [
                {"node_type": "schedule-trigger", "category": "flow"},
                {"node_type": "schedule-trigger", "category": "flow"},
                {"node_type": "manual-trigger", "category": "flow"},
            ]
        )
        # Sorted and de-duplicated: two nightly schedules are one KIND of trigger,
        # and a stable order keeps the document from churning on every reindex.
        assert doc["trigger_types"] == ["manual-trigger", "schedule-trigger"]
        assert doc["trigger_count"] == 2
        assert doc["node_count"] == 3

    def test_unknown_node_type_claiming_trigger_category_is_kept(self):
        # Better an unfamiliar label than a silently missing trigger — a node type
        # added after this code shipped still shows up.
        doc = self._document_for([{"node_type": "future-trigger", "category": "trigger"}])
        assert doc["trigger_types"] == ["future-trigger"]
        assert doc["trigger_count"] == 1

    def test_no_triggers_yields_empty_list(self):
        doc = self._document_for([{"node_type": "audio-transcribe", "category": "flow"}])
        assert doc["trigger_types"] == []
        assert doc["trigger_count"] == 0

    def test_malformed_nodes_do_not_raise(self):
        # Rows predating validation can hold junk; the indexer must not wedge the
        # whole stream shard over one bad node.
        doc = self._document_for(["not-a-dict", {"category": "trigger"}, {"node_type": ""}])
        assert doc["trigger_types"] == []
        assert doc["trigger_count"] == 0
        assert doc["node_count"] == 3

    def test_missing_configuration_yields_empty_list(self):
        from pipelines.workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        doc = _to_pipeline_document(_deserialize_image(_pipeline_new_image()))
        assert doc["trigger_types"] == []
        assert doc["trigger_count"] == 0
        assert doc["node_count"] == 0


# ---------------------------------------------------------------------------
# Node-version projection (what the pipelines list needs to answer
# "is a node update available" without the whole configuration)
# ---------------------------------------------------------------------------


class TestPipelineNodeVersionProjection:
    """`node_versions` is the list's ONLY source of pinned node versions.

    The list payload deliberately omits `configuration`, so a consumer that read
    `configuration.nodes` there got an always-empty set and the node-update chip
    could never appear. These pin the projection that fixed it, in the same raw
    DynamoDB-image shape the live writer receives.
    """

    @staticmethod
    def _image_with_nodes(nodes: list[dict]) -> dict:
        image = _pipeline_new_image()
        image["configuration"] = _dynamodb_string(json.dumps({"nodes": nodes, "edges": []}))
        return image

    def _document_for(self, nodes: list[dict]) -> dict:
        from pipelines.workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        return _to_pipeline_document(_deserialize_image(self._image_with_nodes(nodes)))

    def test_pins_are_projected_as_type_at_version(self):
        doc = self._document_for(
            [
                {"node_type": "audio-transcribe", "version": "1.0.0"},
                {"node_type": "summarize", "version": "2.1.0"},
            ]
        )
        assert doc["node_versions"] == ["audio-transcribe@1.0.0", "summarize@2.1.0"]

    def test_camel_case_node_type_is_read(self):
        # The canvas serializer emits camelCase; seeded templates emit snake_case.
        doc = self._document_for([{"nodeType": "audio-transcribe", "version": "1.0.0"}])
        assert doc["node_versions"] == ["audio-transcribe@1.0.0"]

    def test_duplicate_pins_collapse(self):
        doc = self._document_for(
            [
                {"node_type": "audio-transcribe", "version": "1.0.0"},
                {"node_type": "audio-transcribe", "version": "1.0.0"},
            ]
        )
        assert doc["node_versions"] == ["audio-transcribe@1.0.0"]

    def test_same_node_at_two_versions_is_two_entries(self):
        doc = self._document_for(
            [
                {"node_type": "audio-transcribe", "version": "1.0.0"},
                {"node_type": "audio-transcribe", "version": "2.0.0"},
            ]
        )
        assert doc["node_versions"] == ["audio-transcribe@1.0.0", "audio-transcribe@2.0.0"]

    def test_node_without_a_version_contributes_nothing(self):
        # A half-formed reference cannot be compared with a catalog version, and
        # guessing would surface a wrong "update available".
        doc = self._document_for(
            [
                {"node_type": "audio-transcribe"},
                {"version": "1.0.0"},
                {"node_type": "", "version": ""},
            ]
        )
        assert doc["node_versions"] == []

    def test_malformed_nodes_do_not_raise(self):
        doc = self._document_for(["not-a-dict", None, 42])  # type: ignore[list-item]
        assert doc["node_versions"] == []

    def test_missing_configuration_yields_empty_list(self):
        from pipelines.workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        doc = _to_pipeline_document(_deserialize_image(_pipeline_new_image()))
        assert doc["node_versions"] == []


class TestPipelinePreviousNamesProjection:
    def test_previous_names_ride_the_document(self):
        from workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        image = _pipeline_new_image()
        image["previous_names"] = {"L": [{"S": "Old Name"}, {"S": "Older Name"}]}
        doc = _to_pipeline_document(_deserialize_image(image))
        assert doc["previous_names"] == ["Old Name", "Older Name"]

    def test_no_history_is_an_empty_list(self):
        from workers.pipelines_search_indexer.handler import (
            _deserialize_image,
            _to_pipeline_document,
        )

        assert (
            _to_pipeline_document(_deserialize_image(_pipeline_new_image()))["previous_names"] == []
        )
