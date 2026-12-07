"""Tests for GET /pipelines/{id}/executions/{execId}/nodes/{instanceId}/preview.

Execution-scoped preview delivery:

* authorization via the one decision point (``authorize('view', pipeline)``);
* execution-scope verification (cross-pipeline / cross-tenant → 404,
  tenant isolation);
* path-traversal rejection on the instance-id segment;
* short-lived signed URL for media artifacts inside the execution prefix;
* the distinct honest "unavailable" state for missing/expired artifacts;
* inline delivery for small text/structured payloads (no signed URL).

Mirrors the lightweight in-tree route-test pattern (no moto; all AWS calls
replaced with MagicMock objects).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from botocore.exceptions import ClientError
from domain.models import (
    DeploymentStatus,
    Execution,
    ExecutionStatus,
    NodeStatus,
    Pipeline,
    PipelineConfiguration,
    StepExecution,
)

from shared_utilities import register_exception_handlers

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TENANT_ID = "tenant-abc"
PIPELINE_ID = "11111111-1111-1111-1111-111111111111"
EXECUTION_ID = "22222222-2222-2222-2222-222222222222"
INSTANCE_ID = "33333333-3333-3333-3333-333333333333"
BUCKET = "test-pipeline-data"

SCOPE_PREFIX = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"
OUTPUT_KEY = f"{SCOPE_PREFIX}nodes/{INSTANCE_ID}/output.json"


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = "user-xyz"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pipeline() -> Pipeline:
    return Pipeline(
        pipeline_id=PIPELINE_ID,
        tenant_id=TENANT_ID,
        name="preview-pipeline",
        description="test",
        active=True,
        status=DeploymentStatus.DEPLOYED,
        configuration=PipelineConfiguration(),
        version_token="tok",
    )


def _make_execution(pipeline_id: str = PIPELINE_ID) -> Execution:
    return Execution(
        execution_id=EXECUTION_ID,
        tenant_id=TENANT_ID,
        pipeline_id=pipeline_id,
        pipeline_name="preview-pipeline",
        status=ExecutionStatus.SUCCEEDED,
    )


def _make_step(instance_id: str = INSTANCE_ID) -> StepExecution:
    return StepExecution(
        execution_id=EXECUTION_ID,
        tenant_id=TENANT_ID,
        step_name="generate_image",
        attempt=0,
        status=NodeStatus.SUCCEEDED,
        node_instance_id=instance_id,
    )


def _make_event(instance_id: str = INSTANCE_ID, hint: str | None = None) -> dict:
    path = f"/pipelines/{PIPELINE_ID}/executions/{EXECUTION_ID}/nodes/{instance_id}/preview"
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": {
            "pipelineId": PIPELINE_ID,
            "executionId": EXECUTION_ID,
            "instanceId": instance_id,
        },
        "queryStringParameters": {"type": hint} if hint else None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "GET",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _resolve(resolver: APIGatewayRestResolver, event: dict) -> dict:
    # Patch the module-bound name (the route imports it by value).
    with patch("pipelines.api.routes.node_preview.get_current_context", return_value=_MockCtx()):
        response = resolver.resolve(event, {})
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


def _s3_head_ok(size: int = 100):
    return {"ContentLength": size}


def _client_error(code: str):
    return ClientError({"Error": {"Code": code}}, "HeadObject")


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def preview_env(monkeypatch):
    """Fresh resolver + mocked repositories/S3 for each test."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", "test-pipelines")
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", "test-executions")
    monkeypatch.setenv("PIPELINE_DATA_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    import pipelines.api.routes.node_preview as mod

    mod._pipe_repository = None
    mod._exec_repository = None
    mod._s3_client = None

    pipe_repo = MagicMock()
    exec_repo = MagicMock()
    s3 = MagicMock()
    monkeypatch.setattr(mod, "_get_pipe_repository", lambda: pipe_repo)
    monkeypatch.setattr(mod, "_get_exec_repository", lambda: exec_repo)
    monkeypatch.setattr(mod, "_get_s3_client", lambda: s3)

    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    mod.register_node_preview_route(resolver)

    yield {"resolver": resolver, "pipe_repo": pipe_repo, "exec_repo": exec_repo, "s3": s3}

    mod._pipe_repository = None
    mod._exec_repository = None
    mod._s3_client = None


# ---------------------------------------------------------------------------
# Tests — scope + isolation
# ---------------------------------------------------------------------------


def test_unknown_pipeline_returns_404(preview_env):
    preview_env["pipe_repo"].get.return_value = None
    result = _resolve(preview_env["resolver"], _make_event())
    assert result["statusCode"] == 404


def test_cross_pipeline_execution_returns_404(preview_env):
    """An execution belonging to a different pipeline never resolves."""
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution(
        pipeline_id="99999999-9999-9999-9999-999999999999"
    )
    result = _resolve(preview_env["resolver"], _make_event())
    assert result["statusCode"] == 404


def test_tenant_scoped_lookups(preview_env):
    """Pipeline + execution reads are tenant-scoped point reads."""
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [_make_step()]
    preview_env["s3"].head_object.side_effect = _client_error("404")

    _resolve(preview_env["resolver"], _make_event())

    preview_env["pipe_repo"].get.assert_called_once_with(TENANT_ID, PIPELINE_ID)
    preview_env["exec_repo"].get_execution.assert_called_once_with(TENANT_ID, EXECUTION_ID)


def test_unknown_node_instance_returns_404(preview_env):
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [
        _make_step(instance_id="other-instance")
    ]
    result = _resolve(preview_env["resolver"], _make_event())
    assert result["statusCode"] == 404


def test_path_traversal_instance_id_rejected(preview_env):
    """Dots/slashes in the instance segment are rejected before key building."""
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    result = _resolve(preview_env["resolver"], _make_event(instance_id=".."))
    assert result["statusCode"] == 400
    preview_env["s3"].head_object.assert_not_called()


# ---------------------------------------------------------------------------
# Tests — delivery states
# ---------------------------------------------------------------------------


def _arrange_ready(preview_env, output_doc: dict, size: int = 100):
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [_make_step()]
    preview_env["s3"].head_object.return_value = _s3_head_ok(size)
    body = MagicMock()
    body.read.return_value = json.dumps(output_doc).encode()
    preview_env["s3"].get_object.return_value = {"Body": body}
    preview_env["s3"].generate_presigned_url.return_value = "https://signed.example/artifact"


def test_missing_artifact_returns_unavailable_state(preview_env):
    """Expired/missing output → distinct honest state, not an error."""
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [_make_step()]
    preview_env["s3"].head_object.side_effect = _client_error("NoSuchKey")

    result = _resolve(preview_env["resolver"], _make_event(hint="image"))
    assert result["statusCode"] == 200
    assert result["body"]["data"]["state"] == "unavailable"


def test_image_preview_returns_short_lived_signed_url(preview_env):
    in_scope_uri = f"s3://{BUCKET}/{SCOPE_PREFIX}nodes/{INSTANCE_ID}/generated.png"
    _arrange_ready(preview_env, {"image": in_scope_uri})

    result = _resolve(preview_env["resolver"], _make_event(hint="image"))
    data = result["body"]["data"]
    assert result["statusCode"] == 200
    assert data["state"] == "ready"
    assert data["url"] == "https://signed.example/artifact"
    # Short-lived TTL is threaded to the presign call and echoed to the client.
    _, kwargs = preview_env["s3"].generate_presigned_url.call_args
    assert kwargs["ExpiresIn"] == data["expiresIn"]
    assert kwargs["ExpiresIn"] <= 3600  # never long-lived


def test_audio_preview_is_served(preview_env):
    """``audio`` was absent from the preview-type set, so ?type=audio silently
    degraded to a structured summary and audio nodes previewed nothing."""
    in_scope_uri = f"s3://{BUCKET}/{SCOPE_PREFIX}nodes/{INSTANCE_ID}/stem.wav"
    _arrange_ready(preview_env, {"audio": in_scope_uri})

    result = _resolve(preview_env["resolver"], _make_event(hint="audio"))
    data = result["body"]["data"]
    assert result["statusCode"] == 200
    assert data["state"] == "ready"
    assert data["previewType"] == "audio"
    assert data["url"] == "https://signed.example/artifact"


def test_audio_hint_without_an_audio_artifact_is_unavailable(preview_env):
    """The honest absence state — never a placeholder pointing at a video."""
    in_scope_uri = f"s3://{BUCKET}/{SCOPE_PREFIX}nodes/{INSTANCE_ID}/proxy.mp4"
    _arrange_ready(preview_env, {"video": in_scope_uri})

    result = _resolve(preview_env["resolver"], _make_event(hint="audio"))
    assert result["body"]["data"]["state"] == "unavailable"
    preview_env["s3"].generate_presigned_url.assert_not_called()


def test_out_of_scope_artifact_is_never_served(preview_env):
    """A URI outside the execution prefix is ignored (no traversal)."""
    foreign_uri = f"s3://{BUCKET}/executions/{TENANT_ID}/other-pipeline/other-exec/nodes/x/a.png"
    _arrange_ready(preview_env, {"image": foreign_uri})

    result = _resolve(preview_env["resolver"], _make_event(hint="image"))
    assert result["body"]["data"]["state"] == "unavailable"
    preview_env["s3"].generate_presigned_url.assert_not_called()


def test_text_preview_streams_inline(preview_env):
    _arrange_ready(preview_env, {"summary": "The quick brown fox."})
    result = _resolve(preview_env["resolver"], _make_event(hint="text"))
    data = result["body"]["data"]
    assert data["state"] == "ready"
    assert data["text"] == "The quick brown fox."
    preview_env["s3"].generate_presigned_url.assert_not_called()


def test_structured_preview_inlines_small_output(preview_env):
    _arrange_ready(preview_env, {"labels": ["cat", "dog"], "count": 2})
    result = _resolve(preview_env["resolver"], _make_event())
    data = result["body"]["data"]
    assert data["state"] == "ready"
    assert data["previewType"] == "structured"
    assert data["output"] == {"labels": ["cat", "dog"], "count": 2}


def test_oversize_structured_output_presigns_instead_of_inline(preview_env):
    preview_env["pipe_repo"].get.return_value = _make_pipeline()
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [_make_step()]
    preview_env["s3"].head_object.return_value = _s3_head_ok(size=10 * 1024 * 1024)
    preview_env["s3"].generate_presigned_url.return_value = "https://signed.example/output"

    result = _resolve(preview_env["resolver"], _make_event())
    data = result["body"]["data"]
    assert data["state"] == "ready"
    assert data["url"] == "https://signed.example/output"
    preview_env["s3"].get_object.assert_not_called()


# ---------------------------------------------------------------------------
# Tests — pure helpers
# ---------------------------------------------------------------------------


def test_collect_scoped_artifact_keys_filters_and_classifies():
    from pipelines.api.routes.node_preview import collect_scoped_artifact_keys

    doc = {
        "img": f"s3://{BUCKET}/{SCOPE_PREFIX}a.png",
        "vid": [f"s3://{BUCKET}/{SCOPE_PREFIX}b.mp4"],
        # Audio previously had no extension list anywhere, so an audio-producing
        # node had nothing to preview at all.
        "aud": f"s3://{BUCKET}/{SCOPE_PREFIX}c.wav",
        "doc": f"s3://{BUCKET}/{SCOPE_PREFIX}d.pdf",
        "outside": f"s3://{BUCKET}/executions/other/x/y/e.png",
        "other_bucket": f"s3://another-bucket/{SCOPE_PREFIX}f.png",
        "text": "hello",
    }
    assert collect_scoped_artifact_keys(doc, BUCKET, SCOPE_PREFIX) == [
        (f"{SCOPE_PREFIX}a.png", "image"),
        (f"{SCOPE_PREFIX}b.mp4", "video"),
        (f"{SCOPE_PREFIX}c.wav", "audio"),
        # Unrecognised kinds are still collected — classified honestly as
        # "other" rather than silently dropped.
        (f"{SCOPE_PREFIX}d.pdf", "other"),
    ]


def test_first_key_of_kind_picks_the_matching_artifact():
    from pipelines.api.routes.node_preview import first_key_of_kind

    doc = {
        "thumb": f"s3://{BUCKET}/{SCOPE_PREFIX}a.png",
        "proxy": f"s3://{BUCKET}/{SCOPE_PREFIX}b.mp4",
    }
    assert first_key_of_kind(doc, BUCKET, SCOPE_PREFIX, "video") == f"{SCOPE_PREFIX}b.mp4"
    assert first_key_of_kind(doc, BUCKET, SCOPE_PREFIX, "audio") is None


def test_first_text_value_skips_uris():
    from pipelines.api.routes.node_preview import first_text_value

    assert first_text_value({"a": "s3://bucket/key", "b": {"c": "real text"}}) == "real text"
    assert first_text_value({"a": "s3://bucket/key"}) is None


def test_a_task_token_step_is_found_by_its_alias(preview_env):
    """A wait step is recorded under its alias with no instance id (no middleware runs
    it), so its preview 404'd although its output was in S3 (seen live on a test deployment)."""
    from domain.models import NodeCategory, NodeConfig

    pipeline = _make_pipeline()
    pipeline.configuration.nodes = [
        NodeConfig(
            instance_id=INSTANCE_ID,
            node_type="wait-for-async-job",
            alias="wait_embed",
            category=NodeCategory.FLOW,
            execution_pattern="task_token",
        )
    ]
    step = _make_step()
    step.node_instance_id = None
    step.step_name = "wait_embed"
    preview_env["pipe_repo"].get.return_value = pipeline
    preview_env["exec_repo"].get_execution.return_value = _make_execution()
    preview_env["exec_repo"].list_step_executions.return_value = [step]
    preview_env["s3"].head_object.side_effect = _client_error("404")
    result = _resolve(preview_env["resolver"], _make_event())
    assert result["statusCode"] == 200, result["body"]
