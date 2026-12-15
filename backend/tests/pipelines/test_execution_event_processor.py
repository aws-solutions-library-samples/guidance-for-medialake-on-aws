"""Unit tests for the Execution Event Processor worker."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from domain.models import ExecutionStatus

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_sqs_record(
    sfn_status: str = "RUNNING",
    execution_arn: str = "arn:aws:states:us-east-1:123456789012:execution:my-sfn:exec-001",
    state_machine_arn: str = "arn:aws:states:us-east-1:123456789012:stateMachine:my-sfn",
    pipeline_id: str = "pipe-001",
    tenant_id: str = "t-abc",
    start_date: int | None = 1700000000000,
    stop_date: int | None = None,
    error: str = "",
    cause: str = "",
    detail_type: str = "Step Functions Execution Status Change",
    sfn_version_arn: str = "",
    sfn_alias_arn: str = "",
    context_extra: dict | None = None,
) -> dict:
    """Build a mock SQS record wrapping an EventBridge SFN status change event.

    Mirrors the production shape: the compiled state machine nests execution
    context (pipeline_id, tenant_id, ...) under ``context``. ``context_extra``
    merges further trigger-worker context keys (``input_subjects``,
    ``correlation_id``, ...) into that block.
    """
    context = {"pipeline_id": pipeline_id, "tenant_id": tenant_id, **(context_extra or {})}
    sfn_input = json.dumps({"context": context})
    detail: dict = {
        "executionArn": execution_arn,
        "stateMachineArn": state_machine_arn,
        "status": sfn_status,
        "startDate": start_date,
        "input": sfn_input,
        # Real SFN status-change events always include these keys, emitting an
        # explicit JSON null when not applicable (non-versioned run / no error).
        "stateMachineVersionArn": sfn_version_arn or None,
        "stateMachineAliasArn": sfn_alias_arn or None,
        "stopDate": stop_date,
        "error": error or None,
        "cause": cause or None,
    }

    body = {
        "detail-type": detail_type,
        "source": "aws.states",
        "detail": detail,
    }
    return {"messageId": "msg-001", "body": json.dumps(body)}


def _make_satellite_sqs_record(
    sfn_status: str = "RUNNING",
    execution_arn: str = "arn:aws:states:eu-west-1:123456789012:execution:my-sfn:exec-sat-001",
    state_machine_arn: str = "arn:aws:states:eu-west-1:123456789012:stateMachine:my-sfn",
    pipeline_id: str = "pipe-sat-001",
    tenant_id: str = "t-abc",
    start_date: int | None = 1700000000000,
    stop_date: int | None = None,
    error: str = "",
    cause: str = "",
    source_region: str = "eu-west-1",
    source_account_id: str = "222222222222",
) -> dict:
    """Build a mock SQS record wrapping a forwarded satellite SFN status change event.

    Satellite events arrive with the original detail wrapped inside
    ``detail.original`` and enriched with ``sourceRegion`` / ``sourceAccountId``
    by the satellite EventBridge forwarding rule InputTransformer.
    """
    sfn_input = json.dumps({"context": {"pipeline_id": pipeline_id, "tenant_id": tenant_id}})
    original_detail: dict = {
        "executionArn": execution_arn,
        "stateMachineArn": state_machine_arn,
        "status": sfn_status,
        "startDate": start_date,
        "input": sfn_input,
    }
    if stop_date is not None:
        original_detail["stopDate"] = stop_date
    if error:
        original_detail["error"] = error
    if cause:
        original_detail["cause"] = cause

    body = {
        "detail-type": "Step Functions Execution Status Change",
        "source": "aws.states",
        "detail": {
            "original": original_detail,
            "sourceRegion": source_region,
            "sourceAccountId": source_account_id,
        },
    }
    return {"messageId": "msg-sat-001", "body": json.dumps(body)}


# ===========================================================================
# Helper function tests
# ===========================================================================


class TestHelperFunctions:
    def test_extract_execution_id_from_arn(self):
        from pipelines.workers.execution_event_processor.handler import _extract_execution_id

        arn = "arn:aws:states:us-east-1:123456789012:execution:my-sfn:exec-001"
        assert _extract_execution_id(arn) == "exec-001"

    def test_extract_execution_id_no_colon(self):
        from pipelines.workers.execution_event_processor.handler import _extract_execution_id

        assert _extract_execution_id("simple-id") == "simple-id"

    def test_epoch_millis_to_iso(self):
        from pipelines.workers.execution_event_processor.handler import _epoch_millis_to_iso

        # 1700000000000 ms = 2023-11-14T22:13:20Z
        result = _epoch_millis_to_iso(1700000000000)
        assert result.startswith("2023-11-14")
        assert result.endswith("Z")

    def test_parse_version_number(self):
        from pipelines.workers.execution_event_processor.handler import _parse_version_number

        arn = "arn:aws:states:us-east-1:123:stateMachine:ml2-dev-pipeline-abc:7"
        assert _parse_version_number(arn) == 7
        # Alias ARN (non-numeric suffix) → None; empty → None.
        assert _parse_version_number("arn:aws:states:...:stateMachine:x:dev") is None
        assert _parse_version_number("") is None

    def test_epoch_millis_to_seconds(self):
        from pipelines.workers.execution_event_processor.handler import _epoch_millis_to_seconds

        assert _epoch_millis_to_seconds(1700000000000) == 1700000000

    def test_parse_sfn_input_valid(self):
        from pipelines.workers.execution_event_processor.handler import _parse_sfn_input

        result = _parse_sfn_input('{"pipeline_id": "p1", "tenant_id": "t1"}')
        assert result == {"pipeline_id": "p1", "tenant_id": "t1"}

    def test_parse_sfn_input_none(self):
        from pipelines.workers.execution_event_processor.handler import _parse_sfn_input

        assert _parse_sfn_input(None) == {}

    def test_parse_sfn_input_invalid_json(self):
        from pipelines.workers.execution_event_processor.handler import _parse_sfn_input

        assert _parse_sfn_input("not-json") == {}

    def test_calculate_duration(self):
        from pipelines.workers.execution_event_processor.handler import _calculate_duration

        assert _calculate_duration(1700000000000, 1700003600000) == 3600

    def test_calculate_duration_none_stop(self):
        from pipelines.workers.execution_event_processor.handler import _calculate_duration

        assert _calculate_duration(1700000000000, None) is None

    def test_calculate_duration_none_start(self):
        from pipelines.workers.execution_event_processor.handler import _calculate_duration

        assert _calculate_duration(None, 1700003600000) is None

    def test_calculate_duration_zero_floor(self):
        from pipelines.workers.execution_event_processor.handler import _calculate_duration

        # stop before start should floor to 0
        assert _calculate_duration(1700003600000, 1700000000000) == 0


# ===========================================================================
# _process_record tests — RUNNING status (create execution)
# ===========================================================================


class TestProcessRecordRunning:
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_creates_execution_record(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "My Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(sfn_status="RUNNING")
        _process_record(record)

        mock_exec_repo.create_execution.assert_called_once()
        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.execution_id == "exec-001"
        assert execution.pipeline_id == "pipe-001"
        assert execution.tenant_id == "t-abc"
        assert execution.pipeline_name == "My Pipeline"
        assert execution.status == ExecutionStatus.RUNNING

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_stamps_pipeline_version_from_version_arn(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_pipe_repo = MagicMock()
        mock_pipe_repo.get.return_value = None
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(
            sfn_status="RUNNING",
            sfn_version_arn="arn:aws:states:us-east-1:123:stateMachine:my-sfn:5",
        )
        _process_record(record)

        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.pipeline_version == 5

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_resolves_ids_from_top_level_input(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """Legacy/synthetic inputs carry pipeline_id/tenant_id at the top level
        (no ``context`` wrapper). These must still resolve via fallback."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_pipe_repo = MagicMock()
        mock_pipe_repo.get.return_value = None
        mock_get_pipe_repo.return_value = mock_pipe_repo

        # Build a record whose input has ids only at the top level.
        record = _make_sqs_record(sfn_status="RUNNING")
        body = json.loads(record["body"])
        body["detail"]["input"] = json.dumps({"pipeline_id": "pipe-top", "tenant_id": "t-top"})
        record["body"] = json.dumps(body)

        _process_record(record)

        mock_exec_repo.create_execution.assert_called_once()
        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.pipeline_id == "pipe-top"
        assert execution.tenant_id == "t-top"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_persists_as_ran_version_identity(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """The as-ran version + alias ARNs from the SFN
        status-change event are persisted on the execution record."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "My Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        version_arn = "arn:aws:states:us-east-1:123456789012:stateMachine:my-sfn:7"
        alias_arn = "arn:aws:states:us-east-1:123456789012:stateMachine:my-sfn:production"
        record = _make_sqs_record(
            sfn_status="RUNNING",
            sfn_version_arn=version_arn,
            sfn_alias_arn=alias_arn,
        )
        _process_record(record)

        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.sfn_version_arn == version_arn
        assert execution.sfn_alias_arn == alias_arn
        # A running execution carries no ttl — it never
        # expires mid-flight; ttl is set only at terminal time.
        assert execution.ttl is None

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_publishes_execution_started_event(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "My Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(sfn_status="RUNNING")
        _process_record(record)

        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionStarted"
        assert event.execution_id == "exec-001"
        assert event.pipeline_id == "pipe-001"
        assert event.tenant_id == "t-abc"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_started_carries_subject_assets_and_correlation(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """pipeline-event-trigger@1.1.0 offers 'Execution Started'; the event must be
        subject-bearing like Completed/Failed or the downstream gate refuses it."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_get_exec_repo.return_value = MagicMock()
        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "P"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(
            sfn_status="RUNNING",
            context_extra={
                "correlation_id": "corr-5",
                "input_subjects": [{"assetId": "a-1"}, {"assetId": "a-1"}, {"assetId": "a-2"}],
            },
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionStarted"
        assert event.asset_ids == ["a-1", "a-2"]
        assert event.correlation_id == "corr-5"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_falls_back_to_update_on_duplicate(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.create_execution.side_effect = ValueError("already exists")
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "My Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(sfn_status="RUNNING")
        _process_record(record)

        mock_exec_repo.update_execution.assert_called_once()
        # Should still publish event
        mock_publish.assert_called_once()

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_uses_pipeline_id_as_fallback_name(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipe_repo.get.return_value = None  # Pipeline not found
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(sfn_status="RUNNING")
        _process_record(record)

        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.pipeline_name == "pipe-001"


# ===========================================================================
# _process_record tests — Terminal statuses (update execution)
# ===========================================================================


class TestProcessRecordTerminal:
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_succeeded_updates_execution_with_duration(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="SUCCEEDED",
            start_date=1700000000000,
            stop_date=1700003600000,
        )
        _process_record(record)

        mock_exec_repo.update_execution.assert_called_once()
        call_args = mock_exec_repo.update_execution.call_args
        assert call_args[0][0] == "t-abc"  # tenant_id
        assert call_args[0][1] == "exec-001"  # execution_id
        updates = call_args[0][2]
        assert updates["status"] == "succeeded"
        assert updates["duration_seconds"] == 3600
        # end_time is an ISO-8601 string (matches the Execution model's str type
        # and start_time), not an epoch int — else the detail endpoint rejects
        # the rehydrated row.
        assert updates["end_time"] == "2023-11-14T23:13:20Z"
        assert isinstance(updates["end_time"], str)
        assert "ttl" in updates

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_terminal_ingests_step_timeline_from_history(
        self, mock_get_exec_repo, mock_publish, mock_history_cls
    ):
        """At terminal status the processor fills the step timeline from SFN
        history via guarded advance_step_lifecycle writes."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.list_step_executions.return_value = []  # none persisted yet
        mock_exec_repo.advance_step_lifecycle.return_value = True
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_history_cls.return_value.get_step_states.return_value = [
            {
                "step_name": "n_media_info",
                "status": "TaskSucceeded",
                "start_time": "2026-07-06T05:00:00Z",
                "end_time": "2026-07-06T05:00:05Z",
            },
            {"step_name": "transcode", "status": "TaskFailed", "error_type": "E", "epoch": 0},
        ]

        record = _make_sqs_record(
            sfn_status="SUCCEEDED", start_date=1700000000000, stop_date=1700003600000
        )
        _process_record(record)

        # One guarded write per history step.
        assert mock_exec_repo.advance_step_lifecycle.call_count == 2
        written_steps = {c.args[2] for c in mock_exec_repo.advance_step_lifecycle.call_args_list}
        assert written_steps == {"n_media_info", "transcode"}

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_step_still_running_in_the_table_takes_its_history_status(
        self, mock_get_exec_repo, mock_publish, mock_history_cls
    ):
        """Seen live: the step that succeeded just before the failing one was still
        ``running`` in the table when the run's FAILED event arrived (the log ingester
        lags), and the terminal sweep marked it failed with the run's error. History
        says it succeeded, so that is what it gets; only the failing step is failed."""
        from types import SimpleNamespace

        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor.handler import _process_record

        rows = {
            "seed": SimpleNamespace(step_name="seed", status=NodeStatus.RUNNING, attempt=0),
            "pub": SimpleNamespace(step_name="pub", status=NodeStatus.RUNNING, attempt=0),
        }
        errors: dict[str, dict] = {}

        def advance(tenant, ex, step, epoch, *, status, lifecycle_attrs):
            row = rows.setdefault(step, SimpleNamespace(step_name=step, status=None, attempt=0))
            if row.status not in (None, NodeStatus.RUNNING, NodeStatus.PENDING):
                return False  # the advance guard: a terminal row never changes
            row.status = status
            errors[step] = lifecycle_attrs
            return True

        repo = MagicMock()
        repo.list_step_executions.side_effect = lambda *a: list(rows.values())
        repo.advance_step_lifecycle.side_effect = advance
        mock_get_exec_repo.return_value = repo
        mock_history_cls.return_value.get_step_states.return_value = [
            {"step_name": "seed", "status": "TaskSucceeded", "end_time": "2026-11-01T17:28:17Z"},
            {"step_name": "pub", "status": "TaskStateEntered"},
        ]

        record = _make_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="NodeExecutionFailed",
            cause="Node 'pub' failed during execution.",
        )
        _process_record(record)

        assert rows["seed"].status == NodeStatus.SUCCEEDED
        assert "error_type" not in errors["seed"]
        assert rows["pub"].status == NodeStatus.FAILED
        assert errors["pub"].get("error_message") == "Node 'pub' failed during execution."

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_parallel_branch_step_functions_cancelled_is_aborted_not_failed(
        self, mock_get_exec_repo, mock_publish, mock_history_cls
    ):
        """Branch a failed; Step Functions aborted branch b. b showed Failed with a's
        error. It is aborted, and the run's error is not copied onto it."""
        from types import SimpleNamespace

        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor.handler import _process_record

        rows = {
            "a": SimpleNamespace(step_name="a", status=NodeStatus.RUNNING, attempt=0),
            "b": SimpleNamespace(step_name="b", status=NodeStatus.RUNNING, attempt=0),
        }
        attrs_by_step: dict[str, dict] = {}

        def advance(tenant, ex, step, epoch, *, status, lifecycle_attrs):
            row = rows.setdefault(step, SimpleNamespace(step_name=step, status=None, attempt=0))
            if row.status not in (None, NodeStatus.RUNNING, NodeStatus.PENDING):
                return False
            row.status = status
            attrs_by_step[step] = lifecycle_attrs
            return True

        repo = MagicMock()
        repo.list_step_executions.side_effect = lambda *a: list(rows.values())
        repo.advance_step_lifecycle.side_effect = advance
        mock_get_exec_repo.return_value = repo
        mock_history_cls.return_value.get_step_states.return_value = [
            {
                "step_name": "a",
                "status": "TaskFailed",
                "error_type": "NodeContractError",
                "error_message": "a broke",
            },
            {"step_name": "b", "status": "TaskAborted"},
        ]

        record = _make_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="NodeExecutionFailed",
            cause="Node 'a' failed during execution.",
        )
        _process_record(record)

        assert rows["a"].status == NodeStatus.FAILED
        assert rows["b"].status == NodeStatus.ABORTED
        assert "error_message" not in attrs_by_step["b"]
        assert "error_type" not in attrs_by_step["b"]

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_failed_task_recorded_as_succeeded_is_corrected(
        self, mock_get_exec_repo, mock_publish, mock_history_cls
    ):
        """Seen live: the log ingest recorded a caught failure's TaskStateExited as
        success. History says TaskFailed, so the row is corrected to failed."""
        from types import SimpleNamespace

        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor.handler import _process_record

        repo = MagicMock()
        repo.list_step_executions.return_value = [
            SimpleNamespace(step_name="a", status=NodeStatus.SUCCEEDED, attempt=0),
            SimpleNamespace(step_name="ok", status=NodeStatus.SUCCEEDED, attempt=0),
        ]
        repo.correct_step_to_failed.return_value = True
        mock_get_exec_repo.return_value = repo
        mock_history_cls.return_value.get_step_states.return_value = [
            {
                "step_name": "a",
                "status": "TaskFailed",
                "error_type": "NodeContractError",
                "error_message": "a broke",
            },
            {"step_name": "ok", "status": "TaskSucceeded"},
        ]
        _process_record(
            _make_sqs_record(sfn_status="FAILED", start_date=1700000000000, stop_date=1700000060000)
        )
        repo.correct_step_to_failed.assert_called_once_with(
            "t-abc", "exec-001", "a", 0, error_type="NodeContractError", error_message="a broke"
        )

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_redriven_attempt_lands_on_its_own_row(
        self, mock_get_exec_repo, mock_publish, mock_history_cls
    ):
        """After a Resume the history yields one entry per (step, epoch). The
        first attempt's failed row is settled and untouched; the redriven attempt
        is a new row at its own epoch, never folded onto attempt 0."""
        from types import SimpleNamespace

        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor.handler import _process_record

        repo = MagicMock()
        repo.list_step_executions.return_value = [
            SimpleNamespace(step_name="b", status=NodeStatus.FAILED, attempt=0),
        ]
        repo.advance_step_lifecycle.return_value = True
        repo.correct_step_to_failed.return_value = True
        mock_get_exec_repo.return_value = repo
        mock_history_cls.return_value.get_step_states.return_value = [
            {"step_name": "b", "status": "TaskFailed", "epoch": 0, "source_event_id": "4"},
            {"step_name": "b", "status": "TaskStateExited", "epoch": 1, "source_event_id": "12"},
        ]
        _process_record(
            _make_sqs_record(
                sfn_status="SUCCEEDED", start_date=1700000000000, stop_date=1700000060000
            )
        )
        repo.correct_step_to_failed.assert_not_called()
        writes = [
            (c.args[2], c.args[3], c.kwargs["status"], c.kwargs["lifecycle_attrs"])
            for c in repo.advance_step_lifecycle.call_args_list
        ]
        assert writes == [("b", 1, NodeStatus.SUCCEEDED, {"source_event_id": "12"})]

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_succeeded_publishes_execution_completed(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="SUCCEEDED",
            start_date=1700000000000,
            stop_date=1700003600000,
        )
        _process_record(record)

        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionCompleted"
        assert event.duration_seconds == 3600

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_completed_carries_subject_assets_and_correlation(
        self, mock_get_exec_repo, mock_publish
    ):
        """A chained pipeline-event-trigger needs a subject; the run's assets ride along.

        Before this, ExecutionCompleted named no asset and the downstream trigger
        worker refused every match at its envelope gate.
        """
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_get_exec_repo.return_value = MagicMock()
        record = _make_sqs_record(
            sfn_status="SUCCEEDED",
            start_date=1700000000000,
            stop_date=1700000060000,
            context_extra={
                "correlation_id": "corr-77",
                # Duplicate + a ref without assetId: normalised, deduped, in order.
                "input_subjects": [{"assetId": "a-1"}, {"assetId": "a-2"}, {"assetId": "a-1"}, {}],
            },
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionCompleted"
        assert event.asset_ids == ["a-1", "a-2"]
        assert event.correlation_id == "corr-77"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_failed_carries_subject_assets_and_correlation(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_get_exec_repo.return_value = MagicMock()
        record = _make_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="States.TaskFailed",
            cause="boom",
            context_extra={"correlation_id": "corr-78", "input_subjects": [{"assetId": "a-9"}]},
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionFailed"
        assert event.asset_ids == ["a-9"]
        assert event.correlation_id == "corr-78"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_subjectless_run_publishes_empty_asset_list(self, mock_get_exec_repo, mock_publish):
        """A schedule-triggered run has no subject; the field is an empty list, not absent."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_get_exec_repo.return_value = MagicMock()
        record = _make_sqs_record(
            sfn_status="SUCCEEDED", start_date=1700000000000, stop_date=1700000060000
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.asset_ids == []
        assert event.correlation_id == ""

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_failed_updates_with_error_details(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="States.TaskFailed",
            cause="Lambda function returned error",
        )
        _process_record(record)

        updates = mock_exec_repo.update_execution.call_args[0][2]
        assert updates["status"] == "failed"
        assert updates["error_type"] == "States.TaskFailed"
        assert updates["error_message"] == "Lambda function returned error"
        assert updates["duration_seconds"] == 60

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_failed_publishes_execution_failed_event(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="States.TaskFailed",
            cause="Lambda error",
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionFailed"
        assert event.error_type == "States.TaskFailed"
        assert event.error_message == "Lambda error"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_timed_out_publishes_execution_failed(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="TIMED_OUT",
            start_date=1700000000000,
            stop_date=1700003600000,
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionFailed"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_aborted_publishes_execution_failed(self, mock_get_exec_repo, mock_publish):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(
            sfn_status="ABORTED",
            start_date=1700000000000,
            stop_date=1700000030000,
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionFailed"


# ===========================================================================
# _process_record tests — Edge cases
# ===========================================================================


class TestProcessRecordEdgeCases:
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_skips_non_sfn_event(self, mock_get_exec_repo):
        from pipelines.workers.execution_event_processor.handler import _process_record

        record = _make_sqs_record(detail_type="Some Other Event")
        _process_record(record)

        mock_get_exec_repo.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_skips_missing_pipeline_id(self, mock_get_exec_repo):
        from pipelines.workers.execution_event_processor.handler import _process_record

        record = _make_sqs_record(pipeline_id="", tenant_id="t-abc")
        _process_record(record)

        mock_get_exec_repo.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_skips_missing_tenant_id(self, mock_get_exec_repo):
        from pipelines.workers.execution_event_processor.handler import _process_record

        record = _make_sqs_record(pipeline_id="pipe-001", tenant_id="")
        _process_record(record)

        mock_get_exec_repo.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_ignores_a_run_whose_pipeline_and_row_are_not_in_this_environment(
        self, mock_get_exec_repo, mock_get_pipe_repo
    ):
        """Step Functions events arrive for every state machine in the account.

        A second environment there has the same first tenant id and a ``context`` like
        ours. Its pipeline is not in our pipelines table and we hold no row for its
        run, and that is what tells it apart: no naming rule is involved, so the state
        machine here is named exactly like one of ours.
        """
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.execution_exists.return_value = False
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_get_pipe_repo.return_value.get.return_value = None

        _process_record(_make_sqs_record(sfn_status="RUNNING"))

        mock_exec_repo.create_execution.assert_not_called()
        mock_exec_repo.update_execution.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_ignores_a_foreign_terminal_event_instead_of_upserting_it(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from botocore.exceptions import ClientError

        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.update_execution.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "no row"}},
            "UpdateItem",
        )
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_get_pipe_repo.return_value.get.return_value = None

        _process_record(_make_sqs_record(sfn_status="FAILED", stop_date=1700000005000))

        mock_exec_repo.create_execution.assert_not_called()
        mock_publish.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_records_a_run_it_already_holds_a_row_for_after_its_pipeline_is_gone(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """The trigger worker's skeleton, a recorded test run, a pipeline deleted mid-run."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.execution_exists.return_value = True
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_get_pipe_repo.return_value.get.return_value = None

        _process_record(_make_sqs_record(sfn_status="RUNNING"))

        mock_exec_repo.create_execution.assert_called_once()
        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.pipeline_name == "pipe-001"
        assert execution.pipeline_lineage_id == "pipe-001"

    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_failed_pipeline_read_redelivers_the_event(
        self, mock_get_exec_repo, mock_get_pipe_repo
    ):
        """ "Could not read" must not pass for "not ours": the run would be lost."""
        import pytest

        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_get_exec_repo.return_value = MagicMock()
        mock_get_pipe_repo.return_value.get.side_effect = RuntimeError("table unavailable")

        with pytest.raises(RuntimeError):
            _process_record(_make_sqs_record(sfn_status="RUNNING"))

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_a_run_carries_its_pipelines_lineage(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """An installed pipeline's runs group by its template, any other by its id."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo
        installed = MagicMock()
        installed.name = "Default-Video-Pipeline"
        installed.source_template_id = "default-video-pipeline"
        hand_made = MagicMock()
        hand_made.name = "Mine"
        hand_made.source_template_id = None
        mock_get_pipe_repo.return_value.get.side_effect = [installed, hand_made]

        _process_record(_make_sqs_record(sfn_status="RUNNING"))
        _process_record(_make_sqs_record(sfn_status="RUNNING"))

        first, second = (c[0][1] for c in mock_exec_repo.create_execution.call_args_list)
        assert first.pipeline_lineage_id == "template:default-video-pipeline"
        assert second.pipeline_lineage_id == "pipe-001"

    @patch("pipelines.workers.execution_event_processor.handler._bridge_external_sfn_completion")
    def test_an_external_state_machine_is_bridged_without_an_ownership_check(self, mock_bridge):
        """An external-sfn-step target is a customer's state machine: no pipeline of ours."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        body = {
            "detail-type": "Step Functions Execution Status Change",
            "source": "aws.states",
            "detail": {
                "executionArn": "arn:aws:states:us-east-1:123456789012:execution:customer-sm:e1",
                "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:customer-sm",
                "status": "SUCCEEDED",
                "input": json.dumps({"_medialake_external_ref": {"job_id": "job-1"}}),
                "output": "{}",
            },
        }
        _process_record({"messageId": "m", "body": json.dumps(body)})

        mock_bridge.assert_called_once()

    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_skips_unknown_sfn_status(self, mock_get_exec_repo):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_sqs_record(sfn_status="UNKNOWN_STATUS")
        _process_record(record)

        mock_exec_repo.create_execution.assert_not_called()
        mock_exec_repo.update_execution.assert_not_called()


# ===========================================================================
# handler tests
# ===========================================================================


class TestHandler:
    @patch("pipelines.workers.execution_event_processor.handler._process_record")
    def test_handler_processes_all_records(self, mock_process):
        from pipelines.workers.execution_event_processor.handler import handler

        event = {
            "Records": [
                _make_sqs_record(sfn_status="RUNNING"),
                _make_sqs_record(sfn_status="SUCCEEDED", stop_date=1700003600000),
            ]
        }

        handler(event, MagicMock())
        assert mock_process.call_count == 2

    @patch("pipelines.workers.execution_event_processor.handler._process_record")
    def test_handler_no_records(self, mock_process):
        from pipelines.workers.execution_event_processor.handler import handler

        assert handler({"Records": []}, MagicMock()) == {"batchItemFailures": []}
        mock_process.assert_not_called()

    @patch("pipelines.workers.execution_event_processor.handler._process_record")
    def test_handler_reports_failed_record_for_redelivery(self, mock_process):
        """A record that raised is NOT acknowledged.

        The event source mapping is configured with ``report_batch_item_failures``;
        returning the failed message id makes SQS redeliver it instead of losing the
        terminal event (and every pipeline chained on it).
        """
        from pipelines.workers.execution_event_processor.handler import handler

        mock_process.side_effect = [Exception("boom"), None]

        failing = _make_sqs_record(sfn_status="RUNNING")
        failing["messageId"] = "msg-failing"
        ok = _make_sqs_record(sfn_status="SUCCEEDED", stop_date=1700003600000)
        ok["messageId"] = "msg-ok"

        result = handler({"Records": [failing, ok]}, MagicMock())
        assert mock_process.call_count == 2
        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-failing"}]}

    @patch("pipelines.workers.execution_event_processor.handler._process_record")
    def test_handler_all_ok_reports_no_failures(self, mock_process):
        from pipelines.workers.execution_event_processor.handler import handler

        result = handler({"Records": [_make_sqs_record(sfn_status="RUNNING")]}, MagicMock())
        assert result == {"batchItemFailures": []}
        mock_process.assert_called_once()


# ===========================================================================
# Satellite event forwarding tests
# ===========================================================================


class TestSatelliteEventForwarding:
    """Verify execution events forwarded from satellite regions are handled correctly.

    Satellite events arrive with the original SFN detail wrapped inside
    ``detail.original`` and enriched with ``sourceRegion`` / ``sourceAccountId``
    by the satellite EventBridge forwarding rule InputTransformer.

    """

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_running_creates_execution_with_source_fields(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """Forwarded RUNNING event creates execution record with sourceRegion/sourceAccountId."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "Satellite Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_satellite_sqs_record(
            sfn_status="RUNNING",
            source_region="eu-west-1",
            source_account_id="222222222222",
        )
        _process_record(record)

        mock_exec_repo.create_execution.assert_called_once()
        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.execution_id == "exec-sat-001"
        assert execution.pipeline_id == "pipe-sat-001"
        assert execution.source_region == "eu-west-1"
        assert execution.source_account_id == "222222222222"
        assert execution.status == ExecutionStatus.RUNNING

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_running_publishes_event_with_source_fields(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """Forwarded RUNNING event publishes ExecutionStarted with source region info."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "Satellite Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_satellite_sqs_record(
            sfn_status="RUNNING",
            source_region="ap-southeast-1",
            source_account_id="333333333333",
        )
        _process_record(record)

        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionStarted"
        assert event.source_region == "ap-southeast-1"
        assert event.source_account_id == "333333333333"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_succeeded_updates_with_source_fields(self, mock_get_exec_repo, mock_publish):
        """Forwarded SUCCEEDED event updates execution with sourceRegion/sourceAccountId."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_satellite_sqs_record(
            sfn_status="SUCCEEDED",
            start_date=1700000000000,
            stop_date=1700003600000,
            source_region="eu-west-1",
            source_account_id="222222222222",
        )
        _process_record(record)

        updates = mock_exec_repo.update_execution.call_args[0][2]
        assert updates["status"] == "succeeded"
        assert updates["source_region"] == "eu-west-1"
        assert updates["source_account_id"] == "222222222222"
        assert updates["duration_seconds"] == 3600

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_succeeded_publishes_event_with_source_fields(
        self, mock_get_exec_repo, mock_publish
    ):
        """Forwarded SUCCEEDED event publishes ExecutionCompleted with source region info."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_satellite_sqs_record(
            sfn_status="SUCCEEDED",
            start_date=1700000000000,
            stop_date=1700003600000,
            source_region="eu-west-1",
            source_account_id="222222222222",
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionCompleted"
        assert event.source_region == "eu-west-1"
        assert event.source_account_id == "222222222222"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_failed_publishes_event_with_source_fields(
        self, mock_get_exec_repo, mock_publish
    ):
        """Forwarded FAILED event publishes ExecutionFailed with source region info."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        record = _make_satellite_sqs_record(
            sfn_status="FAILED",
            start_date=1700000000000,
            stop_date=1700000060000,
            error="States.TaskFailed",
            cause="Node Lambda error",
            source_region="eu-west-1",
            source_account_id="222222222222",
        )
        _process_record(record)

        event = mock_publish.call_args[0][0]
        assert event.detail_type == "ExecutionFailed"
        assert event.source_region == "eu-west-1"
        assert event.source_account_id == "222222222222"
        assert event.error_type == "States.TaskFailed"

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_primary_event_has_no_source_fields(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """Non-forwarded (primary) events should have empty source fields."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "Primary Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_sqs_record(sfn_status="RUNNING")
        _process_record(record)

        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.source_region is None
        assert execution.source_account_id is None

        event = mock_publish.call_args[0][0]
        assert event.source_region == ""
        assert event.source_account_id == ""

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_satellite_running_duplicate_updates_with_source_fields(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        """Forwarded RUNNING event that already exists falls back to update with source fields."""
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.create_execution.side_effect = ValueError("already exists")
        mock_get_exec_repo.return_value = mock_exec_repo

        mock_pipe_repo = MagicMock()
        mock_pipeline = MagicMock()
        mock_pipeline.name = "Satellite Pipeline"
        mock_pipe_repo.get.return_value = mock_pipeline
        mock_get_pipe_repo.return_value = mock_pipe_repo

        record = _make_satellite_sqs_record(
            sfn_status="RUNNING",
            source_region="eu-west-1",
            source_account_id="222222222222",
        )
        _process_record(record)

        mock_exec_repo.update_execution.assert_called_once()
        updates = mock_exec_repo.update_execution.call_args[0][2]
        assert updates["source_region"] == "eu-west-1"
        assert updates["source_account_id"] == "222222222222"


class TestFailedStepCorrections:
    """A Task whose caught failure was routed onward played back green (defect
    found on a deployed environment): the live ingest projected the named
    TaskStateExited as step.completed and the nameless TaskFailed never reached
    Playback. The terminal fill now emits the history's verdict as step.failed."""

    def _entries(self):
        return [
            {
                "step_name": "boom",
                "status": "TaskFailed",
                "epoch": 0,
                "start_time": "2026-11-08T09:08:58.000Z",
                "end_time": "2026-11-08T09:09:00.000Z",
                "source_event_id": "6",
                "previous_source_event_id": "5",
                "error_type": "NodeContractError",
                "error_message": "no source",
            },
            {
                "step_name": "ok",
                "status": "TaskSucceeded",
                "epoch": 0,
                "end_time": "2026-11-08T09:09:01.000Z",
                "source_event_id": "9",
            },
            # No evidence id: nothing honest to emit.
            {
                "step_name": "stuck",
                "status": "TaskFailed",
                "epoch": 0,
                "end_time": "2026-11-08T09:09:01.000Z",
            },
            # No end time: nothing honest to emit.
            {"step_name": "open", "status": "TaskTimedOut", "epoch": 1, "source_event_id": "40"},
            {
                "step_name": "late",
                "status": "TaskTimedOut",
                "epoch": 1,
                "end_time": "2026-11-08T09:10:00.000Z",
                "source_event_id": "41",
            },
        ]

    def test_builds_one_step_failed_per_failed_entry_with_evidence(self):
        from pipelines.workers.execution_event_processor.handler import (
            build_failed_step_corrections,
        )

        events = build_failed_step_corrections(self._entries(), "t-abc", "exec-001")
        assert [(e["step_name"], e["status"], e["redrive_epoch"]) for e in events] == [
            ("boom", "failed", 0),
            ("late", "timed_out", 1),
        ]
        boom = events[0]
        assert boom["event_type"] == "step.failed"
        assert boom["source"] == "sfn_history"
        assert boom["source_identity"] == "6"
        assert boom["execution_sequence"] == 6
        assert boom["@timestamp"] == "2026-11-08T09:09:00.000Z"
        assert boom["error_type"] == "NodeContractError"
        assert boom["error_category"] == "contract"
        assert boom["attempt"] == 0

    def test_identity_matches_the_live_ingest_for_a_fail_state(self):
        """A Fail state's live step.failed and the fill's correction must be ONE event."""
        from domain.playback_events import compute_event_id

        from pipelines.workers.execution_event_processor.handler import (
            build_failed_step_corrections,
        )

        [event] = build_failed_step_corrections(
            [
                {
                    "step_name": "Handle_n_x_Error",
                    "status": "TaskFailed",
                    "epoch": 0,
                    "end_time": "2026-11-08T09:09:00.000Z",
                    "source_event_id": "7",
                }
            ],
            "t-abc",
            "exec-001",
        )
        assert event["event_id"] == compute_event_id(
            tenant_id="t-abc",
            execution_id="exec-001",
            redrive_epoch=0,
            source="sfn_history",
            source_identity="7",
            event_type="step.failed",
        )

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_terminal_fill_sends_the_corrections(
        self, mock_get_exec_repo, mock_publish, mock_history_cls, monkeypatch
    ):
        from types import SimpleNamespace

        import infra.event_queue as eq
        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor.handler import _process_record

        sent: list[dict] = []
        monkeypatch.setattr(
            eq, "send_canonical_events", lambda events, **kw: sent.extend(events) or len(events)
        )
        repo = MagicMock()
        repo.list_step_executions.return_value = [
            SimpleNamespace(step_name="boom", status=NodeStatus.SUCCEEDED, attempt=0),
        ]
        repo.correct_step_to_failed.return_value = True
        mock_get_exec_repo.return_value = repo
        mock_history_cls.return_value.get_step_states.return_value = self._entries()[:2]
        _process_record(
            _make_sqs_record(sfn_status="FAILED", start_date=1700000000000, stop_date=1700000060000)
        )
        failed = [e for e in sent if e["event_type"] == "step.failed"]
        assert [e["step_name"] for e in failed] == ["boom"]


class TestTerminalHistoryReadIsBounded:
    """The terminal path reads only the epoch the status-change event reports.

    Re-reading the whole history on every redrive's terminal event made one
    execution with 2,447 redrives issue tens of thousands of
    GetExecutionHistory calls.
    """

    def _record_with_redrive_count(self, redrive_count):
        record = _make_sqs_record(
            sfn_status="FAILED", start_date=1700000000000, stop_date=1700000060000
        )
        body = json.loads(record["body"])
        if redrive_count is not None:
            body["detail"]["redriveCount"] = redrive_count
        record["body"] = json.dumps(body)
        return record

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_reads_history_from_the_events_redrive_epoch(
        self, mock_get_exec_repo, _mock_publish, mock_history_cls
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.list_step_executions.return_value = []
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_history_cls.return_value.get_step_states.return_value = []

        _process_record(self._record_with_redrive_count(7))

        mock_history_cls.return_value.get_step_states.assert_called_once()
        call = mock_history_cls.return_value.get_step_states.call_args
        assert call.kwargs["since_epoch"] == 7

    @patch("infra.sfn_history.SfnGetHistorySource")
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_an_event_without_a_redrive_count_reads_the_current_epoch(
        self, mock_get_exec_repo, _mock_publish, mock_history_cls
    ):
        from infra.sfn_history import LATEST_EPOCH

        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_exec_repo.list_step_executions.return_value = []
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_history_cls.return_value.get_step_states.return_value = []

        _process_record(self._record_with_redrive_count(None))

        call = mock_history_cls.return_value.get_step_states.call_args
        assert call.kwargs["since_epoch"] == LATEST_EPOCH
