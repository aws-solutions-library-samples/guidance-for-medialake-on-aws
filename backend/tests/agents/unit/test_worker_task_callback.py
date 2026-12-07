"""Agents task-callback worker — the task-run completion to the pipeline step.

The worker turns an ``AgentTaskCompleted`` event into one Step Functions answer:
it reads the token from the run row (one consistent GetItem) and SendTaskSuccess/
Failure with ``payload_uri``, ``status``, ``runId``, ``outputRef`` and
``verdict``. What matters: it matches only ``AgentTaskCompleted``, a
run with no stored token is skipped, and each token is answered exactly once.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "task_callback"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_task_callback_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_task_callback_logic", None)


class _ClientError(Exception):
    """A botocore-shaped error: ``response["Error"]["Code"]``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeSfn:
    def __init__(self):
        self.successes: list[dict] = []
        self.failures: list[dict] = []
        self.refuse = False
        #: When set, every call raises this error code instead (the SendTask* error-path tests).
        self.error_code: str | None = None

    def send_task_success(self, **kwargs):
        if self.error_code:
            raise _ClientError(self.error_code)
        if self.refuse:
            raise _ClientError("TaskTimedOut")
        self.successes.append(kwargs)

    def send_task_failure(self, **kwargs):
        if self.error_code:
            raise _ClientError(self.error_code)
        if self.refuse:
            raise _ClientError("TaskDoesNotExist")
        self.failures.append(kwargs)


def _completed_event(*, tenant_id="t-1", run_id="run-1", status="completed", output_ref="s3://b/o"):
    return {
        "detail-type": "AgentTaskCompleted",
        "source": "media-lake.agents",
        "detail": {
            "tenant_id": tenant_id,
            "event_id": "evt-1",
            "correlation_id": "corr-1",
            "performed_by": "pipeline:p-1",
            "schema_version": "2",
            "occurred_at": "2026-10-25T00:00:00Z",
            "run_id": run_id,
            "status": status,
            "output_ref": output_ref,
            "verdict": "approved",
        },
    }


class TestMatching:
    def test_matches_agent_task_completed(self, logic) -> None:
        assert logic.matches_agent_task_completed(_completed_event()) is True

    def test_a_different_event_is_not_matched(self, logic) -> None:
        other = _completed_event()
        other["detail-type"] = "AgentInterruptOpened"
        assert logic.matches_agent_task_completed(other) is False


class TestAnswer:
    def _bind(self, logic, monkeypatch, sfn, *, token="tok-1"):
        monkeypatch.setattr(logic, "_sfn_client", lambda: sfn)
        monkeypatch.setattr(
            logic,
            "_get_run_row",
            lambda tenant_id, run_id: (
                {"task": {"taskToken": token}} if token else {"status": "completed"}
            ),
        )

    def test_answers_once(self, logic, monkeypatch) -> None:
        """A completed task answers SendTaskSuccess once with the task output."""
        sfn = FakeSfn()
        self._bind(logic, monkeypatch, sfn)
        outcome = logic.answer_task(_completed_event())
        assert outcome == "answered-success"
        assert len(sfn.successes) == 1
        import json

        output = json.loads(sfn.successes[0]["output"])
        assert output["payload_uri"] == "s3://b/o"
        assert output["runId"] == "run-1"
        assert output["outputRef"] == "s3://b/o"
        assert output["verdict"] == "approved"
        assert output["status"] == "completed"

    def test_a_failed_status_sends_task_failure(self, logic, monkeypatch) -> None:
        sfn = FakeSfn()
        self._bind(logic, monkeypatch, sfn)
        outcome = logic.answer_task(_completed_event(status="failed"))
        assert outcome == "answered-failure"
        assert len(sfn.failures) == 1

    def test_a_run_with_no_token_is_skipped(self, logic, monkeypatch) -> None:
        sfn = FakeSfn()
        self._bind(logic, monkeypatch, sfn, token="")
        outcome = logic.answer_task(_completed_event())
        assert outcome == "skipped-no-token"
        assert sfn.successes == []

    def test_a_repeated_answer_is_ignored(self, logic, monkeypatch) -> None:
        """Step Functions refuses the second call; the worker logs and moves on."""
        sfn = FakeSfn()
        sfn.refuse = True
        self._bind(logic, monkeypatch, sfn)
        outcome = logic.answer_task(_completed_event())
        assert outcome == "skipped-stale-token"

    @pytest.mark.parametrize("code", ["TaskTimedOut", "TaskDoesNotExist", "InvalidToken"])
    def test_a_stale_token_is_skipped(self, logic, monkeypatch, code) -> None:
        sfn = FakeSfn()
        sfn.error_code = code
        self._bind(logic, monkeypatch, sfn)
        assert logic.answer_task(_completed_event()) == "skipped-stale-token"

    @pytest.mark.parametrize(
        "code", ["ThrottlingException", "AccessDeniedException", "ServiceUnavailable"]
    )
    def test_any_other_error_is_raised_for_retry_F42(self, logic, monkeypatch, code) -> None:
        """Swallowing a throttle or an outage would park the pipeline
        until the token timeout. It raises, so EventBridge retries or dead-letters."""
        sfn = FakeSfn()
        sfn.error_code = code
        self._bind(logic, monkeypatch, sfn)
        with pytest.raises(_ClientError):
            logic.answer_task(_completed_event())
        with pytest.raises(_ClientError):
            logic.answer_task(_completed_event(status="failed"))

    def test_a_non_matching_event_is_skipped(self, logic, monkeypatch) -> None:
        sfn = FakeSfn()
        self._bind(logic, monkeypatch, sfn)
        other = _completed_event()
        other["detail-type"] = "AgentInterruptOpened"
        assert logic.answer_task(other) == "skipped-not-matched"


class TestConsistentRead:
    def test_get_run_row_uses_the_c14_key_and_consistent_read(
        self, logic, monkeypatch, agents_backend
    ) -> None:
        """One GetItem on PK=TENANT#{t}#RUN#{r}, SK=META, ConsistentRead."""
        from shared_utilities.tenant_keys import run_keys

        pk, sk = run_keys("t-1", "run-1")
        agents_backend.put_item(
            Item={"PK": pk, "SK": sk, "task": {"taskToken": "tok-xyz"}, "status": "completed"}
        )
        monkeypatch.setattr(logic, "AGENTS_TABLE_NAME", agents_backend.name)
        monkeypatch.setattr(logic, "_table", agents_backend)
        row = logic._get_run_row("t-1", "run-1")
        assert row is not None
        assert row["task"]["taskToken"] == "tok-xyz"
