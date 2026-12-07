"""Every log line a run emits carries its identity, and failures are metered by class.

Before this, only ``ctx.logger`` lines carried ``node_run_id``. A node's module logger
(``logging.getLogger(__name__)``, used by 224 handler modules) wrote plain text with no
identity, so the per-step log reader — which filters on ``node_run_id`` — never showed
those lines although they were in the log group.
"""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest
from medialake_node_core import log_context
from node_middleware import NodeContext, NodeInput, NodePermanentError, node_handler
from node_middleware.decorator import FAILURE_METRIC, _emit_metrics

from .conftest import INSTANCE_ID, seed_input


@pytest.fixture()
def captured_root():
    """A plain stream handler on root, as the Lambda runtime installs one."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(handler)
    before = root.level
    root.setLevel(logging.INFO)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(before)


def _json_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    out = []
    for line in stream.getvalue().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


class TestModuleLoggersCarryTheRunIdentity:
    def test_a_handlers_module_logger_line_has_node_run_id(
        self, s3_client, base_event, lambda_context, captured_root
    ) -> None:
        seed_input(s3_client)
        node_log = logging.getLogger("extensions.nodes.example.handler")
        seen: dict[str, str] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["node_run_id"] = ctx.node_run_id
            node_log.info("PROBE_LINE frames=%d", 12)
            return {}

        execute(base_event, lambda_context)

        [line] = [
            line
            for line in _json_lines(captured_root)
            if line.get("message") == "PROBE_LINE frames=12"
        ]
        assert line["node_run_id"] == seen["node_run_id"]
        assert line["instance_id"] == INSTANCE_ID
        assert line["service"] == base_event["context"]["node_id"]
        assert line["level"] == "INFO"
        assert line["logger"] == "extensions.nodes.example.handler"

    def test_extra_fields_ride_the_json_line(
        self, s3_client, base_event, lambda_context, captured_root
    ) -> None:
        seed_input(s3_client)
        node_log = logging.getLogger("extensions.nodes.example.handler")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            node_log.info("EXTRA_PROBE", extra={"shot_count": 7})
            return {}

        execute(base_event, lambda_context)
        [line] = [
            line for line in _json_lines(captured_root) if line.get("message") == "EXTRA_PROBE"
        ]
        assert line["shot_count"] == 7

    def test_identity_does_not_leak_past_the_invocation(
        self, s3_client, base_event, lambda_context, captured_root
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)
        assert log_context.current_identity() == {}
        logging.getLogger("after.invocation").warning("AFTER_PROBE")
        [line] = [
            line for line in _json_lines(captured_root) if line.get("message") == "AFTER_PROBE"
        ]
        assert "node_run_id" not in line

    def test_a_caller_set_field_wins_over_the_bound_identity(self, captured_root) -> None:
        log_context.install_json_logging()
        with log_context.bind_run_identity(node_id="bound"):
            logging.getLogger("x").warning("OVERRIDE_PROBE", extra={"node_id": "explicit"})
        [line] = [
            line for line in _json_lines(captured_root) if line.get("message") == "OVERRIDE_PROBE"
        ]
        assert line["node_id"] == "explicit"

    def test_exceptions_are_rendered_on_the_line(self, captured_root) -> None:
        log_context.install_json_logging()
        try:
            raise RuntimeError("kaboom")
        except RuntimeError:
            logging.getLogger("x").exception("EXC_PROBE")
        [line] = [line for line in _json_lines(captured_root) if line.get("message") == "EXC_PROBE"]
        assert line["exception_name"] == "RuntimeError"
        assert "kaboom" in line["exception"]


class _RecordingCloudWatch:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def put_metric_data(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class TestFailureMetric:
    def test_api_transport_adds_one_failure_datum(self, monkeypatch) -> None:
        cloudwatch = _RecordingCloudWatch()
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        monkeypatch.setattr("boto3.client", lambda *_a, **_k: cloudwatch)

        _emit_metrics("audio-proxy", "failed", 10.0, error_class="NodeThrottledError")

        data = cloudwatch.calls[0]["MetricData"]
        failure = [m for m in data if m["MetricName"] == FAILURE_METRIC]
        assert len(failure) == 1
        dims = {d["Name"]: d["Value"] for d in failure[0]["Dimensions"]}
        assert dims == {"NodeId": "audio-proxy", "ErrorClass": "NodeThrottledError"}
        # The execution metrics keep their {NodeId, Status} identity.
        for metric in data:
            if metric["MetricName"] != FAILURE_METRIC:
                assert {d["Name"] for d in metric["Dimensions"]} == {"NodeId", "Status"}

    def test_no_failure_datum_on_success(self, monkeypatch) -> None:
        cloudwatch = _RecordingCloudWatch()
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        monkeypatch.setattr("boto3.client", lambda *_a, **_k: cloudwatch)

        _emit_metrics("audio-proxy", "completed", 10.0)
        names = {m["MetricName"] for m in cloudwatch.calls[0]["MetricData"]}
        assert FAILURE_METRIC not in names

    def test_emf_transport_prints_a_failure_document(self, monkeypatch, capsys) -> None:
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "fn")
        _emit_metrics("audio-proxy", "failed", 10.0, error_class="NodeExecutionError")
        docs = [
            json.loads(line)
            for line in capsys.readouterr().out.splitlines()
            if line.startswith("{")
        ]
        [failure] = [d for d in docs if FAILURE_METRIC in d]
        assert failure["ErrorClass"] == "NodeExecutionError"
        assert failure["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["NodeId", "ErrorClass"]]

    def test_a_failed_run_emits_its_class(
        self, s3_client, base_event, lambda_context, monkeypatch
    ) -> None:
        seed_input(s3_client)
        emitted: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "node_middleware.decorator._emit_metrics",
            lambda *a, **k: emitted.append({"args": a, **k}),
        )

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("bad")

        with pytest.raises(NodePermanentError):
            execute(base_event, lambda_context)
        assert emitted[0]["error_class"] == "NodePermanentError"


def test_identity_reaches_thread_pool_workers(captured_root) -> None:
    """Nodes fan out with ThreadPoolExecutor, whose workers inherit no contextvars."""
    from concurrent.futures import ThreadPoolExecutor

    log_context.install_json_logging()
    worker_log = logging.getLogger("extensions.nodes.example.worker")
    with log_context.bind_run_identity(node_run_id="run-threaded"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(worker_log.info, "WORKER_PROBE").result()
    [line] = [line for line in _json_lines(captured_root) if line.get("message") == "WORKER_PROBE"]
    assert line["node_run_id"] == "run-threaded"
    assert log_context.current_identity() == {}
