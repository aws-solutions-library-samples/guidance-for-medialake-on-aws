"""Unit tests for the Trigger Lambda handler.

Tests for SQS message processing, deterministic execution name generation,
concurrent execution limiting, idempotent duplicate handling, and the S3
payload protocol introduced with the pipeline system.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from shared_utilities.trigger_envelope import OriginKind, build_envelope, parse_envelope

#: A minimal well-formed event. Every producer emits ``detail.envelope``; the worker
#: refuses anything else at the door, so a test event must carry one too.
ENVELOPE_EVENT = {
    "source": "media-lake.connectors",
    "detail-type": "ObjectIngested",
    "detail": {"envelope": build_envelope(origin=OriginKind.CONNECTOR, subject_asset_ids=["a-1"])},
}
from pipelines.workers.trigger.handler import (
    ConcurrencyCheckUnavailable,
    ExecutionThrottled,
    _check_concurrent_executions,
    _identify_trigger_source,
    _normalize_trigger_output,
    _process_record,
    _resolve_correlation_id,
    _resolve_input_subjects,
    _start_execution,
    _synthesize_service_event_envelope,
    _write_first_node_input,
    _write_trigger_payload,
    generate_execution_name,
)

# ---------------------------------------------------------------------------
# _resolve_input_subjects
# ---------------------------------------------------------------------------


class TestResolveInputAssets:
    """The subject comes from the canonical envelope and nowhere else.

    This used to normalise three payload shapes across two nesting levels with a
    snake/camel fallback at each. That flexibility is exactly how the manual and
    run-group producers came to carry different things while both looking correct, so
    there is now one place to read and a producer that has not migrated is refused at
    the door instead of resolving to an empty subject three layers down.
    """

    def _event(envelope):
        return {"detail": {"envelope": envelope}}

    def test_a_single_subject_is_read_from_the_envelope(self):
        envelope = build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["019f3614_abc"])
        assert _resolve_input_subjects({"detail": {"envelope": envelope}}) == [
            {"kind": "asset", "assetId": "019f3614_abc"}
        ]

    def test_every_subject_of_a_fan_out_is_read_in_order(self):
        envelope = build_envelope(origin=OriginKind.RUN_GROUP, subject_asset_ids=["a1", "a2"])
        assert _resolve_input_subjects({"detail": {"envelope": envelope}}) == [
            {"kind": "asset", "assetId": "a1"},
            {"kind": "asset", "assetId": "a2"},
        ]

    def test_a_subjectless_trigger_yields_no_assets(self):
        # A schedule fires on a clock and names nothing. That is legitimate.
        envelope = build_envelope(origin=OriginKind.SCHEDULE)
        assert _resolve_input_subjects({"detail": {"envelope": envelope}}) == []

    def test_a_payload_without_an_envelope_yields_no_assets(self):
        # Not an error here — _process_record refuses it at the door, which is where the
        # refusal belongs. This function must not invent a subject from stray fields.
        assert _resolve_input_subjects({"detail": {"asset_id": "a1"}}) == []
        assert _resolve_input_subjects({}) == []


# ---------------------------------------------------------------------------
# generate_execution_name
# ---------------------------------------------------------------------------


class TestGenerateExecutionName:
    def test_deterministic_same_input(self):
        """Same pipeline_id + event → same execution name."""
        event = {"source": "media-lake.assets", "detail-type": "AssetCreated"}
        name1 = generate_execution_name("pipe-123", event)
        name2 = generate_execution_name("pipe-123", event)
        assert name1 == name2

    def test_different_events_different_names(self):
        """Different events → different execution names."""
        event_a = {"source": "media-lake.assets", "detail-type": "AssetCreated"}
        event_b = {"source": "media-lake.assets", "detail-type": "AssetDeleted"}
        name_a = generate_execution_name("pipe-123", event_a)
        name_b = generate_execution_name("pipe-123", event_b)
        assert name_a != name_b

    def test_different_pipelines_different_names(self):
        """Different pipeline IDs → different execution names."""
        event = {"source": "media-lake.assets", "detail-type": "AssetCreated"}
        name_a = generate_execution_name("pipe-aaa", event)
        name_b = generate_execution_name("pipe-bbb", event)
        assert name_a != name_b

    def test_format_pipeline_id_dash_hash(self):
        """Execution name format: {pipelineId}-{16-char-hex}."""
        event = {"source": "test"}
        name = generate_execution_name("my-pipe", event)
        assert name.startswith("my-pipe-")
        hash_part = name[len("my-pipe-") :]
        assert len(hash_part) == 16
        int(hash_part, 16)

    def test_a_republished_event_starts_the_pipeline_once(self):
        """Two deliveries of one platform event (new envelope id and time, same
        ``detail.event_id``) name one execution; a different event names another."""

        def delivery(envelope_id: str, event_id: str) -> dict:
            return {
                "id": envelope_id,
                "time": f"2026-11-14T00:00:0{envelope_id[-1]}Z",
                "source": "media-lake.assets",
                "detail-type": "AssetCreated",
                "detail": {"event_id": event_id, "asset_id": "a-1"},
            }

        first = generate_execution_name("p", delivery("env-1", "evt-1"))
        assert first == generate_execution_name("p", delivery("env-2", "evt-1"))
        assert first != generate_execution_name("p", delivery("env-3", "evt-2"))

    def test_key_order_does_not_matter(self):
        """Key ordering in the event dict should not affect the hash."""
        event_a = {"b": 2, "a": 1}
        event_b = {"a": 1, "b": 2}
        assert generate_execution_name("p", event_a) == generate_execution_name("p", event_b)


# ---------------------------------------------------------------------------
# _identify_trigger_source
# ---------------------------------------------------------------------------


class TestIdentifyTriggerSource:
    def test_extracts_source_and_detail_type(self):
        event = {"source": "media-lake.assets", "detail-type": "AssetCreated"}
        assert _identify_trigger_source(event) == "media-lake.assets/AssetCreated"

    def test_missing_fields_returns_unknown(self):
        assert _identify_trigger_source({}) == "unknown/unknown"


# ---------------------------------------------------------------------------
# _resolve_correlation_id
# ---------------------------------------------------------------------------


class TestResolveCorrelationId:
    def test_top_level_correlation_id_preserved(self):
        assert _resolve_correlation_id({"correlation_id": "trace-1"}) == "trace-1"

    def test_detail_correlation_id_preserved(self):
        assert _resolve_correlation_id({"detail": {"correlation_id": "nested-2"}}) == "nested-2"

    def test_top_level_wins_over_nested(self):
        assert (
            _resolve_correlation_id(
                {"correlation_id": "top", "detail": {"correlation_id": "nested"}}
            )
            == "top"
        )

    def test_absent_generates_uuid4_hex(self):
        result = _resolve_correlation_id({"source": "test"})
        assert isinstance(result, str)
        assert len(result) == 32

    def test_empty_string_is_treated_as_absent(self):
        result = _resolve_correlation_id({"correlation_id": ""})
        assert isinstance(result, str)
        assert len(result) == 32


# ---------------------------------------------------------------------------
# _check_concurrent_executions
# ---------------------------------------------------------------------------


class TestCheckConcurrentExecutions:
    def test_below_limit_returns_true(self):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": [{"name": "e1"}]}
        assert _check_concurrent_executions(sfn, "arn:sfn:test", 40) is True

    def test_at_limit_returns_false(self):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": [{"name": f"e{i}"} for i in range(40)]}
        assert _check_concurrent_executions(sfn, "arn:sfn:test", 40) is False

    def test_error_fails_closed_and_requeues(self):
        """A transient SFN error must NOT allow the start; it re-queues."""
        sfn = MagicMock()
        sfn.list_executions.side_effect = RuntimeError("API error")
        with pytest.raises(ConcurrencyCheckUnavailable) as exc_info:
            _check_concurrent_executions(sfn, "arn:sfn:test", 40, pipeline_id="pl-1")
        # Takes the same re-queue-with-backoff path as a genuine ceiling hit.
        assert isinstance(exc_info.value, ExecutionThrottled)
        assert exc_info.value.pipeline_id == "pl-1"

    @pytest.mark.parametrize("code", ["ThrottlingException", "AccessDeniedException"])
    def test_throttling_and_access_denied_never_start(self, code):
        """AccessDenied / Throttling must never be treated as 'below ceiling'."""
        sfn = MagicMock()
        sfn.list_executions.side_effect = ClientError(
            {"Error": {"Code": code, "Message": code}}, "ListExecutions"
        )
        with pytest.raises(ConcurrencyCheckUnavailable):
            _check_concurrent_executions(sfn, "arn:sfn:test", 40, pipeline_id="pl-1")

    def test_state_machine_missing_is_a_hard_failure(self):
        """A deleted state machine is definitive — surface it (retry → DLQ)."""
        sfn = MagicMock()
        sfn.list_executions.side_effect = ClientError(
            {"Error": {"Code": "StateMachineDoesNotExist", "Message": "gone"}},
            "ListExecutions",
        )
        with pytest.raises(ClientError):
            _check_concurrent_executions(sfn, "arn:sfn:test", 40, pipeline_id="pl-1")


# ---------------------------------------------------------------------------
# S3 payload writers
# ---------------------------------------------------------------------------


class TestS3PayloadWriters:
    """Trigger worker writes the trigger payload and first-node input to S3."""

    def test_write_trigger_payload_key_format_and_metadata(self):
        s3 = MagicMock()
        uri = _write_trigger_payload(
            s3,
            bucket="runtime-data",
            prefix="executions/t-1/p-1/exec-abc/",
            event_payload={"source": "media-lake.assets"},
            correlation_id="corr-99",
        )
        assert uri == "s3://runtime-data/executions/t-1/p-1/exec-abc/trigger/payload.json"
        s3.put_object.assert_called_once()
        call = s3.put_object.call_args[1]
        assert call["Bucket"] == "runtime-data"
        assert call["Key"] == "executions/t-1/p-1/exec-abc/trigger/payload.json"
        assert call["ContentType"] == "application/json"
        assert call["Metadata"] == {"x-correlation-id": "corr-99"}
        # Body is the normalized trigger output PLUS the untouched event under
        # ``_raw``. This is the ONE place the raw event survives, because Re-run
        # replays the byte-faithful original rather than a reconstruction.
        body = json.loads(call["Body"])
        assert body["schema"] == "trigger-output/3"
        assert body["_raw"] == {"source": "media-lake.assets"}

    def test_the_node_input_does_not_carry_the_raw_event(self):
        """``_raw`` is for Re-run, and only Re-run.

        When it was on a node's input, handlers learned to read ``_raw.detail.*`` and
        rebuilt the producer coupling that normalisation exists to remove.
        """
        s3 = MagicMock()
        _write_first_node_input(
            s3,
            bucket="runtime-data",
            prefix="executions/t-1/p-1/exec-abc/",
            first_instance_id="n_00001",
            event_payload={
                "detail": {
                    "envelope": build_envelope(
                        origin=OriginKind.MANUAL,
                        subject_asset_ids=["a-1"],
                        raw={"input": {"uri": "s3://b/k.mp4"}},
                    )
                }
            },
            correlation_id="corr-99",
        )
        body = json.loads(s3.put_object.call_args[1]["Body"])
        assert "_raw" not in body["data"]
        assert "raw" not in body["data"]["origin"]

    def test_write_first_node_input_key_and_node_input_shape(self):
        s3 = MagicMock()
        uri = _write_first_node_input(
            s3,
            bucket="runtime-data",
            prefix="executions/t-1/p-1/exec-abc/",
            first_instance_id="n_00001",
            event_payload=ENVELOPE_EVENT,
            correlation_id="corr-99",
        )
        assert uri == ("s3://runtime-data/executions/t-1/p-1/exec-abc/nodes/n_00001/input.json")
        call = s3.put_object.call_args[1]
        assert call["Key"] == "executions/t-1/p-1/exec-abc/nodes/n_00001/input.json"
        body = json.loads(call["Body"])
        # ``data`` is the canonical envelope-shaped output: references, no
        # locations, and no ``_raw`` (that is Re-run's, in trigger/payload.json).
        assert body["data"]["schema"] == "trigger-output/3"
        assert body["data"]["subject"] == {"kind": "asset", "assetId": "a-1"}
        assert body["data"]["assetId"] == "a-1"
        for banned in ("uri", "s3_uri", "storage_location", "_raw"):
            assert banned not in body["data"]
        assert body["source_instance_id"] == "trigger"
        assert body["source_handle"] == "trigger"
        assert body["artifacts"] == {}


# ---------------------------------------------------------------------------
# _normalize_trigger_output — source-location surfacing
# ---------------------------------------------------------------------------


class TestNormalizeTriggerOutput:
    """The trigger output carries REFERENCES, never locations.

    Three test classes collapse into one here, and that is the point: they existed to
    pin a twelve-tier URI probe, a dual asset_id/assetId publication, and a
    storage_location reconstruction — all machinery for papering over producers that
    disagreed about what they were sending. ``trigger-output/2`` makes them agree, so
    there is nothing left to probe.
    """

    def _out(self, envelope):
        return _normalize_trigger_output({"detail": {"envelope": envelope}})

    def test_the_schema_marker_is_carried(self):
        out = self._out(build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a1"]))
        assert out["schema"] == "trigger-output/3"

    def test_the_subject_is_a_reference(self):
        out = self._out(build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a1"]))
        assert out["subject"] == {"kind": "asset", "assetId": "a1"}
        assert out["subjects"] == [{"kind": "asset", "assetId": "a1"}]

    def test_a_flat_entity_id_alias_exists_for_an_entity_subject(self):
        """An entity-subject run reaches its entry node the same way an asset one does:
        `{{nodes.trigger.output.entityId}}`, and `input.json`'s `data.entityId`."""
        out = self._out(
            build_envelope(origin=OriginKind.SERVICE_EVENT, subject_entity_ids=["entity-abc"])
        )
        assert out["entityId"] == "entity-abc"
        assert out["subject"] == {"kind": "entity", "entityId": "entity-abc"}
        # An asset-consuming node finds nothing, which is the honest answer here.
        assert "assetId" not in out

    def test_a_flat_asset_id_alias_exists_for_the_single_subject_case(self):
        # So a config can say {{nodes.trigger.output.assetId}} without indexing a list.
        out = self._out(build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a1"]))
        assert out["assetId"] == "a1"

    def test_no_location_is_ever_published(self):
        out = self._out(build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a1"]))
        for banned in ("uri", "s3_uri", "storage_location", "asset"):
            assert banned not in out, f"{banned} must not appear on the trigger output"

    def test_params_are_separate_from_the_subject(self):
        out = self._out(
            build_envelope(
                origin=OriginKind.RUN_GROUP,
                subject_asset_ids=["a1"],
                params={"quality": "high"},
            )
        )
        assert out["params"] == {"quality": "high"}
        assert "quality" not in out["subject"]

    def test_the_origin_is_recorded(self):
        out = self._out(
            build_envelope(
                origin=OriginKind.RUN_GROUP, subject_asset_ids=["a1"], triggered_by="u-1"
            )
        )
        assert out["origin"]["kind"] == "run-group"
        assert out["origin"]["triggeredBy"] == "u-1"

    def test_the_raw_producer_envelope_is_not_copied_onto_the_node_input(self):
        # It lives in trigger/payload.json for Re-run and nowhere a handler can reach.
        # When it was on the node input, handlers learned to read _raw.detail.* and
        # rebuilt exactly the coupling this normalisation removes.
        out = self._out(
            build_envelope(
                origin=OriginKind.MANUAL,
                subject_asset_ids=["a1"],
                raw={"input": {"uri": "s3://b/k.mp4"}},
            )
        )
        assert "raw" not in out["origin"]
        assert "_raw" not in out

    def test_a_subjectless_run_carries_a_null_subject_not_a_fabricated_one(self):
        out = self._out(build_envelope(origin=OriginKind.SCHEDULE))
        assert out["subject"] is None
        assert out["subjects"] == []


class TestStartExecution:
    def test_successful_start(self):
        sfn = MagicMock()
        sfn.start_execution.return_value = {
            "executionArn": "arn:aws:states:us-east-1:123:execution:test:exec-1"
        }
        result = _start_execution(sfn, "arn:sfn:test", "exec-1", {"key": "val"}, "test/source")
        assert result == "arn:aws:states:us-east-1:123:execution:test:exec-1"
        sfn.start_execution.assert_called_once()

    def test_duplicate_execution_returns_none(self):
        from botocore.exceptions import ClientError

        sfn = MagicMock()
        sfn.start_execution.side_effect = ClientError(
            {"Error": {"Code": "ExecutionAlreadyExists", "Message": "dup"}},
            "StartExecution",
        )
        result = _start_execution(sfn, "arn:sfn:test", "exec-1", {}, "test/source")
        assert result is None

    def test_other_client_error_raises(self):
        from botocore.exceptions import ClientError

        sfn = MagicMock()
        sfn.start_execution.side_effect = ClientError(
            {"Error": {"Code": "InvalidArn", "Message": "bad arn"}},
            "StartExecution",
        )
        with pytest.raises(ClientError):
            _start_execution(sfn, "bad-arn", "exec-1", {}, "test/source")


# ---------------------------------------------------------------------------
# _process_record — the end-to-end wiring
# ---------------------------------------------------------------------------


class TestProcessRecord:
    """End-to-end: SQS message → S3 writes → StartExecution with URI references."""

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch(
        "pipelines.workers.trigger.handler.STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123:stateMachine:test",
    )
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_processes_valid_record_writes_s3_and_starts_execution(self, mock_get_sfn, mock_get_s3):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn

        s3 = MagicMock()
        mock_get_s3.return_value = s3

        event = {
            "source": "media-lake.assets",
            "detail-type": "AssetCreated",
            "detail": {
                "envelope": build_envelope(origin=OriginKind.CONNECTOR, subject_asset_ids=["a-1"])
            },
            "correlation_id": "corr-abc",
        }
        record = {"body": json.dumps(event), "messageId": "msg-1"}
        _process_record(record)

        # Two S3 writes: trigger payload + first-node input.
        assert s3.put_object.call_count == 2
        keys_written = {call[1]["Key"] for call in s3.put_object.call_args_list}
        assert any("trigger/payload.json" in k for k in keys_written)
        assert any("nodes/n_00001/input.json" in k for k in keys_written)

        # Every write must start with the execution-scoped prefix.
        for call in s3.put_object.call_args_list:
            key = call[1]["Key"]
            assert key.startswith("executions/tenant-xyz/pipe-abc/pipe-abc-")

        # SFN was started with only URI references — no raw event in the input.
        sfn.start_execution.assert_called_once()
        sfn_call = sfn.start_execution.call_args[1]
        assert sfn_call["stateMachineArn"] == "arn:aws:states:us-east-1:123:stateMachine:test"
        assert sfn_call["name"].startswith("pipe-abc-")
        sfn_input = json.loads(sfn_call["input"])
        # Node data is exchanged via deterministic S3 keys, not SFN state.
        assert "payload_uri" not in sfn_input
        assert "nodes" not in sfn_input
        assert sfn_input["context"]["tenant_id"] == "tenant-xyz"
        assert sfn_input["context"]["data_bucket"] == "runtime-data"
        # The subject asset from the event flows into the context so the
        # execution records involved_assets (per-asset history linkage).
        assert sfn_input["context"]["input_subjects"] == [{"kind": "asset", "assetId": "a-1"}]
        assert sfn_input["context"]["correlation_id"] == "corr-abc"
        # The first node's input.json is seeded at its deterministic S3 key
        # (nodes resolve inputs from S3, not from the SFN state).
        written_keys = [c[1]["Key"] for c in s3.put_object.call_args_list]
        assert any(k.endswith("nodes/n_00001/input.json") for k in written_keys)

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 2)
    def test_throttles_when_at_limit(self, mock_get_sfn, mock_get_s3):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": [{"name": "e1"}, {"name": "e2"}]}
        mock_get_sfn.return_value = sfn

        record = {"body": json.dumps(ENVELOPE_EVENT), "messageId": "msg-1"}
        with pytest.raises(ExecutionThrottled, match="Max concurrent executions"):
            _process_record(record)
        # S3 should NOT be written when throttled — the check happens first.
        mock_get_s3.assert_not_called()

    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "t")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "b")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_1"])
    def test_missing_state_machine_arn_returns_early(self):
        """No error raised, just logs and returns."""
        record = {"body": json.dumps({"source": "test"}), "messageId": "msg-1"}
        _process_record(record)

    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "t")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "b")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_1"])
    def test_missing_pipeline_id_returns_early(self):
        record = {"body": json.dumps({"source": "test"}), "messageId": "msg-1"}
        _process_record(record)

    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "b")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_1"])
    def test_missing_tenant_id_returns_early(self):
        record = {"body": json.dumps({"source": "test"}), "messageId": "msg-1"}
        _process_record(record)

    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "t")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_1"])
    def test_missing_data_bucket_returns_early(self):
        record = {"body": json.dumps({"source": "test"}), "messageId": "msg-1"}
        _process_record(record)

    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "t")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "b")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", "")
    def test_missing_entry_instance_ids_returns_early(self):
        record = {"body": json.dumps({"source": "test"}), "messageId": "msg-1"}
        _process_record(record)

    def test_invalid_json_body_does_not_raise(self):
        """Invalid JSON in body is logged and skipped."""
        record = {"body": "not-json", "messageId": "msg-1"}
        _process_record(record)

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_drops_assetless_connector_object_ingested(self, mock_get_sfn, mock_get_s3):
        """Dev environment finding: a connector ObjectIngested WITHOUT asset_id (e.g. a
        quarantined duplicate from a pre-3.0.1 connector) is dropped before any
        S3 write or StartExecution — it could only produce a guaranteed
        NodePermanentError execution ("Missing or unresolved asset_id")."""
        event = {
            "source": "media-lake.connectors",
            "detail-type": "ObjectIngested",
            "detail": {
                "tenant_id": "tenant-xyz",
                "asset_type": "audio",
                "storage_location": {"uri": "s3://b/dup/qa-audio.wav"},
                # no asset_id — duplicate_review / no_op / rejected shapes
            },
        }
        record = {"body": json.dumps(event), "messageId": "msg-1"}
        _process_record(record)

        mock_get_sfn.assert_not_called()
        mock_get_s3.assert_not_called()

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_connector_object_ingested_with_asset_id_still_starts(self, mock_get_sfn, mock_get_s3):
        """The guard is surgical: a well-formed connector ObjectIngested (asset_id
        present) starts an execution exactly as before."""
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()

        event = {
            "source": "media-lake.connectors",
            "detail-type": "ObjectIngested",
            "detail": {
                "tenant_id": "tenant-xyz",
                "envelope": build_envelope(
                    origin=OriginKind.CONNECTOR, subject_asset_ids=["ast-123"]
                ),
            },
        }
        record = {"body": json.dumps(event), "messageId": "msg-1"}
        _process_record(record)

        sfn.start_execution.assert_called_once()


# ---------------------------------------------------------------------------
# service-event triggers — a DOMAIN event carries no envelope, and must not have to
# ---------------------------------------------------------------------------


class TestServiceEventEnvelopeSynthesis:
    """Live finding on a test deployment: every ``service-event-trigger`` match was silently dropped.

    The three seeded ``Asset-Embeddings-*`` pipelines each got a correct, ENABLED
    EventBridge rule on the custom bus; the audio rule matched 124 events and the video
    rule 4, both trigger queues and DLQs drained to zero, and the state machines had
    ZERO executions. The trigger worker was acking every message after
    ``TriggerEnvelopeRejected`` with ``unsupported trigger envelope schema None``,
    because ``media-lake.assets`` / ``RepresentationRegistered`` is a domain event and
    carries no ``detail.envelope``.

    A silent drop is the specific failure mode these tests exist to prevent: no DLQ, no
    failed execution, nothing to redrive — the pipeline simply never ran.
    """

    _EVENT = {
        "source": "media-lake.assets",
        "detail-type": "RepresentationRegistered",
        "detail": {
            "tenant_id": "default",
            "asset_id": "01a0740b905d_205c7db8dc79",
            "representation_id": "rep-1c018fb3",
            "purposes": ["proxy/viewing"],
            "components": [{"component_id": "comp-95b32ea0", "kind": "audio", "format": "mp3"}],
        },
    }

    def test_the_proxy_registration_event_yields_a_valid_envelope(self):
        """The exact event shape observed in a dev environment now produces a parseable envelope."""
        envelope = _synthesize_service_event_envelope(self._EVENT)
        assert envelope is not None
        # Must survive the gate that was rejecting it.
        assert parse_envelope(envelope) is envelope
        assert envelope["schema"] == "trigger-output/3"
        assert envelope["subject"] == {"kind": "asset", "assetId": "01a0740b905d_205c7db8dc79"}
        assert envelope["origin"]["kind"] == "service-event"
        assert envelope["origin"]["triggeredBy"] == "media-lake.assets/RepresentationRegistered"

    def test_the_subject_is_a_reference_only(self):
        """No URI, no storage location — the rule the envelope contract exists to hold."""
        envelope = _synthesize_service_event_envelope(self._EVENT)
        assert envelope is not None
        assert set(envelope["subject"]) == {"kind", "assetId"}
        # None of the event's own descriptive fields leak into params.
        assert envelope["params"] == {}

    def test_raw_is_not_duplicated_into_the_envelope(self):
        """``_write_trigger_payload`` already stores the whole event under ``_raw``."""
        envelope = _synthesize_service_event_envelope(self._EVENT)
        assert envelope is not None
        assert "raw" not in envelope["origin"]

    def test_a_camel_case_asset_id_is_accepted(self):
        """Connector-era events spell it ``assetId``; both spellings resolve."""
        event = {"source": "media-lake.connectors", "detail": {"kind": "asset", "assetId": "ast-9"}}
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert envelope["subject"] == {"kind": "asset", "assetId": "ast-9"}

    def test_a_plural_asset_list_fans_out_to_every_subject(self):
        event = {"source": "media-lake.collections", "detail": {"asset_ids": ["a1", "a2"]}}
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert envelope["subjects"] == [
            {"kind": "asset", "assetId": "a1"},
            {"kind": "asset", "assetId": "a2"},
        ]
        # The first subject is the single-subject alias, per build_envelope's contract.
        assert envelope["subject"] == {"kind": "asset", "assetId": "a1"}

    def test_an_entity_event_synthesizes_an_entity_subject(self):
        """An `EntityCreated` names an entity, not an asset. Before the subject became a
        typed reference this synthesized nothing and the gate refused the message, so a
        pipeline could not react to an entity at all."""
        event = {
            "source": "media-lake.entities",
            "detail-type": "EntityCreated",
            "detail": {
                "tenant_id": "default",
                "entity_id": "entity-abc",
                "entity_type": "location",
                "name": "Golden Gate Bridge",
            },
        }
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert parse_envelope(envelope) is envelope
        assert envelope["subject"] == {"kind": "entity", "entityId": "entity-abc"}
        assert envelope["origin"]["kind"] == "service-event"
        # The event's descriptive fields are facts, not trigger-form values.
        assert envelope["params"] == {}

    def test_an_entity_subject_is_a_reference_only(self):
        event = {"source": "media-lake.entities", "detail": {"entity_id": "entity-abc"}}
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert set(envelope["subject"]) == {"kind", "entityId"}

    def test_a_camel_case_entity_id_and_a_plural_list_both_resolve(self):
        camel = _synthesize_service_event_envelope(
            {"source": "media-lake.entities", "detail": {"kind": "entity", "entityId": "e-1"}}
        )
        assert camel is not None and camel["subject"] == {"kind": "entity", "entityId": "e-1"}
        plural = _synthesize_service_event_envelope(
            {"source": "media-lake.entities", "detail": {"entity_ids": ["e-1", "e-2"]}}
        )
        assert plural is not None
        assert plural["subjects"] == [
            {"kind": "entity", "entityId": "e-1"},
            {"kind": "entity", "entityId": "e-2"},
        ]

    def test_an_asset_reference_still_wins_when_an_event_names_both(self):
        """Every existing consumer of the flat single-subject alias expects an asset."""
        envelope = _synthesize_service_event_envelope(
            {"source": "media-lake.assets", "detail": {"asset_id": "ast-1", "entity_id": "e-1"}}
        )
        assert envelope is not None
        assert envelope["subject"] == {"kind": "asset", "assetId": "ast-1"}

    def test_an_assetless_event_synthesizes_nothing(self):
        """The guard that keeps the assetless-ObjectIngested drop closed.

        Returning an envelope here would convert a refused message into a run that
        fails several nodes deep, which is strictly worse than refusing it.
        """
        event = {"source": "media-lake.connectors", "detail": {"tenant_id": "t"}}
        assert _synthesize_service_event_envelope(event) is None

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-embed")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "default")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_embed"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_the_embedding_pipeline_now_starts_from_a_proxy_registration(
        self, mock_get_sfn, mock_get_s3
    ):
        """The regression, end to end: this record used to be acked without starting."""
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()

        record = {"body": json.dumps(self._EVENT), "messageId": "msg-1"}
        _process_record(record)

        sfn.start_execution.assert_called_once()
        sfn_input = json.loads(sfn.start_execution.call_args[1]["input"])
        # The subject reached the execution context, so involved_assets links the run
        # back to the asset whose proxy triggered it.
        assert sfn_input["context"]["input_subjects"] == [
            {"kind": "asset", "assetId": "01a0740b905d_205c7db8dc79"}
        ]
        # The tenant came from the event, not from the env fallback.
        assert sfn_input["context"]["tenant_id"] == "default"

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-embed")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "default")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_embed"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_a_malformed_envelope_is_still_refused(self, mock_get_sfn, mock_get_s3):
        """ABSENT vs MALFORMED — the distinction that keeps the gate meaningful.

        An envelope that is PRESENT but not ``trigger-output/2`` is an unmigrated
        trigger producer, which is exactly what the schema marker exists to surface.
        Synthesis must not paper over it.
        """
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "PipelineTriggerRequested",
            "detail": {
                "tenant_id": "default",
                "asset_id": "a-1",
                "envelope": {
                    "schema": "trigger-output/1",
                    "subject": {"kind": "asset", "assetId": "a-1"},
                },
            },
        }
        record = {"body": json.dumps(event), "messageId": "msg-1"}
        _process_record(record)

        mock_get_sfn.assert_not_called()
        mock_get_s3.assert_not_called()


# ---------------------------------------------------------------------------
# fan-out-events — one run per announced item (shared_utilities.fan_out_events)
# ---------------------------------------------------------------------------

_FANOUT_PATCHES = (
    patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:child"),
    patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-child"),
    patch("pipelines.workers.trigger.handler.TENANT_ID", "default"),
    patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data"),
    patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_first"]),
    patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40),
)


class TestFanOutItemEvents:
    _DETAIL = {
        "item": {"speaker": "S1", "start": 12.5},
        "tenant_id": "default",
        "asset_id": "a-1",
        "topic": "speaker-clips",
        "fan_out_group_id": "fo_abc",
        "fan_out_item_id": "fo_abc:3",
        "fan_out_index": 3,
        "fan_out_total": 9,
        "execution_id": "parent-exec",
        "created_by_run_id": "run-1",
        "pipeline_id": "parent-pipe",
        "event_id": "fo_abc:3",
    }

    def _event(self, **extra):
        return {
            "id": "eb-transport-id",
            "source": "media-lake.fanout",
            "detail-type": "FanOutItem",
            "detail": {**self._DETAIL, **extra},
        }

    def _start(self, event):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        s3 = MagicMock()
        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn),
            patch("pipelines.workers.trigger.handler._get_s3_client", return_value=s3),
        ):
            for p in _FANOUT_PATCHES:
                p.start()
            try:
                _process_record({"body": json.dumps(event), "messageId": "m-1"})
            finally:
                for p in _FANOUT_PATCHES:
                    p.stop()
        return sfn, s3

    def _payload(self, s3):
        bodies = [
            json.loads(c.kwargs["Body"])
            for c in s3.put_object.call_args_list
            if c.kwargs["Key"].endswith("trigger/payload.json")
        ]
        return bodies[0]

    def test_the_item_reaches_the_run_as_params(self):
        sfn, s3 = self._start(self._event())
        sfn.start_execution.assert_called_once()
        payload = self._payload(s3)
        assert payload["assetId"] == "a-1"
        assert payload["params"]["item"] == {"speaker": "S1", "start": 12.5}
        assert payload["params"]["fan_out"]["fan_out_group_id"] == "fo_abc"
        assert payload["params"]["fan_out"]["fan_out_index"] == 3

    def test_the_run_name_is_deterministic_per_item(self):
        from shared_utilities.fan_out_events import fan_out_execution_name

        first, _ = self._start(self._event())
        again, _ = self._start({**self._event(), "id": "a-different-delivery"})
        name = first.start_execution.call_args.kwargs["name"]
        assert name == fan_out_execution_name("pipe-child", "fo_abc:3")
        assert again.start_execution.call_args.kwargs["name"] == name

    def test_author_data_cannot_carry_start_directives(self):
        sfn, s3 = self._start(
            self._event(
                execution_name="forged",
                state_machine_arn_override="arn:sfn:someone-else",
                envelope={"schema": "trigger-output/2", "subject": {"assetId": "other"}},
            )
        )
        kwargs = sfn.start_execution.call_args.kwargs
        assert kwargs["stateMachineArn"] == "arn:sfn:child"
        assert kwargs["name"] != "forged"
        assert self._payload(s3)["assetId"] == "a-1"

    def test_an_item_naming_no_subject_starts_nothing(self):
        event = self._event()
        del event["detail"]["asset_id"]
        sfn, _ = self._start(event)
        sfn.start_execution.assert_not_called()

    def test_the_run_is_stamped_with_its_fan_out_group(self):
        captured = {}
        with patch(
            "pipelines.workers.trigger.handler._stamp_execution_attributes",
            side_effect=lambda *a, **k: captured.update(k),
        ):
            self._start(self._event())
        assert captured["fan_out_group_id"] == "fo_abc"

    def test_an_ordinary_event_carries_no_fan_out_group(self):
        captured = {}
        event = {
            "source": "media-lake.assets",
            "detail-type": "AssetCreated",
            "detail": {"tenant_id": "default", "asset_id": "a-1", "fan_out_group_id": "forged"},
        }
        with patch(
            "pipelines.workers.trigger.handler._stamp_execution_attributes",
            side_effect=lambda *a, **k: captured.update(k),
        ):
            self._start(event)
        assert captured.get("fan_out_group_id") == ""
        # Nor a file name: this event announces no stored object.
        assert captured.get("subject_name") == ""

    def test_a_connector_event_stamps_the_run_with_its_file_name(self):
        """The run records the base name of the object the connector announced, so a
        list of this pipeline's runs can be told apart, and searched, by file."""
        captured = {}
        event = {
            "source": "media-lake.assets",
            "detail-type": "AssetCreated",
            "detail": {
                "tenant_id": "default",
                "asset_id": "a-1",
                "storage_location": {"key": "synthetic/format-matrix/vc2_dirac.mov"},
            },
        }
        with patch(
            "pipelines.workers.trigger.handler._stamp_execution_attributes",
            side_effect=lambda *a, **k: captured.update(k),
        ):
            self._start(event)
        assert captured["subject_name"] == "vc2_dirac.mov"


class TestSubjectName:
    """``_subject_name``: what a run calls the file it works on."""

    @pytest.mark.parametrize(
        ("detail", "expected"),
        [
            ({"storage_location": {"key": "a/b/clip.mov"}}, "clip.mov"),
            ({"storage_location": {"key": "clip.mov"}}, "clip.mov"),
            # A "folder" key names its last segment, not nothing.
            ({"storage_location": {"key": "a/b/"}}, "b"),
            ({"storage_location": {"key": ""}}, ""),
            ({"storage_location": {"key": None}}, ""),
            ({"storage_location": "s3://bucket/key"}, ""),
            ({}, ""),
        ],
    )
    def test_is_the_base_name_of_the_announced_object(self, detail, expected):
        from pipelines.workers.trigger.handler import _subject_name

        assert _subject_name(detail) == expected

    def test_a_pathological_key_is_cut_short(self):
        from pipelines.workers.trigger.handler import _subject_name

        name = _subject_name({"storage_location": {"key": "dir/" + "x" * 2000}})
        assert len(name) == 512

    def test_a_domain_event_still_gets_empty_params(self):
        envelope = _synthesize_service_event_envelope(
            {
                "source": "media-lake.assets",
                "detail-type": "AssetCreated",
                "detail": {"asset_id": "a", "item": {"x": 1}},
            }
        )
        assert envelope["params"] == {}


# ---------------------------------------------------------------------------
# Playback — correlation + trigger_recorded_at persistence
# ---------------------------------------------------------------------------
# The correlation id was previously in-flight only (S3 metadata + SFN input);
# the canonical EXEC row had no durable causation evidence. These tests pin
# that EVERY execution creation now stamps correlation_id and
# trigger_recorded_at, exactly once, via the if_not_exists discipline.

try:
    import boto3 as _boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

_STAMP_TABLE = "trigger-stamp-executions"


def _create_stamp_table() -> None:
    ddb = _boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=_STAMP_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestCorrelationPersistence:
    def _get_row(self, execution_id: str) -> dict:
        table = _boto3.resource("dynamodb", region_name="us-east-1").Table(_STAMP_TABLE)
        resp = table.get_item(Key={"PK": "TENANT#tenant-xyz", "SK": f"EXEC#{execution_id}"})
        return resp.get("Item", {})

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", _STAMP_TABLE)
    def test_stamp_persists_correlation_and_recorded_at(self):
        from pipelines.workers.trigger.handler import _stamp_execution_attributes

        with mock_aws():
            _create_stamp_table()
            _stamp_execution_attributes(
                "tenant-xyz", "exec-1", "pipe-abc", correlation_id="corr-abc"
            )
            row = self._get_row("exec-1")
            assert row["correlation_id"] == "corr-abc"
            # Exact UTC write moment, ISO-8601 Z — precise provenance, not a
            # stream-approximate reconstruction.
            assert row["trigger_recorded_at"].endswith("Z")
            assert row["execution_id"] == "exec-1"

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", _STAMP_TABLE)
    def test_stamp_writes_the_file_name_once(self):
        """``if_not_exists``: a re-delivered start can never overwrite the name, and a
        run nothing file-shaped started writes no attribute at all."""
        from pipelines.workers.trigger.handler import _stamp_execution_attributes

        with mock_aws():
            _create_stamp_table()
            _stamp_execution_attributes("tenant-xyz", "exec-1", "pipe-abc", subject_name="a.mov")
            _stamp_execution_attributes("tenant-xyz", "exec-1", "pipe-abc", subject_name="b.mov")
            assert self._get_row("exec-1")["subject_name"] == "a.mov"

            _stamp_execution_attributes("tenant-xyz", "exec-2", "pipe-abc")
            assert "subject_name" not in self._get_row("exec-2")

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", _STAMP_TABLE)
    def test_stamp_decimalizes_a_region_subject(self):
        """The trigger can win the race to create the EXEC# row; its write must accept
        the fractional coordinates of a region subject."""
        from decimal import Decimal

        from pipelines.workers.trigger.handler import _stamp_execution_attributes

        with mock_aws():
            _create_stamp_table()
            _stamp_execution_attributes(
                "tenant-xyz",
                "exec-region",
                "pipe-abc",
                input_subjects=[
                    {
                        "kind": "asset_segment",
                        "assetId": "a1",
                        "extent": {
                            "kind": "region",
                            "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.75},
                        },
                    }
                ],
            )
            box = self._get_row("exec-region")["input_subjects"][0]["extent"]["box"]
            assert box == {
                "x": Decimal("0.125"),
                "y": Decimal("0.25"),
                "width": Decimal("0.5"),
                "height": Decimal("0.75"),
            }

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", _STAMP_TABLE)
    def test_redelivery_cannot_overwrite_first_observation(self):
        from pipelines.workers.trigger.handler import _stamp_execution_attributes

        with mock_aws():
            _create_stamp_table()
            _stamp_execution_attributes(
                "tenant-xyz", "exec-1", "pipe-abc", correlation_id="corr-first"
            )
            first = self._get_row("exec-1")
            _stamp_execution_attributes(
                "tenant-xyz", "exec-1", "pipe-abc", correlation_id="corr-second"
            )
            row = self._get_row("exec-1")
            assert row["correlation_id"] == "corr-first"
            assert row["trigger_recorded_at"] == first["trigger_recorded_at"]

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch(
        "pipelines.workers.trigger.handler.STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123:stateMachine:test",
    )
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", _STAMP_TABLE)
    def test_plain_execution_is_stamped_unconditionally(self, mock_get_sfn, mock_get_s3):
        """G9: no run group, no test source, no parent — the stamp still lands."""
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()

        with mock_aws():
            _create_stamp_table()
            event = {
                "source": "media-lake.assets",
                "detail-type": "AssetCreated",
                "detail": {
                    "envelope": build_envelope(
                        origin=OriginKind.CONNECTOR, subject_asset_ids=["a-1"]
                    )
                },
                "correlation_id": "corr-plain",
            }
            _process_record({"body": json.dumps(event), "messageId": "msg-1"})

            execution_name = sfn.start_execution.call_args[1]["name"]
            row = self._get_row(execution_name)
            assert row["correlation_id"] == "corr-plain"
            assert row["trigger_recorded_at"].endswith("Z")
            assert row["pipeline_id"] == "pipe-abc"
            # Sparse context is genuinely absent — the unconditional stamp
            # must not fabricate run-group/test/parent attributes.
            assert "run_group_id" not in row
            assert "parent_execution_id" not in row


# ---------------------------------------------------------------------------
# Registration-level trigger suppression (POST /assets ``suppressTriggers``)
# ---------------------------------------------------------------------------


_PATCHES = (
    patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test"),
    patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc"),
    patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-xyz"),
    patch("pipelines.workers.trigger.handler.DATA_BUCKET", "runtime-data"),
    patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"]),
    patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40),
)


def _asset_event(detail_type: str, **detail) -> dict:
    return {
        "source": "media-lake.assets",
        "detail-type": detail_type,
        "detail": {
            "tenant_id": "tenant-xyz",
            "asset_id": "a-1",
            "envelope": build_envelope(origin=OriginKind.CONNECTOR, subject_asset_ids=["a-1"]),
            **detail,
        },
    }


class TestTriggerSuppression:
    """A registration that opted out of pipelines starts none — and only that."""

    def _run(self, event: dict):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        s3 = MagicMock()
        with (
            _PATCHES[0],
            _PATCHES[1],
            _PATCHES[2],
            _PATCHES[3],
            _PATCHES[4],
            _PATCHES[5],
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn),
            patch("pipelines.workers.trigger.handler._get_s3_client", return_value=s3),
        ):
            _process_record({"body": json.dumps(event), "messageId": "m-1"})
        return sfn, s3

    @pytest.mark.parametrize(
        "detail_type", ["RepresentationRegistered", "AssetCreated", "ComponentLocationAdded"]
    )
    def test_suppressed_asset_events_start_nothing_and_write_nothing(self, detail_type):
        sfn, s3 = self._run(_asset_event(detail_type, suppress_triggers=True))
        sfn.start_execution.assert_not_called()
        s3.put_object.assert_not_called()

    def test_an_unsuppressed_event_still_starts_its_pipeline(self):
        sfn, _ = self._run(_asset_event("AssetCreated", suppress_triggers=False))
        sfn.start_execution.assert_called_once()

    def test_a_truthy_non_boolean_does_not_suppress(self):
        sfn, _ = self._run(_asset_event("AssetCreated", suppress_triggers="true"))
        sfn.start_execution.assert_called_once()

    def test_only_the_assets_domain_can_suppress(self):
        event = _asset_event("ObjectIngested", suppress_triggers=True)
        event["source"] = "media-lake.connectors"
        sfn, _ = self._run(event)
        sfn.start_execution.assert_called_once()
