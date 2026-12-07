"""SFN CloudWatch-Logs subscription → step lifecycle ingest.

Owns the *lifecycle* attributes of step-execution rows (status, timing,
branch_taken, item_count, error) for every SFN state — including aborts,
timeouts, waits, and human-approval — sourced from the state machine's
CloudWatch Logs (log level ALL, without execution data). I/O attributes
are owned by the separate node-middleware consumer.

Ingestion discipline: each history event is normalized to the canonical
:class:`NodeStatus` and applied via an attribute-scoped, epoch-guarded
conditional ``UpdateItem`` (``ExecutionRepository.advance_step_lifecycle``) so
out-of-order / at-least-once delivery never regresses a newer state and the two
disjoint writers never clobber. No ``GetExecutionHistory`` polling.

Input: a CloudWatch Logs subscription payload (gzipped in production; the AWS
Logs → Lambda integration delivers ``{"awslogs": {"data": "<base64 gzip>"}}``).
Each log event's ``message`` is a JSON SFN history entry with ``type``,
``id``, ``previous_event_id``, an ``execution_arn``, and a type-specific detail
object carrying the state ``name``.

Tenant resolution: the payload envelope's ``logGroup`` is the only tenant
signal available — log events themselves carry none. The pipeline provisioner
therefore names each state machine's vended log group so it CONTAINS the owning
tenant and pipeline (see
:func:`shared_utilities.resource_naming.build_sfn_log_group_name`), and this
consumer parses it back with the matching reader. One group per pipeline, so
retention, subscription, and teardown are per-pipeline decisions.

On execution-terminal history events this
consumer also writes the re-execution readiness rails — ``effectivePathDigest``
(ordered effective step names) and ``branchDecisionDigest`` (resolved Choice
branches) — onto the execution record. These are **write-only** for now
(no reader); they exist so later branch-aware selective re-execution needs
no migration. Present on both real and test executions.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.models import NodeStatus

from shared_utilities import background_middleware
from shared_utilities.resource_naming import parse_sfn_log_group_name

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# SFN history event types → canonical node status. Only "load-bearing" lifecycle
# transitions are mapped; scheduling/heartbeat noise is ignored (returns None).
_HISTORY_TYPE_STATUS: dict[str, NodeStatus] = {
    "TaskStateEntered": NodeStatus.RUNNING,
    "TaskScheduled": NodeStatus.RUNNING,
    "TaskStarted": NodeStatus.RUNNING,
    "TaskSucceeded": NodeStatus.SUCCEEDED,
    "TaskStateExited": NodeStatus.SUCCEEDED,
    "TaskFailed": NodeStatus.FAILED,
    "TaskTimedOut": NodeStatus.TIMED_OUT,
    "TaskAborted": NodeStatus.ABORTED,
    # A state Step Functions cancelled (e.g. the sibling branch of a failed
    # Parallel). Kept in step with ``infra/sfn_history.py``, which fills the row as
    # aborted at terminal time. These events name no state, so this consumer
    # drops them unless a name is present; the terminal fill owns the row.
    "TaskStateAborted": NodeStatus.ABORTED,
    "ParallelStateAborted": NodeStatus.ABORTED,
    "MapStateAborted": NodeStatus.ABORTED,
    "MapStateEntered": NodeStatus.RUNNING,
    "MapStateSucceeded": NodeStatus.SUCCEEDED,
    "MapStateFailed": NodeStatus.FAILED,
    "ChoiceStateEntered": NodeStatus.RUNNING,
    "ChoiceStateExited": NodeStatus.SUCCEEDED,
    "WaitStateEntered": NodeStatus.RUNNING,
    "WaitStateExited": NodeStatus.SUCCEEDED,
    "ParallelStateEntered": NodeStatus.RUNNING,
    "ParallelStateSucceeded": NodeStatus.SUCCEEDED,
    "ParallelStateFailed": NodeStatus.FAILED,
    # Container states EXIT on success — SFN's CWL delivery does not reliably
    # include the *Succeeded variant for Parallel/Map, so without the Exited
    # mapping a wave/parallel/map row is stuck RUNNING forever. Safe with the
    # advance guard: terminal ranks are equal, so a late Exited can never
    # overwrite a FAILED row (and a failed container never exits normally).
    "ParallelStateExited": NodeStatus.SUCCEEDED,
    "MapStateExited": NodeStatus.SUCCEEDED,
    # Pass / Succeed / Fail states. The terminal history fill
    # (``infra/sfn_history.py``) has always written rows for these, with their
    # SFN event id as ordering evidence, but this consumer never projected a
    # canonical event for them. The coverage reconciler then found a terminal
    # row whose evidence event was missing and scored the run ``partial`` —
    # permanently, since nothing would ever produce that event. Every run
    # through a Pass (flow nodes, failure outputs, tolerated failures, Delay),
    # a Succeed (unrouted outcomes) or a Fail (error handlers, Fail Execution)
    # was affected. A Fail state has no Exited event: entering it IS failing.
    "PassStateEntered": NodeStatus.RUNNING,
    "PassStateExited": NodeStatus.SUCCEEDED,
    "SucceedStateEntered": NodeStatus.RUNNING,
    "SucceedStateExited": NodeStatus.SUCCEEDED,
    "FailStateEntered": NodeStatus.FAILED,
}

# Execution-terminal history event types. On these the run's effective path is
# final, so the readiness-rail digests are computed and written.
#: Step statuses that close a step, and therefore carry its end_time.
_TERMINAL_STATUSES = frozenset(
    {
        NodeStatus.SUCCEEDED,
        NodeStatus.FAILED,
        NodeStatus.TIMED_OUT,
        NodeStatus.ABORTED,
    }
)

_EXECUTION_TERMINAL_TYPES = frozenset(
    {
        "ExecutionSucceeded",
        "ExecutionFailed",
        "ExecutionTimedOut",
        "ExecutionAborted",
    }
)

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")

_repo = None


def _get_execution_repository():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import ExecutionRepository

        _repo = ExecutionRepository(_EXECUTIONS_TABLE)
    return _repo


def decode_cwl_payload(event: dict[str, Any]) -> dict[str, Any]:
    """Decode a CloudWatch Logs subscription payload into its full envelope.

    Returns the decoded object, which carries ``logGroup`` / ``logStream`` /
    ``messageType`` alongside ``logEvents``. The whole envelope is returned
    rather than just the events because ``logGroup`` is the ONLY place the
    owning tenant appears — individual log events carry no tenant at all.

    Supports the real ``{"awslogs": {"data": "<base64 gzip>"}}`` envelope and a
    plain already-decoded dict.
    """
    if "awslogs" in event:
        raw = base64.b64decode(event["awslogs"]["data"])
        decoded: dict[str, Any] = json.loads(gzip.decompress(raw))
        return decoded
    return event


def decode_cwl_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Decode a CloudWatch Logs subscription payload into log-event dicts."""
    return list(decode_cwl_payload(event).get("logEvents", []))


def _extract_execution_id(execution_arn: str) -> str:
    return execution_arn.rsplit(":", 1)[-1] if execution_arn else ""


def parse_history_message(message: str) -> dict[str, Any] | None:
    """Parse one SFN history log message into a normalized lifecycle update.

    Returns a dict with ``execution_id``, ``step_name``, ``status`` (canonical),
    and any of ``error_type``/``error_message``/``branch_taken``/``item_count``,
    or ``None`` when the entry is not a load-bearing lifecycle transition or is
    missing a resolvable state name.
    """
    try:
        entry = json.loads(message)
    except (json.JSONDecodeError, TypeError):
        return None

    ev_type = entry.get("type", "")
    status = _HISTORY_TYPE_STATUS.get(ev_type)
    if status is None:
        return None

    # The state name + details live in a type-specific detail object; SFN uses
    # keys like taskStateEnteredEventDetails, stateExitedEventDetails, etc.
    detail = _find_detail(entry)
    step_name = detail.get("name") if detail else None
    execution_arn = entry.get("execution_arn") or entry.get("executionArn") or ""
    execution_id = _extract_execution_id(execution_arn)
    if not step_name or not execution_id:
        return None

    result: dict[str, Any] = {
        "execution_id": execution_id,
        "step_name": step_name,
        "status": status,
        "epoch": _redrive_epoch(entry),
        # Raw SFN history type — the canonical-event family derives from the
        # TRANSITION KIND (Entered vs terminal), not just the mapped status.
        "history_type": ev_type,
    }

    # Playback ordering evidence: the SFN history event id and its
    # predecessor. The vended shape carries them as numeric strings on every
    # entry; both wire spellings are accepted. Persisted alongside the
    # lifecycle write so the advancing observation is identifiable and the
    # canonical event's execution_sequence has a durable anchor.
    source_event_id = entry.get("id", entry.get("event_id"))
    if source_event_id is not None and str(source_event_id).strip():
        result["source_event_id"] = str(source_event_id)
    previous_id = entry.get("previous_event_id", entry.get("previousEventId"))
    if previous_id is not None and str(previous_id).strip():
        result["previous_source_event_id"] = str(previous_id)

    # Timing must ride THIS write. The advance guard only lets a step advance to a
    # higher-ranked status, so whichever writer gets there first owns the row:
    # once this consumer sets SUCCEEDED, the later timing-bearing write from
    # execution_event_processor is rejected as a non-advance and the timestamps
    # are lost. Before this consumer was wired that processor was the only
    # writer, so timing landed by default — wiring per-step ingest without
    # carrying timing here silently emptied startTime/endTime/durationMs on every
    # step row. Each event already carries its own event_timestamp, so the
    # transition that observes a state is exactly the one that can time it.
    moment = _event_time_iso(entry)
    if moment:
        # Any RUNNING observation may open the step (the row keeps the first one;
        # TaskScheduled/TaskStarted stand in when the Entered event was lost).
        # A Fail state is entered and terminal in one observation, so it is both
        # the opening and the closing transition, as the history fill records it.
        if status == NodeStatus.RUNNING or ev_type.endswith("StateEntered"):
            result["start_time"] = moment
        if status in _TERMINAL_STATUSES:
            result["end_time"] = moment
    # Error detail (TaskFailed / *Failed carry error + cause).
    if status == NodeStatus.FAILED:
        if detail.get("error"):
            result["error_type"] = detail["error"]
        if detail.get("cause"):
            result["error_message"] = detail["cause"]
    return result


def _find_detail(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the detail object of an SFN history entry, in either wire shape.

    Step Functions exposes history in TWO different shapes and this consumer must
    handle the one it actually receives:

    * **CloudWatch Logs (vended)** — what a subscription filter delivers, and the
      only shape this worker ever sees in production. The detail object is a flat
      ``details`` key and sibling fields are snake_case
      (``execution_arn``, ``redrive_count``)::

          {"type": "TaskStateExited", "details": {"name": "image_proxy"},
           "execution_arn": "...", "redrive_count": "0"}

    * **GetExecutionHistory API** — camelCase, with a *type-specific* detail key
      such as ``taskStateEnteredEventDetails`` / ``stateExitedEventDetails``.

    Only the second shape was recognised originally, so in a deployed environment
    every event resolved to an empty detail, ``step_name`` was never found, and
    the whole batch was discarded (``applied: 0``) while looking healthy. Checking
    ``details`` FIRST is what makes the live path work; the ``*EventDetails``
    fallback keeps API-sourced entries parseable by the same function.
    """
    flat = entry.get("details")
    if isinstance(flat, dict) and flat:
        return flat
    for key, value in entry.items():
        if key.endswith("EventDetails") and isinstance(value, dict):
            return value
    return {}


def _event_time_iso(entry: dict[str, Any]) -> str:
    """Return the entry's ``event_timestamp`` as an ISO-8601 ``Z`` string.

    The vended shape carries epoch MILLISECONDS as a string. Timestamps are
    stored as ISO strings on the step row (matching the Execution model — writing
    an int makes the detail endpoint reject the row), so the conversion happens
    here. Returns ``""`` when absent or unparseable, which simply omits timing
    rather than writing a fabricated one.
    """
    raw = entry.get("event_timestamp", entry.get("eventTimestamp", ""))
    try:
        millis = int(raw)
    except (TypeError, ValueError):
        return ""
    if millis <= 0:
        return ""
    from datetime import UTC, datetime

    return datetime.fromtimestamp(millis / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _redrive_epoch(entry: dict[str, Any]) -> int:
    """Return the redrive epoch for a history entry (0 when absent/unparseable).

    The vended-log shape carries ``redrive_count`` on EVERY entry (as a string),
    so this consumer can key a step row to the epoch it truly belongs to instead
    of assuming the first run. That matters after a Resume redrive: without it,
    a redriven attempt would be written onto the original attempt's row.
    """
    raw = entry.get("redrive_count", entry.get("redriveCount", 0))
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _terminal_execution_id(message: str) -> str | None:
    """Return the execution id when the message is an execution-terminal event."""
    try:
        entry = json.loads(message)
    except (json.JSONDecodeError, TypeError):
        return None
    if entry.get("type", "") not in _EXECUTION_TERMINAL_TYPES:
        return None
    execution_arn = entry.get("execution_arn") or entry.get("executionArn") or ""
    return _extract_execution_id(execution_arn) or None


def write_path_digests(tenant_id: str, execution_id: str) -> bool:
    """Compute + persist the readiness-rail digests for a finished run.

    ``effectivePathDigest`` digests the ordered step names the run actually
    executed (skipped branches never get step rows, so the step collection IS
    the effective path); ``branchDecisionDigest`` digests the by-node map of
    Choice branches taken — ``{}`` (a deterministic constant) for linear runs.

    Write-only rails: no reader yet; persisted on both real and
    test executions. Returns True when the digests were written.
    """
    from domain.digests import (
        compute_branch_decision_digest,
        compute_effective_path_digest,
    )

    repo = _get_execution_repository()
    steps = repo.list_step_executions(tenant_id, execution_id)
    if not steps:
        return False

    # Latest attempt per step; ordered by first-seen start_time (stable for
    # status-absent rows, mirroring the timeline ordering).
    by_step: dict[str, Any] = {}
    order: list[str] = []
    for step in steps:
        if step.step_name not in by_step:
            by_step[step.step_name] = step
            order.append(step.step_name)
        elif step.attempt > by_step[step.step_name].attempt:
            by_step[step.step_name] = step
    order.sort(
        key=lambda name: (
            by_step[name].start_time is None,
            by_step[name].start_time or "",
        )
    )

    branch_choices = {
        name: by_step[name].branch_taken for name in order if by_step[name].branch_taken
    }

    return repo.write_execution_digests(
        tenant_id,
        execution_id,
        effective_path_digest=compute_effective_path_digest(order),
        branch_decision_digest=compute_branch_decision_digest(branch_choices),
    )


def canonical_event_for_parsed(parsed: dict[str, Any], tenant_id: str) -> dict[str, Any] | None:
    """Build the canonical step event for one parsed history entry.

    The event family derives from the TRANSITION KIND:

    * ``*StateEntered`` → ``step.started``
    * ``SUCCEEDED``-mapped terminals (``TaskSucceeded``, ``*StateExited``,
      ``*Succeeded``) → ``step.completed``
    * ``FAILED``/``TIMED_OUT``/``ABORTED`` terminals → ``step.failed`` (the
      specific status rides the ``status`` field)
    * Scheduling noise (``TaskScheduled``/``TaskStarted``) → no event.

    Returns ``None`` when no canonical event applies or the entry carries no
    SFN source id (identity cannot be minted without it).
    """
    from domain.playback_events import build_event_document

    source_event_id = parsed.get("source_event_id")
    if not source_event_id:
        return None
    history_type = str(parsed.get("history_type", ""))
    status: NodeStatus = parsed["status"]

    if history_type.endswith("StateEntered") and status == NodeStatus.RUNNING:
        # Entering a state starts it — except a Fail state, whose entry is
        # its terminal transition (mapped FAILED) and falls through below.
        event_type = "step.started"
        moment = parsed.get("start_time")
    elif status == NodeStatus.SUCCEEDED:
        event_type = "step.completed"
        moment = parsed.get("end_time")
    elif status in _TERMINAL_STATUSES:
        event_type = "step.failed"
        moment = parsed.get("end_time")
    else:
        return None  # RUNNING-mapped scheduling noise

    if not moment:
        # No usable observed moment → no timeline event (the guarded row
        # write still lands; fabricating a timestamp is worse than absence).
        return None

    error_category = None
    if parsed.get("error_type"):
        from domain.error_classes import classify_error_type

        error_category, _ = classify_error_type(parsed["error_type"])

    try:
        sequence: int | None = int(source_event_id)
    except (TypeError, ValueError):
        sequence = None

    return build_event_document(
        event_type=event_type,
        tenant_id=tenant_id,
        execution_id=parsed["execution_id"],
        redrive_epoch=int(parsed.get("epoch", 0) or 0),
        event_producer="sfn_events_ingest",
        fact_origin="sfn_history",
        source="sfn_history",
        source_identity=str(source_event_id),
        timestamp=str(moment),
        timestamp_source="sfn_history",
        execution_sequence=sequence,
        previous_source_event_id=parsed.get("previous_source_event_id"),
        step_name=parsed["step_name"],
        status=status.value,
        attempt=int(parsed.get("epoch", 0) or 0),
        error_type=parsed.get("error_type"),
        error_message=parsed.get("error_message"),
        error_category=error_category,
        source_record_type="STEP_EXECUTION",
    )


#: SFN Map iteration history types → the map.chunk.* canonical family.
_MAP_ITERATION_EVENT_TYPES: dict[str, str] = {
    "MapIterationStarted": "map.chunk.started",
    "MapIterationSucceeded": "map.chunk.completed",
    "MapIterationFailed": "map.chunk.failed",
    "MapIterationAborted": "map.chunk.failed",
}

#: Bounded map-run enrichment cache keyed
#: ``(tenant_id, execution_id, compiled_state_name, redrive_epoch)``.
#: FIFO-evicted; one Lambda container serves one deployment's pipelines, so a
#: few hundred keys comfortably covers concurrent map runs.
#:
#: RESOLVED VALUES ONLY. A cached ``None`` would be permanent for the container's
#: lifetime (nothing refreshes it, and FIFO eviction needs 256 distinct new keys),
#: so a step row that lands microseconds after the first ``MapIterationStarted``
#: — or one transient DynamoDB fault — would silently strip ``map_run_id``, and
#: with it ``chunk_id``, from every later chunk event of that map run.
_MAP_RUN_CACHE_LIMIT = 256
_map_run_cache: dict[tuple[str, str, str, int], str] = {}


def _resolve_map_run_id(
    tenant_id: str, execution_id: str, state_name: str, epoch: int
) -> str | None:
    """Resolve a Map state's ``map_run_id`` from its step row, bounded-cached.

    The prepare phase persists ``map_run_id`` on the map step row;
    MapIteration history carries only the compiled state name + index, so
    this lookup is the deterministic enrichment bridge. Unresolvable
    (row not yet written, or a pre-Map-node pipeline) → ``None``: the event
    is still emitted honestly, without derived chunk identity.

    An unresolved result is NOT cached — see ``_map_run_cache`` — so the next
    event for the same map run tries again. The lookup is a single point read on
    the step row, and only for Map states, so retrying is cheap; caching the
    negative was not.
    """
    key = (tenant_id, execution_id, state_name, epoch)
    cached = _map_run_cache.get(key)
    if cached is not None:
        return cached
    map_run_id: str | None = None
    try:
        step = _get_execution_repository().get_step_execution(
            tenant_id, execution_id, state_name, epoch
        )
        map_run_id = step.map_run_id if step is not None else None
    except Exception:  # noqa: BLE001 — enrichment must never fail ingestion
        logger.warning(
            "Map-run enrichment lookup failed",
            extra={"execution_id": execution_id, "state_name": state_name},
        )
    if map_run_id is None:
        return None
    if len(_map_run_cache) >= _MAP_RUN_CACHE_LIMIT:
        _map_run_cache.pop(next(iter(_map_run_cache)))
    _map_run_cache[key] = map_run_id
    return map_run_id


def canonical_map_chunk_event(message: str, tenant_id: str) -> dict[str, Any] | None:
    """Build a ``map.chunk.*`` canonical event from a MapIteration entry.

    ``map_run_id`` resolves through the bounded step-row cache;
    ``chunk_id = SHA256(map_run_id + chunk_index)`` is DERIVED, never looked
    up. ``chunk_key`` deliberately does not ride the event — it resolves from
    the immutable map-run manifest at read time, never reconstructed here.
    """
    try:
        entry = json.loads(message)
    except (json.JSONDecodeError, TypeError):
        return None
    event_type = _MAP_ITERATION_EVENT_TYPES.get(entry.get("type", ""))
    if event_type is None:
        return None

    detail = _find_detail(entry)
    state_name = detail.get("name")
    raw_index = detail.get("index")
    execution_id = _extract_execution_id(
        entry.get("execution_arn") or entry.get("executionArn") or ""
    )
    source_event_id = entry.get("id")
    moment = _event_time_iso(entry)
    if not state_name or not execution_id or source_event_id is None or not moment:
        return None
    try:
        chunk_index = int(raw_index)
    except (TypeError, ValueError):
        return None

    epoch = _redrive_epoch(entry)
    map_run_id = _resolve_map_run_id(tenant_id, execution_id, str(state_name), epoch)
    chunk_id: str | None = None
    if map_run_id:
        from domain.map_identity import compute_chunk_id

        chunk_id = compute_chunk_id(map_run_id, chunk_index)

    from domain.playback_events import build_event_document

    try:
        sequence: int | None = int(source_event_id)
    except (TypeError, ValueError):
        sequence = None
    return build_event_document(
        event_type=event_type,
        tenant_id=tenant_id,
        execution_id=execution_id,
        redrive_epoch=epoch,
        event_producer="sfn_events_ingest",
        fact_origin="sfn_history",
        source="sfn_history",
        source_identity=str(source_event_id),
        timestamp=moment,
        timestamp_source="sfn_history",
        execution_sequence=sequence,
        step_name=str(state_name),
        map_run_id=map_run_id,
        chunk_id=chunk_id,
        map_iteration_index=chunk_index,
        map_execution_mode="inline",
        source_record_type="STEP_EXECUTION",
    )


def canonical_redrive_event(message: str, tenant_id: str) -> dict[str, Any] | None:
    """Build ``execution.redrive_started`` from an ``ExecutionRedriven`` entry.

    SFN vended history delivers ``Execution*`` types through the existing
    subscription filter; this producer owns the family where delivery is
    verified (the resume route is the fallback producer otherwise).
    """
    try:
        entry = json.loads(message)
    except (json.JSONDecodeError, TypeError):
        return None
    if entry.get("type") != "ExecutionRedriven":
        return None
    execution_id = _extract_execution_id(
        entry.get("execution_arn") or entry.get("executionArn") or ""
    )
    source_event_id = entry.get("id")
    if not execution_id or source_event_id is None:
        return None

    from domain.playback_events import build_event_document

    moment = _event_time_iso(entry)
    if not moment:
        return None
    try:
        sequence: int | None = int(source_event_id)
    except (TypeError, ValueError):
        sequence = None
    return build_event_document(
        event_type="execution.redrive_started",
        tenant_id=tenant_id,
        execution_id=execution_id,
        redrive_epoch=_redrive_epoch(entry),
        event_producer="sfn_events_ingest",
        fact_origin="sfn_history",
        source="sfn_history",
        source_identity=str(source_event_id),
        timestamp=moment,
        timestamp_source="sfn_history",
        execution_sequence=sequence,
        source_record_type="EXECUTION",
    )


def _process_log_event(
    log_event: dict[str, Any], tenant_id: str
) -> tuple[bool, dict[str, Any] | None]:
    """Process one CloudWatch log event → guarded lifecycle write + canonical event.

    Args:
        log_event: One entry from the subscription payload's ``logEvents``.
        tenant_id: Tenant resolved once from the payload's ``logGroup``.

    Returns ``(applied, canonical_event)``. The canonical event is built even
    when the advance guard REJECTS the row mutation — a rejected non-advancing
    observation produces no stream record but must still reach historical
    Playback (this is exactly why SFN ingest is a direct producer).
    """
    message = log_event.get("message", "")

    # Execution-terminal events close the run — compute + write the
    # readiness-rail digests from the persisted step collection.
    terminal_exec_id = _terminal_execution_id(message)
    if terminal_exec_id:
        return write_path_digests(tenant_id, terminal_exec_id), None

    # execution.redrive_started — SFN ingest owns it where vended
    # history delivers ExecutionRedriven (the Execution* filter covers it).
    redrive_event = canonical_redrive_event(message, tenant_id)
    if redrive_event is not None:
        return False, redrive_event

    # map.chunk.* — MapIteration* history enriched via the bounded
    # step-row cache. Pure events; the map STATE row aggregates lifecycle.
    chunk_event = canonical_map_chunk_event(message, tenant_id)
    if chunk_event is not None:
        return False, chunk_event

    parsed = parse_history_message(message)
    if parsed is None:
        return False, None

    # The vended-log shape carries redrive_count on every entry, so the row is
    # keyed to the epoch it actually belongs to. The other lifecycle writer
    # (``infra/sfn_history.py``) derives the same epoch from the history's
    # ``ExecutionRedriven`` events, so both own the same row per attempt.
    epoch = int(parsed.get("epoch", 0) or 0)
    repo = _get_execution_repository()

    lifecycle_attrs = {
        k: parsed[k]
        for k in (
            "start_time",
            "end_time",
            "error_type",
            "error_message",
            "branch_taken",
            "item_count",
            # Ordering evidence — rides the same rank-guarded
            # write, so the persisted ids always identify the observation that
            # actually advanced the row (never a rejected stale event).
            "source_event_id",
            "previous_source_event_id",
        )
        if k in parsed
    }
    # "epoch" is the row KEY, not a lifecycle attribute — it must never be
    # written as one.
    applied = repo.advance_step_lifecycle(
        tenant_id,
        parsed["execution_id"],
        parsed["step_name"],
        epoch,
        status=parsed["status"],
        lifecycle_attrs=lifecycle_attrs,
    )
    # Direct canonical production: built REGARDLESS of whether the
    # guard applied the row write — a rejected non-advancing observation
    # still happened and must remain in historical Playback.
    canonical = canonical_event_for_parsed(parsed, tenant_id)
    return applied, canonical


def tenant_from_payload(payload: dict[str, Any]) -> str:
    """Resolve the owning tenant for a whole subscription payload.

    The tenant comes from the source ``logGroup`` name, which the pipeline
    provisioner builds as
    ``/aws/vendedlogs/states/{prefix}-{env}-pipe/tenant/{tenant}/pipeline/{pid}``.

    Why the name and not a lookup: a Logs subscription delivers only
    ``logGroup`` + raw messages, and every execution-row read is
    tenant-partitioned (there is no tenant-free execution index). Encoding the
    tenant in the destination makes this consumer self-sufficient — no per-event
    DynamoDB read on the hot path, and no index to keep in sync.

    Returns ``""`` for a log group this platform did not create, which the
    caller treats as "not ours" and skips.
    """
    tenant_id, _pipeline_id = parse_sfn_log_group_name(payload.get("logGroup", ""))
    return tenant_id


def ingest_batch(event: dict[str, Any]) -> dict[str, Any]:
    """Decode a CWL subscription payload and ingest step lifecycle (testable core)."""
    payload = decode_cwl_payload(event)
    log_events = list(payload.get("logEvents", []))
    tenant_id = tenant_from_payload(payload)
    if not tenant_id:
        # Unresolvable tenant means every write in this batch would have to
        # guess a partition. Skipping the batch loudly is the honest outcome —
        # step lifecycle still lands via execution_event_processor.
        logger.warning(
            "Could not resolve tenant from SFN log group; skipping batch",
            extra={
                "log_group": payload.get("logGroup", ""),
                "log_event_count": len(log_events),
            },
        )
        return {"applied": 0, "skipped": len(log_events)}

    applied = 0
    canonical_events: list[dict[str, Any]] = []
    for log_event in log_events:
        try:
            was_applied, canonical = _process_log_event(log_event, tenant_id)
            if was_applied:
                applied += 1
            if canonical is not None:
                canonical_events.append(canonical)
        except Exception:  # noqa: BLE001 — one bad record must not fail the batch
            logger.exception("Failed to process SFN log event")

    # Direct canonical-event production. Best-effort by design: the
    # guarded row writes above are the source of truth and already landed —
    # a failed enqueue must not fail the batch (coverage reconciliation
    # surfaces the gap).
    if canonical_events:
        from infra.event_queue import send_canonical_events

        send_canonical_events(canonical_events)

    logger.info(
        "Ingested SFN step lifecycle events",
        extra={
            "applied": applied,
            "canonical_events": len(canonical_events),
            "log_group": payload.get("logGroup", ""),
        },
    )
    return {"applied": applied, "skipped": 0, "canonical_events": len(canonical_events)}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Entry point — decode a CWL subscription payload and ingest step lifecycle."""
    return ingest_batch(event)
