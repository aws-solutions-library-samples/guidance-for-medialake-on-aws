"""GET /pipelines/executions/{executionId}/steps and /timeline.

Serves the persisted per-node step records for an execution via the platform
response envelope (``data.items`` for the step list; ``data`` object for the
timeline). Reads are strong-consistency point-reads of the step collection
(begins_with, no GSI). The timeline aggregates attempts per step so a
re-entered/retried state (multiple ATTEMPT rows) collapses to one timeline entry
showing the latest attempt plus an attempt count.

Wave containers: the ASL compiler batches independent nodes at the same
topological level into a synthetic ``Parallel`` state (``Wave_{i}``), and the
step projection records that container like any other step. Both routes
annotate the response with the wave structure recomputed from the as-ran
pipeline definition (``SfnGenerator.wave_membership`` — the same naming walk
the compiler used), so the UI can nest member steps inside their wave:

- member entries gain ``parent_wave`` (the wave state name)
- wave entries gain ``is_wave`` + ``wave_members`` (ordered member names) and
  a **derived** status (``domain.waves.derive_wave_status``) that repairs rows
  persisted before the ``ParallelStateExited`` closure mapping shipped.

Annotation is fail-open: if the as-ran definition can't be loaded or parsed,
responses fall back to the flat, un-annotated shape.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.error_classes import classify_error_type
from domain.models import PipelineConfiguration, StepExecution
from domain.version_graph import resolve_version_graph
from domain.waves import derive_wave_status
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.sfn_generator import SfnDefinitionGenerator

from shared_utilities import get_current_context, json_response
from shared_utilities.api_helpers import to_snake_case_dict

logger = Logger(child=True)
tracer = Tracer()

_repository: ExecutionRepository | None = None
_pipeline_repository: PipelineRepository | None = None


def _get_repository() -> ExecutionRepository:
    global _repository  # noqa: PLW0603
    if _repository is None:
        table = os.environ.get("EXECUTIONS_TABLE_NAME") or os.environ.get("EXECUTIONS_TABLE", "")
        _repository = ExecutionRepository(table)
    return _repository


def _get_pipeline_repository() -> PipelineRepository:
    global _pipeline_repository  # noqa: PLW0603
    if _pipeline_repository is None:
        table = os.environ.get("PIPELINES_TABLE_NAME") or os.environ.get("PIPELINES_TABLE", "")
        _pipeline_repository = PipelineRepository(table)
    return _pipeline_repository


def load_wave_membership(tenant_id: str, execution_id: str) -> dict[str, list[str]]:
    """Recompute ``{wave state name: [member state names]}`` for an execution.

    Resolves the as-ran definition exactly like the snapshot route (versioned
    snapshot first, current definition as fallback) and runs the compiler's
    own ``wave_membership`` naming walk over it. Fail-open: any load/parse
    problem returns ``{}`` so the step list degrades to its flat shape rather
    than erroring the whole surface.
    """
    try:
        execution = _get_repository().get_execution(tenant_id, execution_id)
        if execution is None:
            return {}
        pipe_repo = _get_pipeline_repository()

        configuration: dict | None = None
        if execution.pipeline_version is not None:
            configuration = resolve_version_graph(
                lambda v: pipe_repo.get_version(tenant_id, execution.pipeline_id, v),
                execution.pipeline_version,
            )
        if configuration is None:
            pipeline = pipe_repo.get(tenant_id, execution.pipeline_id)
            if pipeline is None:
                return {}
            configuration = pipeline.configuration.model_dump(mode="json")

        config = PipelineConfiguration.model_validate(to_snake_case_dict(configuration))
        return SfnDefinitionGenerator().wave_membership(config.nodes, config.edges, config.settings)
    except Exception:  # noqa: BLE001 — presentation-only annotation, never fatal
        logger.warning(
            "Wave membership unavailable; serving flat step list",
            extra={"execution_id": execution_id},
            exc_info=True,
        )
        return {}


def annotate_waves(items: list[dict], membership: dict[str, list[str]]) -> list[dict]:
    """Annotate step/timeline dicts in place with the wave structure.

    Members get ``parent_wave``; wave container entries get ``is_wave``,
    ``wave_members``, and a derived status (latest attempt per member — the
    read-side repair for pre-closure-fix rows). Returns ``items`` for chaining.
    """
    if not membership:
        return items
    wave_of = {member: wave for wave, members in membership.items() for member in members}

    # Latest-attempt status per step name (items may be per-attempt rows).
    latest_status: dict[str, tuple[int, str]] = {}
    for item in items:
        name = item.get("step_name", "")
        attempt = int(item.get("attempt", 0) or 0)
        current = latest_status.get(name)
        if current is None or attempt >= current[0]:
            latest_status[name] = (attempt, str(item.get("status", "")))

    for item in items:
        name = item.get("step_name", "")
        if name in wave_of:
            item["parent_wave"] = wave_of[name]
        elif name in membership:
            members = membership[name]
            item["is_wave"] = True
            item["wave_members"] = list(members)
            member_statuses = [latest_status[m][1] for m in members if m in latest_status]
            item["status"] = derive_wave_status(
                str(item.get("status", "")), member_statuses, len(members)
            )
    return items


def _step_to_dict(step: StepExecution) -> dict:
    data = step.model_dump(mode="json")
    data["status"] = str(step.status.value)
    # Failure legibility: surface the contract error class
    # (throttled/transient/permanent/timeout/contract/credential) plus a
    # `classified` flag so the UI renders "unrecognized failure" honestly
    # instead of guessing when the error_type is outside the taxonomy.
    if step.error_type:
        error_class, classified = classify_error_type(step.error_type)
        data["error_class"] = error_class
        data["classified"] = classified
    # Emit the recorded documents as a LIST of {role, uri} rather than the
    # stored map. The response boundary camelCases every dict key recursively
    # (``to_camel_case_dict``), which would silently rewrite the role tokens
    # themselves (``step_manifest`` -> ``stepManifest``) and break the shared
    # role vocabulary. A list keeps the roles verbatim.
    document_uris = data.pop("document_uris", None) or {}
    data["documents"] = [{"role": role, "uri": uri} for role, uri in sorted(document_uris.items())]

    # Derive duration when the row has both endpoints but no stored duration.
    # The lifecycle writers observe start and end as SEPARATE events, so neither
    # transition can compute the span on its own without re-reading the row.
    # Deriving here keeps the write path a set of plain facts and means a row
    # written by any of the three writers still reports a duration.
    if data.get("duration_ms") is None:
        span = _duration_ms(data.get("start_time"), data.get("end_time"))
        if span is not None:
            data["duration_ms"] = span
    return data


def _duration_ms(start: str | None, end: str | None) -> int | None:
    """Milliseconds between two ISO-8601 timestamps, or ``None``.

    Returns ``None`` for absent/unparseable input and for a negative span — a
    backwards duration would be a worse answer than no duration.
    """
    if not start or not end:
        return None
    from datetime import datetime

    try:
        started = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        ended = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
    except ValueError:
        return None
    span = int((ended - started).total_seconds() * 1000)
    return span if span >= 0 else None


def build_timeline(steps: list[StepExecution]) -> list[dict]:
    """Aggregate attempt rows into one ordered timeline entry per step.

    Steps are grouped by ``step_name``; the entry reflects the latest attempt
    (highest epoch) and carries ``attempt_count`` + ``attempts`` so the UI can
    show retries. Ordering is by the earliest start_time seen for the step,
    falling back to insertion order for status-absent rows.
    """
    by_step: dict[str, list[StepExecution]] = {}
    order: list[str] = []
    for step in steps:
        if step.step_name not in by_step:
            by_step[step.step_name] = []
            order.append(step.step_name)
        by_step[step.step_name].append(step)

    timeline: list[dict] = []
    for name in order:
        attempts = sorted(by_step[name], key=lambda s: s.attempt)
        latest = attempts[-1]
        entry = _step_to_dict(latest)
        entry["attempt_count"] = len(attempts)
        entry["attempts"] = [_step_to_dict(a) for a in attempts]
        timeline.append(entry)

    # Order by the latest attempt's start_time when available (stable otherwise).
    timeline.sort(key=lambda e: (e.get("start_time") is None, e.get("start_time") or ""))
    return timeline


def register_execution_steps_routes(app: APIGatewayRestResolver) -> None:
    """Register the step-list and timeline routes."""

    @app.get("/pipelines/executions/<executionId>/steps")
    @tracer.capture_method
    def get_execution_steps(executionId: str):
        """List the persisted step-execution rows for an execution."""
        ctx = get_current_context()
        steps = _get_repository().list_step_executions(ctx.tenant_id, executionId)
        membership = load_wave_membership(ctx.tenant_id, executionId)
        items = annotate_waves([_step_to_dict(s) for s in steps], membership)
        return json_response(data={"items": items, "executionId": executionId})

    @app.get("/pipelines/executions/<executionId>/timeline")
    @tracer.capture_method
    def get_execution_timeline(executionId: str):
        """Return the step timeline (one entry per node, attempts aggregated)."""
        ctx = get_current_context()
        steps = _get_repository().list_step_executions(ctx.tenant_id, executionId)
        membership = load_wave_membership(ctx.tenant_id, executionId)
        timeline = annotate_waves(build_timeline(steps), membership)
        return json_response(data={"executionId": executionId, "timeline": timeline})
