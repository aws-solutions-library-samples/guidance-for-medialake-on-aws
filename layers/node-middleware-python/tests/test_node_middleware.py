"""Unit tests for the upgraded ``@node_handler`` decorator.

These tests exercise the S3-URI payload protocol and the correlation / secret /
timeout behaviours. They intentionally stick to non-property tests; the
hypothesis-based correlation tests and SIGALRM timing tests live in
``test_correlation_properties.py`` and ``test_property_middleware.py``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest
from node_middleware import (
    NodeContext,
    NodeContractError,
    NodeExecutionError,
    NodeInput,
    NodeOutput,
    NodeTimeoutError,
    NodeTransientError,
    node_handler,
)

from .conftest import (
    DATA_BUCKET,
    DERIVED_BUCKET,
    EXECUTION_ID,
    INSTANCE_ID,
    PIPELINE_ID,
    PIPELINE_NAME,
    TENANT_ID,
    TRIGGERED_BY,
    seed_input,
)

# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_successful_execution_returns_completed(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"message_id": "m-123"}

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert result["correlation_id"]  # non-empty
    assert result["payload_uri"].startswith(
        f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/",
    )
    # Raw output data never appears in the SFN response.
    assert "output" not in result
    # The output.json payload is what was returned.
    output_obj = s3_client.get_object(
        Bucket=DATA_BUCKET,
        Key=f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json",
    )
    assert json.loads(output_obj["Body"].read())["data"] == {"message_id": "m-123"}


def test_handler_receives_node_context(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)
    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        captured["ctx"] = ctx
        captured["inputs"] = inputs
        return {}

    execute(base_event, lambda_context)

    ctx = captured["ctx"]
    assert isinstance(ctx, NodeContext)
    assert ctx.pipeline_id == PIPELINE_ID
    assert ctx.execution_id == EXECUTION_ID
    assert ctx.tenant_id == TENANT_ID
    assert ctx.node_id == "send-email"
    assert ctx.instance_id == INSTANCE_ID
    assert ctx.version == "1.0.0"
    assert ctx.pipeline_name == PIPELINE_NAME
    assert ctx.triggered_by == TRIGGERED_BY
    assert ctx.correlation_id
    assert ctx.data_bucket == DATA_BUCKET
    assert ctx.derived_bucket == DERIVED_BUCKET
    assert ctx.execution_prefix == (f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/")
    # Helpers are wired.
    assert ctx.s3 is not None
    assert ctx.assets is not None
    assert ctx.time is not None
    assert ctx.events is not None
    assert ctx.http is not None
    assert ctx.logger is not None

    inputs = captured["inputs"]
    assert isinstance(inputs, NodeInput)
    assert inputs.data == {"body": "hello"}


def test_event_started_run_has_no_run_starter(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """A run an event or a schedule started carries ``triggered_by == ""``."""
    seed_input(s3_client)
    base_event["context"]["triggered_by"] = ""
    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        captured["ctx"] = ctx
        return {}

    execute(base_event, lambda_context)

    assert captured["ctx"].triggered_by == ""
    assert captured["ctx"].pipeline_name == PIPELINE_NAME


def test_none_return_produces_empty_output(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> None:
        return None

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    output_obj = s3_client.get_object(
        Bucket=DATA_BUCKET,
        Key=f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json",
    )
    assert json.loads(output_obj["Body"].read())["data"] == {}


def test_context_execution_prefix_wins_over_display_pipeline_id(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """Regression: the ASL may carry the state-machine *display name* in
    ``context.pipeline_id`` while the trigger worker seeded input.json and
    expects output.json under the raw-UUID ``context.execution_prefix``.
    All S3 keys must derive from the explicit prefix, not from pipeline_id.
    """
    seed_input(s3_client)  # seeds under the canonical (uuid-based) prefix
    base_event["context"]["pipeline_id"] = f"ml2-dev-pipeline-{PIPELINE_ID}"
    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        captured["inputs"] = inputs
        return {"ok": True}

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    # The seeded input was found despite the mismatched pipeline_id.
    assert captured["inputs"].data == {"body": "hello"}
    # output.json landed under the seeded prefix (where downstream nodes look).
    output_obj = s3_client.get_object(
        Bucket=DATA_BUCKET,
        Key=f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json",
    )
    assert json.loads(output_obj["Body"].read())["data"] == {"ok": True}


def test_missing_input_json_defaults_to_empty_node_input(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """No ``input.json`` in S3 ⇒ handler sees a default ``NodeInput``."""
    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        captured["inputs"] = inputs
        return {}

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert captured["inputs"].data == {}
    assert captured["inputs"].source_instance_id == "trigger"


# ---------------------------------------------------------------------------
# NodeOutput / artifacts
# ---------------------------------------------------------------------------


def test_node_output_persists_data_metadata_and_artifacts(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(
            data={"ok": True},
            artifacts={"thumb.png": b"thumbnail-bytes"},
        )

    result = execute(base_event, lambda_context)
    assert result["status"] == "completed"

    # output.json
    output_key = (
        f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json"
    )
    body = s3_client.get_object(Bucket=DATA_BUCKET, Key=output_key)["Body"].read()
    assert json.loads(body)["data"] == {"ok": True}

    # metadata.json
    metadata_key = output_key.replace("output.json", "metadata.json")
    metadata = json.loads(
        s3_client.get_object(Bucket=DATA_BUCKET, Key=metadata_key)["Body"].read(),
    )
    assert metadata["artifact_count"] == 1
    assert metadata["artifacts"]["thumb.png"].endswith("artifacts/thumb.png")
    assert metadata["correlation_id"] == result["correlation_id"]

    # Artifact bytes
    artifact_key = (
        f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}"
        "/artifacts/thumb.png"
    )
    artifact_body = s3_client.get_object(Bucket=DATA_BUCKET, Key=artifact_key)["Body"].read()
    assert artifact_body == b"thumbnail-bytes"


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_handler_exception_raises_classified_error(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """No-swallow: an unrecognised exception re-raises as the catch-all."""
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        raise RuntimeError("something broke")

    with pytest.raises(NodeExecutionError, match="something broke"):
        execute(base_event, lambda_context)

    error_key = (
        f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/error.json"
    )
    error_body = json.loads(
        s3_client.get_object(Bucket=DATA_BUCKET, Key=error_key)["Body"].read(),
    )
    # Contract shape: {class, message, context, classified}.
    assert error_body["class"] == "NodeExecutionError"
    assert error_body["message"] == "something broke"
    assert error_body["classified"] is False
    assert error_body["context"]["original_error"] == "RuntimeError"
    # Legacy fields retained additively.
    assert error_body["class"] == "NodeExecutionError"
    assert error_body["context"]["correlation_id"]


def test_timeout_error_raises_node_timeout(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        raise TimeoutError("timed out")

    with pytest.raises(NodeTimeoutError, match="timed out"):
        execute(base_event, lambda_context)


def test_connection_error_raises_node_transient(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        raise ConnectionError("connection refused")

    with pytest.raises(NodeTransientError, match="connection refused"):
        execute(base_event, lambda_context)


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def test_missing_required_fields_raises_contract_error(lambda_context) -> None:
    """Events without the required context block fail fast before S3 reads.

    A malformed invocation broke the execution contract, so it raises
    ``NodeContractError`` class-named for SFN — the same class the JS
    middleware raises.
    """

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {}

    with pytest.raises(NodeContractError, match="Missing required context fields"):
        execute({"context": {"config": {}}}, lambda_context)


@pytest.mark.parametrize(
    "bad_context",
    [
        {},
        {"pipeline_id": "p"},
        {"pipeline_id": "p", "execution_id": "e"},
        {
            "pipeline_id": "p",
            "execution_id": "e",
            "tenant_id": "t",
            "node_id": "n",
            # missing instance_id and version
        },
    ],
)
def test_partial_missing_fields(lambda_context, bad_context) -> None:
    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {}

    with pytest.raises(NodeContractError):
        execute({"context": bad_context}, lambda_context)


# ---------------------------------------------------------------------------
# Defaults for optional fields
# ---------------------------------------------------------------------------


def test_missing_config_defaults_to_empty_dict(
    s3_client: Any,
    base_context: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)
    # Remove config from the context block.
    ctx_without_config = dict(base_context)
    ctx_without_config.pop("config", None)
    event = {"context": ctx_without_config}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"config_keys": list(ctx.config.keys())}

    result = execute(event, lambda_context)
    assert result["status"] == "completed"


# ---------------------------------------------------------------------------
# Correlation id propagation
# ---------------------------------------------------------------------------


def test_trigger_provided_correlation_id_is_preserved(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)
    base_event["context"]["correlation_id"] = "trace-abc-123"

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"seen": ctx.correlation_id}

    result = execute(base_event, lambda_context)

    assert result["correlation_id"] == "trace-abc-123"
    # The output.json preserves the id via the handler return value.
    output_body = s3_client.get_object(
        Bucket=DATA_BUCKET,
        Key=f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json",
    )["Body"].read()
    assert json.loads(output_body)["data"] == {"seen": "trace-abc-123"}


def test_missing_correlation_id_generates_fresh_uuid(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)
    base_event["context"].pop("correlation_id", None)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {}

    result = execute(base_event, lambda_context)

    # Generated UUIDv4 hex is 32 chars.
    assert isinstance(result["correlation_id"], str)
    assert len(result["correlation_id"]) == 32


# ---------------------------------------------------------------------------
# Metrics and events (best-effort, should not break execution)
# ---------------------------------------------------------------------------


def test_metrics_failure_does_not_break_execution(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"ok": True}

    with patch(
        "node_middleware.decorator._emit_metrics",
        side_effect=Exception("metrics boom"),
    ):
        result = execute(base_event, lambda_context)

    assert result["status"] == "completed"


def test_event_publish_failure_does_not_break_execution(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"ok": True}

    with patch(
        "node_middleware.decorator.EventPublisher.publish_lineage",
        side_effect=Exception("eb boom"),
    ):
        result = execute(base_event, lambda_context)

    assert result["status"] == "completed"


# ---------------------------------------------------------------------------
# routing_key → routed_to control scalar (CB-1)
# ---------------------------------------------------------------------------


def test_routing_key_present_in_response(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """Handler returning ``routing_key`` has ``routed_to`` in the SFN response."""
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={"ok": True}, routing_key="branch_video")

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert result["routed_to"] == "branch_video"


def test_routing_key_absent_response_unchanged(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """Handler NOT setting ``routing_key`` must produce a response with no ``routed_to`` key."""
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={"ok": True})

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert "routed_to" not in result


def test_routing_key_none_response_unchanged(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """Explicitly setting ``routing_key=None`` is identical to omitting it."""
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={"ok": True}, routing_key=None)

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert "routed_to" not in result


def test_routing_key_invalid_bad_chars_raises_contract_error(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """``routing_key`` with bad characters raises a non-retryable contract error."""
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={}, routing_key="Branch Video!")

    with pytest.raises(NodeContractError, match="routing_key"):
        execute(base_event, lambda_context)
    assert NodeContractError.retryable is False


def test_routing_key_invalid_too_long_raises_contract_error(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """``routing_key`` exceeding 64 characters raises a non-retryable contract error."""
    seed_input(s3_client)

    long_key = "a" * 65

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={}, routing_key=long_key)

    with pytest.raises(NodeContractError, match="routing_key"):
        execute(base_event, lambda_context)


def test_routing_key_boundary_64_chars_valid(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """A ``routing_key`` of exactly 64 characters is valid."""
    seed_input(s3_client)

    exactly_64 = "a" * 64

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data={}, routing_key=exactly_64)

    result = execute(base_event, lambda_context)

    assert result["status"] == "completed"
    assert result["routed_to"] == exactly_64
