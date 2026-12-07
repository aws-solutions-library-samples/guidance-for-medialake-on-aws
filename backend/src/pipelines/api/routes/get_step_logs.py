"""GET /pipelines/{pipelineId}/executions/{executionId}/steps/{stepId}/logs

On-demand, scoped CloudWatch Logs query for a single step's logs (no
console access required). The query is scoped four ways:

1. **Log group** — read from the step row, which the node middleware populated
   from its own runtime (``AWS_LAMBDA_LOG_GROUP_NAME``). The pipeline's
   ``resource_manifest`` is only a fallback: it maps *Lambda* node instances
   only, so container, agentcore and external-SFN steps could never resolve a
   group through it.
2. **Log stream** — when the step row recorded the exact stream, the query
   targets it instead of scanning the whole group.
3. **Correlation** — filtered by the step's ``node_run_id`` (one per attempt)
   when the middleware recorded one; otherwise time-window-only.
4. **Time window** — the step's ``start_time``..``end_time`` (padded) so log
   lines from other executions sharing the function never leak in.

Query parameters: ``attempt`` (defaults to the latest), ``limit``, ``order``
(``asc``/``desc``), ``q`` (a substring every returned line must contain — sent
to CloudWatch as an additional filter term, not post-filtered locally, so
pagination stays coherent) and ``nextToken`` to continue a previous page.

Authorization: gated by ``pipelines:read_logs`` — deliberately distinct from
``pipelines:read``, because log lines can disclose payload detail that a
status/timing read never exposes, so log access is grantable on its own. The
authoritative decision happens at the edge authorizer; ``check_permission`` here
is defence in depth. The tenant-scoped pipeline lookup also guarantees
cross-tenant isolation (404 on a foreign pipeline).

Distinct result states for the UI:
* 200 with ``logLines: []`` and ``logsExpired: false`` — query ran, nothing
  matched (empty state).
* 200 with ``logsExpired: true`` — the run is older than the configured
  retention window, so "no entries" would be a lie (retention state).
* 200 with ``logGroup: null`` — no log location was ever recorded for this step
  (a non-compute state such as a Choice, or a run that predates the middleware
  reporting it).
* 403 — caller lacks the log-read permission (permission-denied state).
* 404 — pipeline/execution/step not found in the caller's tenant.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from botocore.exceptions import ClientError
from domain.models import StepExecution
from infra.repositories import ExecutionRepository, PipelineRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError, NotFoundError

logger = Logger(child=True)
tracer = Tracer()

# Pad the step window so lines emitted just before START / after END (e.g.
# Lambda INIT, flush-on-shutdown) are not cut off.
_WINDOW_PAD = timedelta(seconds=60)

#: Fallback when ``STEP_LOG_RETENTION_DAYS`` is not injected. Mirrors
#: ``PipelinesService.DEFAULT_STEP_LOG_RETENTION_DAYS`` in infra/constants;
#: the deployed value comes from the config system, not from this constant.
_DEFAULT_RETENTION_DAYS = 30

# ---------------------------------------------------------------------------
# Lazy singletons — dependency-injectable for tests
# ---------------------------------------------------------------------------

_exec_repository: ExecutionRepository | None = None
_pipe_repository: PipelineRepository | None = None
_logs_client = None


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


def _get_logs_client():
    global _logs_client  # noqa: PLW0603
    if _logs_client is None:
        _logs_client = boto3.client("logs")
    return _logs_client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _latest_attempt(steps: list[StepExecution], step_name: str) -> StepExecution | None:
    """Return the highest-attempt row for ``step_name`` (or None)."""
    attempts = [s for s in steps if s.step_name == step_name]
    if not attempts:
        return None
    return max(attempts, key=lambda s: s.attempt)


def select_attempt(
    steps: list[StepExecution], step_name: str, attempt: int | None
) -> StepExecution | None:
    """Return the requested attempt of ``step_name``, or the latest.

    A step that was redriven has one row per epoch; asking for a specific
    ``attempt`` is how the UI compares "why did the retry succeed". An
    explicitly requested attempt that does not exist returns ``None`` (404)
    rather than silently falling back to a different attempt's logs.
    """
    if attempt is None:
        return _latest_attempt(steps, step_name)
    for step in steps:
        if step.step_name == step_name and step.attempt == attempt:
            return step
    return None


def resolve_step_log_location(
    step: StepExecution, resource_manifest: dict[str, Any] | None
) -> tuple[str | None, str | None]:
    """Return ``(log_group, log_stream)`` for a step.

    The step row is authoritative: the node middleware reports its own runtime
    log location, which works for every execution pattern. The manifest walk is
    a fallback for rows whose I/O event never arrived — it can only ever resolve
    Lambda-backed nodes.
    """
    if step.log_group:
        return step.log_group, step.log_stream or None
    return resolve_log_group(resource_manifest, step.node_instance_id), None


def retention_days() -> int:
    """Configured step-log retention in days (from the config system).

    ``0`` is a real, meaningful value: it means the node log groups were left at
    CloudWatch's "never expire", so nothing ever ages out. Only an absent or
    unparseable env var falls back to the default — a deployment that
    deliberately configured 0 must not be silently reported as 30.
    """
    raw = os.environ.get("STEP_LOG_RETENTION_DAYS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_RETENTION_DAYS
    return value if value >= 0 else _DEFAULT_RETENTION_DAYS


def logs_expired(step: StepExecution, days: int, *, now: datetime | None = None) -> bool:
    """True when the step ended outside the retention window.

    Distinguishes "this step produced no logs" from "the logs aged out", which
    otherwise render identically and mislead an operator into thinking a step
    was silent.

    ``days <= 0`` means retention is unbounded, so nothing can have expired.
    """
    if days <= 0:
        return False
    reference = _parse_iso(step.end_time) or _parse_iso(step.start_time)
    if reference is None:
        return False
    return reference < (now or datetime.now(UTC)) - timedelta(days=days)


def resolve_log_group(
    resource_manifest: dict[str, Any] | None, node_instance_id: str | None
) -> str | None:
    """Resolve the node's Lambda log group from the pipeline resource manifest.

    The Deploy Lambda records one ``LambdaResourceEntry`` per node instance in
    ``resource_manifest.lambdas`` keyed by instance id; the log group is the
    conventional ``/aws/lambda/{function_name}`` (the Deploy Lambda registers
    exactly this name for teardown).
    """
    if not resource_manifest or not node_instance_id:
        return None
    lambdas = resource_manifest.get("lambdas") or {}
    entry = lambdas.get(node_instance_id)
    if not entry:
        # Manifest may key by a different id — fall back to matching the
        # entry's own node_instance_id field.
        entry = next(
            (
                v
                for v in lambdas.values()
                if isinstance(v, dict) and v.get("node_instance_id") == node_instance_id
            ),
            None,
        )
    if not isinstance(entry, dict):
        return None
    arn = entry.get("arn") or ""
    if ":function:" not in arn:
        return None
    function_name = arn.split(":function:")[-1].split(":")[0]
    return f"/aws/lambda/{function_name}"


def step_time_window(step: StepExecution) -> tuple[int, int]:
    """Compute the padded query window as epoch-milliseconds.

    Falls back to a 24h-wide window ending now when the step carries no
    timestamps (status-absent tolerance) so the query is still bounded.
    """
    now = datetime.now(UTC)
    start = _parse_iso(step.start_time) or (now - timedelta(hours=24))
    end = _parse_iso(step.end_time) or now
    start_ms = int((start - _WINDOW_PAD).timestamp() * 1000)
    end_ms = int((end + _WINDOW_PAD).timestamp() * 1000)
    return start_ms, end_ms


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def build_filter_pattern(node_run_id: str | None, query: str | None) -> str | None:
    """Build the CloudWatch filter pattern from the correlation id + a search.

    Multiple space-separated quoted terms are ANDed by CloudWatch, so a caller
    search is pushed down to the service rather than filtered locally. That
    matters for pagination: locally dropping lines from a page would make the
    returned count and the cursor disagree.
    """
    terms = [term for term in (node_run_id, query) if term]
    if not terms:
        return None
    return " ".join(f'"{term}"' for term in terms)


def _query_logs(
    log_group: str,
    *,
    log_stream: str | None,
    node_run_id: str | None,
    query: str | None,
    start_ms: int,
    end_ms: int,
    limit: int,
    next_token: str | None = None,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """Run the scoped CloudWatch Logs query.

    Returns ``(lines, truncated, next_token)``. ``truncated`` means more lines
    exist beyond this page; ``next_token`` is the cursor to fetch them, so a
    caller can keep reading (or tail a running step) instead of being silently
    capped.

    Raises the caller-facing errors:

    * ``NotFoundError`` — the log group does not exist (never-invoked node).
    * ``ForbiddenError`` — the API's own IAM role is denied logs access.
    """
    client = _get_logs_client()
    kwargs: dict[str, Any] = {
        "logGroupName": log_group,
        "startTime": start_ms,
        "endTime": end_ms,
        "limit": limit,
    }
    if log_stream:
        # Exact stream for this invocation — avoids scanning every stream of a
        # log group shared by concurrent executions of the same node.
        kwargs["logStreamNames"] = [log_stream]
    pattern = build_filter_pattern(node_run_id, query)
    if pattern:
        # Quoted-term filter pattern: matches the term anywhere in the
        # (JSON-structured) log line — the middleware injects node_run_id as a
        # correlation key on every record for this attempt.
        kwargs["filterPattern"] = pattern
    if next_token:
        kwargs["nextToken"] = next_token

    lines: list[dict[str, Any]] = []
    truncated = False
    cursor: str | None = None
    try:
        while True:
            resp = client.filter_log_events(**kwargs)
            for event in resp.get("events", []):
                if len(lines) >= limit:
                    truncated = True
                    break
                lines.append(
                    {
                        "timestamp": event.get("timestamp"),
                        "message": event.get("message", ""),
                        "log_stream": event.get("logStreamName", ""),
                    }
                )
            cursor = resp.get("nextToken")
            if truncated or not cursor or len(lines) >= limit:
                truncated = truncated or bool(cursor)
                break
            kwargs["nextToken"] = cursor
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ResourceNotFoundException":
            raise NotFoundError(f"Log group {log_group} not found") from exc
        if code in ("AccessDeniedException", "UnauthorizedOperation"):
            raise ForbiddenError("Not permitted to read logs for this pipeline") from exc
        raise
    return lines, truncated, (cursor if truncated else None)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_get_step_logs_route(app: APIGatewayRestResolver) -> None:
    """Register the step-logs route on the given resolver."""
    try:  # Lambda runtime — routes live at the code root next to auth.py
        from auth import check_permission
    except ImportError:  # pragma: no cover — package-context import for tests
        from pipelines.api.auth import check_permission

    @app.get("/pipelines/<pipelineId>/executions/<executionId>/steps/<stepId>/logs")
    @check_permission("pipelines:read_logs")
    @tracer.capture_method
    def get_step_logs(
        pipelineId: str,
        executionId: str,
        stepId: str,
        limit: int = Query(default=100, ge=1, le=1000),
        attempt: int | None = Query(default=None, ge=0),
        order: str = Query(default="asc"),
        q: str | None = Query(default=None, max_length=256),
        nextToken: str | None = Query(default=None),
    ):
        """Return the step's scoped log lines (no console access)."""
        ctx = get_current_context()

        # Tenant-scoped pipeline lookup — authorization boundary + manifest.
        pipeline = _get_pipe_repository().get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        steps = _get_exec_repository().list_step_executions(ctx.tenant_id, executionId)
        if not steps:
            raise NotFoundError(f"Execution {executionId} not found")
        step = select_attempt(steps, stepId, attempt)
        if step is None:
            raise NotFoundError(f"Step {stepId} not found in execution {executionId}")

        days = retention_days()
        expired = logs_expired(step, days)
        log_group, log_stream = resolve_step_log_location(step, pipeline.resource_manifest)

        def _response(
            lines: list[dict[str, Any]],
            *,
            truncated: bool,
            cursor: str | None,
            window: tuple[int, int] | None,
        ):
            return json_response(
                data={
                    "execution_id": executionId,
                    "step_id": stepId,
                    "attempt": step.attempt,
                    "log_lines": lines if order != "desc" else list(reversed(lines)),
                    "truncated": truncated,
                    "next_token": cursor,
                    "order": "desc" if order == "desc" else "asc",
                    "log_group": log_group,
                    "log_stream": log_stream,
                    "node_run_id": step.node_run_id,
                    "retention_days": days,
                    "logs_expired": expired,
                    "window_start": window[0] if window else None,
                    "window_end": window[1] if window else None,
                }
            )

        if log_group is None:
            # No log location was ever recorded: a non-compute state (Choice /
            # Wave container) or a step whose I/O event never arrived. An empty
            # list with a null group says that honestly.
            logger.info(
                "No log location recorded for step",
                extra={"execution_id": executionId, "step": stepId},
            )
            return _response([], truncated=False, cursor=None, window=None)

        window = step_time_window(step)
        try:
            lines, truncated, cursor = _query_logs(
                log_group,
                log_stream=log_stream,
                node_run_id=step.node_run_id,
                query=q,
                start_ms=window[0],
                end_ms=window[1],
                limit=limit,
                next_token=nextToken,
            )
        except NotFoundError:
            # Log group missing (node never invoked / already reaped) —
            # surface as the empty state, not a hard 404: the step exists.
            lines, truncated, cursor = [], False, None

        logger.info(
            "Step logs query served",
            extra={
                "execution_id": executionId,
                "step": stepId,
                "attempt": step.attempt,
                "log_group": log_group,
                "log_stream": log_stream,
                "line_count": len(lines),
                "truncated": truncated,
                "logs_expired": expired,
                "filtered": bool(q),
            },
        )
        return _response(lines, truncated=truncated, cursor=cursor, window=window)
