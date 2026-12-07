"""GET /pipelines/{pipelineId}/executions/{executionId}/nodes/{instanceId}/preview

Execution-scoped preview delivery. Serves a
node's persisted output artifact for canvas previews through an authorized,
execution-scoped path:

* **One decision point** — ``authorize("view", pipeline)``; an
  unauthorized caller gets the standard 403 with no artifact-existence leak.
* **Execution scope** — every S3 key served is verified to live under the
  execution's own prefix (``executions/{tenant}/{pipeline}/{execution}/`` —
  property); no path traversal outside the execution scope.
* **Short-lived signed URLs only** — never public or long-lived; small
  text/JSON payloads are streamed inline instead. TTL and inline size caps
  are configured in ``infra/constants`` (PipelinesService.PREVIEW_*) and
  injected via environment variables.
* **No new compute** — the route serves what the platform already holds;
  a missing/expired artifact returns a distinct honest state
  (``state: "unavailable"``) the UI can render ("preview no longer
  retained"), never a broken image.

"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from botocore.exceptions import ClientError
from domain.media_kinds import classify
from domain.models import StepExecution
from infra.authorization import authorize
from infra.data_bucket_paths import execution_prefix, node_output_key
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.s3_clients import build_presigning_s3_client

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError, ValidationError

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Constants (defaults mirror infra/constants PipelinesService.PREVIEW_*)
# ---------------------------------------------------------------------------

#: Signed-URL TTL in seconds — short-lived by design (preview delivery rule).
_DEFAULT_URL_TTL_SECONDS = 300

#: Maximum artifact size served inline (text/JSON); larger payloads are
#: presigned instead of streamed.
_DEFAULT_INLINE_MAX_BYTES = 64 * 1024

#: Node instance ids are opaque single-segment tokens (UUIDs). Anything else
#: (slashes, dots, empty) is rejected before any key is built — the
#: path-traversal guard.
_INSTANCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

#: Preview shapes a caller may request. Media kinds are delivered by signed URL;
#: text and structured are streamed inline. Audio is included here now: the
#: previous set omitted it, so ``?type=audio`` silently degraded to structured
#: and an audio node's preview region rendered nothing.
_PREVIEW_TYPES = frozenset({"image", "video", "audio", "text", "structured"})

#: Preview shapes served as an artifact reference rather than inline bytes.
_ARTIFACT_PREVIEW_TYPES = frozenset({"image", "video", "audio"})

# ---------------------------------------------------------------------------
# Lazy singletons — dependency-injectable for tests
# ---------------------------------------------------------------------------

_pipe_repository: PipelineRepository | None = None
_exec_repository: ExecutionRepository | None = None
_s3_client = None


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository  # noqa: PLW0603
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


def _get_exec_repository() -> ExecutionRepository:
    global _exec_repository  # noqa: PLW0603
    if _exec_repository is None:
        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


def _get_s3_client():
    """S3 client for this route's presigned URLs.

    Must be SigV4 — the previewed objects live in an SSE-KMS bucket and KMS
    rejects older signatures with a 400, which would make every previewed
    media file unfetchable while the API response still looked healthy. See
    ``infra.s3_clients``.
    """
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = build_presigning_s3_client()
    return _s3_client


def _url_ttl_seconds() -> int:
    return int(os.environ.get("PREVIEW_URL_TTL_SECONDS", _DEFAULT_URL_TTL_SECONDS))


def _inline_max_bytes() -> int:
    return int(os.environ.get("PREVIEW_INLINE_MAX_BYTES", _DEFAULT_INLINE_MAX_BYTES))


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _latest_attempt_for_instance(
    steps: list[StepExecution], instance_id: str, alias: str | None = None
) -> StepExecution | None:
    """Latest attempt row whose node_instance_id, or step_name (the id or the alias), matches."""
    names = {instance_id, alias} - {None}
    attempts = [s for s in steps if s.node_instance_id == instance_id or s.step_name in names]
    if not attempts:
        return None
    return max(attempts, key=lambda s: s.attempt)


def collect_scoped_artifact_keys(
    output: Any, bucket: str, scope_prefix: str
) -> list[tuple[str, str]]:
    """Recursively collect in-scope S3 keys with their classified kind.

    Only ``s3://{bucket}/{scope_prefix}...`` URIs count — anything outside the
    execution prefix is ignored (never served), enforcing the
    no-path-traversal rule at the data level too.

    Classification is delegated to :mod:`domain.media_kinds`, the single table
    shared with the step-documents route. The previous local extension tuples
    recognised six image and five video suffixes and **no audio at all**, so an
    audio-producing node had nothing to preview anywhere in the product.

    Returns:
        ``[(key, kind), ...]`` in encounter order.
    """
    found: list[tuple[str, str]] = []
    prefix = f"s3://{bucket}/"

    def _walk(value: Any) -> None:
        if isinstance(value, str):
            if value.startswith(prefix):
                key = value[len(prefix) :]
                if key.startswith(scope_prefix):
                    found.append((key, classify(None, key)))
        elif isinstance(value, dict):
            for v in value.values():
                _walk(v)
        elif isinstance(value, list):
            for v in value:
                _walk(v)

    _walk(output)
    return found


def first_key_of_kind(output: Any, bucket: str, scope_prefix: str, kind: str) -> str | None:
    """First in-scope artifact key whose classified kind matches ``kind``."""
    for key, found_kind in collect_scoped_artifact_keys(output, bucket, scope_prefix):
        if found_kind == kind:
            return key
    return None


def first_text_value(output: Any) -> str | None:
    """First non-URI string value in the output document (depth-first)."""
    if isinstance(output, str):
        return None if output.startswith("s3://") else output
    if isinstance(output, dict):
        for v in output.values():
            found = first_text_value(v)
            if found is not None:
                return found
    elif isinstance(output, list):
        for v in output:
            found = first_text_value(v)
            if found is not None:
                return found
    return None


def _unavailable(execution_id: str, instance_id: str, preview_type: str):
    """The honest absence state — artifact missing or no longer retained."""
    return json_response(
        data={
            "execution_id": execution_id,
            "instance_id": instance_id,
            "state": "unavailable",
            "preview_type": preview_type,
        }
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_node_preview_route(app: APIGatewayRestResolver) -> None:
    """Register the execution-scoped node preview route."""

    @app.get("/pipelines/<pipelineId>/executions/<executionId>/nodes/<instanceId>/preview")
    @tracer.capture_method
    def get_node_preview(pipelineId: str, executionId: str, instanceId: str):
        """Return a short-lived signed URL (or inline bytes) for a node's output."""
        ctx = get_current_context()

        # Path-traversal guard BEFORE any key construction.
        if not _INSTANCE_ID_PATTERN.match(instanceId):
            raise ValidationError("Invalid node instance id", field="instanceId")

        # Tenant-scoped pipeline lookup + the one decision point.
        pipeline = _get_pipe_repository().get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")
        authorize("view", pipeline)

        # The execution must belong to THIS pipeline — authorization is
        # per-pipeline, so a cross-pipeline execution id resolves to 404.
        execution = _get_exec_repository().get_execution(ctx.tenant_id, executionId)
        if execution is None or execution.pipeline_id != pipelineId:
            raise NotFoundError(f"Execution {executionId} not found")

        # The node must be part of this execution's persisted I/O.
        steps = _get_exec_repository().list_step_executions(ctx.tenant_id, executionId)
        # A step the middleware does not run (a task-token wait) is recorded under its
        # alias with no instance id, so the alias this instance has is matched too.
        alias = next(
            (
                n.alias
                for n in (pipeline.configuration.nodes if pipeline.configuration else [])
                if n.instance_id == instanceId
            ),
            None,
        )
        step = _latest_attempt_for_instance(steps, instanceId, alias)
        if step is None:
            raise NotFoundError(f"Node {instanceId} not found in execution {executionId}")

        # Client hint for the preview shape; the server enforces scope
        # regardless. Unknown hints fall back to structured.
        params = app.current_event.query_string_parameters or {}
        hint = params.get("type", "structured")
        if hint not in _PREVIEW_TYPES:
            hint = "structured"

        instance_key = step.node_instance_id or instanceId
        bucket = os.environ.get("PIPELINE_DATA_BUCKET", "")
        scope = execution_prefix(ctx.tenant_id, pipelineId, executionId)
        output_key = node_output_key(ctx.tenant_id, pipelineId, executionId, instance_key)

        s3 = _get_s3_client()
        try:
            head = s3.head_object(Bucket=bucket, Key=output_key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                # Missing / retention-expired — the honest absence state.
                return _unavailable(executionId, instanceId, hint)
            raise

        size = int(head.get("ContentLength", 0))
        ttl = _url_ttl_seconds()

        # Media hints (image / video / audio): serve a signed URL for an
        # in-scope artifact referenced by the output document, classified by the
        # shared media table. The route never generates derivatives — an absent
        # artifact yields the honest "unavailable" state rather than a
        # placeholder pointing at some other artifact of the wrong kind.
        output_doc: Any = None
        if size <= _inline_max_bytes():
            body = s3.get_object(Bucket=bucket, Key=output_key)["Body"].read()
            try:
                output_doc = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                output_doc = None

        if hint in _ARTIFACT_PREVIEW_TYPES and output_doc is not None:
            artifact_key = first_key_of_kind(output_doc, bucket, scope, hint)
            if artifact_key:
                url = s3.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": bucket, "Key": artifact_key},
                    ExpiresIn=ttl,
                )
                return json_response(
                    data={
                        "execution_id": executionId,
                        "instance_id": instanceId,
                        "state": "ready",
                        "preview_type": hint,
                        "url": url,
                        "expires_in": ttl,
                    }
                )
            # No in-scope media artifact → placeholder state (never compute).
            return _unavailable(executionId, instanceId, hint)

        if hint == "text" and output_doc is not None:
            text = first_text_value(output_doc)
            if text is None:
                return _unavailable(executionId, instanceId, hint)
            return json_response(
                data={
                    "execution_id": executionId,
                    "instance_id": instanceId,
                    "state": "ready",
                    "preview_type": "text",
                    "text": text[:2000],
                }
            )

        # Structured (default): inline when small; presign the JSON otherwise.
        if output_doc is not None:
            return json_response(
                data={
                    "execution_id": executionId,
                    "instance_id": instanceId,
                    "state": "ready",
                    "preview_type": "structured",
                    "output": output_doc,
                }
            )

        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": output_key},
            ExpiresIn=ttl,
        )
        logger.info(
            "Node preview presigned (oversize inline)",
            extra={"execution_id": executionId, "instance_id": instanceId, "size": size},
        )
        return json_response(
            data={
                "execution_id": executionId,
                "instance_id": instanceId,
                "state": "ready",
                "preview_type": "structured",
                "url": url,
                "expires_in": ttl,
            }
        )
