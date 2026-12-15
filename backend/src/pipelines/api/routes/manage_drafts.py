"""Draft snapshot routes.

POST /pipelines/{id}/drafts               — snapshot the current canvas into DRAFT#
GET  /pipelines/{id}/drafts               — the deliberate, separate opt-in query
GET  /pipelines/{id}/drafts/{draftId}     — fetch one draft (with manifest)
POST /pipelines/{id}/drafts/{draftId}/test — run a canvas test from the draft

Drafts are a separate identity space: the snapshot never consumes the
monotonic version sequence, so versioning surfaces (history, compare,
promotion candidates) structurally cannot see it. Draft visibility is this
module's explicit ``GET .../drafts`` query — never a filter flag on the
version query.

"""

from __future__ import annotations

import json
import os

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    InternalServerError,
)
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.drafts import snapshot_draft
from domain.models import mask_secrets
from infra.repositories import ExecutionRepository, PipelineRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)
tracer = Tracer()


class TestSourceInputUnavailableError(MediaLakeError):
    """A test asked to reuse a past run's input that cannot be read (400).

    The code travels as the error's own code. It used to be JSON packed into a
    BAD_REQUEST message, which the app showed as an unknown error.
    """

    __test__ = False  # not a pytest class, despite the name

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            error_code="PIPE_TEST_SOURCE_INPUT_UNAVAILABLE",
            status_code=400,
            field="sourceExecutionId",
        )


# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None
_execution_repository: ExecutionRepository | None = None
_lambda_client = None


def _get_repository() -> PipelineRepository:
    global _repository  # noqa: PLW0603
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def _get_execution_repository() -> ExecutionRepository:
    global _execution_repository  # noqa: PLW0603
    if _execution_repository is None:
        table = os.environ.get("EXECUTIONS_TABLE_NAME") or os.environ.get("EXECUTIONS_TABLE", "")
        _execution_repository = ExecutionRepository(table)
    return _execution_repository


def _get_lambda_client():
    global _lambda_client  # noqa: PLW0603
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------


class CreateDraftRequest(BaseRequest):
    """Request body for POST /pipelines/{id}/drafts.

    ``configuration`` is the canvas state to snapshot. When omitted, the
    pipeline's currently-saved configuration is snapshotted (the canvas
    autosaves before pressing Test).
    """

    configuration: dict | None = None


class TestDraftRequest(BaseRequest):
    """Request body for POST /pipelines/{id}/drafts/{draftId}/test.

    ``source_execution_id`` references a past execution
    whose secret-free ``trigger_input`` should drive this test — the API never
    accepts the input blob itself when a source reference is used.
    """

    test_payload: dict = Field(default_factory=dict)
    source_execution_id: str | None = None
    start_from: str | None = None
    stop_at: str | None = None
    timeout_seconds: int = Field(default=600, ge=30, le=900)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_draft_routes(app: APIGatewayRestResolver) -> None:
    """Register draft snapshot + draft-test routes."""

    @app.post("/pipelines/<pipelineId>/drafts")
    @tracer.capture_method
    def create_draft(pipelineId: str):
        """Snapshot the current canvas into an immutable DRAFT# item."""
        ctx = get_current_context()
        body = parse_request_body(app, CreateDraftRequest)
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        if body.configuration is None:
            if pipeline.configuration is None:
                raise BadRequestError("Pipeline has no configuration to snapshot")
            manifest = pipeline.configuration.model_dump(mode="json")
        else:
            # The canvas serializer emits camelCase; normalize to the
            # snake_case domain shape and validate so the immutable snapshot
            # is always a well-formed PipelineConfiguration.
            from domain.models import PipelineConfiguration

            try:
                normalized = PipelineConfiguration.model_validate(
                    to_snake_case_dict(body.configuration)
                )
            except Exception as exc:  # noqa: BLE001 — surface as a 400
                raise BadRequestError(f"Invalid canvas configuration: {exc}") from None
            manifest = normalized.model_dump(mode="json")

        draft = snapshot_draft(
            tenant_id=ctx.tenant_id,
            pipeline_id=pipelineId,
            manifest=manifest,
            created_by=ctx.user_id,
        )
        repo.create_draft(ctx.tenant_id, draft)

        logger.info(
            "Draft snapshot created",
            extra={
                "pipeline_id": pipelineId,
                "draft_id": draft.draft_id,
                "pipeline_digest": draft.pipeline_digest,
            },
        )

        return json_response(
            data={
                "draft_id": draft.draft_id,
                "pipeline_id": pipelineId,
                "pipeline_digest": draft.pipeline_digest,
                "created_at": draft.created_at,
            },
            status_code=201,
        )

    @app.get("/pipelines/<pipelineId>/drafts")
    @tracer.capture_method
    def list_drafts(
        pipelineId: str,
        page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
        cursor: str | None = Query(default=None),
    ):
        """List draft snapshots — the deliberate opt-in query over DRAFT#.

        This is intentionally a separate route from ``GET .../versions``:
        version history and compare never see drafts (key-family exclusion),
        and draft visibility requires this explicit second query.
        """
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        items, next_cursor = repo.list_drafts(
            ctx.tenant_id, pipelineId, limit=page_size, cursor=cursor
        )
        return json_response(
            data={
                "drafts": items,
                "next_cursor": next_cursor,
                "pipeline_id": pipelineId,
            }
        )

    @app.get("/pipelines/<pipelineId>/drafts/<draftId>")
    @tracer.capture_method
    def get_draft(pipelineId: str, draftId: str):
        """Fetch a single draft snapshot including its immutable manifest."""
        ctx = get_current_context()
        repo = _get_repository()

        draft = repo.get_draft(ctx.tenant_id, pipelineId, draftId)
        if not draft:
            raise NotFoundError(f"Draft {draftId} not found")
        return json_response(data=draft)

    @app.post("/pipelines/<pipelineId>/drafts/<draftId>/test")
    @tracer.capture_method
    def test_draft(pipelineId: str, draftId: str):
        """Run a canvas test from a draft snapshot.

        Provisions ephemeral test resources from the draft's manifest through
        the existing Deploy-Lambda test machinery (catalog-resolved, triggers
        inactive, no alias moves). ``source_execution_id`` drives the test
        with a past run's secret-free ``trigger_input`` — resolved server-side
        with an execution-read authz check.
        """
        ctx = get_current_context()
        body = parse_request_body(app, TestDraftRequest)
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        draft = repo.get_draft(ctx.tenant_id, pipelineId, draftId)
        if not draft:
            raise NotFoundError(f"Draft {draftId} not found")

        # --- Resolve a past input by reference (never a blob) ---
        test_payload = body.test_payload
        test_input_source: str | None = None
        if body.source_execution_id:
            exec_repo = _get_execution_repository()
            # Tenant-partition read == the caller's execution-read scope: an
            # execution outside the tenant (or missing) resolves to None. The
            # distinct error contract lets the UI show "source input
            # unavailable" instead of a generic failure.
            source = exec_repo.get_execution(ctx.tenant_id, body.source_execution_id)
            if source is None:
                raise TestSourceInputUnavailableError(
                    "That run was not found, or you cannot read it. "
                    "Choose another run, or use a custom payload."
                )
            if source.trigger_input is None:
                raise TestSourceInputUnavailableError(
                    "That run did not keep its input, so it cannot start a test. "
                    "Choose another run, or use a custom payload."
                )
            # trigger_input is persisted secret-free; re-masking is a
            # defense-in-depth no-op for conformant rows.
            test_payload = mask_secrets(source.trigger_input)
            test_input_source = body.source_execution_id

        function_arn = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")
        if not function_arn:
            logger.error(
                "DEPLOY_PIPELINE_FN_ARN not configured",
                extra={"pipeline_id": pipelineId},
            )
            raise InternalServerError("Deploy Lambda is not configured")

        payload = {
            "action": "test",
            "pipeline_id": pipelineId,
            "tenant_id": ctx.tenant_id,
            "test_payload": test_payload,
            "start_from": body.start_from,
            "stop_at": body.stop_at,
            "timeout_seconds": body.timeout_seconds,
            "user_id": ctx.user_id or "",
            # Draft-manifest provisioning + provenance + baseline.
            "draft_id": draftId,
            "draft_manifest": draft.get("manifest") or {},
            "test_input_source": test_input_source,
            "test_started_at": utc_iso(),
        }

        client = _get_lambda_client()
        response = client.invoke(
            FunctionName=function_arn,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )

        raw_payload = response.get("Payload")
        body_bytes = raw_payload.read() if hasattr(raw_payload, "read") else raw_payload or b""
        try:
            decoded = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except json.JSONDecodeError:
            logger.exception(
                "Deploy Lambda returned non-JSON payload",
                extra={"pipeline_id": pipelineId, "draft_id": draftId},
            )
            raise InternalServerError("Deploy Lambda returned invalid payload") from None

        if response.get("FunctionError"):
            logger.error(
                "Deploy Lambda returned FunctionError",
                extra={
                    "pipeline_id": pipelineId,
                    "draft_id": draftId,
                    "function_error": response.get("FunctionError"),
                    "deploy_response": decoded,
                },
            )
            raise InternalServerError(json.dumps({"deploy_error": decoded}, default=str))

        # Retention clock counts from the last test run.
        try:
            repo.touch_draft_last_test_run(ctx.tenant_id, pipelineId, draftId)
        except Exception:  # noqa: BLE001 — best-effort; sweep falls back to created_at
            logger.warning(
                "Failed to refresh draft last_test_run_at",
                extra={"pipeline_id": pipelineId, "draft_id": draftId},
            )

        logger.info(
            "Draft test started",
            extra={
                "pipeline_id": pipelineId,
                "draft_id": draftId,
                "execution_arn": decoded.get("execution_arn"),
                "test_input_source": test_input_source,
            },
        )
        return json_response(data=decoded, status_code=202)
