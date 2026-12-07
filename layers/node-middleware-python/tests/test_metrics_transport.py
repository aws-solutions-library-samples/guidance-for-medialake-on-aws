"""Metric emission must reach CloudWatch on BOTH execution tiers.

EMF-on-stdout is a Lambda *platform* feature, not a CloudWatch Logs one: the
Lambda log ingestion path extracts metrics from the embedded metric format.
Under the ECS ``awslogs`` driver the identical JSON line is stored as an
ordinary log event and no metric is ever created — silently, because nothing
raises. That was verified live: every Lambda-tier node in a pipeline reported
to ``MediaLake/Nodes`` while the ecs_fargate-tier node reported nothing.

These tests pin the transport switch so a container node cannot go metric-dark
again without a test failing.
"""

from __future__ import annotations

import builtins
from typing import Any
from unittest.mock import patch

import pytest
from node_middleware.decorator import _emf_is_auto_parsed, _emit_metrics


class _RecordingCloudWatch:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def put_metric_data(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


@pytest.fixture
def cloudwatch(monkeypatch: pytest.MonkeyPatch) -> _RecordingCloudWatch:
    client = _RecordingCloudWatch()
    import boto3

    monkeypatch.setattr(boto3, "client", lambda service, *a, **k: client)
    return client


class TestTransportSelection:
    def test_lambda_runtime_is_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "ml2-dev-pipe-x")
        assert _emf_is_auto_parsed() is True

    def test_container_runtime_is_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """AWS_LAMBDA_FUNCTION_NAME is set by the Lambda runtime and nothing else."""
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        assert _emf_is_auto_parsed() is False


class TestContainerTier:
    def test_metrics_go_through_the_cloudwatch_api(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch, capsys
    ) -> None:
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        _emit_metrics("audio-proxy", "completed", 1234.5, correlation_id="corr-1")

        assert len(cloudwatch.calls) == 1
        call = cloudwatch.calls[0]
        assert call["Namespace"] == "MediaLake/Nodes"
        names = {m["MetricName"] for m in call["MetricData"]}
        assert names == {"NodeExecutionDuration", "NodeExecutionCount"}
        # No EMF line printed: it would be dead weight in the log group.
        assert capsys.readouterr().out == ""

    def test_dimensions_match_the_lambda_tier(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch
    ) -> None:
        """Dashboards and alarms must not have to know which tier ran a node."""
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        _emit_metrics("audio-proxy", "failed", 10.0)

        for metric in cloudwatch.calls[0]["MetricData"]:
            dims = {d["Name"]: d["Value"] for d in metric["Dimensions"]}
            assert dims == {"NodeId": "audio-proxy", "Status": "failed"}

    def test_correlation_id_is_not_a_dimension(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch
    ) -> None:
        """Per-invocation values as dimensions would explode cardinality."""
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        _emit_metrics("audio-proxy", "completed", 1.0, correlation_id="corr-unique")

        rendered = repr(cloudwatch.calls[0])
        assert "corr-unique" not in rendered

    def test_namespace_override_is_honoured(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch
    ) -> None:
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "Custom/Ns")
        _emit_metrics("n", "completed", 1.0)
        assert cloudwatch.calls[0]["Namespace"] == "Custom/Ns"

    def test_api_failure_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Metrics are best-effort: a throttle must not fail the node run."""
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        with patch(
            "node_middleware.decorator._put_metric_data",
            side_effect=Exception("throttled"),
        ):
            _emit_metrics("n", "completed", 1.0)  # must not raise

    def test_metrics_do_not_require_powertools(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch
    ) -> None:
        """The API transport must work in an image with no Powertools.

        This is a REGRESSION test for the first attempt at the container-tier
        metrics fix, which imported Powertools before choosing a transport. The
        node middleware's container packaging does not necessarily carry
        Powertools, so that import raised ImportError, the surrounding
        best-effort handler swallowed it, and container nodes stayed invisible
        in MediaLake/Nodes exactly as before — verified live.
        """
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        real_import = builtins.__import__

        def no_powertools(name: str, *args: Any, **kwargs: Any):
            if name.startswith("aws_lambda_powertools"):
                raise ImportError("No module named 'aws_lambda_powertools'")
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", no_powertools):
            _emit_metrics("audio-proxy", "completed", 500.0)

        assert len(cloudwatch.calls) == 1
        assert cloudwatch.calls[0]["Namespace"] == "MediaLake/Nodes"


class TestLambdaTier:
    def test_emf_is_still_printed_and_no_api_call_is_made(
        self, monkeypatch: pytest.MonkeyPatch, cloudwatch: _RecordingCloudWatch, capsys
    ) -> None:
        """The free path must stay free: no PutMetricData cost or latency."""
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "ml2-dev-pipe-x")
        _emit_metrics("s3-copy", "completed", 42.0)

        assert cloudwatch.calls == []
        printed = capsys.readouterr().out
        assert "NodeExecutionDuration" in printed
        assert "_aws" in printed  # the EMF envelope
