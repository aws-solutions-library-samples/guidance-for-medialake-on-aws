"""The node itself.

The claim worth most here is the one about FAILURE: this node must never fail the
pipeline. Cost accounting describes work that has already been billed, so a missing IAM
grant or a throttled API call turning a completed diarization into a failed execution would
be a strictly worse outcome than an absent number.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeInput

_run = h.handler.__wrapped__

ARN_A = "arn:aws:lambda:us-east-1:1:function:state-a"
EXEC_ARN = "arn:aws:states:us-east-1:1:execution:sm-name:exec-name"


class FakeS3:
    def __init__(self) -> None:
        self.writes: dict[str, Any] = {}

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://bucket/runs/e-1/nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, payload: Any) -> None:
        self.writes[uri] = payload


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "exec-name"
    execution_arn: str = EXEC_ARN
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "pipeline-usage-tracking"
    instance_id: str = "n_usage"
    step_name: str = "usage"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    s3: Any = field(default_factory=FakeS3)


def _history() -> list[dict[str, Any]]:
    return [
        {
            "id": 1,
            "previousEventId": 0,
            "type": "TaskStateEntered",
            "timestamp": 100.0,
            "stateEnteredEventDetails": {"name": "segment"},
        },
        {
            "id": 2,
            "previousEventId": 1,
            "type": "LambdaFunctionScheduled",
            "timestamp": 100.0,
            "lambdaFunctionScheduledEventDetails": {"resource": ARN_A},
        },
        {
            "id": 3,
            "previousEventId": 2,
            "type": "LambdaFunctionSucceeded",
            "timestamp": 110.0,
        },
    ]


def _install_boto3(
    monkeypatch: pytest.MonkeyPatch,
    *,
    history: list[dict[str, Any]] | None = None,
    history_error: Exception | None = None,
    config_error: Exception | None = None,
) -> dict[str, Any]:
    """A fake ``boto3`` module, since the node imports it lazily inside the handler."""
    calls: dict[str, Any] = {"history_kwargs": [], "configs": []}

    class _Sfn:
        def get_execution_history(self, **kwargs: Any) -> dict[str, Any]:
            calls["history_kwargs"].append(kwargs)
            if history_error is not None:
                raise history_error
            return {"events": history or []}

    class _Lambda:
        def get_function_configuration(self, **kwargs: Any) -> dict[str, Any]:
            calls["configs"].append(kwargs["FunctionName"])
            if config_error is not None:
                raise config_error
            return {"MemorySize": 1024, "Architectures": ["arm64"]}

    module = types.ModuleType("boto3")
    module.client = lambda name, **_: _Sfn() if name == "stepfunctions" else _Lambda()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", module)
    return calls


class TestTheHappyPath:
    def test_it_writes_the_usage_document_and_returns_a_pointer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_boto3(monkeypatch, history=_history())
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert out.data["usage"]["status"] == "complete"
        assert out.data["usage_uri"].endswith(f"usage/{h.USAGE_DOCUMENT_NAME}")
        document = ctx.s3.writes[out.data["usage_uri"]]
        assert document["status"] == "complete"
        assert [row["state"] for row in document["states"]] == ["segment"]
        assert document["num_invocations"] == 1
        assert document["total_estimated_cost"] > 0.0

    def test_the_document_says_HOW_the_numbers_were_obtained(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cost figure invites over-trust, so its provenance travels with it: the billed
        seconds are approximated from the history and the price table is one region's."""
        _install_boto3(monkeypatch, history=_history())
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data={}))
        document = ctx.s3.writes[out.data["usage_uri"]]

        assert document["billed_sec_source"] == h.usage.BILLED_SEC_SOURCE
        assert document["pricing_region"] == h.usage.PRICING_REGION
        assert document["history_truncated"] is False
        assert document["unresolved_configs"] == []

    def test_it_never_asks_for_execution_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Execution data on a diarization run carries transcript TEXT. This node needs
        event types and timestamps only, so requesting payloads would put that text in
        this Lambda's memory and logs for nothing."""
        calls = _install_boto3(monkeypatch, history=_history())

        _run(FakeCtx(), NodeInput(data={}))

        assert calls["history_kwargs"][0]["includeExecutionData"] is False

    def test_one_config_read_serves_every_attempt_of_the_same_function(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Map schedules one function many times; N reads would be N throttling risks."""
        history = _history()
        history.append(
            {
                "id": 4,
                "previousEventId": 1,
                "type": "LambdaFunctionScheduled",
                "timestamp": 100.0,
                "lambdaFunctionScheduledEventDetails": {"resource": ARN_A},
            }
        )
        history.append(
            {"id": 5, "previousEventId": 4, "type": "LambdaFunctionSucceeded", "timestamp": 104.0}
        )
        calls = _install_boto3(monkeypatch, history=history)

        _run(FakeCtx(), NodeInput(data={}))

        assert calls["configs"] == [ARN_A]

    def test_wall_time_comes_from_the_execution_not_from_summing_states(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """States overlap inside a Map, so a sum would exceed the run's real duration."""
        _install_boto3(monkeypatch, history=_history())
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data={}))

        assert ctx.s3.writes[out.data["usage_uri"]]["pipeline_wall_sec"] == 10.0


class TestItNeverFailsThePipeline:
    """Every failure path returns a successful run reporting `unavailable`."""

    def test_an_unreadable_history_reports_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The realistic case: the pipeline role has no states:GetExecutionHistory grant.
        _install_boto3(monkeypatch, history_error=RuntimeError("AccessDeniedException"))

        out = _run(FakeCtx(), NodeInput(data={}))

        assert out.data["usage"]["status"] == "unavailable"
        assert out.data["usage"]["reason"] == "history_unreadable"
        assert "AccessDenied" in out.data["usage"]["detail"]
        assert out.data["usage_key"] is None

    def test_no_execution_arn_reports_unavailable_rather_than_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A direct/manual invocation has no execution to read. That is a fact about the
        invocation, not a fault."""
        _install_boto3(monkeypatch, history=_history())

        out = _run(FakeCtx(execution_arn=""), NodeInput(data={}))

        assert out.data["usage"]["reason"] == "no_execution_arn"

    def test_a_history_with_no_lambda_attempts_reports_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_boto3(monkeypatch, history=[])

        out = _run(FakeCtx(), NodeInput(data={}))

        assert out.data["usage"]["reason"] == "no_lambda_attempts"

    def test_an_unresolvable_function_config_still_produces_a_document(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Named in `unresolved_configs` and priced conservatively, so the total is a
        LOWER BOUND with the gap stated rather than a number that looks complete."""
        _install_boto3(monkeypatch, history=_history(), config_error=RuntimeError("AccessDenied"))
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data={}))
        document = ctx.s3.writes[out.data["usage_uri"]]

        assert document["status"] == "complete"
        assert document["unresolved_configs"] == [ARN_A]
        assert document["states"][0]["config_resolved"] is False


class TestPagingIsBounded:
    def test_a_history_longer_than_the_cap_is_reported_as_truncated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rather than quietly pricing a prefix of the run as though it were the whole
        thing. This node is bookkeeping and must not spend the wall clock paging."""
        pages = {"n": 0}

        class _Sfn:
            def get_execution_history(self, **_: Any) -> dict[str, Any]:
                pages["n"] += 1
                return {"events": _history(), "nextToken": "more"}

        class _Lambda:
            def get_function_configuration(self, **_: Any) -> dict[str, Any]:
                return {"MemorySize": 512, "Architectures": ["arm64"]}

        module = types.ModuleType("boto3")
        module.client = lambda name, **_: _Sfn() if name == "stepfunctions" else _Lambda()  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "boto3", module)
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data={}))

        assert pages["n"] == h.MAX_HISTORY_PAGES
        assert ctx.s3.writes[out.data["usage_uri"]]["history_truncated"] is True
        assert out.data["usage"]["history_truncated"] is True
