"""Agents resume worker — re-invokes a run's runtime on ``live``.

When an interrupt is answered on a non-chat run, the resume port dispatches to
this worker, which re-invokes the run's IAM-inbound deployment on the ``live``
endpoint with the run id only. If the invoke fails after retries,
the run is ended failed with ``runtime-not-resumed``.

What matters: the invoke targets ``live`` with ``{runId}`` only, and a failed
invoke ends the run with the right reason rather than leaving it stuck.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "resume_worker"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_resume_worker_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_resume_worker_logic", None)


class TestResumeRequest:
    def test_reads_the_run_id_from_the_resume_message(self, logic) -> None:
        import json

        msg = {"body": json.dumps({"run_id": "run-1", "via": "resume-worker"})}
        assert logic.run_id_from_message(msg) == "run-1"

    def test_a_message_without_a_run_id_is_refused(self, logic) -> None:
        with pytest.raises(ValueError):
            logic.run_id_from_message({"body": "{}"})


class FakeRuntime:
    def __init__(self, *, fail=False):
        self.calls: list[dict] = []
        self._fail = fail

    def invoke_runtime(self, *, runtime_arn, runtime_session_id, run_id, qualifier):
        self.calls.append(
            {
                "runtime_arn": runtime_arn,
                "run_id": run_id,
                "qualifier": qualifier,
            }
        )
        if self._fail:
            raise RuntimeError("invoke failed")
        return {"ok": True}


class FakeRunService:
    def __init__(self):
        self.ended: list[tuple[str, str]] = []

    def end_runtime_failure(self, run_id: str, reason: str) -> None:
        self.ended.append((run_id, reason))


class TestResume:
    def test_resume_invokes_live(self, logic) -> None:
        runtime = FakeRuntime()
        runs = FakeRunService()
        outcome = logic.resume_run(
            "run-1",
            runtime=runtime,
            runs=runs,
            runtime_arn="arn:aws:...:runtime/r",
            runtime_session_id="s" * 33,
        )
        assert outcome.resumed is True
        assert runtime.calls[0]["qualifier"] == "live"
        assert runtime.calls[0]["run_id"] == "run-1"
        assert runs.ended == []

    def test_a_failed_invoke_ends_the_run_runtime_not_resumed(self, logic) -> None:
        """A resume whose runtime does not come back ends the run failed."""
        runtime = FakeRuntime(fail=True)
        runs = FakeRunService()
        outcome = logic.resume_run(
            "run-1",
            runtime=runtime,
            runs=runs,
            runtime_arn="arn:aws:...:runtime/r",
            runtime_session_id="s" * 33,
        )
        assert outcome.resumed is False
        assert runs.ended == [("run-1", "runtime-not-resumed")]


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_resume_worker_handler", None)
            sys.modules.pop("agents_resume_worker_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_each_record_logs_its_run_NFR10_10(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        import json

        monkeypatch.setattr(handler_module, "_resume_one", lambda run_id: None)
        event = {"Records": [{"messageId": "m-1", "body": json.dumps({"run_id": "run-9"})}]}
        handler_module.handler(event, lambda_context)
        assert handler_module.logger.get_current_keys()["runId"] == "run-9"

    def test_handler_resumes_each_record(self, handler_module, monkeypatch, lambda_context) -> None:
        import json

        resumed: list = []
        monkeypatch.setattr(handler_module, "_resume_one", lambda run_id: resumed.append(run_id))
        event = {"Records": [{"messageId": "m-1", "body": json.dumps({"run_id": "run-1"})}]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": []}
        assert resumed == ["run-1"]

    def test_resume_targets_the_iam_inbound_runtime_on_live(
        self, handler_module, monkeypatch
    ) -> None:
        """Non-chat runs resume on the IAM-inbound runtime's live endpoint (ISPEC)."""
        calls = []

        class _Runtime:
            def invoke_runtime(self, **kwargs):
                calls.append(kwargs)

        monkeypatch.setenv(
            "WORKFLOW_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-east-1:1:runtime/task"
        )
        monkeypatch.setenv(
            "INTERFACE_AGENT_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-east-1:1:runtime/chat"
        )
        monkeypatch.setattr(handler_module, "_runtime", lambda: _Runtime())
        # A run with no pinned stream: the Strands IAM-inbound runtime.
        monkeypatch.setattr(
            handler_module,
            "_runs",
            lambda: type("R", (), {"get": lambda self, run_id, tenant_id=None: None})(),
        )

        handler_module._resume_one("run_0123456789abcdef0123456789abcdef")

        (call,) = calls
        assert call["runtime_arn"].endswith("runtime/task")
        assert call["qualifier"] == "live"


class TestThePinnedRuntime(TestHandler):
    """A resumed run goes back to the runtime it was pinned to.

    The run row's ``stream`` names the pinned deployment's runtime and qualifier;
    before this the worker always invoked ``WORKFLOW_RUNTIME_ARN`` (the Strands
    IAM-inbound runtime), so a paused LangGraph run would have resumed on Strands.
    """

    LANGGRAPH = "arn:aws:bedrock-agentcore:us-east-1:1:runtime/langgraph"
    STRANDS = "arn:aws:bedrock-agentcore:us-east-1:1:runtime/task"
    RUN = "run_0123456789abcdef0123456789abcdef"

    # Only TestHandler's ``handler_module`` fixture is inherited; its tests are not rerun.
    test_each_record_logs_its_run_NFR10_10 = None
    test_handler_resumes_each_record = None
    test_resume_targets_the_iam_inbound_runtime_on_live = None

    def _resume(self, handler_module, monkeypatch, run):
        calls, reads = [], []

        class _Runtime:
            def invoke_runtime(self, **kwargs):
                calls.append(kwargs)

        class _Runs:
            def get(self, run_id, tenant_id=None):
                reads.append(run_id)
                return run

        monkeypatch.setenv("WORKFLOW_RUNTIME_ARN", self.STRANDS)
        monkeypatch.setattr(handler_module, "_runtime", lambda: _Runtime())
        monkeypatch.setattr(handler_module, "_runs", lambda: _Runs())
        handler_module._resume_one(self.RUN)
        assert reads == [self.RUN]
        (call,) = calls
        return call

    def test_a_langgraph_run_resumes_on_the_langgraph_runtime(
        self, handler_module, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        run = SimpleNamespace(stream={"runtimeArn": self.LANGGRAPH, "qualifier": "live"})
        call = self._resume(handler_module, monkeypatch, run)
        assert call["runtime_arn"] == self.LANGGRAPH
        assert call["qualifier"] == "live"
        assert call["run_id"] == self.RUN

    def test_the_pinned_qualifier_is_used(self, handler_module, monkeypatch) -> None:
        from types import SimpleNamespace

        run = SimpleNamespace(stream={"runtimeArn": self.LANGGRAPH, "qualifier": "canary"})
        assert self._resume(handler_module, monkeypatch, run)["qualifier"] == "canary"

    def test_a_run_with_no_pinned_stream_falls_back_to_the_task_runtime(
        self, handler_module, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        call = self._resume(handler_module, monkeypatch, SimpleNamespace(stream=None))
        assert call["runtime_arn"] == self.STRANDS and call["qualifier"] == "live"

    def test_a_run_the_lookup_cannot_find_falls_back_to_the_task_runtime(
        self, handler_module, monkeypatch
    ) -> None:
        call = self._resume(handler_module, monkeypatch, None)
        assert call["runtime_arn"] == self.STRANDS
