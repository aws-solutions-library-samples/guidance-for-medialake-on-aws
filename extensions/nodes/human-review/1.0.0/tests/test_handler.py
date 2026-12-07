"""Unit tests for the human-review pipeline node.

Covers the node→Reviews-API contract:

* success: 201 {reviewId} surfaced on step output;
* tenant binding: tenant identity NEVER rides the request body (header only);
* retry idempotency: 409 DUPLICATE_REVIEW with a matching stored token is
  success; a non-matching token is a hard failure;
* create-failure (non-2xx) raises → the SFN task fails;
* the workflow-execution context (workflowExecutionId, pipelineId, stepToken)
  is carried in the body;
* waitForCompletion / config validation edges.

The node NEVER imports Review Service code — it speaks only the HTTP
contract, so these tests fake the middleware HTTP client.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler
from medialake_node_core.errors import (
    NodeContractError,
    NodeExecutionError,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeHttpResponse:
    """Minimal HttpResponse stand-in (status_code + json body)."""

    status_code: int = 201
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


@dataclass
class FakeHttpClient:
    """Captures POST calls (endpoint + json body + headers) and returns a canned response."""

    response: FakeHttpResponse = field(
        default_factory=lambda: FakeHttpResponse(201, {"data": {"reviewId": "rev_abc123"}})
    )
    post_calls: list = field(default_factory=list)

    def post(self, endpoint: str, json: dict | None = None, **kwargs: Any) -> FakeHttpResponse:  # noqa: A002
        self.post_calls.append({"endpoint": endpoint, "json": json, **kwargs})
        return self.response


@dataclass
class FakeTimeHelpers:
    """Deterministic clock for dueAt derivation."""

    fixed: datetime = field(default_factory=lambda: datetime(2026, 7, 22, 12, 0, 0, tzinfo=UTC))

    def now_utc(self) -> datetime:
        return self.fixed


@dataclass
class FakeNodeContext:
    """Fake NodeContext for testing."""

    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "human-review"
    instance_id: str = "n_review"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-42"
    task_token: str = "task-token-xyz"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    """Fake NodeInput for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _service_url(monkeypatch):
    from medialake_node_core import service_urls

    monkeypatch.setenv("REVIEW_SERVICE_URL", "https://reviews.test")
    monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def make_ctx(
    config: dict,
    http: FakeHttpClient | None = None,
    task_token: str = "task-token-xyz",
) -> FakeNodeContext:
    return FakeNodeContext(
        http=http or FakeHttpClient(),
        time=FakeTimeHelpers(),
        config=config,
        task_token=task_token,
        logger=MagicMock(),
    )


def make_inputs(data: dict | None = None) -> FakeNodeInput:
    return FakeNodeInput(data=data or {"asset_id": "asset-aaa"})


def _base_config(**extra: Any) -> dict:
    cfg = {"reviewType": "content-moderation"}
    cfg.update(extra)
    return cfg


# ---------------------------------------------------------------------------
# Success contract — 201 {reviewId}
# ---------------------------------------------------------------------------


class TestSuccessContract:
    def test_posts_to_reviews_endpoint(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config())
        ctx.http = http
        handler.__wrapped__(ctx, make_inputs())
        assert len(http.post_calls) == 1
        assert http.post_calls[0]["endpoint"] == "https://reviews.test/v1/reviews"

    def test_endpoint_carries_the_v1_stage(self, monkeypatch):
        # The env var is a stage-less API Gateway origin. Without /v1 the path's first
        # segment is read as the stage, and API Gateway answers 403 before any auth runs.
        monkeypatch.setenv(
            "REVIEW_SERVICE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/"
        )
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(), http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert (
            http.post_calls[0]["endpoint"]
            == "https://abc123.execute-api.us-east-1.amazonaws.com/v1/reviews"
        )

    def test_surfaces_review_id_on_output(self):
        http = FakeHttpClient(FakeHttpResponse(201, {"data": {"reviewId": "rev_zzz999"}}))
        ctx = make_ctx(_base_config(), http=http)
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["review_id"] == "rev_zzz999"
        assert result.data["workflow_execution_id"] == "exec-ghi789"
        assert result.data["wait_for_completion"] is True

    def test_body_carries_workflow_execution_context(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(), http=http)
        handler.__wrapped__(ctx, make_inputs())
        body = http.post_calls[0]["json"]
        assert body["workflowExecutionId"] == "exec-ghi789"
        assert body["pipelineId"] == "pipe-def456"
        assert body["stepToken"] == "task-token-xyz"
        assert body["typeId"] == "content-moderation"

    def test_config_fields_mapped_into_body(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            _base_config(
                title="Moderate this",
                queueId="moderation",
                priority="high",
                instructions="Check for policy violations",
                timeoutAction="auto_reject",
                assignees=["u1", "u2"],
            ),
            http=http,
        )
        handler.__wrapped__(ctx, make_inputs())
        body = http.post_calls[0]["json"]
        assert body["title"] == "Moderate this"
        assert body["queueId"] == "moderation"
        assert body["priority"] == "high"
        assert body["instructions"] == "Check for policy violations"
        assert body["timeoutAction"] == "auto_reject"
        assert body["assignees"] == ["u1", "u2"]

    def test_with_only_a_queue_the_review_waits_unassigned(self):
        http = FakeHttpClient()
        handler.__wrapped__(make_ctx(_base_config(queueId="moderation"), http=http), make_inputs())
        body = http.post_calls[0]["json"]
        assert body["queueId"] == "moderation" and "assignees" not in body

    def test_with_no_queue_the_service_picks_the_types_default(self):
        http = FakeHttpClient()
        handler.__wrapped__(make_ctx(_base_config(), http=http), make_inputs())
        assert "queueId" not in http.post_calls[0]["json"]

    def test_a_team_left_in_a_1_2_0_config_is_not_sent(self):
        """The API refuses the removed fields; a stale config must not fail every run."""
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(assignmentType="team", teamId="moderators"), http=http)
        handler.__wrapped__(ctx, make_inputs())
        body = http.post_calls[0]["json"]
        assert "teamId" not in body and "assignmentType" not in body

    def test_timeout_hours_derives_due_at(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(timeoutHours=24), http=http)
        handler.__wrapped__(ctx, make_inputs())
        body = http.post_calls[0]["json"]
        expected = (datetime(2026, 7, 22, 12, 0, 0, tzinfo=UTC) + timedelta(hours=24)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        assert body["dueAt"] == expected

    def test_explicit_due_at_wins_over_timeout_hours(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(timeoutHours=24, dueAt="2026-08-01T00:00:00Z"), http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert http.post_calls[0]["json"]["dueAt"] == "2026-08-01T00:00:00Z"

    def test_assets_from_config_win(self):
        http = FakeHttpClient()
        cfg_assets = [{"assetId": "asset-cfg", "role": "primary"}]
        ctx = make_ctx(_base_config(assets=cfg_assets), http=http)
        handler.__wrapped__(ctx, make_inputs(data={"asset_id": "asset-from-input"}))
        assert http.post_calls[0]["json"]["assets"] == cfg_assets

    def test_assets_fallback_to_input_asset_id(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(), http=http)
        handler.__wrapped__(ctx, make_inputs(data={"detail": {"asset_id": "asset-detail"}}))
        assert http.post_calls[0]["json"]["assets"] == [
            {"assetId": "asset-detail", "role": "primary"}
        ]


# ---------------------------------------------------------------------------
# Tenant binding — tenant NEVER in the body
# ---------------------------------------------------------------------------


class TestTenantBinding:
    def test_tenant_never_in_body(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(), http=http)
        handler.__wrapped__(ctx, make_inputs())
        serialized = json.dumps(http.post_calls[0]["json"])
        assert "t-abc123" not in serialized
        assert "tenant" not in serialized.lower()

    def test_tenant_binding_survives_forged_config(self):
        """A tenantId placed in config must not leak into the request body."""
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(tenantId="t-attacker"), http=http)
        handler.__wrapped__(ctx, make_inputs())
        body = http.post_calls[0]["json"]
        assert "tenantId" not in body
        assert "tenant_id" not in body


# ---------------------------------------------------------------------------
# Retry idempotency — 409 DUPLICATE_REVIEW token comparison
# ---------------------------------------------------------------------------


def _duplicate_response(stored_tokens: list[str], review_ids: list[str]) -> FakeHttpResponse:
    return FakeHttpResponse(
        409,
        {
            "error": {
                "code": "DUPLICATE_REVIEW",
                "message": "A review already exists for this workflow execution",
                "details": {
                    "reviewIds": review_ids,
                    "workflowExecutionId": "exec-ghi789",
                    "stepTokens": stored_tokens,
                },
            }
        },
    )


class TestRetryIdempotency:
    def test_matching_token_is_success(self):
        """409 with stored token == sent token → idempotent re-drive success."""
        http = FakeHttpClient(
            _duplicate_response(stored_tokens=["task-token-xyz"], review_ids=["rev_existing"])
        )
        ctx = make_ctx(_base_config(), http=http, task_token="task-token-xyz")
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["review_id"] == "rev_existing"

    def test_non_matching_token_is_hard_failure(self):
        """409 with a different stored token → genuine duplicate → raise."""
        http = FakeHttpClient(
            _duplicate_response(stored_tokens=["some-other-token"], review_ids=["rev_other"])
        )
        ctx = make_ctx(_base_config(), http=http, task_token="task-token-xyz")
        with pytest.raises(NodePermanentError, match="DUPLICATE"):
            handler.__wrapped__(ctx, make_inputs())

    def test_duplicate_without_stored_token_is_failure(self):
        http = FakeHttpClient(_duplicate_response(stored_tokens=[], review_ids=["rev_x"]))
        ctx = make_ctx(_base_config(), http=http, task_token="task-token-xyz")
        with pytest.raises(NodePermanentError):
            handler.__wrapped__(ctx, make_inputs())

    def test_other_409_code_raises(self):
        http = FakeHttpClient(
            FakeHttpResponse(409, {"error": {"code": "REVIEW_ALREADY_DECIDED", "message": "x"}})
        )
        ctx = make_ctx(_base_config(), http=http)
        # Unnamed 409s (an optimistic-concurrency conflict) are retried, unclassified.
        with pytest.raises(NodeExecutionError, match="409"):
            handler.__wrapped__(ctx, make_inputs())


# ---------------------------------------------------------------------------
# Create-failure → raise (fails the SFN task)
# ---------------------------------------------------------------------------


class TestCreateFailure:
    def test_500_is_transient(self):
        http = FakeHttpClient(FakeHttpResponse(500, {"error": {"message": "boom"}}))
        ctx = make_ctx(_base_config(), http=http)
        with pytest.raises(NodeTransientError, match="500"):
            handler.__wrapped__(ctx, make_inputs())

    def test_429_is_throttled(self):
        http = FakeHttpClient(FakeHttpResponse(429, {"error": {"message": "slow down"}}))
        with pytest.raises(NodeThrottledError):
            handler.__wrapped__(make_ctx(_base_config(), http=http), make_inputs())

    def test_an_unknown_queue_is_permanent(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                404, {"error": {"code": "QUEUE_NOT_FOUND", "message": "Queue nope not found"}}
            )
        )
        ctx = make_ctx(_base_config(queueId="nope"), http=http)
        with pytest.raises(NodePermanentError, match="nope"):
            handler.__wrapped__(ctx, make_inputs())

    def test_422_raises(self):
        http = FakeHttpClient(
            FakeHttpResponse(422, {"error": {"code": "VALIDATION_ERROR", "message": "bad type"}})
        )
        ctx = make_ctx(_base_config(), http=http)
        with pytest.raises(NodePermanentError, match="422"):
            handler.__wrapped__(ctx, make_inputs())

    def test_success_without_review_id_raises(self):
        http = FakeHttpClient(FakeHttpResponse(201, {"data": {}}))
        ctx = make_ctx(_base_config(), http=http)
        with pytest.raises(NodeContractError, match="reviewId"):
            handler.__wrapped__(ctx, make_inputs())


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


class TestConfigValidation:
    def test_missing_review_type_raises(self):
        ctx = make_ctx({})
        with pytest.raises(ValueError, match="reviewType"):
            handler.__wrapped__(ctx, make_inputs())

    def test_no_asset_raises(self):
        ctx = make_ctx(_base_config())
        with pytest.raises(ValueError, match="asset"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_wait_for_completion_without_token_raises(self):
        ctx = make_ctx(_base_config(), task_token="")
        with pytest.raises(ValueError, match="task token"):
            handler.__wrapped__(ctx, make_inputs())

    def test_missing_service_url_raises(self, monkeypatch):
        monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        ctx = make_ctx(_base_config())
        with pytest.raises(RuntimeError, match="PLATFORM_API_BASE_URL"):
            handler.__wrapped__(ctx, make_inputs())

    def test_falls_back_to_asset_service_url(self, monkeypatch):
        monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
        monkeypatch.setenv("ASSET_SERVICE_URL", "https://api.test")
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(), http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert http.post_calls[0]["endpoint"] == "https://api.test/v1/reviews"

    def test_the_deployed_base_url_with_its_stage_is_not_staged_twice(self, monkeypatch):
        # The deploy worker injects PLATFORM_API_BASE_URL as "<origin>/v1/".
        monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
        monkeypatch.setenv(
            "PLATFORM_API_BASE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/v1/"
        )
        from medialake_node_core import service_urls

        service_urls.reset_cache()
        try:
            http = FakeHttpClient()
            ctx = make_ctx(_base_config(), http=http)
            handler.__wrapped__(ctx, make_inputs())
            assert (
                http.post_calls[0]["endpoint"]
                == "https://abc123.execute-api.us-east-1.amazonaws.com/v1/reviews"
            )
        finally:
            service_urls.reset_cache()


# ---------------------------------------------------------------------------
# waitForCompletion=false — create and continue
# ---------------------------------------------------------------------------


class TestWaitForCompletionFalse:
    def test_no_token_required_when_not_waiting(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(waitForCompletion=False), http=http, task_token="")
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["wait_for_completion"] is False
        assert result.data["review_id"] == "rev_abc123"

    def test_step_token_omitted_when_absent(self):
        http = FakeHttpClient()
        ctx = make_ctx(_base_config(waitForCompletion=False), http=http, task_token="")
        handler.__wrapped__(ctx, make_inputs())
        assert "stepToken" not in http.post_calls[0]["json"]
