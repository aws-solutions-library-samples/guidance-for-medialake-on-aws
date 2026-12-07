"""Tests for the step-DLQ redrive worker + auto-redrive decision."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from domain.step_dlq import (
    AUTO_REDRIVE_COOLDOWN_SECONDS,
    MAX_AUTO_REDRIVE_COOLDOWN_SECONDS,
    MAX_AUTO_REDRIVES,
    SFN_REDRIVE_WINDOW_SECONDS,
    AutoRedriveDecision,
    Disposition,
    auto_redrive_cooldown_seconds,
    decide_auto_redrive,
)


class TestDecideAutoRedrive:
    def _decide(self, **over):
        base = {
            "disposition": Disposition.AUTO_REDRIVE,
            "redrive_count": 0,
            "seconds_since_failure": AUTO_REDRIVE_COOLDOWN_SECONDS + 1,
            "execution_age_seconds": 100.0,
        }
        base.update(over)
        return decide_auto_redrive(**base)

    def test_human_review_disposition_never_redrives(self):
        assert (
            self._decide(disposition=Disposition.HUMAN_REVIEW) == AutoRedriveDecision.HUMAN_REVIEW
        )

    def test_within_cooldown_waits(self):
        assert self._decide(seconds_since_failure=1) == AutoRedriveDecision.WAIT

    def test_cooled_down_redrives(self):
        assert self._decide() == AutoRedriveDecision.REDRIVE

    def test_exhausted_attempts_to_human_review(self):
        assert self._decide(redrive_count=MAX_AUTO_REDRIVES) == AutoRedriveDecision.HUMAN_REVIEW

    def test_outside_redrive_window_to_human_review(self):
        assert (
            self._decide(execution_age_seconds=SFN_REDRIVE_WINDOW_SECONDS + 1)
            == AutoRedriveDecision.HUMAN_REVIEW
        )


def _sqs_record(
    disposition: str, *, receive_count: int = 1, execution_id: str = "ex-1", failed_at: str = ""
):
    body = {
        "tenant_id": "t1",
        "pipeline_id": "pl-1",
        "execution_id": execution_id,
        "step_name": "s",
        "error_class": "throttled" if disposition == "auto_redrive" else "contract",
        "error_type": "NodeThrottledError"
        if disposition == "auto_redrive"
        else "NodeContractError",
        "disposition": disposition,
        "attempt": 0,
        "failed_at": failed_at,
    }
    return {
        "messageId": f"m-{execution_id}",
        "body": json.dumps(body),
        "attributes": {"ApproximateReceiveCount": str(receive_count)},
    }


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _described(
    *,
    status: str = "FAILED",
    redrive_count: int = 0,
    stopped_seconds_ago: float = 10_000.0,
    started_seconds_ago: float = 20_000.0,
    with_start: bool = True,
):
    """A ``DescribeExecution`` response as boto3 returns it (datetimes)."""
    now = datetime.now(UTC)
    out = {
        "executionArn": "arn:sfn:exec",
        "status": status,
        "redriveCount": redrive_count,
        "stopDate": now - timedelta(seconds=stopped_seconds_ago),
    }
    if with_start:
        out["startDate"] = now - timedelta(seconds=started_seconds_ago)
    return out


def _fake_sfn(**described):
    sfn = MagicMock()
    sfn.describe_execution.return_value = _described(**described)
    return sfn


def _recent_exec():
    return MagicMock(execution_arn="arn:sfn:exec", start_time=_now_iso())


class TestRedriveWorker:
    def _handler(self):
        import importlib

        return importlib.import_module("pipelines.workers.step_dlq_redrive.handler")

    def test_auto_redrive_calls_redrive_execution(self):
        mod = self._handler()
        fake_sfn = _fake_sfn()
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_emit_pipeline_redrive_metric") as per_pipeline,
        ):
            out = mod.handler({"Records": [rec]}, None)
        fake_sfn.describe_execution.assert_called_once_with(executionArn="arn:sfn:exec")
        fake_sfn.redrive_execution.assert_called_once_with(executionArn="arn:sfn:exec")
        per_pipeline.assert_called_once_with("pl-1")
        assert out["batchItemFailures"] == []

    def test_wait_reports_batch_item_failure(self):
        mod = self._handler()
        # The execution failed just now → within cooldown → WAIT → redeliver.
        fake_sfn = _fake_sfn(stopped_seconds_ago=1)
        rec = _sqs_record("auto_redrive", failed_at=_now_iso())
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        fake_sfn.redrive_execution.assert_not_called()

    def test_human_review_marks_step_and_acks(self):
        mod = self._handler()
        with (
            patch.object(mod, "_get_execution", return_value=MagicMock(start_time="")),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [_sqs_record("human_review")]}, None)
        mark.assert_called_once()
        assert out["batchItemFailures"] == []

    def test_exhausted_auto_redrive_goes_to_human_review(self):
        mod = self._handler()
        fake_sfn = _fake_sfn(redrive_count=MAX_AUTO_REDRIVES)
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        fake_sfn.redrive_execution.assert_not_called()
        mark.assert_called_once()
        assert out["batchItemFailures"] == []


class TestRedriveCapHoldsAcrossNewMessages:
    """The 2026-11 loop: every redrive that failed again dead-lettered NEW
    messages (receive count 1), so a receive-count cap never tripped and one
    execution was redriven 2,447 times. The cap is the execution's own count."""

    def _handler(self):
        import importlib

        return importlib.import_module("pipelines.workers.step_dlq_redrive.handler")

    def test_a_fresh_message_for_an_exhausted_execution_does_not_redrive(self):
        mod = self._handler()
        fake_sfn = _fake_sfn(redrive_count=2447)
        rec = _sqs_record("auto_redrive", receive_count=1, failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        fake_sfn.redrive_execution.assert_not_called()
        mark.assert_called_once()
        assert out["batchItemFailures"] == []

    def test_an_execution_is_redriven_at_most_max_times_in_total(self):
        """Replay the loop: each redrive fails again and produces two new
        receive-count-1 messages. Redrives stop at the cap."""
        mod = self._handler()
        state = {"redrive_count": 0}

        def describe(**_kwargs):
            # Long cooled down, so only the cap can stop the loop.
            return _described(redrive_count=state["redrive_count"])

        def redrive(**_kwargs):
            state["redrive_count"] += 1

        fake_sfn = MagicMock()
        fake_sfn.describe_execution.side_effect = describe
        fake_sfn.redrive_execution.side_effect = redrive

        queue = [_sqs_record("auto_redrive", receive_count=1, execution_id="ex-1")] * 2
        handled = 0
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
            patch.object(mod, "_emit_pipeline_redrive_metric"),
        ):
            while queue and handled < 50:
                record = queue.pop(0)
                before = state["redrive_count"]
                out = mod.handler({"Records": [record]}, None)
                assert out["batchItemFailures"] == []
                handled += 1
                if state["redrive_count"] > before:
                    # The redriven run failed again: the producer dead-letters
                    # two brand-new messages for the same execution.
                    queue += [_sqs_record("auto_redrive", receive_count=1)] * 2
        assert state["redrive_count"] == MAX_AUTO_REDRIVES
        assert fake_sfn.redrive_execution.call_count == MAX_AUTO_REDRIVES
        assert not queue
        assert mark.call_count == handled - MAX_AUTO_REDRIVES


class TestRedriveBackoff:
    def _handler(self):
        import importlib

        return importlib.import_module("pipelines.workers.step_dlq_redrive.handler")

    def test_cooldown_doubles_per_redrive_and_is_capped(self):
        base = AUTO_REDRIVE_COOLDOWN_SECONDS
        assert auto_redrive_cooldown_seconds(0) == base
        assert auto_redrive_cooldown_seconds(1) == base * 2
        assert auto_redrive_cooldown_seconds(2) == base * 4
        assert auto_redrive_cooldown_seconds(100) == MAX_AUTO_REDRIVE_COOLDOWN_SECONDS
        assert auto_redrive_cooldown_seconds(-1) == base

    @pytest.mark.parametrize("redrive_count", [0, 1, 2])
    def test_decision_waits_for_the_backed_off_cooldown(self, redrive_count):
        cooldown = auto_redrive_cooldown_seconds(redrive_count)
        common = {
            "disposition": Disposition.AUTO_REDRIVE,
            "redrive_count": redrive_count,
            "execution_age_seconds": 100.0,
        }
        assert (
            decide_auto_redrive(seconds_since_failure=cooldown - 1, **common)
            == AutoRedriveDecision.WAIT
        )
        assert (
            decide_auto_redrive(seconds_since_failure=cooldown, **common)
            == AutoRedriveDecision.REDRIVE
        )

    def test_a_fast_failing_redrive_restarts_the_cooldown(self):
        """The message's failed_at is the FIRST failure (hours ago); the redrive
        failed again 45 ms ago. The cooldown runs from the latest stopDate."""
        mod = self._handler()
        fake_sfn = _fake_sfn(redrive_count=1, stopped_seconds_ago=0.05)
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        fake_sfn.redrive_execution.assert_not_called()

    def test_second_redrive_waits_longer_than_the_first(self):
        mod = self._handler()
        # 200 s after the latest failure: past the first cooldown (120 s) but
        # inside the second (240 s).
        fake_sfn = _fake_sfn(redrive_count=1, stopped_seconds_ago=200)
        rec = _sqs_record("auto_redrive")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        fake_sfn.redrive_execution.assert_not_called()

    @pytest.mark.parametrize("status", ["RUNNING", "PENDING_REDRIVE"])
    def test_a_running_execution_is_redelivered_not_redriven(self, status):
        mod = self._handler()
        fake_sfn = _fake_sfn(status=status)
        rec = _sqs_record("auto_redrive")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        fake_sfn.redrive_execution.assert_not_called()
        mark.assert_not_called()

    def test_a_succeeded_execution_is_acked_without_action(self):
        mod = self._handler()
        fake_sfn = _fake_sfn(status="SUCCEEDED", redrive_count=1)
        rec = _sqs_record("auto_redrive")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == []
        fake_sfn.redrive_execution.assert_not_called()
        mark.assert_not_called()


class TestRedriveWorkerFailsClosed:
    """Transient failures must redeliver, never ack-and-drop."""

    def _handler(self):
        import importlib

        return importlib.import_module("pipelines.workers.step_dlq_redrive.handler")

    def _client_error(self, code: str, op: str = "RedriveExecution") -> ClientError:
        return ClientError({"Error": {"Code": code, "Message": code}}, op)

    def test_dynamodb_read_error_redelivers_instead_of_human_review(self):
        """A throttled execution read must NOT reclassify the message as human review."""
        mod = self._handler()
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=MagicMock()) as sfn,
            patch.object(
                mod,
                "_get_execution",
                side_effect=self._client_error("ProvisionedThroughputExceededException", "Query"),
            ),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        mark.assert_not_called()
        sfn.return_value.redrive_execution.assert_not_called()

    def test_unknown_start_time_waits_rather_than_expiring(self):
        """Unparsable start_time must not read as '56 years old' → human review."""
        mod = self._handler()
        fake_exec = MagicMock(execution_arn="arn:sfn:exec", start_time="")
        fake_sfn = _fake_sfn(with_start=False)
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=fake_exec),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        mark.assert_not_called()
        fake_sfn.redrive_execution.assert_not_called()

    def test_missing_execution_row_marks_human_review_durably(self):
        """Execution genuinely absent → durable marker, not a silent ack."""
        mod = self._handler()
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=MagicMock()),
            patch.object(mod, "_get_execution", return_value=None),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        mark.assert_called_once()
        assert out["batchItemFailures"] == []

    def test_describe_throttle_redelivers(self):
        mod = self._handler()
        fake_sfn = MagicMock()
        fake_sfn.describe_execution.side_effect = self._client_error(
            "ThrottlingException", "DescribeExecution"
        )
        rec = _sqs_record("auto_redrive")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        mark.assert_not_called()
        fake_sfn.redrive_execution.assert_not_called()

    def test_describe_execution_gone_marks_human_review(self):
        mod = self._handler()
        fake_sfn = MagicMock()
        fake_sfn.describe_execution.side_effect = self._client_error(
            "ExecutionDoesNotExist", "DescribeExecution"
        )
        rec = _sqs_record("auto_redrive")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == []
        mark.assert_called_once()
        fake_sfn.redrive_execution.assert_not_called()

    @pytest.mark.parametrize(
        "code", ["ThrottlingException", "ExecutionLimitExceeded", "AccessDeniedException"]
    )
    def test_transient_redrive_error_redelivers(self, code):
        mod = self._handler()
        fake_sfn = _fake_sfn()
        fake_sfn.redrive_execution.side_effect = self._client_error(code)
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
        mark.assert_not_called()

    @pytest.mark.parametrize("code", ["ExecutionNotRedrivable", "ExecutionDoesNotExist"])
    def test_definitive_redrive_error_marks_human_review_and_acks(self, code):
        mod = self._handler()
        fake_sfn = _fake_sfn()
        fake_sfn.redrive_execution.side_effect = self._client_error(code)
        rec = _sqs_record("auto_redrive", failed_at="2000-01-01T00:00:00Z")
        with (
            patch.object(mod, "_sfn_client", return_value=fake_sfn),
            patch.object(mod, "_get_execution", return_value=_recent_exec()),
            patch.object(mod, "_mark_human_review") as mark,
        ):
            out = mod.handler({"Records": [rec]}, None)
        mark.assert_called_once()
        assert out["batchItemFailures"] == []

    def test_human_review_marker_write_failure_redelivers(self):
        """The marker is the only durable trace — a failed write must redeliver."""
        mod = self._handler()
        repo = MagicMock()
        repo.set_step_dead_letter.side_effect = self._client_error(
            "ProvisionedThroughputExceededException", "UpdateItem"
        )
        fake_repo_cls = MagicMock(return_value=repo)
        rec = _sqs_record("human_review")
        with (
            patch.object(mod, "_get_execution", return_value=MagicMock(start_time="")),
            patch.dict(
                "sys.modules",
                {"infra.repositories": MagicMock(ExecutionRepository=fake_repo_cls)},
            ),
        ):
            out = mod.handler({"Records": [rec]}, None)
        assert out["batchItemFailures"] == [{"itemIdentifier": rec["messageId"]}]
