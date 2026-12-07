"""GET /pipelines/{pipelineId}/executions/{executionId}/logs/search

Cross-step log search for one execution. Answers "which step logged this asset
id / this error string" without opening every step's panel in turn.

Why CloudWatch Logs Insights rather than an index:
* The per-step read path (``/steps/{id}/logs``) is a point read — one group, one
  stream, one correlation id — and covers the overwhelming majority of use. It
  costs a single ``FilterLogEvents`` call.
* Search across an execution is the rare case, and Logs Insights is pay-per-scan
  with no ingest pipeline. Shipping every node log line into a hot index would
  mean paying storage and indexing on the highest-volume, lowest-read-rate data
  in the platform.
* Because a query takes seconds rather than milliseconds, this is an explicit
  action the caller invokes — never something a panel does on open.

Scope: only the log groups this execution's own step rows recorded. Nothing else
is searchable through this route, so a caller cannot reach another pipeline's or
tenant's logs by crafting a query — the query string itself is never taken from
the caller, only the search term.

Authorization: gated by ``pipelines:read_logs``, the same log-content capability
as the per-step route — searching log lines discloses exactly what reading them
does.

Degradation (following the connector-service precedent): any CloudWatch error,
or a query still running past the bounded poll, yields an empty result set with
``complete: false`` rather than a 500. A search that could not finish must say so
instead of implying "no matches".
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from botocore.exceptions import ClientError
from domain.models import Execution, StepExecution
from infra.repositories import ExecutionRepository, PipelineRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

#: Bounded poll for query completion — the request must not hang on a slow scan.
_POLL_ATTEMPTS = 12
_POLL_INTERVAL_SECONDS = 0.5

#: Pad the execution window so lines emitted around the boundaries are included.
_WINDOW_PAD = timedelta(seconds=60)

#: Fallback window when the execution carries no usable timestamps.
_FALLBACK_WINDOW = timedelta(hours=24)

#: Logs Insights caps the number of log groups per query.
_MAX_LOG_GROUPS = 50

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
# Pure helpers
# ---------------------------------------------------------------------------


def collect_log_groups(steps: list[StepExecution]) -> list[str]:
    """Distinct log groups recorded by this execution's steps, in step order.

    This is the entire searchable surface: a caller can only ever reach log
    groups that this execution's own rows point at.
    """
    groups: list[str] = []
    for step in steps:
        group = step.log_group
        if group and group not in groups:
            groups.append(group)
    return groups[:_MAX_LOG_GROUPS]


def stream_to_step(steps: list[StepExecution]) -> dict[str, str]:
    """Map each recorded log stream to the step name that wrote it.

    Logs Insights returns ``@logStream``, not a step name, so results are
    attributed back through this map. A line from a stream no attempt recorded
    is reported without a step rather than guessed at.
    """
    mapping: dict[str, str] = {}
    for step in steps:
        if step.log_stream:
            mapping[step.log_stream] = step.step_name
    return mapping


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp, tolerating a trailing ``Z``."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def execution_window(
    execution: Execution, steps: list[StepExecution], *, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """Padded search window covering the whole execution.

    Widens to the earliest/latest step timestamps when present, so a step that
    outlived the recorded execution end (a late flush) is still searchable.
    """
    reference = now or datetime.now(UTC)
    starts = [parse_iso(execution.start_time)] + [parse_iso(s.start_time) for s in steps]
    ends = [parse_iso(execution.end_time)] + [parse_iso(s.end_time) for s in steps]
    known_starts = [value for value in starts if value is not None]
    known_ends = [value for value in ends if value is not None]

    start = min(known_starts) if known_starts else reference - _FALLBACK_WINDOW
    end = max(known_ends) if known_ends else reference
    if end < start:
        end = reference
    return start - _WINDOW_PAD, end + _WINDOW_PAD


def build_query(
    term: str,
    limit: int,
    *,
    execution_id: str,
    log_streams: tuple[str, ...] = (),
) -> str:
    """Build the Insights query for a caller's search term.

    The term is used only as an argument to ``strcontains`` — never
    concatenated into the query's structure — so a caller cannot inject
    additional query clauses. Double quotes and backslashes are escaped for the
    string literal.

    **The scope clause is a tenant-isolation control, not an optimisation.**
    Log groups are not all single-tenant: container-tier (``ecs_fargate``)
    nodes write to ONE shared node log group for the whole deployment, so a
    group-scoped search alone would return other tenants' log lines that happen
    to contain the caller's search term inside the time window. Two
    discriminators are ORed, and every line matches at least one of them for
    the execution the caller legitimately opened:

    * ``@logStream in [...]`` — the streams this execution's own steps
      recorded. For a container step the stream belongs to exactly one ECS
      task, i.e. one step of one execution, so this is exact; it also keeps
      non-JSON lines (raw ffmpeg stderr) searchable, which a field filter
      would silently drop.
    * ``execution_id = "..."`` — the structured key the middleware appends to
      every log line it emits. This covers steps whose row predates log-stream
      capture, so legacy executions keep working instead of returning nothing.

    Both are unique per tenant by construction, so neither can widen the search
    beyond the caller's own execution.
    """
    escaped = term.replace("\\", "\\\\").replace('"', '\\"')
    bounded = min(max(limit, 1), 1000)

    scope: list[str] = []
    if log_streams:
        quoted = ", ".join(
            '"{}"'.format(stream.replace("\\", "\\\\").replace('"', '\\"'))
            for stream in log_streams
        )
        scope.append(f"@logStream in [{quoted}]")
    scope.append('execution_id = "{}"'.format(execution_id.replace('"', '\\"')))

    return (
        "fields @timestamp, @message, @logStream "
        f"| filter ({' or '.join(scope)}) "
        f'| filter strcontains(@message, "{escaped}") '
        "| sort @timestamp desc "
        f"| limit {bounded}"
    )


def shape_results(
    rows: list[dict[str, str]], step_by_stream: dict[str, str]
) -> list[dict[str, Any]]:
    """Attribute raw Insights rows back to their step."""
    matches: list[dict[str, Any]] = []
    for row in rows:
        stream = row.get("@logStream", "")
        matches.append(
            {
                "step_name": step_by_stream.get(stream),
                "log_stream": stream,
                "timestamp": row.get("@timestamp"),
                "message": row.get("@message", ""),
            }
        )
    return matches


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------


def _run_query(
    log_groups: list[str], query: str, start: datetime, end: datetime
) -> tuple[list[dict[str, str]], bool]:
    """Run a Logs Insights query and poll for completion.

    Returns ``(rows, complete)``. ``complete=False`` means the search did not
    finish (error, cancellation, or still running past the bounded poll) — the
    caller must not present that as "no matches".
    """
    client = _get_logs_client()
    try:
        started = client.start_query(
            logGroupNames=log_groups,
            startTime=int(start.timestamp()),
            endTime=int(end.timestamp()),
            queryString=query,
        )
        query_id = started["queryId"]
    except ClientError as exc:
        # Missing log group (never invoked) / access issue → empty, not a 500.
        logger.warning(
            "Logs Insights start_query failed",
            extra={"error": exc.response.get("Error", {}).get("Code", "")},
        )
        return [], False

    for _ in range(_POLL_ATTEMPTS):
        try:
            resp = client.get_query_results(queryId=query_id)
        except ClientError as exc:
            logger.warning(
                "Logs Insights get_query_results failed",
                extra={"error": exc.response.get("Error", {}).get("Code", "")},
            )
            return [], False
        status = resp.get("status")
        if status == "Complete":
            return (
                [{col["field"]: col["value"] for col in row} for row in resp.get("results", [])],
                True,
            )
        if status in ("Failed", "Cancelled", "Timeout"):
            logger.warning("Logs Insights query did not complete", extra={"status": status})
            return [], False
        time.sleep(_POLL_INTERVAL_SECONDS)

    logger.info("Logs Insights query still running past the bounded poll")
    return [], False


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_search_execution_logs_route(app: APIGatewayRestResolver) -> None:
    """Register the cross-step log-search route."""
    try:  # Lambda runtime — routes live at the code root next to auth.py
        from auth import check_permission
    except ImportError:  # pragma: no cover — package-context import for tests
        from pipelines.api.auth import check_permission

    @app.get("/pipelines/<pipelineId>/executions/<executionId>/logs/search")
    @check_permission("pipelines:read_logs")
    @tracer.capture_method
    def search_execution_logs(
        pipelineId: str,
        executionId: str,
        q: str = Query(min_length=1, max_length=256),
        limit: int = Query(default=100, ge=1, le=1000),
    ):
        """Search every step's logs in one execution for ``q``."""
        ctx = get_current_context()

        # Tenant-scoped pipeline lookup — the authorization boundary.
        pipeline = _get_pipe_repository().get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        execution = _get_exec_repository().get_execution(ctx.tenant_id, executionId)
        if execution is None or execution.pipeline_id != pipelineId:
            raise NotFoundError(f"Execution {executionId} not found")

        steps = _get_exec_repository().list_step_executions(ctx.tenant_id, executionId)
        log_groups = collect_log_groups(steps)

        def _response(matches: list[dict[str, Any]], *, complete: bool):
            return json_response(
                data={
                    "execution_id": executionId,
                    "query": q,
                    "matches": matches,
                    "match_count": len(matches),
                    # False means the search itself did not finish — distinct
                    # from "finished and found nothing".
                    "complete": complete,
                    "log_groups_searched": log_groups,
                }
            )

        if not log_groups:
            # No step recorded a log location, so there is nothing to search.
            # Reported as a complete search over an empty surface.
            logger.info(
                "No searchable log groups for execution",
                extra={"execution_id": executionId},
            )
            return _response([], complete=True)

        start, end = execution_window(execution, steps)
        streams = stream_to_step(steps)
        rows, complete = _run_query(
            log_groups,
            build_query(
                q,
                limit,
                execution_id=executionId,
                log_streams=tuple(streams),
            ),
            start,
            end,
        )
        matches = shape_results(rows, streams)

        logger.info(
            "Execution log search served",
            extra={
                "execution_id": executionId,
                "log_group_count": len(log_groups),
                "match_count": len(matches),
                "complete": complete,
            },
        )
        return _response(matches, complete=complete)
