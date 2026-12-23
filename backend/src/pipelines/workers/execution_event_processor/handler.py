"""Execution Event Processor — processes SFN status change events.

Worker Lambda consuming Step Functions execution status change events from
the central EventBridge bus via SQS. Creates or updates execution records
in DynamoDB and publishes domain events for downstream consumers
(Notifications, Activity, Audit).

"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import (
    ExecutionCompleted,
    ExecutionFailed,
    ExecutionStarted,
    NodeExternalJobCompleted,
)
from domain.models import Execution, ExecutionStatus, mask_secrets
from domain.pipeline_lineage import pipeline_lineage_id

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Environment variables
EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")


def _hot_window_seconds() -> int:
    """Configurable Hot Window, default 90 days.

    Read at call time from ``HOT_WINDOW_DAYS`` so the config service can adjust
    it without a redeploy; the value is applied as the DynamoDB TTL horizon
    measured from an execution's TERMINAL time (never while running).
    """
    days = int(os.environ.get("HOT_WINDOW_DAYS", "90") or "90")
    return days * 24 * 60 * 60


def _max_runtime_seconds() -> int:
    """Configurable max-runtime guard horizon, default 24 hours.

    A ``running`` execution older than this is considered stuck; a sweep uses
    :func:`is_execution_stuck` to terminate it (→ ``timed_out``), after which it
    follows the normal terminal→ttl path. Kept SEPARATE from the ``is_test``
    ephemeral sweep so the two TTL semantics never share one horizon.
    """
    hours = int(os.environ.get("MAX_RUNTIME_HOURS", "24") or "24")
    return hours * 60 * 60


def is_execution_stuck(status: str, start_epoch: int, now_epoch: int) -> bool:
    """True when a running execution has exceeded the max-runtime guard.

    Only ``running`` executions can be stuck; a terminal run is never stuck.
    """
    if status != ExecutionStatus.RUNNING.value:
        return False
    return (now_epoch - start_epoch) > _max_runtime_seconds()


# SFN status → ExecutionStatus mapping
_SFN_STATUS_MAP: dict[str, ExecutionStatus] = {
    "RUNNING": ExecutionStatus.RUNNING,
    "SUCCEEDED": ExecutionStatus.SUCCEEDED,
    "FAILED": ExecutionStatus.FAILED,
    "TIMED_OUT": ExecutionStatus.TIMED_OUT,
    "ABORTED": ExecutionStatus.ABORTED,
}

#: The execution.* canonical family this processor owns.
_CANONICAL_EVENT_BY_STATUS: dict[ExecutionStatus, str] = {
    ExecutionStatus.RUNNING: "execution.started",
    ExecutionStatus.SUCCEEDED: "execution.completed",
    ExecutionStatus.FAILED: "execution.failed",
    ExecutionStatus.TIMED_OUT: "execution.timed_out",
    ExecutionStatus.ABORTED: "execution.aborted",
}


def build_canonical_execution_event(
    *,
    eventbridge_event_id: str,
    tenant_id: str,
    execution_id: str,
    pipeline_id: str,
    status: ExecutionStatus,
    moment_iso: str,
    pipeline_version: int | None = None,
    sfn_version_arn: str = "",
    duration_seconds: int | None = None,
    error: str = "",
    cause: str = "",
    correlation_id: str = "",
    run_group_id: str = "",
    parent_execution_id: str = "",
) -> dict[str, Any] | None:
    """Build the canonical ``execution.*`` event for one status observation.

    Direct production: this processor is one of the two
    direct producers; identity is minted from the EventBridge event id.
    Returns ``None`` when identity cannot be minted (no EventBridge id) —
    the row write is the source of truth either way.
    """
    if not eventbridge_event_id or not moment_iso:
        return None
    from domain.error_classes import classify_error_type
    from domain.playback_events import build_event_document

    event_type = _CANONICAL_EVENT_BY_STATUS.get(status)
    if event_type is None:
        return None
    error_category, _ = classify_error_type(error or None)
    return build_event_document(
        event_type=event_type,
        tenant_id=tenant_id,
        execution_id=execution_id,
        redrive_epoch=0,
        event_producer="execution_event_processor",
        fact_origin="workflow_eventbridge",
        source="workflow_eventbridge",
        source_identity=eventbridge_event_id,
        timestamp=moment_iso,
        timestamp_source="workflow_eventbridge",
        pipeline_id=pipeline_id or None,
        pipeline_version=pipeline_version,
        sfn_version_arn=sfn_version_arn or None,
        status=status.value,
        duration_ms=(duration_seconds * 1000) if duration_seconds is not None else None,
        error_type=error or None,
        error_message=cause or None,
        error_category=error_category,
        correlation_id=correlation_id or None,
        run_group_id=run_group_id or None,
        parent_execution_id=parent_execution_id or None,
        source_record_type="EXECUTION",
    )


def _get_execution_repository():
    """Lazy-load ExecutionRepository."""
    from infra.repositories import ExecutionRepository

    return ExecutionRepository(EXECUTIONS_TABLE)


def _get_pipeline_repository():
    """Lazy-load PipelineRepository."""
    from infra.repositories import PipelineRepository

    return PipelineRepository(PIPELINES_TABLE)


def _extract_execution_id(execution_arn: str) -> str:
    """Extract execution name from SFN execution ARN.

    ARN format: arn:aws:states:{region}:{account}:execution:{sfn-name}:{exec-name}
    """
    parts = execution_arn.rsplit(":", 1)
    return parts[-1] if len(parts) > 1 else execution_arn


def _epoch_millis_to_iso(epoch_millis: int | float) -> str:
    """Convert epoch milliseconds to ISO 8601 string."""
    return datetime.fromtimestamp(epoch_millis / 1000, tz=UTC).isoformat().replace("+00:00", "Z")


def _epoch_millis_to_seconds(epoch_millis: int | float) -> int:
    """Convert epoch milliseconds to epoch seconds."""
    return int(epoch_millis / 1000)


def _parse_version_number(version_arn: str) -> int | None:
    """Extract the numeric pipeline version from an SFN version ARN.

    ``arn:aws:states:…:stateMachine:{name}:{N}`` → ``N``. Returns None for an
    empty ARN or an alias ARN (non-numeric suffix like ``…:dev``).
    """
    if not version_arn:
        return None
    suffix = version_arn.rsplit(":", 1)[-1]
    return int(suffix) if suffix.isdigit() else None


def _optional_int(value: Any) -> int | None:
    """``int(value)`` for a non-negative integer-like value, else ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _parse_sfn_input(raw_input: str | None) -> dict[str, Any]:
    """Parse the SFN execution input JSON string."""
    if not raw_input:
        return {}
    try:
        return json.loads(raw_input)
    except (json.JSONDecodeError, TypeError):
        logger.warning("Failed to parse SFN input", extra={"raw_input": raw_input})
        return {}


def _extract_input_subjects(sfn_input: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's subjects as the trigger worker stamped them.

    ``context.input_subjects`` is a list of platform refs — ``{"kind": "asset", ...}``,
    ``{"kind": "asset_segment", ..., "extent"}`` or ``{"kind": "entity", ...}`` — kept
    whole so the execution record can be replayed on exactly the subjects it ran on.
    A single ``context.asset_id`` shorthand is accepted for hand-built starts.
    """
    context = sfn_input.get("context", {}) or {}
    subjects = context.get("input_subjects")
    if isinstance(subjects, list) and subjects:
        return [
            s for s in subjects if isinstance(s, dict) and (s.get("assetId") or s.get("entityId"))
        ]
    asset_id = context.get("asset_id") or context.get("assetId")
    if asset_id:
        return [{"kind": "asset", "assetId": asset_id}]
    return []


def _involved_asset_ids(*subject_lists: list[dict[str, Any]]) -> list[str]:
    """Deduped, order-stable union of OWNING asset ids across the given ref lists.

    An asset segment involves its owning asset (its ``assetId``); an entity involves
    no asset, so the per-asset history never links to an entity-subject run.
    """
    seen: dict[str, None] = {}
    for refs in subject_lists:
        for ref in refs:
            aid = ref.get("assetId")
            if aid and aid not in seen:
                seen[aid] = None
    return list(seen.keys())


def _calculate_duration(
    start_date: int | float | None, stop_date: int | float | None
) -> int | None:
    """Calculate duration in seconds from start/stop epoch milliseconds."""
    if start_date and stop_date:
        return max(0, int((stop_date - start_date) / 1000))
    return None


def _find_pipeline(tenant_id: str, pipeline_id: str) -> Any | None:
    """The pipeline as this environment's pipelines table holds it, or ``None``.

    Raises when the table cannot be read. "Not found" decides whether a run is this
    environment's (:func:`_owns_run`), so a failed read must redeliver the event
    rather than pass for an absent pipeline.
    """
    return _get_pipeline_repository().get(tenant_id, pipeline_id)


def _owns_run(pipeline: Any | None, exec_repo: Any, tenant_id: str, execution_id: str) -> bool:
    """Whether a Media Lake run belongs to THIS environment.

    Step Functions status events arrive for every state machine in the account and
    Region, so an environment deployed there under another resource prefix delivers
    its runs here too. Its run input has a ``context`` like ours and its first tenant
    has the same id, so the input alone cannot tell the two apart.

    This environment's own tables can. A run is ours when:

    * its pipeline is in our pipelines table. Pipeline ids are minted per pipeline
      and never reused, so another environment's pipeline is not there; or
    * we already hold a row for the run: the trigger worker's skeleton, a test run
      the deploy worker recorded, or a run whose pipeline was deleted while it ran.

    No naming rule is involved, so it holds whatever the other environment is called.
    """
    if pipeline is not None:
        return True
    return bool(exec_repo.execution_exists(tenant_id, execution_id))


def _ignore_foreign_run(execution_arn: str, state_machine_arn: str, pipeline_id: str) -> None:
    logger.info(
        "Ignoring a run this environment does not own",
        extra={
            "execution_arn": execution_arn,
            "state_machine_arn": state_machine_arn,
            "pipeline_id": pipeline_id,
        },
    )
    metrics.add_metric(name="ForeignExecutionIgnored", unit=MetricUnit.Count, value=1)


#: History tokens that mean the state itself failed (a caught Task failure
#: routed onward, a timeout, an abort, or a Fail state). ``TaskStateExited`` after
#: one of these is the Catch leaving the state, not a success.
_FAILED_HISTORY_TOKENS = frozenset({"TaskFailed", "TaskTimedOut", "TaskAborted"})


def build_failed_step_corrections(
    history_entries: list[dict[str, Any]], tenant_id: str, execution_id: str
) -> list[dict[str, Any]]:
    """Canonical ``step.failed`` events for every history entry that failed.

    One per failed ``(step, epoch)`` entry carrying ordering evidence and a terminal
    moment. The identity is minted from the entry's own evidence id (the named
    transition the live ingest also projected), so a Fail state the live ingest
    already recorded as ``step.failed`` yields the SAME ``event_id`` and the
    create-only projection drops the duplicate; a caught Task failure yields a
    ``step.failed`` beside the live ingest's ``step.completed`` at the same
    instant, which the Playback reducer resolves in favour of the failure.
    Entries without evidence or without an end time produce nothing: no
    identity and no recorded moment means nothing honest to emit.
    """
    from domain.error_classes import classify_error_type
    from domain.models import normalize_node_status
    from domain.playback_events import build_event_document

    events: list[dict[str, Any]] = []
    for entry in history_entries:
        if str(entry.get("status", "")) not in _FAILED_HISTORY_TOKENS:
            continue
        step_name = entry.get("step_name")
        source_event_id = entry.get("source_event_id")
        moment = entry.get("end_time")
        if not step_name or not source_event_id or not moment:
            continue
        try:
            node_status = normalize_node_status(str(entry["status"]))
        except ValueError:
            continue
        epoch = int(entry.get("epoch", 0) or 0)
        try:
            sequence: int | None = int(source_event_id)
        except (TypeError, ValueError):
            sequence = None
        error_type = entry.get("error_type")
        error_category, _ = classify_error_type(error_type) if error_type else (None, False)
        events.append(
            build_event_document(
                event_type="step.failed",
                tenant_id=tenant_id,
                execution_id=execution_id,
                redrive_epoch=epoch,
                event_producer="execution_event_processor",
                fact_origin="sfn_history",
                source="sfn_history",
                source_identity=str(source_event_id),
                timestamp=str(moment),
                timestamp_source="sfn_history",
                execution_sequence=sequence,
                previous_source_event_id=entry.get("previous_source_event_id"),
                step_name=str(step_name),
                status=node_status.value,
                attempt=epoch,
                error_type=error_type,
                error_message=entry.get("error_message"),
                error_category=error_category,
                source_record_type="STEP_EXECUTION",
            )
        )
    return events


def _ingest_step_timeline(
    exec_repo: Any,
    tenant_id: str,
    execution_id: str,
    execution_arn: str,
    status: str,
    *,
    pipeline_id: str = "",
    error_type: str | None = None,
    error_message: str | None = None,
    redrive_count: int | None = None,
) -> None:
    """Fill the per-step timeline from SFN history at terminal time.

    Delegates to the history reconciler (idempotent, guarded lifecycle
    writes) backed by ``GetExecutionHistory``. Best-effort: any failure is
    logged and swallowed so execution-level ingest still succeeds; the
    scheduled reconciler sweep is the backstop.

    Also performs a **terminal sweep**: when the execution reaches a
    non-success terminal state, any step still left ``running``/``pending`` (the
    live log ingester enters a state but a runtime/parameter failure — e.g. a
    JSONPath error surfaced as ``ExecutionFailed`` with no per-task ``TaskFailed``
    — never emits its terminal event) is advanced to the execution's terminal
    status so the timeline never shows a step stuck "running" under a failed run.

    History is read only from the redrive epoch this terminal event reports
    (``redrive_count``; the current epoch when the event carries none). Earlier
    epochs were filled by their own terminal events, and re-reading the whole
    history on every redrive's terminal event is what made one much-redriven
    execution issue tens of thousands of ``GetExecutionHistory`` calls.
    """
    if not execution_arn:
        return
    try:
        # infra.* is served from the domain-pipelines layer (/opt/python), so
        # this import resolves in the Lambda runtime; the reconciler *worker*
        # bundle is NOT on the path, so its guarded-write logic is inlined here.
        from domain.models import NodeStatus, normalize_node_status
        from infra.sfn_history import LATEST_EPOCH, SfnGetHistorySource

        existing_steps = exec_repo.list_step_executions(tenant_id, execution_id)
        # A row that is still running/pending is filled from history too. The live
        # log ingester and this EventBridge event race: a step that succeeded just
        # before the failing one can still be ``running`` here, and the terminal
        # sweep below would then mark it failed with the run's error (seen live:
        # every step before the failing one showed "failed"). History is the
        # authority at terminal time; advance_step_lifecycle only ever advances.
        # Keyed by (step, redrive epoch): rows are per attempt, and the
        # history yields one entry per attempt too, so a step that failed in
        # epoch 0 and succeeded after a Resume is two rows, not one.
        settled = {
            (s.step_name, s.attempt)
            for s in existing_steps
            if s.status not in (NodeStatus.RUNNING, NodeStatus.PENDING)
        }
        succeeded = {
            (s.step_name, s.attempt) for s in existing_steps if s.status == NodeStatus.SUCCEEDED
        }
        written = 0
        corrected = 0
        history_source = SfnGetHistorySource()
        history_entries = history_source.get_step_states(
            execution_arn,
            since_epoch=redrive_count if redrive_count is not None else LATEST_EPOCH,
        )
        pages_read = getattr(history_source, "last_page_count", None)
        if isinstance(pages_read, int) and pages_read > 0:
            # Alarmed in PipelinesServiceStack: the account publishes no
            # States usage metric, so this is the GetExecutionHistory call rate.
            metrics.add_metric(name="SfnHistoryPages", unit=MetricUnit.Count, value=pages_read)
        for entry in history_entries:
            step_name = entry.get("step_name")
            epoch = int(entry.get("epoch", 0) or 0)
            if (
                (step_name, epoch) in succeeded
                and entry.get("status") in ("TaskFailed", "TaskTimedOut")
                and exec_repo.correct_step_to_failed(
                    tenant_id,
                    execution_id,
                    step_name,
                    epoch,
                    error_type=str(entry.get("error_type") or "Error"),
                    error_message=str(entry.get("error_message") or ""),
                )
                is True
            ):
                # The live ingest read a caught failure's TaskStateExited as success.
                corrected += 1
            if not step_name or (step_name, epoch) in settled:
                continue
            try:
                node_status = normalize_node_status(entry.get("status", ""))
            except ValueError:
                continue
            attrs = {
                k: entry[k]
                for k in (
                    "start_time",
                    "end_time",
                    "duration_ms",
                    "error_type",
                    "error_message",
                    "branch_taken",
                    "item_count",
                    # Ordering evidence — without it a history-filled row
                    # (native Map state: no NodeRun pre-creates the row) can
                    # never be chain-verified and coverage sticks at partial.
                    "source_event_id",
                    "previous_source_event_id",
                )
                if k in entry
            }
            if exec_repo.advance_step_lifecycle(
                tenant_id,
                execution_id,
                step_name,
                epoch,
                status=node_status,
                lifecycle_attrs=attrs,
            ):
                written += 1

        # Terminal sweep: a failed/timed_out/aborted execution must not leave any
        # step showing running/pending. ExecutionStatus and NodeStatus share the
        # same terminal string values, so map directly. Re-read the steps AFTER
        # the history-fill above — SFN history often shows the failing state as
        # "entered but not exited" (a JSONPath/parameter error emits no per-task
        # terminal event), so the fill just wrote it as `running`; sweeping the
        # pre-fill snapshot would miss it.
        swept = 0
        if status in ("failed", "timed_out", "aborted"):
            terminal_node = NodeStatus(status)
            for s in exec_repo.list_step_executions(tenant_id, execution_id):
                if s.status not in (NodeStatus.RUNNING, NodeStatus.PENDING):
                    continue
                sweep_attrs: dict[str, Any] = {}
                # Attribute the execution's error to the node that was still
                # in-flight when the run failed (best-effort — it's the failing one).
                if terminal_node == NodeStatus.FAILED:
                    if error_type:
                        sweep_attrs["error_type"] = error_type
                    if error_message:
                        sweep_attrs["error_message"] = error_message
                if exec_repo.advance_step_lifecycle(
                    tenant_id,
                    execution_id,
                    s.step_name,
                    s.attempt,
                    status=terminal_node,
                    lifecycle_attrs=sweep_attrs,
                ):
                    swept += 1

        # Playback sees what the LIVE ingest projected, and for a Task whose
        # failure was caught (a failure output, or on_failure: continue) that is
        # a step.completed from the named TaskStateExited — the TaskFailed itself
        # carries no state name and is never projected. The row above was
        # corrected to failed from history; without an event saying so the canvas
        # played the step back green while the step list showed it Failed.
        # Emit the history's verdict as a canonical step.failed at the same
        # recorded instant; the Playback reducer lets a failure at the same
        # instant win over the misread exit. Deterministic identity makes this
        # idempotent across the fast path and the reconciler sweep.
        corrections = build_failed_step_corrections(history_entries, tenant_id, execution_id)
        if corrections:
            from infra.event_queue import send_canonical_events

            send_canonical_events(corrections)

        logger.info(
            "Ingested step timeline from SFN history",
            extra={
                "execution_id": execution_id,
                "steps_written": written,
                "steps_corrected": corrected,
                "steps_swept": swept,
                "failure_corrections_emitted": len(corrections),
            },
        )

        # Per-task dead-letter (class-routed). On a non-success terminal run,
        # enqueue every FAILED step to the step-failure DLQ, routed by error
        # class (throttled/transient → auto_redrive; permanent/contract/
        # credential/timeout/unrecognized → human_review). Best-effort: the
        # step rows are the source of truth, so a DLQ-send failure never fails
        # ingest (infra.step_dlq swallows + metrics). No-op when the DLQ URL is
        # unset (feature ships dark, enabled per environment).
        if status in ("failed", "timed_out", "aborted"):
            _dead_letter_failed_steps(
                exec_repo,
                tenant_id=tenant_id,
                execution_id=execution_id,
                pipeline_id=pipeline_id,
                fallback_error_type=error_type,
                fallback_error_message=error_message,
            )
    except Exception:  # noqa: BLE001 — never fail execution ingest on step-ingest
        logger.exception(
            "Step-timeline ingest failed (reconciler sweep will retry)",
            extra={"execution_id": execution_id},
        )


def _dead_letter_failed_steps(
    exec_repo: Any,
    *,
    tenant_id: str,
    execution_id: str,
    pipeline_id: str,
    fallback_error_type: str | None,
    fallback_error_message: str | None,
) -> None:
    """Enqueue each FAILED step of a terminal run to the class-routed step DLQ.

    Best-effort: any failure here is logged and swallowed — the durable step
    rows already recorded the failure.
    """
    try:
        from domain.models import NodeStatus
        from domain.step_dlq import (
            build_step_failure_record,
            is_intentional_stop,
            is_synthetic_failure_row,
        )
        from infra.step_dlq import send_step_failures

        # Resolve THIS pipeline's own step-failure DLQ URL from its resource
        # manifest (per-pipeline, self-contained — created at deploy, torn down
        # on undeploy). No manifest / no queue → skip (the pipeline predates the
        # feature or its deploy did not provision one).
        dlq_url = _resolve_pipeline_step_dlq_url(tenant_id, pipeline_id)
        if not dlq_url:
            return

        records = []
        failed_rows = [
            s
            for s in exec_repo.list_step_executions(tenant_id, execution_id)
            if s.status == NodeStatus.FAILED
        ]
        failed_pairs = [(s.step_name, getattr(s, "node_instance_id", None)) for s in failed_rows]
        for s in failed_rows:
            # A fail-execution step stopped the run on purpose (and a wave's
            # Parallel row carries the same error): nothing to review or redrive.
            if is_intentional_stop(getattr(s, "error_type", None) or fallback_error_type):
                continue
            # The compiler's {state}__failed states only
            # re-state the node's failure; one DLQ record per failure, not two.
            if is_synthetic_failure_row(s.step_name, failed_pairs):
                continue
            records.append(
                build_step_failure_record(
                    tenant_id=tenant_id,
                    pipeline_id=pipeline_id or "",
                    execution_id=execution_id,
                    step_name=s.step_name,
                    error_type=getattr(s, "error_type", None) or fallback_error_type,
                    error_message=getattr(s, "error_message", None) or fallback_error_message,
                    node_type=getattr(s, "node_type", "") or "",
                    node_version=getattr(s, "node_version", "") or "",
                    attempt=int(getattr(s, "attempt", 0) or 0),
                    node_run_id=getattr(s, "node_run_id", "") or "",
                    error_json_uri=getattr(s, "error_json_uri", "") or "",
                    failed_at=getattr(s, "end_time", "") or "",
                )
            )
        if records:
            sent = send_step_failures(records, queue_url=dlq_url)
            logger.info(
                "Dead-lettered failed steps",
                extra={"execution_id": execution_id, "count": len(records), "sent": sent},
            )
    except Exception:  # noqa: BLE001 — DLQ is best-effort, rows are the truth
        logger.exception(
            "Step-failure dead-letter enqueue failed",
            extra={"execution_id": execution_id},
        )


def _resolve_pipeline_step_dlq_url(tenant_id: str, pipeline_id: str) -> str:
    """Return the pipeline's per-pipeline step-DLQ URL from its manifest, or ''."""
    if not pipeline_id:
        return ""
    try:
        from domain.resource_manifest import ResourceManifest

        pipe_repo = _get_pipeline_repository()
        # `PipelineRepository.get` — this called a `get_pipeline` that never
        # existed, the AttributeError landed in the except below at DEBUG level,
        # and every deployed run resolved to "": the per-step dead-letter path
        # had never fired anywhere. The tests mocked this resolver away, so
        # nothing noticed until a deployed failed run produced no DLQ record.
        pipeline = pipe_repo.get(tenant_id, pipeline_id)
        raw = getattr(pipeline, "resource_manifest", None) if pipeline else None
        if not raw:
            return ""
        manifest = raw if isinstance(raw, ResourceManifest) else ResourceManifest.from_dict(raw)
        return manifest.step_dlq_url or ""
    except Exception:  # noqa: BLE001 — best-effort resolution
        # WARNING, not DEBUG: a resolver that fails on every call is a silent
        # feature outage, and DEBUG is filtered out in a deployed Lambda.
        logger.warning(
            "Could not resolve pipeline step-DLQ URL; failed steps will not be dead-lettered",
            extra={"pipeline_id": pipeline_id},
            exc_info=True,
        )
        return ""


# Terminal SFN status → async-job child-status vocabulary (media-lake.nodes).
# Mirrors the parent_execution_id bridge below; ABORTED/TIMED_OUT stay distinct
# so the parked external-sfn-step fails class-preserved, never a generic timeout.
_EXTERNAL_SFN_TERMINAL_STATUS: dict[str, tuple[str, str]] = {
    "SUCCEEDED": ("completed", ""),
    "FAILED": ("failed", "NodePermanentError"),
    "TIMED_OUT": ("timed_out", "NodeTimeoutError"),
    "ABORTED": ("aborted", "ChildExecutionAborted"),
}


def _bridge_external_sfn_completion(
    *,
    external_ref: dict[str, Any],
    sfn_status: str,
    raw_output: str | None,
    error: str,
    cause: str,
    execution_arn: str,
) -> None:
    """Bridge an external-sfn-step target's terminal state to the async-job router.

    The external-sfn-step node parks on a task token and starts a customer-owned
    state machine that is NOT Media Lake-aware and never calls the completion
    webhook. The node stamps a ``_medialake_external_ref`` marker
    (``{tenant_id, job_id, event_source}``) into the external input; that marker
    rides the external execution's "Step Functions Execution Status Change" event
    here. On a terminal state we publish the ``NodeExternalJobCompleted`` the
    AsyncJobCompletionRouter correlates on (media-lake.nodes, job_id == the
    marker's job_id == the external execution name), resuming the parked step
    with the external output (success) or failing it class-preserved.

    No-op on non-terminal (RUNNING) status.
    """
    mapped = _EXTERNAL_SFN_TERMINAL_STATUS.get(sfn_status)
    if mapped is None:
        return
    child_status, default_error_class = mapped
    job_id = str(external_ref.get("job_id") or "")
    tenant_id = str(external_ref.get("tenant_id") or "")

    output_dict: dict[str, Any] | None = None
    if child_status == "completed":
        parsed = _parse_sfn_input(raw_output)
        output_dict = parsed if isinstance(parsed, dict) else None
        error_class = ""
        error_msg = ""
    else:
        error_class = error or default_error_class
        error_msg = cause or f"External execution {execution_arn} ended: {sfn_status}"

    publish_event(
        NodeExternalJobCompleted(
            job_id=job_id,
            tenant_id=tenant_id,
            status=child_status,
            error_class=error_class,
            error=error_msg,
            child_execution_id=_extract_execution_id(execution_arn),
            output=output_dict,
        )
    )
    logger.info(
        "Bridged external SFN terminal state to async-job router",
        extra={
            "job_id": job_id,
            "tenant_id": tenant_id,
            "external_status": sfn_status,
            "child_status": child_status,
            "execution_arn": execution_arn,
        },
    )


@tracer.capture_method
def _process_record(record: dict[str, Any]) -> None:
    """Process a single SQS record containing an EventBridge SFN status change event.

    Handles both direct events (from primary region) and forwarded satellite
    events where the detail is wrapped inside ``detail.original`` with
    ``detail.sourceRegion`` and ``detail.sourceAccountId`` enrichment fields
    added by the satellite EventBridge forwarding rule InputTransformer.
    """
    # Parse SQS body → EventBridge event
    body = json.loads(record.get("body", "{}"))
    detail = body.get("detail", {})
    detail_type = body.get("detail-type", "")

    if detail_type != "Step Functions Execution Status Change":
        logger.debug("Skipping non-SFN event", extra={"detail_type": detail_type})
        return

    # Detect forwarded satellite events: detail contains "original" wrapper
    source_region: str = ""
    source_account_id: str = ""
    if "original" in detail and "sourceRegion" in detail:
        source_region = detail.get("sourceRegion", "")
        source_account_id = detail.get("sourceAccountId", "")
        detail = detail["original"]
        logger.info(
            "Processing forwarded satellite execution event",
            extra={"source_region": source_region, "source_account_id": source_account_id},
        )

    # NOTE: SFN status-change events include these keys with an explicit JSON
    # ``null`` when not applicable (e.g. a non-versioned run reports
    # stateMachineVersionArn: null, error: null). ``dict.get(k, "")`` returns
    # ``None`` in that case (the key exists), which fails string validation on
    # the Execution model — so coerce every string field with ``or ""``.
    execution_arn = detail.get("executionArn") or ""
    state_machine_arn = detail.get("stateMachineArn") or ""
    # As-ran identity: when a run is started against an
    # environment alias, SFN reports the resolved immutable version ARN and the
    # alias ARN on the status-change event. Persisting them binds the execution
    # to the exact definition that ran for Visual Replay / Re-run.
    sfn_version_arn = detail.get("stateMachineVersionArn") or ""
    sfn_alias_arn = detail.get("stateMachineAliasArn") or ""
    # The as-ran pipeline version = the numeric suffix of the SFN version ARN
    # (``…:stateMachine:{name}:{N}``), which the provisioner publishes 1:1 with
    # each pipeline deploy. Surfaced on the execution so the hub/detail show
    # "which version of the pipeline ran".
    pipeline_version = _parse_version_number(sfn_version_arn)
    sfn_status = detail.get("status") or ""
    start_date = detail.get("startDate")
    stop_date = detail.get("stopDate")
    error = detail.get("error") or ""
    cause = detail.get("cause") or ""
    # The redrive epoch this status change belongs to (0 for the first run).
    # Bounds the terminal history read to that epoch.
    redrive_count = _optional_int(detail.get("redriveCount"))

    # Parse SFN input to extract pipeline_id and tenant_id. The compiled state
    # machine nests execution context under ``context`` (pipeline_id, tenant_id,
    # execution_id, ...); older/synthetic inputs may carry them at the top
    # level. Prefer ``context`` and fall back to the top level so both shapes
    # resolve.
    sfn_input = _parse_sfn_input(detail.get("input"))
    sfn_context = sfn_input.get("context", {}) or {}
    pipeline_id = sfn_context.get("pipeline_id") or sfn_input.get("pipeline_id", "")
    tenant_id = sfn_context.get("tenant_id") or sfn_input.get("tenant_id", "")

    # External-SFN completion bridge: an external-sfn-step target is a
    # customer-owned state machine with no Media Lake ``context`` block — it
    # carries the node's ``_medialake_external_ref`` marker instead. Bridge its
    # terminal state to the async-job router so the parked step resumes; runs
    # BEFORE the pipeline_id/tenant_id guard (which would otherwise drop it).
    external_ref = sfn_input.get("_medialake_external_ref")
    if isinstance(external_ref, dict) and external_ref.get("job_id"):
        _bridge_external_sfn_completion(
            external_ref=external_ref,
            sfn_status=sfn_status,
            raw_output=detail.get("output"),
            error=error,
            cause=cause,
            execution_arn=execution_arn,
        )
        return

    if not pipeline_id or not tenant_id:
        logger.warning(
            "Missing pipeline_id or tenant_id in SFN input",
            extra={"execution_arn": execution_arn, "sfn_input": sfn_input},
        )
        return

    execution_id = _extract_execution_id(execution_arn)
    status = _SFN_STATUS_MAP.get(sfn_status)
    if status is None:
        logger.warning("Unknown SFN status", extra={"sfn_status": sfn_status})
        return

    exec_repo = _get_execution_repository()
    now_epoch = int(time.time())

    if status == ExecutionStatus.RUNNING:
        pipeline = _find_pipeline(tenant_id, pipeline_id)
        if not _owns_run(pipeline, exec_repo, tenant_id, execution_id):
            _ignore_foreign_run(execution_arn, state_machine_arn, pipeline_id)
            return
        # Create new execution record. A run that outlives its pipeline has no name
        # to read any more; the id stands in for it.
        pipeline_name = pipeline.name if pipeline is not None else pipeline_id
        lineage_id = pipeline_lineage_id(
            pipeline_id, pipeline.source_template_id if pipeline is not None else None
        )
        start_time_iso = (
            _epoch_millis_to_iso(start_date)
            if start_date
            else datetime.now(UTC).isoformat().replace("+00:00", "Z")
        )

        # Subject-asset + secret-free trigger-input persistence.
        input_subjects = _extract_input_subjects(sfn_input)
        involved = _involved_asset_ids(input_subjects)
        trigger_input = mask_secrets(sfn_input.get("context", {}).get("trigger_input")) or None
        # Pointer to the run's persisted trigger payload, stamped into the SFN
        # context by the trigger worker. This is what makes Re-run work: the
        # inline ``trigger_input`` above is only ever present for paths that put
        # the payload in SFN state, and the trigger worker deliberately does not
        # (metadata-only input), so without this pointer every Re-run replayed
        # an empty payload and the first content node could resolve no source.
        trigger_input_uri = str(sfn_input.get("context", {}).get("trigger_input_uri") or "") or None

        execution = Execution(
            execution_id=execution_id,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            pipeline_name=pipeline_name,
            pipeline_lineage_id=lineage_id,
            pipeline_version=pipeline_version,
            status=ExecutionStatus.RUNNING,
            state_machine_arn=state_machine_arn,
            execution_arn=execution_arn,
            sfn_version_arn=sfn_version_arn,
            sfn_alias_arn=sfn_alias_arn,
            start_time=start_time_iso,
            # A `running` execution never carries a ttl (never expires
            # mid-flight). ttl is set only at terminal time (below); a separate
            # max-runtime guard bounds stuck runs.
            ttl=None,
            source_region=source_region or None,
            source_account_id=source_account_id or None,
            environment_id=sfn_input.get("context", {}).get("environment_id"),
            # The trigger worker records what started the run (e.g.
            # "media-lake.assets/AssetCreated") in the SFN input context; carry
            # it onto the record so the list Trigger column + trigger-source filter work.
            trigger_source=sfn_context.get("trigger_source"),
            environment_slug=sfn_context.get("environment_slug")
            or sfn_context.get("environment_id"),
            input_subjects=input_subjects,
            involved_assets=involved,
            trigger_input=trigger_input,
            trigger_input_uri=trigger_input_uri,
        )

        try:
            exec_repo.create_execution(tenant_id, execution)
        except ValueError:
            # Already exists — backfill identity fields only. Crucially, do NOT
            # force status back to RUNNING: an out-of-order batch may have
            # already written the terminal status (see the terminal-upsert path),
            # and downgrading it would leave the run stuck "running" forever.
            updates_map: dict[str, Any] = {
                "state_machine_arn": state_machine_arn,
                "execution_arn": execution_arn,
            }
            if sfn_version_arn:
                updates_map["sfn_version_arn"] = sfn_version_arn
            if pipeline_version is not None:
                updates_map["pipeline_version"] = pipeline_version
            if sfn_alias_arn:
                updates_map["sfn_alias_arn"] = sfn_alias_arn
            if source_region:
                updates_map["source_region"] = source_region
            if source_account_id:
                updates_map["source_account_id"] = source_account_id
            exec_repo.update_execution(tenant_id, execution_id, updates_map)

            # Merge-around: the trigger worker may have created
            # the row SKELETON first (identity + run_group_id, written
            # exclusively by the worker). In that case the conditional create
            # above lost the race and the plain backfill wrote only ARNs —
            # merge the RUNNING creation fields via if_not_exists so the row
            # gains status/start_time/name/assets without ever overwriting a
            # value another writer (worker or terminal upsert) already owns.
            defaults: dict[str, Any] = {
                "type": "EXECUTION",
                "status": ExecutionStatus.RUNNING.value,
                "start_time": start_time_iso,
                "pipeline_name": pipeline_name,
                "pipeline_lineage_id": lineage_id,
            }
            if input_subjects:
                defaults["input_subjects"] = input_subjects
            if involved:
                defaults["involved_assets"] = involved
            if trigger_input is not None:
                defaults["trigger_input"] = trigger_input
            if trigger_input_uri:
                defaults["trigger_input_uri"] = trigger_input_uri
            trigger_src = sfn_context.get("trigger_source")
            if trigger_src:
                defaults["trigger_source"] = trigger_src
            try:
                exec_repo.merge_execution_defaults(tenant_id, execution_id, defaults)
            except Exception:  # noqa: BLE001 — merge is best-effort backfill
                logger.warning(
                    "Failed to merge execution defaults on create collision",
                    extra={"execution_id": execution_id},
                )

        logger.info(
            "Created execution record",
            extra={"execution_id": execution_id, "pipeline_id": pipeline_id},
        )

        # Publish ExecutionStarted domain event. run_group_id rides
        # the SFN context so the realtime bridge fans out to the
        # executions:rungroup:{id} channel for bin live counts. asset_ids +
        # correlation_id make it subject-bearing like Completed/Failed, so a
        # pipeline-event-trigger on "Execution Started" can synthesise a subject
        # instead of being refused at the trigger worker's envelope gate.
        publish_event(
            ExecutionStarted(
                execution_id=execution_id,
                pipeline_id=pipeline_id,
                tenant_id=tenant_id,
                source_region=source_region,
                source_account_id=source_account_id,
                run_group_id=str(sfn_context.get("run_group_id") or ""),
                asset_ids=involved,
                correlation_id=str(sfn_context.get("correlation_id") or ""),
                trigger_source=str(sfn_context.get("trigger_source") or ""),
            )
        )

    else:
        # Terminal state — update existing execution record
        duration = _calculate_duration(start_date, stop_date)
        updates: dict[str, Any] = {
            "status": status.value,
        }

        if stop_date:
            # end_time is an ISO-8601 string on the Execution model (matching
            # start_time). Writing an int here made the detail endpoint reject
            # the row ("end_time: Input should be a valid string") when it
            # rehydrates the model, even though the list projection tolerated it.
            updates["end_time"] = _epoch_millis_to_iso(stop_date)

        if duration is not None:
            updates["duration_seconds"] = duration

        # The run's error fields describe how THIS attempt ended. A resumed run that
        # succeeds, or fails with a different error, must not keep the error of the
        # attempt before it, so a field this event does not carry is removed.
        if error:
            updates["error_type"] = error
        if cause:
            updates["error_message"] = cause
        stale_error_fields = [f for f in ("error_type", "error_message") if f not in updates]

        # Backfill as-ran identity if the terminal event is the first to carry it.
        if sfn_version_arn:
            updates["sfn_version_arn"] = sfn_version_arn
        if sfn_alias_arn:
            updates["sfn_alias_arn"] = sfn_alias_arn
        if pipeline_version is not None:
            updates["pipeline_version"] = pipeline_version

        if source_region:
            updates["source_region"] = source_region
        if source_account_id:
            updates["source_account_id"] = source_account_id

        # Set ttl ONLY now that the run is terminal, measured from
        # terminal time using the configurable Hot Window (default 90d).
        updates["ttl"] = now_epoch + _hot_window_seconds()

        # Events are ordered by their redrive count (0 for the first attempt): the row
        # refuses an event of an attempt it has already moved past, so a late or
        # replayed FAILED of the first attempt cannot undo a Resume.
        from infra.repositories import StaleExecutionEvent

        try:
            exec_repo.update_execution(
                tenant_id,
                execution_id,
                updates,
                remove=stale_error_fields,
                event_redrive_count=redrive_count or 0,
            )
        except StaleExecutionEvent:
            logger.warning(
                "Ignoring a terminal event of an earlier redrive attempt",
                extra={
                    "execution_id": execution_id,
                    "status": status.value,
                    "redrive_count": redrive_count or 0,
                },
            )
            return
        except ClientError as exc:
            # Out-of-order batch: a fast run (e.g. a JSONPath/parameter error that
            # fails in <100ms) can deliver RUNNING and the terminal event in the
            # SAME SQS batch, processed FAILED-before-RUNNING. The terminal update
            # then finds no record yet (attribute_exists(PK) guard fails) and,
            # without this, the later RUNNING create wins → the row is stuck
            # "running" forever. Upsert a terminal record instead so the terminal
            # state is never lost; the trailing RUNNING event is then rejected by
            # create_execution's guard (already-exists) and dropped.
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                logger.exception(
                    "Failed to update execution record",
                    extra={"execution_id": execution_id, "status": status.value},
                )
                raise
            # No row and no pipeline of ours: the run is another environment's.
            # (With a row, the update above would have succeeded.)
            pipeline = _find_pipeline(tenant_id, pipeline_id)
            if pipeline is None:
                _ignore_foreign_run(execution_arn, state_machine_arn, pipeline_id)
                return
            logger.warning(
                "Terminal event arrived before RUNNING (out-of-order batch); "
                "upserting terminal execution record",
                extra={"execution_id": execution_id, "status": status.value},
            )
            terminal_input_subjects = _extract_input_subjects(sfn_input)
            terminal_exec = Execution(
                execution_id=execution_id,
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                pipeline_name=pipeline.name,
                pipeline_lineage_id=pipeline_lineage_id(pipeline_id, pipeline.source_template_id),
                pipeline_version=pipeline_version,
                status=status,
                state_machine_arn=state_machine_arn,
                execution_arn=execution_arn,
                sfn_version_arn=sfn_version_arn,
                sfn_alias_arn=sfn_alias_arn,
                start_time=_epoch_millis_to_iso(start_date)
                if start_date
                else datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                end_time=_epoch_millis_to_iso(stop_date) if stop_date else None,
                duration_seconds=duration,
                error_type=error or None,
                error_message=cause or None,
                ttl=now_epoch + _hot_window_seconds(),
                source_region=source_region or None,
                source_account_id=source_account_id or None,
                environment_id=sfn_context.get("environment_id"),
                trigger_source=sfn_context.get("trigger_source"),
                environment_slug=sfn_context.get("environment_slug")
                or sfn_context.get("environment_id"),
                input_subjects=terminal_input_subjects,
                involved_assets=_involved_asset_ids(terminal_input_subjects),
                trigger_input=mask_secrets(sfn_context.get("trigger_input")) or None,
                # Same Re-run pointer as the RUNNING path — an out-of-order
                # terminal event must not produce a row that Re-run cannot replay.
                trigger_input_uri=str(sfn_context.get("trigger_input_uri") or "") or None,
            )
            try:
                exec_repo.create_execution(tenant_id, terminal_exec)
            except ValueError:
                # It DID exist after all (a concurrent RUNNING create landed
                # between our update and create) — retry the update, which now
                # finds the row.
                exec_repo.update_execution(tenant_id, execution_id, updates)
        except Exception:
            logger.exception(
                "Failed to update execution record",
                extra={"execution_id": execution_id, "status": status.value},
            )
            raise

        logger.info(
            "Updated execution record",
            extra={
                "execution_id": execution_id,
                "status": status.value,
                "duration_seconds": duration,
            },
        )

        # Populate the per-step timeline from authoritative SFN history now that
        # the run is terminal (via the history reconciler). This
        # runs on the terminal event only (never the hot RUNNING path) and is
        # idempotent + best-effort — a failure here must not fail execution-level
        # ingest, since the reconciler sweep can repair it later.
        _ingest_step_timeline(
            exec_repo,
            tenant_id,
            execution_id,
            execution_arn,
            status.value,
            pipeline_id=pipeline_id,
            error_type=error,
            error_message=cause,
            redrive_count=redrive_count,
        )

        # Publish domain event based on terminal status. run_group_id
        # rides the SFN context so terminal updates reach the rungroup channel.
        run_group_id = str(sfn_context.get("run_group_id") or "")
        # Initiator (the user who launched this run) also rides the SFN context
        # so completion notifications can reach whoever kicked it off — the
        # agent-launched-workflow golden path. Empty for event/system triggers.
        initiator_user_id = str(sfn_context.get("initiator_user_id") or "")
        # Subject + correlation for chaining: a pipeline-event-trigger downstream
        # needs a subject it can synthesise an envelope from, and the same
        # correlation root so the chained run joins this one's story.
        terminal_asset_ids = _involved_asset_ids(_extract_input_subjects(sfn_input))
        terminal_correlation_id = str(sfn_context.get("correlation_id") or "")
        if status == ExecutionStatus.SUCCEEDED:
            publish_event(
                ExecutionCompleted(
                    execution_id=execution_id,
                    pipeline_id=pipeline_id,
                    tenant_id=tenant_id,
                    duration_seconds=duration or 0,
                    source_region=source_region,
                    source_account_id=source_account_id,
                    run_group_id=run_group_id,
                    initiator_user_id=initiator_user_id,
                    asset_ids=terminal_asset_ids,
                    correlation_id=terminal_correlation_id,
                )
            )
        elif status in (ExecutionStatus.FAILED, ExecutionStatus.TIMED_OUT, ExecutionStatus.ABORTED):
            publish_event(
                ExecutionFailed(
                    execution_id=execution_id,
                    pipeline_id=pipeline_id,
                    tenant_id=tenant_id,
                    error_type=error,
                    error_message=cause,
                    source_region=source_region,
                    source_account_id=source_account_id,
                    run_group_id=run_group_id,
                    initiator_user_id=initiator_user_id,
                    asset_ids=terminal_asset_ids,
                    correlation_id=terminal_correlation_id,
                )
            )

        # Composition bridge: a SPAWNED child execution's
        # terminal state resumes the parent's parked invoke-pipeline step.
        # The trigger worker put parent lineage into the SFN context; publish
        # a NodeExternalJobCompleted completion the async-job router
        # correlates on (media-lake.nodes, job_id == child execution id).
        parent_execution_id = str(sfn_context.get("parent_execution_id") or "")
        # A child started by "One per item, don't wait" has no parked step to resume.
        if parent_execution_id and sfn_context.get("parent_awaits") is not False:
            if status == ExecutionStatus.SUCCEEDED:
                child_status = "completed"
                child_error_class = ""
                child_error = ""
            elif status == ExecutionStatus.ABORTED:
                # Distinct aborted-child failure — never a generic timeout.
                child_status = "aborted"
                child_error_class = "ChildExecutionAborted"
                child_error = cause or f"Child execution {execution_id} was aborted"
            elif status == ExecutionStatus.TIMED_OUT:
                child_status = "timed_out"
                child_error_class = "NodeTimeoutError"
                child_error = cause or f"Child execution {execution_id} timed out"
            else:
                child_status = "failed"
                # Preserve the child's terminal error class where mapped so the
                # parent step's Retry/Catch semantics see the taxonomy.
                child_error_class = error or "NodePermanentError"
                child_error = cause or f"Child execution {execution_id} failed"
            publish_event(
                NodeExternalJobCompleted(
                    job_id=execution_id,
                    tenant_id=tenant_id,
                    status=child_status,
                    error_class=child_error_class,
                    error=child_error,
                    child_execution_id=execution_id,
                    child_pipeline_id=pipeline_id,
                )
            )
            logger.info(
                "Bridged child terminal state to parent resume path",
                extra={
                    "child_execution_id": execution_id,
                    "parent_execution_id": parent_execution_id,
                    "child_status": child_status,
                },
            )

    # Direct canonical production: one execution.* event per
    # processed status observation, identity minted from the EventBridge
    # event id. Best-effort by design — the row write above is the source of
    # truth; a failed enqueue is surfaced by coverage reconciliation.
    moment_millis = stop_date if status != ExecutionStatus.RUNNING else start_date
    canonical = build_canonical_execution_event(
        eventbridge_event_id=str(body.get("id") or ""),
        tenant_id=tenant_id,
        execution_id=execution_id,
        pipeline_id=pipeline_id,
        status=status,
        moment_iso=_epoch_millis_to_iso(moment_millis) if moment_millis else "",
        pipeline_version=pipeline_version,
        sfn_version_arn=sfn_version_arn,
        duration_seconds=duration if status != ExecutionStatus.RUNNING else None,
        error=error,
        cause=cause,
        correlation_id=str(sfn_context.get("correlation_id") or ""),
        run_group_id=str(sfn_context.get("run_group_id") or ""),
        parent_execution_id=str(sfn_context.get("parent_execution_id") or ""),
    )
    if canonical is not None:
        from infra.event_queue import send_canonical_events

        send_canonical_events([canonical])


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS event handler — process SFN execution status change events.

    Expected event shape (SQS → Lambda):
    {
        "Records": [{
            "body": "{\"detail-type\": \"Step Functions Execution Status Change\", ...}"
        }]
    }

    Returns the partial-batch response the event source mapping is configured
    for (``report_batch_item_failures=True`` in ``pipelines_service_stack``). A
    record that raised is reported in ``batchItemFailures`` so SQS redelivers it;
    previously every failure was logged and the whole batch acknowledged, which
    meant a terminal event whose ``ExecutionCompleted`` publish never happened
    was silently lost — and with it every pipeline chained on that completion.
    """
    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return {"batchItemFailures": []}

    failures: list[dict[str, str]] = []

    for record in records:
        message_id = str(record.get("messageId") or "")
        try:
            _process_record(record)
        except Exception:
            logger.exception(
                "Failed to process execution event",
                extra={"message_id": message_id or "unknown"},
            )
            if message_id:
                failures.append({"itemIdentifier": message_id})

    if failures:
        logger.warning(
            "Some execution events failed processing; reported for redelivery",
            extra={"failed": len(failures), "total": len(records)},
        )

    return {"batchItemFailures": failures}
