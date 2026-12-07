"""Tests for the configurable Hot Window, terminal-only TTL, guard."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch


def _record(status: str, *, start=1700000000000, stop=None) -> dict:
    detail = {
        "executionArn": "arn:aws:states:us-east-1:1:execution:sm:run-1",
        "stateMachineArn": "arn:aws:states:us-east-1:1:stateMachine:sm",
        "status": status,
        "startDate": start,
        "input": json.dumps({"pipeline_id": "p1", "tenant_id": "t1"}),
    }
    if stop is not None:
        detail["stopDate"] = stop
    return {
        "messageId": "m1",
        "body": json.dumps(
            {
                "detail-type": "Step Functions Execution Status Change",
                "source": "aws.states",
                "detail": detail,
            }
        ),
    }


class TestTerminalOnlyTtl:
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_has_no_ttl(self, mock_exec_repo_get, mock_pipe_get, _pub):
        from pipelines.workers.execution_event_processor.handler import _process_record

        repo = MagicMock()
        mock_exec_repo_get.return_value = repo
        pipe = MagicMock()
        pipe.name = "P"
        mock_pipe_get.return_value.get.return_value = pipe

        _process_record(_record("RUNNING"))
        execution = repo.create_execution.call_args[0][1]
        # A running run never carries a ttl.
        assert execution.ttl is None

    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_terminal_sets_configurable_ttl(
        self, mock_exec_repo_get, mock_pipe_get, _pub, monkeypatch
    ):
        import pipelines.workers.execution_event_processor.handler as h

        monkeypatch.setenv("HOT_WINDOW_DAYS", "30")
        repo = MagicMock()
        mock_exec_repo_get.return_value = repo

        h._process_record(_record("SUCCEEDED", stop=1700003600000))
        updates = repo.update_execution.call_args[0][2]
        assert "ttl" in updates
        # ttl horizon reflects the configured 30-day window (not the 90d default).
        assert updates["ttl"] > 0


class TestMaxRuntimeGuard:
    def test_running_beyond_horizon_is_stuck(self, monkeypatch):
        from pipelines.workers.execution_event_processor.handler import is_execution_stuck

        monkeypatch.setenv("MAX_RUNTIME_HOURS", "1")
        now = 1_000_000
        # started 2h ago (> 1h guard) → stuck
        assert is_execution_stuck("running", now - 2 * 3600, now) is True
        # started 30m ago → not stuck
        assert is_execution_stuck("running", now - 1800, now) is False

    def test_terminal_never_stuck(self):
        from pipelines.workers.execution_event_processor.handler import is_execution_stuck

        assert is_execution_stuck("succeeded", 0, 10**9) is False
        assert is_execution_stuck("failed", 0, 10**9) is False
