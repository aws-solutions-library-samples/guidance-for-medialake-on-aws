"""GET /pipelines/{pipelineId}/executions/{executionId}/steps/{stepId}/artifacts

The generic per-step **document list**. Instead of a fixed response shape with
one field per document kind, this route returns whatever the step actually
persisted, each entry self-describing:

    {"role": "output", "kind": "structured", "inline": {...}}
    {"role": "artifact", "kind": "video", "url": "<signed>", "contentType": ...}

``role`` says *where* an entry belongs (which view/tab), ``kind`` says *how* to
render it. Those axes are independent, which is what keeps the contract generic:
a text artifact and a text output use the same renderer, and a document that was
never written is simply **absent** rather than present-and-null. Absence is the
signal — a downstream node has no ``input`` document because it assembles its
input from upstream outputs, so the reader omits the Input view entirely instead
of offering one that resolves to nothing.

Enumeration is **manifest-first**: the step row records the URIs the middleware
wrote, so this route HEADs known keys rather than listing a prefix. Optional
``discover=true`` adds a ``ListObjectsV2`` sweep of the node's own prefix to
catch objects a node wrote without recording them.

Scope: every key served is verified to live under this execution's own prefix
(a correctness property), so no path outside the execution can be reached even if a
recorded URI were malformed.

Distinct 200 states for the UI:
* ``retained: false`` — the documents aged out of the data bucket's lifecycle
  window; an empty list would otherwise read as "this step produced nothing".
* ``reusedFrom`` set — nothing executed for this run; the documents belong to
  the producing execution and are labelled as such.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from botocore.exceptions import ClientError
from domain.media_kinds import classify
from domain.models import StepExecution
from infra.authorization import authorize
from infra.data_bucket_paths import execution_prefix
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.s3_clients import build_presigning_s3_client

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError, ValidationError

logger = Logger(child=True)
tracer = Tracer()

#: Signed-URL TTL and inline caps mirror the node-preview route so a caller sees
#: one delivery policy across both surfaces (infra/constants PipelinesService.*).
_DEFAULT_URL_TTL_SECONDS = 300
_DEFAULT_INLINE_MAX_BYTES = 64 * 1024
_CALLS_INLINE_MAX_BYTES = 2 * 1024 * 1024 + 64 * 1024

#: Roles ordered as the UI presents them; unknown roles sort last, so a role
#: added by a future middleware version still appears rather than being dropped.
_ROLE_ORDER: tuple[str, ...] = (
    "input",
    "output",
    "config",
    "calls",
    "error",
    "metadata",
    "step_manifest",
    "artifact",
)

#: Discovered files that are documents, not artifacts, by filename.
_DISCOVERED_ROLES: dict[str, str] = {"calls.json": "calls"}

#: Human labels for the document roles. Artifacts use their own name instead.
_ROLE_LABELS: dict[str, str] = {
    "input": "Input",
    "output": "Output",
    "config": "Config",
    # Outbound calls the node made (models, HTTP, AWS SDK), request + response.
    "calls": "Calls",
    "error": "Error",
    "metadata": "Metadata",
    "step_manifest": "Step manifest",
}

#: Step ids are single-segment state names. Anything with a slash or traversal
#: sequence is rejected before a key is built.
_STEP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,255}$")

# ---------------------------------------------------------------------------
# Lazy singletons — dependency-injectable for tests
# ---------------------------------------------------------------------------

_exec_repository: ExecutionRepository | None = None
_pipe_repository: PipelineRepository | None = None
_s3_client = None


def _get_exec_repository() -> ExecutionRepository:
    global _exec_repository  # noqa: PLW0603
    if _exec_repository is None:
        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository  # noqa: PLW0603
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


def _get_s3_client():
    """S3 client for this route's presigned URLs.

    Must be SigV4 — the artifacts live in an SSE-KMS bucket and KMS rejects
    older signatures with a 400, which would make every media document
    unfetchable while the API response still looked healthy. See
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


def parse_s3_uri(uri: str) -> tuple[str, str] | None:
    """Split ``s3://bucket/key`` into ``(bucket, key)``, or ``None`` if invalid."""
    if not uri or not uri.startswith("s3://"):
        return None
    remainder = uri[len("s3://") :]
    bucket, _, key = remainder.partition("/")
    if not bucket or not key:
        return None
    return bucket, key


def in_execution_scope(uri: str, bucket: str, scope_prefix: str) -> bool:
    """True when ``uri`` points inside this execution's own prefix.

    A recorded URI is still validated: the step row is trusted input, but this
    route must not become a way to read an arbitrary key by writing one into an
    event. ``..`` is rejected outright so a normalising client cannot escape.
    """
    parsed = parse_s3_uri(uri)
    if parsed is None:
        return False
    uri_bucket, key = parsed
    if uri_bucket != bucket or ".." in key:
        return False
    return key.startswith(scope_prefix)


def role_sort_key(role: str) -> tuple[int, str]:
    """Sort roles in presentation order, unknown roles last (never dropped)."""
    try:
        return (_ROLE_ORDER.index(role), "")
    except ValueError:
        return (len(_ROLE_ORDER), role)


def document_label(role: str, name: str | None = None) -> str:
    """Display label for a document entry."""
    if name:
        return name
    return _ROLE_LABELS.get(role, role.replace("_", " ").strip().capitalize() or role)


def _filename(key: str) -> str:
    return key.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Entry building
# ---------------------------------------------------------------------------


def _build_entry(
    *,
    role: str,
    uri: str,
    bucket: str,
    scope_prefix: str,
    name: str | None = None,
    content_type: str | None = None,
    size_bytes: int | None = None,
) -> dict[str, Any] | None:
    """HEAD the object and build one self-describing document entry.

    Returns ``None`` when the object is out of scope or absent — absence is how
    the reader learns a view should not be offered at all.
    """
    if not in_execution_scope(uri, bucket, scope_prefix):
        logger.warning("Skipping out-of-scope document URI", extra={"role": role})
        return None
    parsed = parse_s3_uri(uri)
    if parsed is None:  # pragma: no cover — guarded by in_execution_scope
        return None
    _, key = parsed

    s3 = _get_s3_client()
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound", "403", "AccessDenied"):
            return None
        raise

    resolved_type = content_type or head.get("ContentType") or None
    size = int(head.get("ContentLength", size_bytes or 0))
    kind = classify(resolved_type, key)

    entry: dict[str, Any] = {
        "role": role,
        "label": document_label(role, name or (_filename(key) if role == "artifact" else None)),
        "kind": kind,
        "uri": uri,
        "content_type": resolved_type,
        "size_bytes": size,
    }

    inline_cap = _inline_max_bytes()
    # The calls document is read as a list of calls, never downloaded: allow it
    # inline up to the recorder's own ceiling (call_recorder.MAX_DOCUMENT_BYTES),
    # well inside the API's response limit. Everything else keeps the preview cap.
    if role == "calls":
        inline_cap = max(inline_cap, _CALLS_INLINE_MAX_BYTES)
    body: bytes | None = None
    if kind in ("structured", "text") and size <= inline_cap:
        try:
            body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except ClientError as exc:
            # Inlining is an optimisation, not the contract. A read failure here
            # (most commonly AccessDenied because the bucket is SSE-KMS encrypted
            # and the caller lacks kms:Decrypt) previously escaped as a 500 and
            # took down the WHOLE document list — so one unreadable document hid
            # every other document on the step. Fall through to the presigned-URL
            # form instead and let the client decide.
            logger.warning(
                "Could not inline step document; falling back to a signed URL",
                extra={
                    "key": key,
                    "error_code": exc.response.get("Error", {}).get("Code", ""),
                },
            )
            body = None

    if body is not None:
        if kind == "structured":
            try:
                entry["inline"] = json.loads(body)
                return entry
            except (ValueError, UnicodeDecodeError):
                # Not actually JSON — fall through to a text rendering rather
                # than claiming a structured view the client cannot build.
                entry["kind"] = "text"
        try:
            entry["inline"] = body.decode("utf-8")
            return entry
        except UnicodeDecodeError:
            entry["kind"] = "other"

    ttl = _url_ttl_seconds()
    entry["url"] = s3.generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=ttl
    )
    entry["expires_in"] = ttl
    return entry


def _discover_extra_uris(bucket: str, node_prefix: str, known: set[str]) -> list[str]:
    """List the node's own prefix for objects the step row did not record.

    Opt-in (``discover=true``): the manifest path is one round trip, while this
    is a prefix scan. It exists for nodes that write objects without reporting
    them — a debugging affordance, not the default read path.
    """
    s3 = _get_s3_client()
    found: list[str] = []
    token: str | None = None
    try:
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": node_prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = s3.list_objects_v2(**kwargs)
            for obj in resp.get("Contents", []):
                uri = f"s3://{bucket}/{obj['Key']}"
                if uri not in known:
                    found.append(uri)
            token = resp.get("NextContinuationToken")
            if not resp.get("IsTruncated") or not token:
                break
    except ClientError as exc:
        # Discovery is best-effort: a missing ListBucket grant must degrade to
        # the manifest-only list, never fail the request.
        logger.info(
            "Document discovery skipped",
            extra={"error": exc.response.get("Error", {}).get("Code", "")},
        )
    return found


def build_documents(
    step: StepExecution,
    *,
    bucket: str,
    scope_prefix: str,
    discover: bool = False,
) -> list[dict[str, Any]]:
    """Enumerate the step's documents, manifest-first.

    Recorded roles are HEADed in presentation order; recorded artifacts follow.
    Anything absent or out of scope is omitted entirely.
    """
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    for role, uri in sorted(
        (step.document_uris or {}).items(), key=lambda kv: role_sort_key(kv[0])
    ):
        if not uri or uri in seen:
            continue
        seen.add(uri)
        entry = _build_entry(role=role, uri=uri, bucket=bucket, scope_prefix=scope_prefix)
        if entry is not None:
            entries.append(entry)

    for artifact in step.artifacts or []:
        uri = str(artifact.get("s3_uri") or "")
        if not uri or uri in seen:
            continue
        seen.add(uri)
        entry = _build_entry(
            role="artifact",
            uri=uri,
            bucket=bucket,
            scope_prefix=scope_prefix,
            name=artifact.get("name"),
            content_type=artifact.get("content_type"),
            size_bytes=artifact.get("size_bytes"),
        )
        if entry is not None:
            entries.append(entry)

    if discover and step.node_instance_id:
        node_prefix = f"{scope_prefix}nodes/{step.node_instance_id}/"
        for uri in _discover_extra_uris(bucket, node_prefix, seen):
            seen.add(uri)
            # A discovered file that is a known document keeps its role: nodes
            # outside @node_handler (agent-task) write calls.json but report no
            # document map, and it must still open as the Calls tab.
            entry = _build_entry(
                role=_DISCOVERED_ROLES.get(_filename(uri), "artifact"),
                uri=uri,
                bucket=bucket,
                scope_prefix=scope_prefix,
            )
            if entry is not None:
                entries.append(entry)

    return entries


def _aliases_by_instance(configuration: dict[str, Any]) -> dict[str, str]:
    """Node instance id → alias, from a pipeline definition."""
    out: dict[str, str] = {}
    for node in configuration.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        instance_id = node.get("instanceId") or node.get("instance_id")
        if instance_id:
            out[str(instance_id)] = str(node.get("alias") or instance_id)
    return out


def step_alias(step: StepExecution, configuration: dict[str, Any] | None) -> str | None:
    """The alias other nodes use to reference this step's output
    (``{{nodes.<alias>.output.…}}``), or ``None`` when it cannot be known.

    Returned so the inspector can offer "copy reference" with the exact syntax,
    rather than guessing the alias from the step name.
    """
    instance_id = _step_instance_id(step, configuration)
    if not configuration or not instance_id:
        return None
    return _aliases_by_instance(configuration).get(instance_id)


def _step_instance_id(step: StepExecution, configuration: dict[str, Any] | None) -> str | None:
    """The node this step ran, as an instance id in the definition.

    The step row's own ``node_instance_id`` when it has one. Many rows do not
    (seen in a test deployment: every step of several pipelines). Then the STATE NAME decides:
    the compiler names a node's state by its alias, or by its instance id when two
    aliases collide (``SfnGenerator._state_naming``), so a step name that equals a
    node's alias or instance id in this definition identifies that node exactly.
    Anything else is not matched — no guessing.
    """
    if step.node_instance_id:
        return step.node_instance_id
    if not configuration or not step.step_name:
        return None
    aliases = _aliases_by_instance(configuration)
    if step.step_name in aliases:
        return step.step_name
    matches = [iid for iid, alias in aliases.items() if alias == step.step_name]
    return matches[0] if len(matches) == 1 else None


def build_upstream(
    step: StepExecution, configuration: dict[str, Any] | None
) -> list[dict[str, str]]:
    """Resolve the steps whose outputs fed this one, as ``{alias, stepName}``.

    A downstream node has no input document of its own — its input IS the
    upstream outputs. Linking to them is the honest representation, and it costs
    nothing: the edges are already in the as-ran definition.
    """
    instance_id = _step_instance_id(step, configuration)
    if not configuration or not instance_id:
        return []
    edges = configuration.get("edges") or []
    alias_by_instance = _aliases_by_instance(configuration)

    upstream: list[dict[str, str]] = []
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        if str(edge.get("target") or "") != instance_id:
            continue
        source = str(edge.get("source") or "")
        if not source:
            continue
        alias = alias_by_instance.get(source, source)
        entry = {"alias": alias, "step_name": alias}
        if entry not in upstream:
            upstream.append(entry)
    return upstream


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_step_artifacts_route(app: APIGatewayRestResolver) -> None:
    """Register the per-step document-list route."""

    @app.get("/pipelines/<pipelineId>/executions/<executionId>/steps/<stepId>/artifacts")
    @tracer.capture_method
    def get_step_artifacts(
        pipelineId: str,
        executionId: str,
        stepId: str,
        attempt: int | None = Query(default=None, ge=0),
        discover: bool = Query(default=False),
    ):
        """Return every document this step persisted, each self-describing."""
        from .get_step_logs import select_attempt

        ctx = get_current_context()

        # Path-traversal guard BEFORE any key construction.
        if not _STEP_ID_PATTERN.match(stepId):
            raise ValidationError("Invalid step id", field="stepId")

        # Tenant-scoped lookup + the one decision point.
        pipeline = _get_pipe_repository().get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")
        authorize("view", pipeline)

        # The execution must belong to THIS pipeline — a cross-pipeline id 404s.
        execution = _get_exec_repository().get_execution(ctx.tenant_id, executionId)
        if execution is None or execution.pipeline_id != pipelineId:
            raise NotFoundError(f"Execution {executionId} not found")

        steps = _get_exec_repository().list_step_executions(ctx.tenant_id, executionId)
        step = select_attempt(steps, stepId, attempt)
        if step is None:
            raise NotFoundError(f"Step {stepId} not found in execution {executionId}")

        bucket = os.environ.get("PIPELINE_DATA_BUCKET", "")
        scope_prefix = execution_prefix(ctx.tenant_id, pipelineId, executionId)
        documents = build_documents(
            step, bucket=bucket, scope_prefix=scope_prefix, discover=discover
        )
        expected_any = bool(step.document_uris or step.artifacts)
        definition = (
            pipeline.configuration.model_dump(mode="json") if pipeline.configuration else None
        )

        logger.info(
            "Step documents served",
            extra={
                "execution_id": executionId,
                "step": stepId,
                "attempt": step.attempt,
                "document_count": len(documents),
                "discover": discover,
                "reused": step.reused,
            },
        )
        return json_response(
            data={
                "execution_id": executionId,
                "step_name": step.step_name,
                "attempt": step.attempt,
                # The step recorded documents but none resolve: they aged out of
                # the bucket lifecycle. Distinct from "produced nothing".
                "retained": bool(documents) or not expected_any,
                "reused": step.reused,
                "reused_from_execution_id": step.reused_from_execution_id,
                "documents": documents,
                "upstream": build_upstream(step, definition),
                "alias": step_alias(step, definition),
            },
            # The inline payloads are the node's OWN documents: their keys are
            # user data, not API fields, and must round-trip verbatim.
            preserve_keys={"inline"},
        )
