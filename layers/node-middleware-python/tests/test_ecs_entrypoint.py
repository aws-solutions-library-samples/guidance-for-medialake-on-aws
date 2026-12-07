"""Tests for the ECS Fargate runtime adapter (``node_middleware.ecs_entrypoint``).

The adapter's job is translation: Lambda-style event in, decorated handler
run on the main thread, Step Functions callback out. These tests pin the
three legs independently (event loading, heartbeat lifecycle, result
delivery) and then run the REAL ``@node_handler`` decorator end-to-end
through ``run()`` to prove the fake context and event reconstruction are
accepted by the production middleware, not just by stubs.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from node_middleware.ecs_entrypoint import (
    EXIT_BAD_CONTRACT,
    EXIT_NODE_FAILED,
    EXIT_OK,
    EXIT_SIGNAL_LOST,
    EcsAdapterError,
    EcsTaskContext,
    HeartbeatThread,
    TaskTelemetry,
    apply_task_telemetry,
    load_event,
    read_task_telemetry,
    resolve_handler,
    run,
)
from tests.conftest import DATA_BUCKET, INSTANCE_ID, seed_input

TASK_TOKEN = "tok-123"


class _StubSfn:
    """Records callback calls; optionally fails them."""

    def __init__(self, *, heartbeat_error: Exception | None = None) -> None:
        self.successes: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []
        self.heartbeats: int = 0
        self._heartbeat_error = heartbeat_error
        self.success_error: Exception | None = None

    def send_task_success(self, **kwargs: Any) -> None:
        if self.success_error is not None:
            raise self.success_error
        self.successes.append(kwargs)

    def send_task_failure(self, **kwargs: Any) -> None:
        self.failures.append(kwargs)

    def send_task_heartbeat(self, **kwargs: Any) -> None:
        self.heartbeats += 1
        if self._heartbeat_error is not None:
            raise self._heartbeat_error


def _client_error(code: str) -> Exception:
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": code}}, "SendTaskHeartbeat")


# ---------------------------------------------------------------------------
# load_event
# ---------------------------------------------------------------------------


class TestLoadEvent:
    def test_inline_json_wins(self):
        env = {"NODE_EVENT_JSON": json.dumps({"context": {"a": 1}})}
        assert load_event(environ=env) == {"context": {"a": 1}}

    def test_inline_invalid_json_raises(self):
        with pytest.raises(EcsAdapterError, match="not valid JSON"):
            load_event(environ={"NODE_EVENT_JSON": "{nope"})

    def test_inline_non_object_raises(self):
        with pytest.raises(EcsAdapterError, match="JSON object"):
            load_event(environ={"NODE_EVENT_JSON": "[1, 2]"})

    def test_missing_both_raises(self):
        with pytest.raises(EcsAdapterError, match="NODE_DISPATCH_URI"):
            load_event(environ={})

    def test_reads_dispatch_json_from_s3(self, s3_client):
        key = "executions/t/p/e/nodes/n1/dispatch.json"
        event = {"context": {"pipeline_id": "p"}, "taskToken": TASK_TOKEN}
        s3_client.put_object(Bucket=DATA_BUCKET, Key=key, Body=json.dumps(event))
        loaded = load_event(
            s3_client=s3_client,
            environ={"NODE_DISPATCH_URI": f"s3://{DATA_BUCKET}/{key}"},
        )
        assert loaded == event


# ---------------------------------------------------------------------------
# resolve_handler / EcsTaskContext
# ---------------------------------------------------------------------------


class TestResolveHandler:
    def test_bad_spec_raises(self):
        with pytest.raises(EcsAdapterError, match="module.function"):
            resolve_handler("nodots")

    def test_missing_module_raises(self):
        with pytest.raises(EcsAdapterError, match="Cannot import"):
            resolve_handler("definitely_not_a_module.handler")

    def test_resolves_callable(self):
        func = resolve_handler("json.dumps")
        assert func is json.dumps


class TestEcsTaskContext:
    def test_no_deadline_reports_none(self):
        ctx = EcsTaskContext()
        assert ctx.get_remaining_time_in_millis() is None

    def test_deadline_counts_down(self):
        ctx = EcsTaskContext(timeout_seconds=10)
        first = ctx.get_remaining_time_in_millis()
        assert first is not None and 0 < first <= 10_000
        time.sleep(0.01)
        second = ctx.get_remaining_time_in_millis()
        assert second is not None and second <= first

    def test_deadline_floors_at_zero(self):
        ctx = EcsTaskContext(timeout_seconds=0.001)
        time.sleep(0.01)
        assert ctx.get_remaining_time_in_millis() == 0

    def test_request_id_defaults_to_a_uuid_when_no_task_id_is_known(self):
        """Local runs / older agents keep the previous non-empty behaviour."""
        ctx = EcsTaskContext()
        assert len(ctx.aws_request_id) == 36

    def test_task_id_becomes_the_request_id(self):
        """The step row's only runtime correlation handle must be real.

        It surfaces as ``lambda_request_id``; a random UUID would satisfy the
        field's type while correlating with nothing an operator can look up.
        """
        ctx = EcsTaskContext(request_id="9f8e7d6c5b4a")
        assert ctx.aws_request_id == "9f8e7d6c5b4a"


# ---------------------------------------------------------------------------
# Task self-identification
# ---------------------------------------------------------------------------


class _FakeMetadataResponse:
    def __init__(self, body: str) -> None:
        self._body = body.encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeMetadataResponse:
        return self

    def __exit__(self, *_: Any) -> None:
        return None


def _metadata_opener(document: Any, *, calls: list[str] | None = None):
    def opener(url: str, timeout: float | None = None):  # noqa: ARG001
        if calls is not None:
            calls.append(url)
        body = document if isinstance(document, str) else json.dumps(document)
        return _FakeMetadataResponse(body)

    return opener


_TASK_ARN = "arn:aws:ecs:us-east-1:123456789012:task/ml2-dev-pipeline-nodes/abc123def456"

_METADATA_DOC = {
    "LogDriver": "awslogs",
    "LogOptions": {
        "awslogs-group": "/ml2/dev/pipeline-nodes/ecs",
        "awslogs-stream": "ml2-dev-pipe-audio-proxy/node/abc123def456",
        "awslogs-region": "us-east-1",
    },
    "Labels": {"com.amazonaws.ecs.task-arn": _TASK_ARN},
}


class TestReadTaskTelemetry:
    """The stream name is only knowable at runtime, so it is read, not built."""

    def test_reads_group_stream_and_task_id(self):
        calls: list[str] = []
        telemetry = read_task_telemetry(
            environ={"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/xyz"},
            opener=_metadata_opener(_METADATA_DOC, calls=calls),
        )
        assert telemetry.log_group == "/ml2/dev/pipeline-nodes/ecs"
        assert telemetry.log_stream == "ml2-dev-pipe-audio-proxy/node/abc123def456"
        # Task id is the last ARN segment — what the console, StopTask and the
        # awslogs stream name all key on.
        assert telemetry.task_id == "abc123def456"
        assert calls == ["http://169.254.170.2/v4/xyz"]

    def test_trailing_slash_is_normalised(self):
        calls: list[str] = []
        read_task_telemetry(
            environ={"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/xyz/"},
            opener=_metadata_opener(_METADATA_DOC, calls=calls),
        )
        assert calls == ["http://169.254.170.2/v4/xyz"]

    def test_absent_endpoint_yields_empty_without_calling_out(self):
        """Not on ECS (local run, unit test): no request is attempted."""
        calls: list[str] = []
        telemetry = read_task_telemetry(
            environ={}, opener=_metadata_opener(_METADATA_DOC, calls=calls)
        )
        assert telemetry == ("", "", "")
        assert calls == []

    @pytest.mark.parametrize(
        "document",
        [
            "not json at all",
            "[]",
            {},
            {"LogOptions": "not-a-dict", "Labels": None},
            {"LogOptions": {}, "Labels": {}},
        ],
    )
    def test_malformed_metadata_degrades_to_empty(self, document: Any):
        telemetry = read_task_telemetry(
            environ={"ECS_CONTAINER_METADATA_URI_V4": "http://x"},
            opener=_metadata_opener(document),
        )
        assert telemetry.log_stream == ""
        assert telemetry.task_id == ""

    def test_endpoint_failure_never_raises(self):
        """Telemetry enrichment must not be able to fail a node run."""

        def exploding_opener(*_: Any, **__: Any):
            raise OSError("connection refused")

        telemetry = read_task_telemetry(
            environ={"ECS_CONTAINER_METADATA_URI_V4": "http://x"},
            opener=exploding_opener,
        )
        assert telemetry == ("", "", "")


class TestApplyTaskTelemetry:
    def test_discovered_stream_is_published_for_the_middleware(self):
        """``resolve_log_location`` prefers these env vars over the context."""
        env: dict[str, str] = {}
        apply_task_telemetry(TaskTelemetry("g", "s", "t"), env)
        assert env["AWS_LAMBDA_LOG_GROUP_NAME"] == "g"
        assert env["AWS_LAMBDA_LOG_STREAM_NAME"] == "s"

    def test_task_definition_pin_wins_over_discovery(self):
        """The provisioner's pinned group is the operator's explicit choice."""
        env = {"AWS_LAMBDA_LOG_GROUP_NAME": "/pinned/group"}
        apply_task_telemetry(TaskTelemetry("discovered", "s", "t"), env)
        assert env["AWS_LAMBDA_LOG_GROUP_NAME"] == "/pinned/group"
        assert env["AWS_LAMBDA_LOG_STREAM_NAME"] == "s"

    def test_empty_values_are_not_written(self):
        """An unknown value must stay absent, not become an empty string."""
        env: dict[str, str] = {}
        apply_task_telemetry(TaskTelemetry("", "", ""), env)
        assert env == {}


# ---------------------------------------------------------------------------
# HeartbeatThread
# ---------------------------------------------------------------------------


class TestHeartbeat:
    def test_dead_token_invokes_kill_callback(self):
        sfn = _StubSfn(heartbeat_error=_client_error("TaskTimedOut"))
        killed = []
        hb = HeartbeatThread(
            task_token=TASK_TOKEN,
            sfn_client=sfn,
            interval_seconds=0.01,
            on_token_dead=lambda: killed.append(True),
        )
        hb.start()
        hb.join(timeout=2)
        assert killed == [True]
        assert sfn.heartbeats == 1  # stopped immediately after the dead token

    def test_transient_error_keeps_beating(self):
        sfn = _StubSfn(heartbeat_error=_client_error("ThrottlingException"))
        killed = []
        hb = HeartbeatThread(
            task_token=TASK_TOKEN,
            sfn_client=sfn,
            interval_seconds=0.01,
            on_token_dead=lambda: killed.append(True),
        )
        hb.start()
        time.sleep(0.1)
        hb.stop()
        hb.join(timeout=2)
        assert killed == []
        assert sfn.heartbeats >= 2  # kept retrying through the transient failure

    def test_stop_ends_thread(self):
        sfn = _StubSfn()
        hb = HeartbeatThread(task_token=TASK_TOKEN, sfn_client=sfn, interval_seconds=0.01)
        hb.start()
        time.sleep(0.05)
        hb.stop()
        hb.join(timeout=2)
        assert not hb.is_alive()
        assert sfn.heartbeats >= 1


# ---------------------------------------------------------------------------
# run() with stub handlers
# ---------------------------------------------------------------------------


def _event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {"context": {"pipeline_id": "p"}, "taskToken": TASK_TOKEN}
    event.update(overrides)
    return event


class TestTaskTokenSource:
    """The token comes from the override; the event is a fallback.

    The dispatcher strips ``taskToken`` from the persisted dispatch.json because
    it is a capability that can forge the step's outcome, so the adapter must be
    able to run from ``NODE_TASK_TOKEN`` alone.
    """

    def test_token_from_env_when_event_has_none(self):
        sfn = _StubSfn()
        event = _event()
        event.pop("taskToken")
        code = run(
            event=event,
            handler=lambda _e, _c: {"payload_uri": "s3://b/k", "status": "completed"},
            sfn_client=sfn,
            environ={"NODE_TASK_TOKEN": "tok-from-env"},
            install_sigterm_handler=False,
        )
        assert code == EXIT_OK
        assert sfn.successes[0]["taskToken"] == "tok-from-env"

    def test_env_token_wins_over_the_event(self):
        """A stale token inside a replayed dispatch.json must not be redeemed."""
        sfn = _StubSfn()
        code = run(
            event=_event(),
            handler=lambda _e, _c: {"payload_uri": "s3://b/k", "status": "completed"},
            sfn_client=sfn,
            environ={"NODE_TASK_TOKEN": "tok-current"},
            install_sigterm_handler=False,
        )
        assert code == EXIT_OK
        assert sfn.successes[0]["taskToken"] == "tok-current"

    def test_inline_event_token_still_works(self):
        """Local/inline NODE_EVENT_JSON runs need no second variable."""
        sfn = _StubSfn()
        code = run(
            event=_event(),
            handler=lambda _e, _c: {"payload_uri": "s3://b/k", "status": "completed"},
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_OK
        assert sfn.successes[0]["taskToken"] == TASK_TOKEN

    def test_no_token_anywhere_is_a_contract_error(self):
        sfn = _StubSfn()
        event = _event()
        event.pop("taskToken")
        code = run(
            event=event,
            handler=lambda _e, _c: {"payload_uri": "s3://b/k"},
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_BAD_CONTRACT
        assert sfn.successes == [] and sfn.failures == []


class TestRun:
    def test_success_delivers_output(self):
        sfn = _StubSfn()
        result = {"payload_uri": "s3://b/k", "status": "completed", "correlation_id": "c1"}
        code = run(
            event=_event(),
            handler=lambda _e, _c: result,
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_OK
        assert json.loads(sfn.successes[0]["output"]) == result
        assert sfn.successes[0]["taskToken"] == TASK_TOKEN
        assert sfn.failures == []

    def test_handler_returned_failed_status_is_still_success_callback(self):
        # The adapter forwards whatever the wrapped handler RETURNS. The
        # decorator itself now raises on a handler-declared failure (that path
        # is test_exception_class_name_becomes_sfn_error); this pins that the
        # adapter does not reinterpret a returned payload.
        sfn = _StubSfn()
        result = {"payload_uri": "s3://b/k", "status": "failed", "correlation_id": "c1"}
        code = run(
            event=_event(),
            handler=lambda _e, _c: result,
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_OK
        assert json.loads(sfn.successes[0]["output"])["status"] == "failed"

    def test_exception_class_name_becomes_sfn_error(self):
        class NodeTransientError(Exception):
            pass

        def _boom(_e: Any, _c: Any) -> None:
            raise NodeTransientError("upstream 503")

        sfn = _StubSfn()
        code = run(
            event=_event(),
            handler=_boom,
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_NODE_FAILED
        assert sfn.failures[0]["error"] == "NodeTransientError"
        assert "upstream 503" in sfn.failures[0]["cause"]
        assert sfn.successes == []

    def test_missing_task_token_is_contract_error(self):
        sfn = _StubSfn()
        code = run(
            event={"context": {}},
            handler=lambda _e, _c: {},
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_BAD_CONTRACT
        assert sfn.successes == [] and sfn.failures == []

    def test_non_dict_result_is_contract_failure(self):
        sfn = _StubSfn()
        code = run(
            event=_event(),
            handler=lambda _e, _c: "nope",
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_NODE_FAILED
        assert sfn.failures[0]["error"] == "NodeContractError"

    def test_undeliverable_success_reports_signal_lost(self):
        sfn = _StubSfn()
        sfn.success_error = _client_error("TaskTimedOut")
        code = run(
            event=_event(),
            handler=lambda _e, _c: {"payload_uri": "s3://b/k", "status": "completed"},
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_SIGNAL_LOST

    def test_error_and_cause_are_truncated(self):
        class VeryLongError(Exception):
            pass

        sfn = _StubSfn()
        code = run(
            event=_event(),
            handler=lambda _e, _c: (_ for _ in ()).throw(VeryLongError("x" * 50_000)),
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )
        assert code == EXIT_NODE_FAILED
        assert len(sfn.failures[0]["error"]) <= 256
        assert len(sfn.failures[0]["cause"]) <= 32768


# ---------------------------------------------------------------------------
# run() end-to-end through the REAL @node_handler decorator
# ---------------------------------------------------------------------------


class TestRunWithRealDecorator:
    def test_decorated_handler_end_to_end(self, s3_client, base_event, monkeypatch):
        """The production decorator accepts the adapter's event + fake context.

        Proves: event reconstruction satisfies _extract_context, the fake
        context's None remaining-time disarms the SIGALRM guard, output.json
        is written, and the decorator's return dict round-trips into
        SendTaskSuccess exactly as the task-token ResultSelector expects.
        """
        from node_middleware import NodeInput, NodeOutput, node_handler

        monkeypatch.setenv("EVENT_BUS_NAME", "")  # skip EventBridge publishing

        @node_handler
        def _handler(ctx: Any, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(data={"echo": inputs.data.get("body", "")})

        seed_input(s3_client, data={"body": "hello-ecs"})
        event = dict(base_event)
        event["taskToken"] = TASK_TOKEN

        sfn = _StubSfn()
        code = run(
            event=event,
            handler=_handler,
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )

        assert code == EXIT_OK
        output = json.loads(sfn.successes[0]["output"])
        assert output["status"] == "completed"
        assert output["payload_uri"].endswith(f"nodes/{INSTANCE_ID}/output.json")
        # The output the decorator persisted is really in S3.
        bucket_key = output["payload_uri"].replace("s3://", "").split("/", 1)
        body = json.loads(
            s3_client.get_object(Bucket=bucket_key[0], Key=bucket_key[1])["Body"].read()
        )
        assert body["data"] == {"echo": "hello-ecs"}

    def test_decorated_handler_failure_maps_contract_class(
        self, s3_client, base_event, monkeypatch
    ):
        """A raising handler surfaces its classified contract class to SFN."""
        from node_middleware import NodeInput, NodeOutput, node_handler

        monkeypatch.setenv("EVENT_BUS_NAME", "")

        @node_handler
        def _handler(ctx: Any, inputs: NodeInput) -> NodeOutput:
            raise ValueError("bad input shape")  # classifies to NodePermanentError

        seed_input(s3_client)
        event = dict(base_event)
        event["taskToken"] = TASK_TOKEN

        sfn = _StubSfn()
        code = run(
            event=event,
            handler=_handler,
            sfn_client=sfn,
            environ={},
            install_sigterm_handler=False,
        )

        assert code == EXIT_NODE_FAILED
        assert sfn.failures[0]["error"] == "NodePermanentError"
