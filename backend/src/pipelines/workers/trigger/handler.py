"""Trigger Lambda — shared trigger consuming from pipeline SQS queue.

Consumes SQS messages routed from EventBridge rules, writes the trigger
payload to S3 under the execution prefix, seeds the first node's
``input.json`` under the same prefix, and starts the per-pipeline Step
Functions state machine with only S3 URI references in its input.

The SFN input written by this worker carries only execution context::

    {
        "context": {
            "tenant_id": "...",
            "data_bucket": "...",
            "execution_prefix": "executions/{tenant}/{pipeline}/{exec}/",
            "correlation_id": "..."
        }
    }

Node data is never threaded through SFN state: the first node's ``input.json``
is written to its deterministic S3 key (``.../nodes/{first_instance}/input.json``)
and each node's middleware reads its own ``input.json`` and its upstream nodes'
``output.json`` directly from S3 (see the SFN generator's S3 input-assembly
contract).

Start-path convergence
----------------------
Every execution start on the platform flows through this worker — manual
triggers, re-runs, bulk re-runs, and run-group launches all enqueue
``PipelineTriggerRequested`` messages here; **no API handler calls
``sfn:StartExecution``**. The event ``detail`` may carry start directives
this worker alone honours:

- ``execution_name``               — pre-minted execution name (dedup pin);
- ``state_machine_arn_override``   — a FROZEN version/alias ARN (re-run
  as-ran, run-group pinned version — never re-resolved);
- ``run_group_id``                 — the run group this start belongs to;
- ``test_input_source``            — provenance of a test-run's input;
- ``re_driven_from``               — the parent execution of a re-run.

This worker is also the **sole transition writer** of run-group per-asset
start statuses: conditional ``pending→started`` (with execution id) or
``pending→failed_start`` (with error class); any message whose asset is no
longer ``pending`` is dropped, so duplicate delivery starts nothing twice.
It exclusively owns the ``run_group_id`` / ``test_input_source`` /
``input_subjects`` attributes on the execution row (conditional
create-or-merge via ``if_not_exists``) — ingestion merges around them.

Ordered triggers (live-source)
-------------------------------------------------------
A pipeline with an ``ordered`` trigger has a second, FIFO queue. On EventsV2 the
ordered trigger's route is a FIFO subscriber that delivers there directly, grouped by
the event's ``EventGroupId``; this worker forwards nothing. Only an ordered trigger
with a classic route (a Region without EventsV2, or a pattern a classic producer may
match) sets ``TRIGGER_ORDERED_QUEUE_URL``: a record from the standard queue whose
``detail-type`` an ordered trigger lists is then FORWARDED to the FIFO queue, grouped
by the event's ``event_group_id`` and deduplicated by its ``deduplication_id`` (a
record without both is refused to the DLQ). Without that URL such a record on the
standard queue (a classic rule still live during a migration redeploy) is acked and
counted, not started: its FIFO subscriber delivers the same event, and starting it
here would bypass the gate. Any other record starts its execution as before. Records
from the FIFO queue are handled in GATE
mode: one execution at a time per group, named after the group's first record
(``g-`` + 40 hex of SHA-256 of its ``deduplication_id``), with a held group reported
as batch item failures on a progressive visibility (2, 5, 10, then 20 s, keyed by
the running execution's start) — never re-queued, which would reorder the group.
With ``supersede_waiting`` a group's leading records of one type start one execution
from the record with the greatest ``head`` / ``available_from`` (else the last), and
the others' ids ride in its input as ``superseded_ids``.

On a compound-trigger pipeline (``asset-conditions-trigger``, ``metadata-trigger``)
an explicit start — a Re-run, a run-group asset, a manual trigger — is decided
from the asset's current state rather than folded into the trigger-state row; a
Re-run replays its original run's snapshot instead. Conditions that do not hold
refuse the start (a run-group asset reads ``failed_start`` /
``ConditionsNotSatisfied``).

"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import random
import time
import uuid
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.events import publish_raw_detail, v2_bus_arn
from shared_utilities.fan_out_events import (
    fan_out_execution_name,
    fan_out_params,
    is_fan_out_event,
    sanitize_fan_out_detail,
)
from shared_utilities.refs import RefError, owning_asset_id, parse_ref
from shared_utilities.sqs_send import PLATFORM_TENANT, TENANT_ATTRIBUTE, send_message
from shared_utilities.time_utils import utc_iso
from shared_utilities.trigger_envelope import (
    TRIGGER_OUTPUT_SCHEMA,
    OriginKind,
    TriggerEnvelopeError,
    build_envelope,
    parse_envelope,
    subject_refs,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

STATE_MACHINE_ARN = os.environ.get("STATE_MACHINE_ARN", "")
PIPELINE_ID = os.environ.get("PIPELINE_ID", "")
#: The pipeline's event-params declaration (``NodeConfig.event_params``), compiled into
#: the env by the deploy worker. Empty: a synthesized service-event envelope carries no
#: params.
TRIGGER_EVENT_PARAMS_RAW = os.environ.get("TRIGGER_EVENT_PARAMS", "")
_event_params_cache: dict[str, str] | None = None


def _event_params_declaration() -> dict[str, str]:
    """The pipeline's validated event-params declaration (parsed once per container).

    Raises :class:`domain.event_params.EventParamsError` for an unusable one.
    """
    global _event_params_cache  # noqa: PLW0603
    from domain.event_params import validate_event_params  # noqa: PLC0415

    if _event_params_cache is None:
        raw = json.loads(TRIGGER_EVENT_PARAMS_RAW) if TRIGGER_EVENT_PARAMS_RAW else {}
        _event_params_cache = validate_event_params(raw)
    return _event_params_cache


TENANT_ID = os.environ.get("TENANT_ID", "")
PIPELINE_NAME = os.environ.get("PIPELINE_NAME", "")
PIPELINE_OWNER_ID = os.environ.get("PIPELINE_OWNER_ID", "")
DATA_BUCKET = os.environ.get("RUNTIME_DATA_BUCKET", "")
# Managed derived-media bucket (CloudFront-served). Flows into the SFN context
# block so producer nodes (MediaConvert proxy) write proxies to the managed plane.
DERIVED_BUCKET = os.environ.get("DERIVED_BUCKET", "")
# Every ENTRY node of the graph — the nodes with no inbound edge from another
# execution node. A JSON list, computed at deploy time from the EDGES.
#
# This replaces a single FIRST_INSTANCE_ID that was `non_trigger_nodes[0]`: the first
# element of the AUTHORED ARRAY, with no reference to the graph at all. The SFN
# generator computes entry-ness properly and independently, and nothing reconciled the
# two — so the seeded input.json landed on whichever node the author happened to place
# first, and a graph fanning out from its trigger to two roots only ever seeded one of
# them. The middleware then defaulted a missing input.json to an EMPTY NodeInput and
# proceeded, so the run completed against nothing.
ENTRY_INSTANCE_IDS = [
    instance_id
    for instance_id in json.loads(os.environ.get("ENTRY_INSTANCE_IDS", "[]") or "[]")
    if instance_id
]
# The trigger node's own instance_id. The trigger writes its canonical output
# here (nodes/{TRIGGER_INSTANCE_ID}/output.json) so downstream
# {{nodes.<trigger_alias>.output.*}} references resolve via the uniform
# node_output_uri lookup.
TRIGGER_INSTANCE_ID = os.environ.get("TRIGGER_INSTANCE_ID", "")
MAX_CONCURRENT_EXECUTIONS = int(os.environ.get("MAX_CONCURRENT_EXECUTIONS", "40"))
# Compound trigger (asset-conditions-trigger). When set, this worker
# runs the durable state machine in ``domain.trigger_conditions`` instead of
# starting one execution per event: observations accumulate in
# TRIGGER_STATE_TABLE and a start happens once every condition is observed. Empty
# for every single-event trigger, whose path is unchanged.
TRIGGER_CONDITIONS_RAW = os.environ.get("TRIGGER_CONDITIONS", "")
#: Opt-in ROW fan-out. ``"segment_rows"`` makes a MetadataAliasUpdated
#: with ``grain == "segment"`` start one execution per row of the published version, each
#: with an asset-segment subject (extent from the row, the row as provenance, every lane
#: version pinned). Empty (the default) keeps today's one-execution-per-asset start, so no
#: existing pipeline fans out until its author asks.
TRIGGER_SUBJECT_EXPANSION = os.environ.get("TRIGGER_SUBJECT_EXPANSION", "")
#: The reference kinds the trigger runs on (deploy env, ``_subject_kinds_env``). Decides
#: whether a domain event that names an asset SEGMENT starts a run on the segment or on
#: its asset. Empty (a deploy before this env existed) means whole assets only.
TRIGGER_SUBJECT_KINDS = frozenset(
    k for k in os.environ.get("TRIGGER_SUBJECT_KINDS", "").split(",") if k
)
#: Ceiling on rows one alias event may expand into. Beyond it the worker emits
#: TriggerRejected rather than starting a storm; a deploy-config setting.
MAX_SEGMENT_ROW_FANOUT = int(os.environ.get("MAX_SEGMENT_ROW_FANOUT", "500"))
TRIGGER_STATE_TABLE = os.environ.get("TRIGGER_STATE_TABLE", "")
#: The pipeline's state-store settings the start path needs (pipeline), compiled by the deploy worker: ``{"group_key", "group_key_by_origin",
#: "single_flight", "hold_budget_seconds"}``. Empty for a pipeline without
#: ``settings.state``; its runs still get ``context.state_group = ""``.
PIPELINE_STATE_RAW = os.environ.get("PIPELINE_STATE", "")
# How long a starter may hold the row while it writes S3 and calls StartExecution.
# Longer than this Lambda's 60 s timeout so a crashed starter's lease provably
# expires after it could still be running; short enough that a redelivery is not
# parked for long.
TRIGGER_START_LEASE_SECONDS = int(os.environ.get("TRIGGER_START_LEASE_SECONDS", "120"))
#: How long an admitted start counts against the pipeline's ceiling before
#: ListExecutions is trusted to show it. ListExecutions lags a fresh StartExecution, so
#: a burst counted only by listing overshoots the cap (43 running against 40); the
#: reservation ledger (``_admit_start``) bridges that gap. Longer than this Lambda's
#: 60 s timeout, so a crashed starter's reservation outlives the start it guarded.
TRIGGER_RESERVATION_SECONDS = int(os.environ.get("TRIGGER_RESERVATION_SECONDS", "120"))
#: Conditional-write conflicts tolerated per admission before the start is throttled.
_ADMISSION_MAX_ATTEMPTS = 5
#: The reconciler's re-drive message (workers/trigger_reconciler). Carries a subject
#: envelope and no observation; the worker reads the row and starts if startable.
RECONCILE_DETAIL_TYPE = "TriggerReconcileRequested"
# Back-pressure retry shape. A pipeline at its concurrency ceiling is the NORMAL
# response to a burst — a connector sync can enqueue hundreds of ObjectIngested
# events in seconds against a ceiling of 40 — so a throttled message is re-queued
# with a delay rather than failed.
#
# Base/cap are seconds. The cap is 900 because that is SQS's maximum
# ``DelaySeconds``; asking for more raises InvalidParameterValue.
TRIGGER_RETRY_BASE_SECONDS = int(os.environ.get("TRIGGER_RETRY_BASE_SECONDS", "20"))
TRIGGER_RETRY_MAX_SECONDS = min(int(os.environ.get("TRIGGER_RETRY_MAX_SECONDS", "900")), 900)
# Generous on purpose. Draining N queued starts takes ceil(N / ceiling) waves of
# whatever the pipeline's runtime is, and the video pipeline runs ~30 min, so a
# message at the back of a 180-event burst legitimately waits hours. This bound
# exists to stop an INFINITE loop, not to ration patience: at the 900 s cap, 50
# attempts is over 12 hours of retrying before anything is dead-lettered.
TRIGGER_MAX_RETRY_ATTEMPTS = int(os.environ.get("TRIGGER_MAX_RETRY_ATTEMPTS", "50"))
#: Message attribute carrying our own retry counter.
#:
#: Deliberately NOT SQS's ``ApproximateReceiveCount``: re-queueing mints a new
#: message, so the receive count resets to 1 every time. That reset is the point —
#: it is what keeps back-pressure from consuming the queue's ``maxReceiveCount``
#: budget and dead-lettering work that was never broken, only early.
RETRY_ATTEMPT_ATTRIBUTE = "TriggerRetryAttempt"
#: Single flight (pipeline): the epoch second a held start gives up.
#: Stamped on the first hold, carried verbatim on every later one; held re-queues
#: do not advance ``TriggerRetryAttempt``, whose 50 x 15 s is shorter than a run.
SINGLE_FLIGHT_DEADLINE_ATTRIBUTE = "TriggerSingleFlightDeadline"
#: The flat re-poll delay of a held start (4-6 s at the default). 6 rather than 15:
#: a live hour's next window commit usually arrives while the previous run is still
#: running, and each hold added up to 15 s after that run ended (trigger-to-start p90
#: 41 s on a test deployment); a re-poll is one DescribeExecution and one SendMessage.
TRIGGER_SINGLE_FLIGHT_DELAY_SECONDS = int(
    os.environ.get("TRIGGER_SINGLE_FLIGHT_DELAY_SECONDS", "6")
)
#: How long an ``SF#`` row whose execution does not exist yet still holds the group:
#: the window between a winner's row write and its StartExecution.
TRIGGER_SINGLE_FLIGHT_START_GRACE_SECONDS = int(
    os.environ.get("TRIGGER_SINGLE_FLIGHT_START_GRACE_SECONDS", "60")
)
# Run-group subject rows live in the pipelines table
# (SK=RUNGROUP#{id}#SUBJECT#{ref_key}); execution
# rows in the executions table (SK=EXEC#{id}). Both optional — when unset the
# worker still starts executions, it just cannot stamp run-group state.
RUN_GROUPS_TABLE = os.environ.get("RUN_GROUPS_TABLE", "")
EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
#: Runtime hop guard. Every event-chained start is one hop deeper than
#: the execution that caused it; a start deeper than this is refused and acked. The
#: deploy-time self-loop check catches a pipeline restarting ITSELF; this catches the
#: cycle that spans pipelines — A writes what B triggers on, B writes what A triggers
#: on — which cannot be decided from one body. Eight is well past any designed chain
#: (producer → consumer is two) and well short of a bill.
TRIGGER_MAX_HOP_DEPTH = int(os.environ.get("TRIGGER_MAX_HOP_DEPTH", "8"))
#: The ordered stage, set by the provisioner only for a pipeline with
#: an ``ordered`` trigger: the FIFO queue ordered records are forwarded to, and
#: ``{detail-type: supersede_waiting}`` for the ordered triggers' event types.
ORDERED_QUEUE_URL = os.environ.get("TRIGGER_ORDERED_QUEUE_URL", "")
ORDERED_TYPES_RAW = os.environ.get("TRIGGER_ORDERED_TYPES", "")


def _ordered_types() -> dict[str, bool]:
    """The ordered event types (``{}`` when the pipeline has no ordered trigger)."""
    if not ORDERED_TYPES_RAW:
        return {}
    try:
        parsed = json.loads(ORDERED_TYPES_RAW)
    except ValueError:
        logger.error("TRIGGER_ORDERED_TYPES is not JSON; no record is ordered")
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v is True for k, v in parsed.items()}


#: Gate holds, in seconds after the running execution's ``startDate``: the next of
#: these, then every :data:`GATE_HOLD_STEP_SECONDS` after the last (holds of 2, 5, 10,
#: 20, 20 ... s). Keyed by the execution's age, not by ``ApproximateReceiveCount``: a
#: record that waited behind earlier heads arrives with a raised count.
GATE_HOLD_BOUNDARIES_SECONDS = (2, 7, 17, 37)
GATE_HOLD_STEP_SECONDS = 20
#: The hold when the gate is back-pressured (the concurrency ceiling): long enough
#: not to spend the group's receive budget spinning, the base of the standard
#: queue's re-queue backoff.
GATE_THROTTLE_HOLD_SECONDS = TRIGGER_RETRY_BASE_SECONDS
#: Step Functions statuses of an execution that still holds its group.
_GATE_HOLDING_STATUSES = frozenset({"RUNNING", "PENDING_REDRIVE"})
#: The cumulative field the superseding record is chosen by (step 3a).
#: Every other type keeps the set's last record.
_SUPERSEDE_BY = {
    "TamsFlowSegmentsAdded": "head",
    "TamsFlowSegmentsDeleted": "available_from",
}
#: SQS FIFO ``MessageGroupId`` / ``MessageDeduplicationId``: up to 128 characters.
_ORDERED_KEY_MAX_CHARS = 128


# ---------------------------------------------------------------------------
# Lazy boto3 clients
# ---------------------------------------------------------------------------


def _get_sfn_client():
    """Lazy-load Step Functions client."""
    import boto3

    return boto3.client("stepfunctions")


def _get_s3_client():
    """Lazy-load S3 client."""
    import boto3

    return boto3.client("s3")


def _get_sqs_client():
    """Lazy-load SQS client."""
    import boto3

    return boto3.client("sqs")


def _get_dynamodb_resource():
    """Lazy-load DynamoDB resource."""
    import boto3

    return boto3.resource("dynamodb")


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def generate_execution_name(pipeline_id: str, event_payload: dict[str, Any]) -> str:
    """Generate a deterministic execution name from pipeline ID and the triggering event.

    Format: ``{pipelineId}-{SHA256(key)[:16]}``. Step Functions rejects a duplicate
    execution name within 90 days, so one key starts a pipeline at most once.

    The key is the event's identity when it has one: ``source``, ``detail-type`` and the
    platform ``detail.event_id``. A delivery's envelope (``id``, ``time``) differs on
    every publish, and a producer may publish one event more than once on purpose: the
    transactional outbox republishes a recorded event after a failed or unconfirmed
    first attempt. Keying on the envelope would start the pipeline once per copy.
    An event without a platform ``event_id`` (AWS service events) is keyed on its whole
    payload, canonicalized with sorted keys.
    """
    detail = event_payload.get("detail") if isinstance(event_payload, dict) else None
    event_id = detail.get("event_id") if isinstance(detail, dict) else None
    if isinstance(event_id, str) and event_id:
        key: Any = {
            "source": event_payload.get("source"),
            "detail-type": event_payload.get("detail-type"),
            "event_id": event_id,
        }
    else:
        key = event_payload
    canonical = json.dumps(key, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{pipeline_id}-{payload_hash}"


def _row_execution_name(
    pipeline_id: str, detail: dict[str, Any], subject: dict[str, Any]
) -> str | None:
    """The execution name of one row of a segment row fan-out, or ``None``.

    Every row event inherits the alias event's ``event_id`` (and any pre-minted
    ``execution_name``), and :func:`generate_execution_name` names by ``event_id``
    alone, so without this every row would share one name and rows 2..N would be
    dropped as duplicates. The row's canonical subject key is hashed in with that
    key, plus the row id from its provenance: lane rows may share an extent (two
    labels over one shot), and the id is fixed within an immutable lane version,
    so redelivery still mints the same names. ``None`` when the alias event
    carries neither: the payload hash then already covers the row's own envelope.
    """
    key = str(detail.get("execution_name") or detail.get("event_id") or "")
    if not key:
        return None
    row = _subject_identity(subject) or json.dumps(subject, sort_keys=True, default=str)
    provenance = subject.get("provenance") or []
    first = provenance[0] if isinstance(provenance, list) and provenance else {}
    row_id = str(first.get("rowId") or "") if isinstance(first, dict) else ""
    basis = f"row:{key}:{row}:{row_id}"
    return f"{pipeline_id}-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


def _identify_trigger_source(event_detail: dict[str, Any]) -> str:
    """Extract a human-readable trigger source from the EventBridge event detail."""
    source = event_detail.get("source", "unknown")
    detail_type = event_detail.get("detail-type", "unknown")
    return f"{source}/{detail_type}"


#: Origins a person starts. Every other origin (a connector, a schedule, a domain
#: event, a webhook, a parent pipeline) names a machine in ``triggeredBy``, not a user.
_PERSON_ORIGINS: frozenset[str] = frozenset(
    {
        OriginKind.MANUAL.value,
        OriginKind.RUN_GROUP.value,
        OriginKind.AGENT.value,
        OriginKind.RERUN.value,
        OriginKind.BATCH.value,
    }
)


def _run_starter(detail: dict[str, Any], initiator_user_id: str) -> str:
    """The user id of the person who started this run, ``""`` when no person did.

    The explicit initiator (``detail.initiator_user_id`` / ``detail.triggered_by``,
    which a Re-run overlays on the replayed original) wins; then, for a run a parent pipeline
    started, the parent's own run starter (``detail.parent_run_starter``, empty when no person
    started the parent), so a grandchild carries it too; otherwise ``origin.triggeredBy`` when
    the origin is one a person starts.
    """
    if initiator_user_id:
        return initiator_user_id
    if detail.get("initiated_by") == "parent":
        return str(detail.get("parent_run_starter") or "")
    envelope = detail.get("envelope")
    origin = envelope.get("origin") if isinstance(envelope, dict) else None
    if not isinstance(origin, dict) or origin.get("kind") not in _PERSON_ORIGINS:
        return ""
    return str(origin.get("triggeredBy") or "")


def _resolve_tenant_id(event_payload: dict[str, Any]) -> str:
    """Return the tenant that owns the triggering event, or the env fallback.

    The tenant is established at the *source* of the execution — the
    connector that emitted ``ObjectIngested`` is tenant-scoped, as is the
    asset service that emits ``AssetCreated`` and the API that emits
    ``PipelineTriggerRequested``. That tenant identifies the asset the
    pipeline will act on, so it must propagate unchanged through the whole
    execution (SFN context → node ``ctx.tenant_id`` → the ``X-Tenant-Id``
    header on node→service calls). Re-deriving it from the pipeline's
    static ``TENANT_ID`` env var is wrong for shared/system pipelines and
    silently routes node calls to the wrong tenant when the two disagree.

    We therefore read the tenant carried on the event and fall back to the
    ``TENANT_ID`` env var only when the event has none (e.g. schedule
    triggers). Both ``tenantId`` (connectors) and ``tenant_id`` (assets /
    pipelines) casings are accepted, on the ``detail`` block first and the
    top level second.
    """
    detail = event_payload.get("detail")
    if isinstance(detail, dict):
        for key in ("tenantId", "tenant_id"):
            value = detail.get(key)
            if isinstance(value, str) and value:
                return value
    for key in ("tenant_id", "tenantId"):
        value = event_payload.get(key)
        if isinstance(value, str) and value:
            return value
    return TENANT_ID


def _record_tenant(record: dict[str, Any]) -> str:
    """The tenant to stamp on a record this worker puts back on a queue.

    The tenant already on the record's message attributes wins; otherwise the one the
    event body carries, as for an execution. A record that names none is platform-scoped.
    """
    attributes = record.get("messageAttributes") or {}
    stamped = (attributes.get(TENANT_ATTRIBUTE) or {}).get("stringValue")
    if isinstance(stamped, str) and stamped.strip():
        return stamped
    try:
        payload = json.loads(record.get("body") or "{}")
    except ValueError:
        payload = {}
    tenant = _resolve_tenant_id(payload) if isinstance(payload, dict) else TENANT_ID
    return tenant or PLATFORM_TENANT


#: How the run's correlation id was obtained. Persisted on the execution row so a
#: correlation view can tell a producer-minted root from one the worker had to infer.
CORRELATION_EXPLICIT = "explicit"  # a correlation_id was on the event
CORRELATION_EVENT = "event"  # the producer's event_id stood in for it
CORRELATION_TRANSPORT = "transport"  # EventBridge's own delivery id stood in
CORRELATION_MINTED = "minted"  # nothing usable on the event; fresh uuid4


def _resolve_correlation(event_payload: dict[str, Any]) -> tuple[str, str]:
    """Return ``(correlation_id, quality)`` for the incoming event.

    Precedence, most durable first:
      1. Top-level ``correlation_id``  → ``explicit``
      2. ``detail.correlation_id``      → ``explicit``
      3. ``detail.event_id``            → ``event``. Every ``publish_event`` caller
         mints one, so a domain event that lost its correlation still has a stable
         producer-side identity every subscriber of that same event shares.
      4. EventBridge top-level ``id``   → ``transport``. The connector's
         ``ObjectIngested`` carries neither of the above; before this fallback the N
         pipelines subscribed to one ingest each minted an unrelated root, so a single
         upload produced N disconnected correlation trees. Every rule delivery of one
         event shares this id, which is exactly the sibling join that was missing.
         It is transport identity, not causation — a republished event gets a new one
         — hence the quality tag.
      5. A fresh UUIDv4                 → ``minted``
    """
    existing = event_payload.get("correlation_id")
    if isinstance(existing, str) and existing:
        return existing, CORRELATION_EXPLICIT
    detail = event_payload.get("detail")
    if isinstance(detail, dict):
        nested = detail.get("correlation_id")
        if isinstance(nested, str) and nested:
            return nested, CORRELATION_EXPLICIT
        event_id = detail.get("event_id")
        if isinstance(event_id, str) and event_id:
            return event_id, CORRELATION_EVENT
    transport_id = event_payload.get("id")
    if isinstance(transport_id, str) and transport_id:
        return transport_id, CORRELATION_TRANSPORT
    return uuid.uuid4().hex, CORRELATION_MINTED


def _resolve_correlation_id(event_payload: dict[str, Any]) -> str:
    """Correlation id only — see :func:`_resolve_correlation` for the precedence."""
    return _resolve_correlation(event_payload)[0]


def _resolve_cause(event_payload: dict[str, Any]) -> dict[str, str]:
    """What, concretely, started this run — the causal edge for a correlation view.

    A correlation id says two executions belong to the same story; it does not say
    which one caused which. The domain events that chain pipelines already carry the
    producer's identity: a metadata write names ``created_by_run_id`` (the node run
    that wrote it) and an ``execution_id``; an alias move names the same run as
    ``actor.run_id``; a representation registration names ``produced_by``. Those are
    lifted here into flat, stable keys.

    Kept separate from ``initiator_user_id`` / ``detail.triggered_by`` on purpose:
    that field is WHO launched a manual run and is stringified into the initiator.
    Overloading it with a cause object would corrupt every initiator-scoped
    notification.

    Returns only the keys that are present, all as strings; an empty dict for an
    event that names no cause (a manual start, a connector ingest).
    """
    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}
    cause: dict[str, str] = {}

    event_id = detail.get("event_id")
    if isinstance(event_id, str) and event_id:
        cause["trigger_event_id"] = event_id
    detail_type = event_payload.get("detail-type")
    if isinstance(detail_type, str) and detail_type:
        cause["trigger_detail_type"] = detail_type

    node_run_id = detail.get("created_by_run_id")
    execution_id = detail.get("execution_id")
    produced_by = detail.get("produced_by")
    if isinstance(produced_by, dict):
        node_run_id = node_run_id or produced_by.get("node_run_id") or produced_by.get("nodeRunId")
        # ``pipeline_run_id`` is what the node middleware actually stamps
        # (``AssetAccessor`` → ``producedBy.pipeline_run_id = ctx.execution_id``);
        # ``execution_id`` is accepted for callers that spell it that way. Found
        # live: every proxy registration named its execution and every cause
        # still read "unresolved" because only the second spelling was checked.
        execution_id = (
            execution_id
            or produced_by.get("execution_id")
            or produced_by.get("executionId")
            or produced_by.get("pipeline_run_id")
            or produced_by.get("pipelineRunId")
        )
    # An alias move spells the producer differently. One versioned metadata write
    # emits TWO events — ``AssetMetadataUpdated`` (carrying ``created_by_run_id``)
    # and then ``MetadataAliasUpdated`` (carrying the same run id as
    # ``actor.run_id``, per the four-eyes actor projection in
    # ``assets/api/routes/manage_metadata.py``). A compound trigger subscribes to
    # both, so WHICH one satisfies its last condition is a race, and reading only
    # the first spelling made the causal edge depend on that race: measured live on
    # two real broadcast programmes, the one satisfied by the alias event reported
    # ``causeResolution: unresolved`` with zero edges while its twin resolved to
    # depth 1. Only a ``workflow`` actor names a run; a ``human`` promote is a
    # person, not a cause, and must stay unresolved.
    actor = detail.get("actor")
    if isinstance(actor, dict) and actor.get("type") == "workflow":
        node_run_id = node_run_id or actor.get("run_id") or actor.get("runId")
    # The entity domain spells the producer a third way. ``EntityCreated``,
    # ``RelationshipCreated`` and ``AssetRelationshipCreated`` carry no flat run
    # keys at all — the producing run lives only inside the contract
    # ``provenance`` stamp the owner recorded (``shared_utilities.provenance``):
    # ``writerRun.executionId`` / ``writerRun.nodeRunId`` for a run the Pipelines
    # service verified, or ``unverifiedNodeRunId`` for one it could not. Not
    # reading it left every entity-started run ``causeResolution: unresolved``
    # inside its own correlation, with no edge back to the workflow that wrote
    # the entity. An unverified id is only a node run: it is resolved to an
    # execution through the NODERUN pointer like any other, never trusted as one.
    provenance = detail.get("provenance")
    if isinstance(provenance, dict):
        writer = provenance.get("writerRun") or provenance.get("writer_run")
        if isinstance(writer, dict):
            node_run_id = node_run_id or writer.get("nodeRunId") or writer.get("node_run_id")
            execution_id = execution_id or writer.get("executionId") or writer.get("execution_id")
        node_run_id = (
            node_run_id
            or provenance.get("unverifiedNodeRunId")
            or provenance.get("unverified_node_run_id")
        )
    if isinstance(node_run_id, str) and node_run_id:
        cause["cause_node_run_id"] = node_run_id
    if isinstance(execution_id, str) and execution_id:
        cause["cause_execution_id"] = execution_id
    return cause


def _resolve_cause_execution_from_node_run(tenant_id: str, cause: dict[str, str]) -> None:
    """Fill ``cause_execution_id`` from ``cause_node_run_id`` via the NODERUN pointer.

    A metadata write names only the node run that made it (``created_by_run_id``);
    the execution it belongs to is the pipelines domain's own fact, kept as the
    ``NODERUN#{id}`` pointer row the step-I/O ingest writes when the run starts.
    Resolving it here is what turns "started by some node run" into a drawable
    edge. Best-effort: a missing pointer (ingest lag, an old row) leaves the cause
    ``unresolved`` — never guessed. Mutates ``cause`` in place.
    """
    node_run_id = cause.get("cause_node_run_id", "")
    if cause.get("cause_execution_id") or not node_run_id or not EXECUTIONS_TABLE:
        return
    try:
        table = _get_dynamodb_resource().Table(EXECUTIONS_TABLE)
        item = table.get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"NODERUN#{node_run_id}"},
            ProjectionExpression="execution_id",
        ).get("Item")
    except Exception as exc:  # noqa: BLE001 — best-effort, see docstring
        logger.warning(
            "Could not resolve the causing node run to its execution",
            extra={"cause_node_run_id": node_run_id, "error": str(exc)},
        )
        return
    execution_id = (item or {}).get("execution_id")
    if isinstance(execution_id, str) and execution_id:
        cause["cause_execution_id"] = execution_id


def _root_execution_id(tenant_id: str, parent_execution_id: str) -> str:
    """The run at the top of a child run's chain, read from the parent's ``EXEC#`` row.

    This worker writes ``root_execution_id`` on every run's row before the run starts
    (:func:`_record_run_root`), so a parent row without one, or no parent row, is refused:
    the message raises, is retried and then dead-lettered, and never starts under a
    fresh budget. Never read from the trigger message.
    """
    if not EXECUTIONS_TABLE:
        raise RuntimeError("EXECUTIONS_TABLE not configured; cannot read the parent run's root")
    item = (
        _get_dynamodb_resource()
        .Table(EXECUTIONS_TABLE)
        .get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{parent_execution_id}"},
            ProjectionExpression="root_execution_id",
            ConsistentRead=True,
        )
        .get("Item")
        or {}
    )
    root = item.get("root_execution_id")
    if not isinstance(root, str) or not root:
        raise RuntimeError(
            f"Parent run {parent_execution_id} has no recorded root; refusing to start its child"
        )
    return root


def _record_run_root(
    tenant_id: str, execution_id: str, pipeline_id: str, root_execution_id: str
) -> None:
    """Write the run at the top of this run's chain onto its row, BEFORE the start.

    Every run gets one: its own id for a top-level run. :func:`_root_execution_id` reads it
    when this run starts a child, and refuses a row without it, so the write is fatal to
    the start, like :func:`_record_run_starter`. Written once (``if_not_exists``).
    """
    if not EXECUTIONS_TABLE:
        raise RuntimeError("EXECUTIONS_TABLE not configured; cannot record the run's root")
    _get_dynamodb_resource().Table(EXECUTIONS_TABLE).update_item(
        Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"},
        UpdateExpression=(
            "SET #eid = if_not_exists(#eid, :eid), #tid = if_not_exists(#tid, :tid), "
            "#pid = if_not_exists(#pid, :pid), #type = if_not_exists(#type, :type), "
            "#rex = if_not_exists(#rex, :rex)"
        ),
        ExpressionAttributeNames={
            "#eid": "execution_id",
            "#tid": "tenant_id",
            "#pid": "pipeline_id",
            "#type": "type",
            "#rex": "root_execution_id",
        },
        ExpressionAttributeValues={
            ":eid": execution_id,
            ":tid": tenant_id,
            ":pid": pipeline_id,
            ":type": "EXECUTION",
            ":rex": root_execution_id,
        },
    )


def _resolve_trigger_depth(tenant_id: str, cause: dict[str, str]) -> int:
    """How many event-chained starts precede this one, within its correlation.

    A run with no causing execution is depth 0. A run caused by another execution
    is that execution's depth + 1 — read from the ``trigger_depth`` this worker
    stamped on the causing row. A missing row or attribute (an execution started
    before this stamp existed, or a table this worker cannot read) counts the cause
    as depth 0, so this run is depth 1: the guard exists to stop runaway chains,
    not to refuse a start over bookkeeping it cannot see.
    """
    cause_execution_id = cause.get("cause_execution_id", "")
    if not cause_execution_id or not EXECUTIONS_TABLE:
        return 0
    try:
        table = _get_dynamodb_resource().Table(EXECUTIONS_TABLE)
        item = table.get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{cause_execution_id}"},
            ProjectionExpression="trigger_depth",
        ).get("Item")
    except Exception as exc:  # noqa: BLE001 — fail open, see docstring
        logger.warning(
            "Could not read causing execution for hop depth; treating cause as depth 0",
            extra={"cause_execution_id": cause_execution_id, "error": str(exc)},
        )
        return 1
    depth = (item or {}).get("trigger_depth", 0)
    try:
        return int(depth) + 1
    except (TypeError, ValueError):
        return 1


#: How a platform domain event names the thing it concerns. Snake_case first because
#: event detail is snake_case by repo convention (``AGENTS.md``); camelCase accepted because
#: the connector events predate that rule. ONE table rather than two parallel probes
#:: each row says which ``Ref`` kind the key yields.
_EVENT_SUBJECT_KEYS: tuple[tuple[str, str, bool], ...] = (
    # (detail key, ref kind, is_list)
    ("asset_ids", "asset", True),
    ("assetIds", "asset", True),
    ("asset_id", "asset", False),
    ("assetId", "asset", False),
    ("entity_ids", "entity", True),
    ("entityIds", "entity", True),
    ("entity_id", "entity", False),
    ("entityId", "entity", False),
)


def _ref_from_domain_event(detail: dict[str, Any]) -> dict[str, Any] | None:
    """The platform ``Ref`` a domain event carries whole under ``ref``, honoured as such.

    Collections and reviews publish the exact item — an asset OR an asset segment — as
    ``detail.ref`` beside the flat ``asset_id``. Reading only the flat
    id reframed, transcribed or reviewed the WHOLE asset when a segment was added to a
    collection. The segment is kept when the pipeline's trigger accepts segments
    (``TRIGGER_SUBJECT_KINDS``); otherwise the run starts on the owning asset, which is
    what every pipeline deployed before this read received. A malformed ``ref`` is
    ignored (the flat keys still apply), never a failed run.
    """
    raw = detail.get("ref")
    if not isinstance(raw, dict) or not raw.get("kind"):
        return None
    try:
        ref = parse_ref(raw)
    except RefError:
        return None
    kind = str(raw.get("kind"))
    if kind == "asset_segment" and "asset_segment" not in TRIGGER_SUBJECT_KINDS:
        asset_id = owning_asset_id(ref)
        return {"kind": "asset", "assetId": asset_id} if asset_id else None
    if kind == "entity" and TRIGGER_SUBJECT_KINDS and "entity" not in TRIGGER_SUBJECT_KINDS:
        return None
    return dict(raw)


def _refs_from_domain_event(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """The platform ``Ref``s a domain event names, assets before entities.

    A whole ``detail.ref`` wins (see :func:`_ref_from_domain_event`). Otherwise the flat
    keys: the FIRST kind that resolves — an event naming both is read the way every
    consumer of the flat single-subject alias expects (an asset), and never both — two
    subjects of two kinds from one event would be two runs wearing one envelope.
    """
    whole = _ref_from_domain_event(detail)
    if whole is not None:
        return [whole]
    for kind in ("asset", "entity"):
        for key, key_kind, is_list in _EVENT_SUBJECT_KEYS:
            if key_kind != kind:
                continue
            value = detail.get(key)
            ids: list[str] = []
            if is_list and isinstance(value, list):
                ids = [item for item in value if isinstance(item, str) and item]
            elif not is_list and isinstance(value, str) and value:
                ids = [value]
            if ids:
                id_key = "assetId" if kind == "asset" else "entityId"
                return [{"kind": kind, id_key: item} for item in ids]
    return []


#: EventBridge source of the Collections domain. Only its events may name a collection subject.
COLLECTIONS_EVENT_SOURCE = "media-lake.collections"
#: EventBridge source of the Reviews domain.
REVIEWS_EVENT_SOURCE = "media-lake.reviews"


def _collection_id_from_domain_event(detail: dict[str, Any]) -> str:
    """The collection a Collections event concerns, or ``""``.

    ``CollectionCreated``, ``CollectionUpdated`` and ``CollectionRuleStateChanged`` carry only
    ``collection_id``: a collection is not a platform ``Ref`` (an asset, an entity or a
    segment), so it is the subject of the RUN, not of the envelope. It is read only when the
    event names no asset or entity, so an item event keeps its asset subject.
    """
    value = detail.get("collection_id") or detail.get("collectionId")
    return value if isinstance(value, str) else ""


def _synthesize_service_event_envelope(
    event_payload: dict[str, Any], *, event_params: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """Adapt a raw platform domain event into a canonical ``service-event`` envelope.

    ``service-event-trigger`` and ``representation-registered-trigger`` start a run
    from an event a DOMAIN published — ``media-lake.assets`` /
    ``RepresentationRegistered`` when a proxy is registered, for instance. Such an
    event carries no ``detail.envelope`` and must not be expected to: requiring the
    assets domain to embed a pipelines-owned trigger payload would invert the
    dependency the EventBridge boundary exists to keep apart, and every other
    subscriber of that event would then be carrying a field only Pipelines reads.

    So the adaptation happens HERE, at the boundary that turns "something happened in
    the platform" into "a run starts". The subject is read from the event's own
    REFERENCE and nothing else — an asset id, or an entity id — and emitted as a platform
    ``Ref``. No URI, no storage location: the same rule as every other producer.

    Returns ``None`` when the event names NOTHING, which leaves the envelope absent and
    lets the gate refuse the message. That is deliberate: the gate subsumes the
    assetless-``ObjectIngested`` drop (a connector event announcing nothing actionable —
    pinned by ``test_drops_assetless_connector_object_ingested``),
    and synthesizing a subjectless envelope would silently reopen that hole by turning a
    refused message into a run that fails several nodes deep.

    The whole incoming event is NOT kept as ``origin.raw``: :func:`_write_trigger_payload`
    already stores it whole under ``_raw``.
    """
    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}
    refs = _refs_from_domain_event(detail)
    collection_id = (
        ""
        if refs or event_payload.get("source") != COLLECTIONS_EVENT_SOURCE
        else _collection_id_from_domain_event(detail)
    )
    if not refs and not collection_id:
        return None
    from domain.event_params import extract_event_params  # noqa: PLC0415 — lazy

    params = (
        fan_out_params(detail)
        if is_fan_out_event(event_payload)
        else extract_event_params(event_params, detail)
    )
    if collection_id:
        # The run input of a collection-subject event is ``{collectionId}``; it wins over a
        # declared param of the same name.
        params = {**params, "collectionId": collection_id}
    return build_envelope(
        origin=OriginKind.SERVICE_EVENT,
        subjects=refs,
        # A domain event announces a fact, not a set of trigger-form values. Only the
        # fields the pipeline DECLARED (its triggers' ``event_params``) become params —
        # never the whole detail smuggled in as if a user had typed it; raises
        # ``EventParamsError`` for a value outside the limits. A fan-out item event is
        # the exception: handing the item to a run is its whole purpose
        # (domain.fan_out_events.fan_out_params).
        params=params,
        triggered_by=_identify_trigger_source(event_payload),
    )


# ---------------------------------------------------------------------------
# Lane-version snapshot and opt-in row fan-out
# ---------------------------------------------------------------------------

SEGMENT_ROWS_EXPANSION = "segment_rows"


def _read_segment_groups(tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
    """``GET assets/{id}/segments`` → the per-lane alias map (``groups``), over SigV4."""
    from shared_utilities.service_urls import base_url_configured, get_base_url  # noqa: PLC0415

    if not base_url_configured():
        raise RuntimeError("PLATFORM_API_BASE_URL not configured")
    body = _signed_get_json(f"{get_base_url()}/assets/{asset_id}/segments", tenant_id=tenant_id)
    data = body.get("data") if isinstance(body, dict) else None
    data = data if isinstance(data, dict) else {}
    groups = data.get("groups")
    return [g for g in groups if isinstance(g, dict)] if isinstance(groups, list) else []


def _read_segment_rows(
    tenant_id: str, asset_id: str, namespace: str, version: int, *, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """Rows of one lane at one PINNED version, newest page-cursor walk; ``(rows, truncated)``.

    Reads through ``version=`` rather than an alias so the fan-out sees exactly the rows
    the event announced even if the alias has moved again since. Stops reading once
    ``limit`` is exceeded — the cap is about to refuse the run, so the rest is wasted.
    """
    from urllib.parse import urlencode  # noqa: PLC0415

    from shared_utilities.service_urls import base_url_configured, get_base_url  # noqa: PLC0415

    if not base_url_configured():
        raise RuntimeError("PLATFORM_API_BASE_URL not configured")
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params = {"namespace": namespace, "version": str(version), "limit": "200"}
        if cursor:
            params["cursor"] = cursor
        body = _signed_get_json(
            f"{get_base_url()}/assets/{asset_id}/segments?{urlencode(params)}",
            tenant_id=tenant_id,
        )
        data = body.get("data") if isinstance(body, dict) else None
        segments = (data or {}).get("segments") if isinstance(data, dict) else None
        segments = segments if isinstance(segments, dict) else {}
        items = segments.get("items")
        rows.extend(i for i in (items if isinstance(items, list) else []) if isinstance(i, dict))
        if len(rows) > limit:
            return rows, True
        pagination = segments.get("pagination")
        pagination = pagination if isinstance(pagination, dict) else {}
        cursor = pagination.get("nextCursor") if pagination.get("hasMore") else None
        if not cursor:
            return rows, False


def _production_versions(groups: list[dict[str, Any]]) -> dict[str, int]:
    """``{namespace: production version}`` for every lane that has a production."""
    out: dict[str, int] = {}
    for group in groups:
        namespace = str(group.get("namespace") or "")
        production = group.get("production")
        if namespace and production is not None:
            out[namespace] = int(production)
    return out


def _snapshot_subject_versions(tenant_id: str, subjects: list[dict[str, Any]]) -> None:
    """Pin ``metadata.versions`` on every asset-bearing subject.

    A run that reads a lane through its alias sees whatever is production WHEN THE NODE
    RUNS, not when the run was started; across a long run or a re-run that is a
    different lane. So the trigger worker — the one place that sees the start — stamps
    the production version of every lane onto the subject, and ``list_segments`` with
    ``version=`` lets a node read exactly that. A subject that already pins a version
    (an author who chose one) keeps it: the snapshot fills, never overwrites.

    Best-effort: a failed read logs and leaves the subject unpinned rather than refusing
    the run, because the pin is a REPRODUCIBILITY aid and the alias read it falls back
    to is what every pipeline did before lane pinning.
    """
    cache: dict[str, dict[str, int]] = {}
    for subject in subjects:
        if subject.get("kind") not in ("asset", "asset_segment"):
            continue
        asset_id = str(subject.get("assetId") or "")
        if not asset_id:
            continue
        if asset_id not in cache:
            try:
                cache[asset_id] = _production_versions(_read_segment_groups(tenant_id, asset_id))
            except Exception as exc:  # noqa: BLE001 — best-effort, see docstring
                logger.warning(
                    "Could not snapshot lane versions for subject; leaving it unpinned",
                    extra={"asset_id": asset_id, "error": str(exc)},
                )
                cache[asset_id] = {}
        versions = cache[asset_id]
        if not versions:
            continue
        metadata = subject.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        pinned = metadata.get("versions")
        pinned = dict(pinned) if isinstance(pinned, dict) else {}
        for namespace, version in versions.items():
            pinned.setdefault(namespace, version)
        metadata["versions"] = pinned
        subject["metadata"] = metadata


def _subject_identity(subject: dict[str, Any]) -> str | None:
    """The canonical ref key of a subject (its metadata/provenance aside), or ``None``."""
    from shared_utilities.refs import RefError, parse_ref, ref_key  # noqa: PLC0415

    ref = {k: v for k, v in subject.items() if k in ("kind", "assetId", "entityId", "extent")}
    try:
        return ref_key(parse_ref(_floatify_numbers(ref)))
    except (RefError, ValueError, TypeError):
        return None


def _floatify_numbers(value: Any) -> Any:
    """DynamoDB ``Decimal`` back to ``int``/``float`` so a stored ref re-parses."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _floatify_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_floatify_numbers(item) for item in value]
    return value


def _original_input_subjects(tenant_id: str, execution_id: str) -> list[dict[str, Any]]:
    """The subjects (with their lane pins) the original run of a Re-run was stamped with."""
    if not EXECUTIONS_TABLE:
        return []
    item = (
        _get_dynamodb_resource()
        .Table(EXECUTIONS_TABLE)
        .get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"})
        .get("Item")
        or {}
    )
    subjects = item.get("input_subjects")
    return [s for s in subjects if isinstance(s, dict)] if isinstance(subjects, list) else []


def _replay_subject_versions(
    tenant_id: str, subjects: list[dict[str, Any]], *, original_execution_id: str
) -> None:
    """Pin a Re-run's subjects to the lane versions its ORIGINAL run was pinned to.

    A Re-run replays the original trigger to reproduce the run, so it must read
    the lanes the original read rather than snapshot whatever is production now — and it
    reads no lane alias map to do it. A pin already on the Re-run's subject (an author's)
    is kept. An original stamped before lane pinning carries no pins, which leaves the Re-run
    reading through the alias exactly as the original did. Best-effort, like the
    snapshot: an unreadable original leaves the subjects unpinned.
    """
    try:
        original = _original_input_subjects(tenant_id, original_execution_id)
    except Exception as exc:  # noqa: BLE001 — a reproducibility aid, never a refusal
        logger.warning(
            "Could not read the original run's lane pins; leaving the Re-run unpinned",
            extra={"re_driven_from": original_execution_id, "error": str(exc)},
        )
        return
    pins: dict[str, dict[str, int]] = {}
    #: The source representation version the original ran on: a
    #: Re-run reproduces the run, so it reads that version even if a newer one landed.
    rep_pins: dict[str, dict[str, Any]] = {}
    for subject in original:
        metadata = subject.get("metadata")
        versions = metadata.get("versions") if isinstance(metadata, dict) else None
        key = _subject_identity(subject)
        if key and isinstance(versions, dict) and versions:
            pins[key] = {str(ns): int(v) for ns, v in versions.items()}
        representation = metadata.get("representation") if isinstance(metadata, dict) else None
        if key and isinstance(representation, dict) and representation.get("representationId"):
            rep_pins[key] = {
                "representationId": str(representation["representationId"]),
                "versionId": str(representation["versionId"]),
            }
    if not pins and not rep_pins:
        return
    for subject in subjects:
        key = _subject_identity(subject) or ""
        replayed = pins.get(key)
        replayed_rep = rep_pins.get(key)
        if not replayed and not replayed_rep:
            continue
        metadata = subject.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if replayed:
            pinned = metadata.get("versions")
            pinned = dict(pinned) if isinstance(pinned, dict) else {}
            for namespace, version in replayed.items():
                pinned.setdefault(namespace, version)
            metadata["versions"] = pinned
        if replayed_rep and not metadata.get("representation"):
            metadata["representation"] = replayed_rep
        subject["metadata"] = metadata


def _row_subject(
    *,
    asset_id: str,
    namespace: str,
    version: int,
    row: dict[str, Any],
    versions: dict[str, int],
) -> dict[str, Any] | None:
    """One ``asset_segment`` subject from one lane row; ``None`` for a row with no extent."""
    time_range = row.get("timeRange")
    extent: dict[str, Any] | None = None
    if isinstance(time_range, dict) and time_range.get("start_time") and time_range.get("duration"):
        extent = {"kind": "time_range", "timeRange": time_range}
    else:
        start_ms = row.get("startMs")
        end_ms = row.get("endMs")
        if isinstance(start_ms, int) and isinstance(end_ms, int) and end_ms > start_ms:
            extent = {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": start_ms, "rate": 1000},
                    "duration": {"value": end_ms - start_ms, "rate": 1000},
                },
            }
    if extent is None:
        return None
    if not row.get("id"):
        # Provenance names a row; a row without an id cannot be pointed back to,
        # and a subject without provenance is still a valid asset segment.
        provenance: list[dict[str, Any]] = []
    else:
        provenance = [{"namespace": namespace, "version": version, "rowId": str(row["id"])}]
    pinned = dict(versions)
    pinned[namespace] = version
    return {
        "kind": "asset_segment",
        "assetId": asset_id,
        "extent": extent,
        "provenance": provenance,
        "metadata": {"versions": pinned},
    }


class _FanOutRefused(Exception):
    """Row fan-out exceeded ``MAX_SEGMENT_ROW_FANOUT``; carries the TriggerRejected reason."""

    reason = "segment_row_fanout_exceeded"


def _expand_segment_rows(
    event_payload: dict[str, Any], *, tenant_id: str
) -> list[dict[str, Any]] | None:
    """Opt-in row fan-out.

    When ``TRIGGER_SUBJECT_EXPANSION == "segment_rows"`` and the event is a
    ``MetadataAliasUpdated`` with ``grain == "segment"``, returns one ``asset_segment``
    subject per row of the lane version the alias now points at, each carrying the row's
    extent, the row as provenance, and every lane's production version pinned (the
    announced lane at the announced version). Returns ``None`` when the expansion does
    not apply, so the caller falls through to the ordinary one-subject start.

    Raises :class:`_FanOutRefused` past ``MAX_SEGMENT_ROW_FANOUT``: a storm of
    executions is a worse failure than a refused run, and the cap is a deploy-config
    setting rather than a constant for exactly that reason.
    """
    if TRIGGER_SUBJECT_EXPANSION != SEGMENT_ROWS_EXPANSION:
        return None
    if event_payload.get("detail-type") != "MetadataAliasUpdated":
        return None
    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}
    if detail.get("grain") != "segment":
        return None
    # The caller only asks for a BARE domain event (one that arrived without an
    # envelope); a row this fan-out minted re-enters with one and is never expanded
    # again, which is what keeps the recursion one level deep.
    asset_id = str(detail.get("asset_id") or "")
    namespace = str(detail.get("namespace") or "")
    try:
        version = int(detail.get("to_version"))
    except (TypeError, ValueError):
        return None
    if not asset_id or not namespace or version < 1:
        return None

    rows, truncated = _read_segment_rows(
        tenant_id, asset_id, namespace, version, limit=MAX_SEGMENT_ROW_FANOUT
    )
    if truncated or len(rows) > MAX_SEGMENT_ROW_FANOUT:
        raise _FanOutRefused()
    try:
        versions = _production_versions(_read_segment_groups(tenant_id, asset_id))
    except Exception as exc:  # noqa: BLE001 — pin what we know, see _snapshot_subject_versions
        logger.warning(
            "Could not snapshot lane versions for row fan-out; pinning the announced lane only",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        versions = {}
    subjects = [
        subject
        for row in rows
        if (
            subject := _row_subject(
                asset_id=asset_id, namespace=namespace, version=version, row=row, versions=versions
            )
        )
        is not None
    ]
    return subjects


def _resolve_input_subjects(event_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The subject(s) the run will act on, as platform refs, read from the canonical envelope.

    The subject is established at the SOURCE of the execution and flows through the SFN
    context so the execution records ``involved_assets`` and the per-asset Pipelines
    history can link the run back to its asset.

    One place to read from. This used to normalise three shapes across two nesting
    levels with a snake/camel fallback at each — which is how the manual and run-group
    paths came to carry different things while both looking correct. Every producer now
    emits ``detail.envelope`` and this reads exactly that; a producer that has not
    migrated fails :func:`parse_envelope` at the door rather than resolving to nothing.
    """
    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}
    envelope = detail.get("envelope")
    envelope = envelope if isinstance(envelope, dict) else {}
    # The subjects AS REFS: an asset, an asset segment (which keeps
    # its ``assetId`` and adds ``extent``), or an entity. Every existing reader of
    # ``subject_assets[*].assetId`` keeps working; a node that acts on an asset
    # segment reads the extent through ``{{subject.segment.*}}``. Entities are
    # included — a node consuming entities reads ``entityId`` — exactly as the flat
    # alias on the trigger output has always done.
    return [dict(subject) for subject in subject_refs(envelope)]


#: Published whenever the worker refuses to start a run it was asked to start.
#: Before this a refusal was a log line only, so a caller that had been handed an
#: execution id (a webhook sender's 202) could never learn the run would not exist.
TRIGGER_REJECTED_DETAIL_TYPE = "TriggerRejected"
_events_client = None


def _get_events_client():
    global _events_client
    if _events_client is None:
        import boto3  # noqa: PLC0415

        _events_client = boto3.client("events")
    return _events_client


def _publish_trigger_rejected(event_payload: dict[str, Any], reason: str) -> None:
    """Best-effort ``TriggerRejected``. Never raises: the refusal itself must stand.

    On EventsV2 (``EVENT_BUS_ARN`` set) it goes through the shared publisher, grouped
    by execution name so the refusals of one start stay in order. The detail is
    published as-is: its contract carries no platform envelope.
    """
    bus = os.environ.get("EVENT_BUS_NAME", "")
    if not bus and not v2_bus_arn():
        return
    detail = event_payload.get("detail") if isinstance(event_payload, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    tenant_id = str(detail.get("tenant_id") or TENANT_ID or "")
    if not tenant_id:
        return
    payload = {
        "tenant_id": tenant_id,
        "pipeline_id": PIPELINE_ID or str(detail.get("pipeline_id") or ""),
        "execution_name": str(detail.get("execution_name") or ""),
        "reason": reason,
        "trigger_source": _identify_trigger_source(event_payload),
        # The notification bridge tells the owner when an AUTOMATED start was refused.
        "pipeline_name": PIPELINE_NAME,
        "owner_id": PIPELINE_OWNER_ID,
    }
    for key in ("endpoint_id", "delivery_id"):
        if detail.get(key):
            payload[key] = str(detail[key])
    if v2_bus_arn():
        try:
            if not publish_raw_detail(
                "media-lake.pipelines",
                TRIGGER_REJECTED_DETAIL_TYPE,
                payload,
                group_by="execution_name" if payload["execution_name"] else None,
            ):
                logger.warning("TriggerRejected not accepted", extra={"reason": reason})
        except Exception:  # noqa: BLE001
            logger.warning("Could not publish TriggerRejected", extra={"reason": reason})
        return
    try:
        _get_events_client().put_events(
            Entries=[
                {
                    "Source": "media-lake.pipelines",
                    "DetailType": TRIGGER_REJECTED_DETAIL_TYPE,
                    "Detail": json.dumps(payload, default=str),
                    "EventBusName": bus,
                }
            ]
        )
    except Exception:  # noqa: BLE001
        logger.warning("Could not publish TriggerRejected", extra={"reason": reason})


class ExecutionThrottled(Exception):
    """The pipeline is at its concurrency ceiling; this start must be retried later.

    Distinct from a bare ``RuntimeError`` because the two need OPPOSITE handling and
    used to get the same: an unexpected error should surface (retry, then the DLQ,
    where a human sees it), whereas back-pressure is the system working as designed
    and must never be treated as a failure of the message. Conflating them is how a
    burst of 179 connector events lost 132 of them — the ceiling raised, the batch
    handler swallowed it, and SQS deleted work that had nothing wrong with it.
    """

    def __init__(self, pipeline_id: str, max_concurrent: int) -> None:
        super().__init__(
            f"Max concurrent executions ({max_concurrent}) reached for pipeline {pipeline_id}"
        )
        self.pipeline_id = pipeline_id
        self.max_concurrent = max_concurrent


class StartLeaseHeld(ExecutionThrottled):
    """Another delivery is mid-start on this asset's generation; come back later.

    A subclass of :class:`ExecutionThrottled` on purpose: it takes the same
    re-queue-with-backoff path, never the failure path. The lease expires in
    ``TRIGGER_START_LEASE_SECONDS``; if the holder crashed, the re-queued copy
    acquires it and resumes the SAME start (same deterministic execution name).
    """

    def __init__(self, pipeline_id: str, asset_id: str, lease_expires_at: str) -> None:
        Exception.__init__(
            self,
            f"Start lease held for asset {asset_id} on pipeline {pipeline_id} "
            f"until {lease_expires_at}",
        )
        self.pipeline_id = pipeline_id
        self.max_concurrent = 0
        self.asset_id = asset_id


class ConcurrencyCheckUnavailable(ExecutionThrottled):
    """The concurrency ceiling could not be verified; treat as "at ceiling".

    Fail CLOSED. Step Functions throttling, an IAM regression or an
    endpoint blip used to be logged and the start allowed through — exactly when
    AWS is already degraded, every trigger bypassed the ceiling and fanned out
    unbounded. A subclass of :class:`ExecutionThrottled` so the message takes the
    re-queue-with-backoff path and is retried once the check works again; it is
    never acked and never dropped.
    """

    def __init__(self, pipeline_id: str, max_concurrent: int, cause: str) -> None:
        Exception.__init__(
            self,
            f"Could not verify concurrency ceiling ({max_concurrent}) for pipeline "
            f"{pipeline_id}: {cause}",
        )
        self.pipeline_id = pipeline_id
        self.max_concurrent = max_concurrent


class SingleFlightHeld(ExecutionThrottled):
    """Another execution of this state group is running (single flight).

    A subclass of :class:`ExecutionThrottled` so it is never acked as handled, but
    the batch handler re-queues it on its own flat schedule and deadline
    (:func:`_requeue_single_flight_hold`), not the throttle path's attempt budget.
    """

    def __init__(
        self,
        pipeline_id: str,
        gk: str,
        holder: str,
        hold_budget_seconds: int,
        *,
        execution_name: str = "",
        tenant_id: str = "",
        streaming: bool = False,
    ) -> None:
        Exception.__init__(
            self, f"State group {gk} of pipeline {pipeline_id} is held by execution {holder}"
        )
        self.pipeline_id = pipeline_id
        self.max_concurrent = 0
        self.gk = gk
        self.holder = holder
        self.hold_budget_seconds = hold_budget_seconds
        #: The held start's own execution name (the hold log counts waiters by it).
        self.execution_name = execution_name
        self.tenant_id = tenant_id
        #: The pipeline declares ``settings.state.coalesce``: an expired hold is
        #: logged and counted, never published as ``TriggerRejected``.
        self.streaming = streaming


class SingleFlightCoalesced(Exception):  # noqa: N818 — a control-flow signal, like SingleFlightHeld
    """A newer (or sticky) start is its group's waiter: this start is acked unstarted.

    Streaming pipelines only (``settings.state.coalesce``). The waiter reads the
    stream to its head when it runs, so nothing this start would have processed
    is lost. Not a rejection: no ``TriggerRejected`` is published.
    """

    def __init__(self, pipeline_id: str, gk: str, execution_name: str, waiter: str) -> None:
        super().__init__(
            f"Start {execution_name} of group {gk} (pipeline {pipeline_id}) is superseded "
            f"by waiter {waiter}"
        )
        self.pipeline_id = pipeline_id
        self.gk = gk
        self.execution_name = execution_name
        self.waiter = waiter


# ---------------------------------------------------------------------------
# Compound trigger (asset-conditions-trigger)
# ---------------------------------------------------------------------------

_compound_spec_cache: Any = None
_trigger_state_repo: Any = None


class MetadataValuePending(ExecutionThrottled):
    """A metadata-value trigger could not read the namespace at the event's version yet.

    A subclass of :class:`ExecutionThrottled` so it takes the re-queue-with-backoff
    path: the assets read model is eventually consistent behind the event that
    announced the alias move, and a read that lags (or fails) must be retried, never
    acked — acking would lose the one delivery that carries this version.
    """

    def __init__(self, pipeline_id: str, asset_id: str, reason: str) -> None:
        Exception.__init__(self, f"metadata value not readable for asset {asset_id}: {reason}")
        self.pipeline_id = pipeline_id
        self.max_concurrent = 0
        self.asset_id = asset_id


class ConditionsReadPending(ExecutionThrottled):
    """An explicit start could not read the asset's current state; retry later.

    A subclass of :class:`ExecutionThrottled` for the same reason as
    :class:`MetadataValuePending`: a failed or throttled read says nothing about the
    asset, so the start is re-queued with backoff rather than refused or acked.
    """

    def __init__(self, pipeline_id: str, asset_id: str, reason: str) -> None:
        Exception.__init__(self, f"asset state not readable for asset {asset_id}: {reason}")
        self.pipeline_id = pipeline_id
        self.max_concurrent = 0
        self.asset_id = asset_id


class SignedGetError(RuntimeError):
    """A platform API read answered with a non-200 status, kept so a 404 can be told apart."""

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"GET {url} returned {status}")
        self.status = status


def _signed_get_json(url: str, *, tenant_id: str) -> dict[str, Any]:
    """SigV4 GET returning the parsed JSON body; raises on any non-200.

    Stdlib + botocore + the shared-utilities layer only, on purpose: this worker
    ships as its own small zip (the trigger buildspec copies just
    ``trigger_conditions.py`` and ``trigger_state_repository.py``), so
    ``infra.sigv4_http`` and ``requests`` are not importable here.
    """
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    from botocore.awsrequest import AWSRequest  # noqa: PLC0415

    from shared_utilities.service_signing import sign_platform_request  # noqa: PLC0415

    # The tenant trigger role binds to its tenant's ``pipeline-trigger`` (asset
    # reads only) through the signed identity proof sign_platform_request adds;
    # X-Source-Service just names that identity.
    headers = {"X-Source-Service": "pipeline-trigger", "X-Tenant-ID": tenant_id}
    aws_request = AWSRequest(method="GET", url=url, headers=headers)
    sign_platform_request(aws_request, region=os.environ.get("AWS_REGION", "us-east-1"))
    request = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:  # nosec B310 — https platform API
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raise SignedGetError(url, exc.code) from exc


def _read_namespace_value(tenant_id: str, asset_id: str, namespace: str) -> tuple[int | None, dict]:
    """``(activeVersion, value)`` of ``namespace`` at production, over SigV4.

    Same read the reconciler's backfill uses (``GET assets/{id}/metadata``). Returns
    ``(None, {})`` when the namespace has no production version; raises
    ``RuntimeError`` when the read itself fails.
    """
    from shared_utilities.service_urls import base_url_configured, get_base_url  # noqa: PLC0415

    if not base_url_configured():
        raise RuntimeError("PLATFORM_API_BASE_URL not configured")
    body = _signed_get_json(f"{get_base_url()}/assets/{asset_id}/metadata", tenant_id=tenant_id)
    data = body.get("data") if isinstance(body, dict) else None
    data = data if isinstance(data, dict) else {}
    active = next(
        (
            n.get("activeVersion")
            for n in data.get("namespaces") or []
            if str(n.get("namespace") or "") == namespace
        ),
        None,
    )
    value = (data.get("metadata") or {}).get(namespace) or {}
    return (int(active) if active is not None else None), (value if isinstance(value, dict) else {})


def _attach_metadata_values(
    spec: Any,
    observations: list[tuple[str, Any]],
    *,
    tenant_id: str,
    pipeline_id: str,
    asset_id: str,
) -> list[tuple[str, Any]]:
    """Give each observation of a condition with value fields (``where`` or
    ``watchFields``, in either mode) the production values it was made at.

    Observations of conditions without value fields pass through untouched.
    Events carry no values, so the worker reads them — pinned to the event's version:

    * read version == event version → attach (``with_values``).
    * read version  > event version → this event is superseded; a newer alias-move
      event is already on its way and is the one to act on. Dropped.
    * read version  < event version, or no production yet, or the read failed →
      the read model lags the event: re-queue with backoff (never ack).
    """
    from domain.trigger_conditions import with_values  # noqa: PLC0415

    by_id = {c.id: c for c in spec.conditions}
    out: list[tuple[str, Any]] = []
    for cond_id, obs in observations:
        cond = by_id[cond_id]
        if not cond.value_fields:
            out.append((cond_id, obs))
            continue
        try:
            active, value = _read_namespace_value(tenant_id, asset_id, cond.namespace)
        except Exception as exc:  # noqa: BLE001 — every read failure is a retry
            raise MetadataValuePending(pipeline_id, asset_id, str(exc)) from exc
        if active is None or active < obs.version:
            raise MetadataValuePending(
                pipeline_id,
                asset_id,
                f"production of {cond.namespace} at {active}, event says {obs.version}",
            )
        if active > obs.version:
            logger.info(
                "Metadata-value observation superseded by a newer production version; dropped",
                extra={
                    "asset_id": asset_id,
                    "event_version": obs.version,
                    "active_version": active,
                },
            )
            metrics.add_metric(name="TriggerMetadataSuperseded", unit="Count", value=1)
            continue
        out.append((cond_id, with_values(cond, obs, value)))
    return out


def _compound_spec() -> Any:
    """Parse TRIGGER_CONDITIONS once. ``None`` for single-event triggers."""
    global _compound_spec_cache  # noqa: PLW0603 — per-container parse cache
    if not TRIGGER_CONDITIONS_RAW:
        return None
    if _compound_spec_cache is None:
        from domain.trigger_conditions import TriggerSpec  # noqa: PLC0415

        raw = json.loads(TRIGGER_CONDITIONS_RAW)
        _compound_spec_cache = TriggerSpec.from_config(TRIGGER_INSTANCE_ID, raw)
    return _compound_spec_cache


def _get_trigger_state_repo() -> Any:
    global _trigger_state_repo  # noqa: PLW0603 — per-container client cache
    if _trigger_state_repo is None:
        from infra.trigger_state_repository import TriggerStateRepository  # noqa: PLC0415

        _trigger_state_repo = TriggerStateRepository(TRIGGER_STATE_TABLE)
    return _trigger_state_repo


_MAX_REVISION_RETRIES = 5


def _advance_compound_state(
    spec: Any,
    *,
    tenant_id: str,
    pipeline_id: str,
    asset_id: str,
    event_payload: dict[str, Any],
) -> Any:
    """Fold this event's observation(s) into the asset's row. Returns the row.

    Optimistic loop: read, apply (pure), conditional put; on a revision conflict
    re-read and re-apply. Two concurrent deliveries serialise here, which is what
    makes eligibility exactly-once without a lock.
    """
    from domain.trigger_conditions import (  # noqa: PLC0415
        apply_observation,
        observation_from_event,
    )
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    repo = _get_trigger_state_repo()
    now = utc_iso()
    observations = [
        (cond.id, obs)
        for cond in spec.conditions
        if (obs := observation_from_event(cond, event_payload, seen_at=now)) is not None
    ]
    observed_ids = {cid for cid, _ in observations}
    if any(c.value_fields for c in spec.conditions if c.id in observed_ids):
        # 'where'/'watchFields' need the production values, in either mode.
        observations = _attach_metadata_values(
            spec, observations, tenant_id=tenant_id, pipeline_id=pipeline_id, asset_id=asset_id
        )
        if not observations:
            # Every observation was superseded by a newer production version.
            return None
    if not observations:
        logger.info(
            "Event matched the compound trigger's rule but none of its conditions",
            extra={"asset_id": asset_id, "detail_type": event_payload.get("detail-type")},
        )
        metrics.add_metric(name="TriggerConditionUnmatched", unit="Count", value=1)
        return None

    for _ in range(_MAX_REVISION_RETRIES):
        state = repo.get(
            tenant_id,
            pipeline_id,
            spec.trigger_instance_id,
            asset_id,
            fingerprint=spec.fingerprint(),
        )
        changed = False
        became_eligible = False
        for cond_id, obs in observations:
            result = apply_observation(spec, state, cond_id, obs)
            state = result.state
            changed = changed or result.changed
            became_eligible = became_eligible or result.became_eligible
            if result.stale:
                metrics.add_metric(name="TriggerObservationStale", unit="Count", value=1)
            if result.pairing_violation:
                logger.warning(
                    "Compound trigger conditions observed but do not share a source",
                    extra={
                        "asset_id": asset_id,
                        "observed": {k: v.to_dict() for k, v in state.observed.items()},
                    },
                )
                metrics.add_metric(name="TriggerPairingViolation", unit="Count", value=1)
        if not changed:
            return state
        try:
            state = repo.put(state, now_epoch=int(_epoch_now()))
        except RevisionConflict:
            metrics.add_metric(name="TriggerStateRevisionConflict", unit="Count", value=1)
            continue
        if became_eligible:
            metrics.add_metric(name="TriggerBecameEligible", unit="Count", value=1)
        return state
    raise RuntimeError(
        f"trigger state for asset {asset_id} kept changing under {_MAX_REVISION_RETRIES} retries"
    )


# ---------------------------------------------------------------------------
# Pipeline state: the group key (spec pipeline-state-live-entities)
# ---------------------------------------------------------------------------

STATE_GROUP_UNRESOLVED = "state_group_unresolved"
_pipeline_state_cache: dict[str, Any] | None = None


def _pipeline_state() -> dict[str, Any]:
    """``PIPELINE_STATE`` parsed once; ``{}`` for a pipeline without state."""
    global _pipeline_state_cache  # noqa: PLW0603 — per-container parse cache
    if _pipeline_state_cache is None:
        try:
            parsed = json.loads(PIPELINE_STATE_RAW) if PIPELINE_STATE_RAW else {}
        except ValueError:
            # A deploy defect, not an event problem: fail every start loudly rather
            # than run state nodes against a guessed group.
            raise RuntimeError("PIPELINE_STATE is not valid JSON") from None
        _pipeline_state_cache = parsed if isinstance(parsed, dict) else {}
    return _pipeline_state_cache


def _resolve_state_group(event_payload: dict[str, Any]) -> str:
    """The run's raw state group, ``""`` when it has none.

    Resolved over the same normalized trigger output the run's nodes read, so the
    template's ``{{trigger.*}}`` paths mean what they mean on the canvas. Raises
    ``domain.state_group.GroupUnresolved``.
    """
    state = _pipeline_state()
    if not state:
        return ""
    from domain.state_group import resolve_group  # noqa: PLC0415

    return resolve_group(
        group_key=state.get("group_key"),
        group_key_by_origin=state.get("group_key_by_origin") or {},
        trigger_output=_normalize_trigger_output(event_payload),
    )


SINGLE_FLIGHT_EXPIRED = "single_flight_expired"
_DEFAULT_HOLD_BUDGET_SECONDS = 3_900


#: Message attribute: the holder the last poll of a held start saw. A different
#: holder on the next poll restarts the hold deadline (``deadline_after``).
SINGLE_FLIGHT_HOLDER_ATTRIBUTE = "TriggerSingleFlightHolder"


def _coalesce_event_types() -> frozenset[str]:
    """``settings.state.coalesce.eventTypes`` of this pipeline (empty = not streaming)."""
    raw = _pipeline_state().get("coalesce_event_types") or []
    return frozenset(str(t) for t in raw if isinstance(t, str) and t)


def _hold_budget_seconds() -> int:
    try:
        return int(_pipeline_state().get("hold_budget_seconds") or _DEFAULT_HOLD_BUDGET_SECONDS)
    except (TypeError, ValueError):
        return _DEFAULT_HOLD_BUDGET_SECONDS


def _single_flight_gate(
    sfn_client: Any,
    *,
    state_machine_arn: str,
    tenant_id: str,
    pipeline_id: str,
    state_group: str,
    execution_name: str,
    detail_type: str = "",
    was_held: bool = False,
) -> None:
    """Claim the group's ``SF#`` row for ``execution_name`` or raise :class:`SingleFlightHeld`.

    Read the row (consistent), ask Step Functions about the execution it names,
    decide (``domain.single_flight.decide``), and claim it with a write
    conditioned on the revision read; a conflict re-evaluates from the read.

    A streaming pipeline (``settings.state.coalesce``) also keeps one waiter per
    group (``domain.single_flight.waiter_decision``): ``detail_type`` is the
    start's source event type, ``was_held`` whether a hold re-queued it before.
    A start the waiter replaced raises :class:`SingleFlightCoalesced`. Every
    other pipeline behaves exactly as before.
    """
    from domain.single_flight import (  # noqa: PLC0415
        Decision,
        WaiterAction,
        decide,
        waiter_after_claim,
        waiter_decision,
    )
    from domain.state_keys import encode_group  # noqa: PLC0415
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    repo = _get_trigger_state_repo()
    gk = encode_group(state_group)
    budget = _hold_budget_seconds()
    coalesce = _coalesce_event_types()
    streaming = bool(coalesce)
    coalescible = detail_type in coalesce

    def held(holder: str) -> SingleFlightHeld:
        return SingleFlightHeld(
            pipeline_id,
            gk,
            holder,
            budget,
            execution_name=execution_name,
            tenant_id=tenant_id,
            streaming=streaming,
        )

    for _ in range(_MAX_REVISION_RETRIES):
        row = repo.get_single_flight(tenant_id, pipeline_id, gk)
        if row.execution_name == execution_name:
            return  # our own claim: a redelivery of this start
        status: str | None = None
        if row.execution_name:
            execution = _describe_gate_execution(
                sfn_client, _gate_execution_arn(state_machine_arn, row.execution_name)
            )
            status = None if execution is None else str(execution.get("status") or "")
        now = _epoch_now()
        decision = decide(
            row_execution=row.execution_name,
            own_execution=execution_name,
            status=status,
            age_seconds=now - row.started_at,
            grace_seconds=TRIGGER_SINGLE_FLIGHT_START_GRACE_SECONDS,
        )
        if streaming:
            action = waiter_decision(
                free=decision is Decision.FREE,
                own_execution=execution_name,
                coalescible=coalescible,
                was_held=was_held,
                waiter_execution=row.waiter_execution,
                waiter_sticky=row.waiter_sticky,
            )
            if action is WaiterAction.SUPERSEDED:
                raise SingleFlightCoalesced(pipeline_id, gk, execution_name, row.waiter_execution)
            if action is WaiterAction.WAIT:
                if row.waiter_execution != execution_name:
                    try:
                        repo.set_waiter(
                            tenant_id,
                            pipeline_id,
                            row,
                            waiter_execution=execution_name,
                            waiter_sticky=not coalescible,
                        )
                    except RevisionConflict:
                        metrics.add_metric(
                            name="TriggerSingleFlightConflict", unit="Count", value=1
                        )
                        continue
                raise held(row.execution_name)
        elif decision is Decision.HELD:
            raise held(row.execution_name)
        waiter, sticky = (
            waiter_after_claim(
                own_execution=execution_name,
                waiter_execution=row.waiter_execution,
                waiter_sticky=row.waiter_sticky,
            )
            if streaming
            else ("", False)
        )
        try:
            repo.put_single_flight(
                tenant_id,
                pipeline_id,
                row,
                execution_name=execution_name,
                now_epoch=now,
                hold_budget_seconds=budget,
                waiter_execution=waiter,
                waiter_sticky=sticky,
            )
        except RevisionConflict:
            metrics.add_metric(name="TriggerSingleFlightConflict", unit="Count", value=1)
            continue
        return
    # The row kept moving under us: another start is claiming it right now.
    raise held("(contended)")


def _single_flight_deadline_of(record: dict[str, Any]) -> float | None:
    attrs = record.get("messageAttributes") or {}
    raw = (attrs.get(SINGLE_FLIGHT_DEADLINE_ATTRIBUTE) or {}).get("stringValue")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _requeue_single_flight_hold(record: dict[str, Any], held: SingleFlightHeld) -> bool:
    """Re-queue a held start on the flat single-flight schedule, or give it up.

    Returns ``True`` when the original may be acked: either a delayed copy is
    queued, or the hold passed its deadline and the start was rejected
    (``TriggerRejected`` ``single_flight_expired``, metric and alarm) — never
    silently dropped, because a later event covers the skipped work only when one
    arrives. A streaming pipeline (``settings.state.coalesce``) logs and counts an
    expired start but publishes nothing: its next start reads the stream to its head.
    ``False`` means the caller reports a batch item failure.
    """
    from domain.single_flight import deadline_after, hold_delay_seconds, is_expired  # noqa: PLC0415

    now = _epoch_now()
    deadline = _single_flight_deadline_of(record)
    if deadline is None:
        deadline = now + held.hold_budget_seconds
    else:
        # The budget bounds the wait for one run: a new holder restarts it.
        deadline = deadline_after(
            previous_holder=_single_flight_holder_of(record),
            holder=held.holder,
            deadline=deadline,
            now=now,
            budget=held.hold_budget_seconds,
        )
    if is_expired(now=now, deadline=deadline):
        logger.error(
            "Giving up a single-flight start: its group stayed held past the hold budget",
            extra={
                "pipeline_id": held.pipeline_id,
                "group": held.gk,
                "holder": held.holder,
                "deadline": deadline,
                "execution_name": held.execution_name,
            },
        )
        metrics.add_metric(name="TriggerSingleFlightExpired", unit="Count", value=1)
        if held.streaming:
            # A streaming pipeline's next start reads the stream to its head, so a
            # given-up start loses nothing a user should be told about: no
            # TriggerRejected. Clear this start's waiter so the next one can wait.
            _clear_own_waiter(held)
            return True
        with contextlib.suppress(ValueError):
            _publish_trigger_rejected(json.loads(record.get("body") or "{}"), SINGLE_FLIGHT_EXPIRED)
        return True
    try:
        queue_url = _queue_url_from_arn(record.get("eventSourceARN") or "")
    except ValueError:
        logger.exception("Cannot re-queue a held start — unusable event source ARN")
        return False
    delay = hold_delay_seconds(TRIGGER_SINGLE_FLIGHT_DELAY_SECONDS)
    attributes = {
        # The shared attempt counter travels unchanged: holds do not spend it.
        RETRY_ATTEMPT_ATTRIBUTE: str(_retry_attempt_of(record)),
        SINGLE_FLIGHT_DEADLINE_ATTRIBUTE: str(int(deadline)),
        SINGLE_FLIGHT_HOLDER_ATTRIBUTE: held.holder or "(none)",
    }
    try:
        send_message(
            queue_url,
            record.get("body", ""),
            tenant_id=_record_tenant(record),
            attributes=attributes,
            delay_seconds=delay,
            client=_get_sqs_client(),
        )
    except Exception:
        logger.exception("Failed to re-queue a held start — falling back to SQS retry")
        return False
    logger.info(
        "Single flight: group held, start re-queued",
        extra={
            "pipeline_id": held.pipeline_id,
            "group": held.gk,
            "holder": held.holder,
            "delay_seconds": delay,
            "deadline": int(deadline),
            "execution_name": held.execution_name,
        },
    )
    metrics.add_metric(name="TriggerSingleFlightHeld", unit="Count", value=1)
    return True


def _single_flight_holder_of(record: dict[str, Any]) -> str:
    attrs = record.get("messageAttributes") or {}
    return str((attrs.get(SINGLE_FLIGHT_HOLDER_ATTRIBUTE) or {}).get("stringValue") or "")


def _clear_own_waiter(held: SingleFlightHeld) -> None:
    """Drop ``held``'s start from its group's waiter slot, best effort."""
    if not held.execution_name or not held.tenant_id:
        return
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    try:
        repo = _get_trigger_state_repo()
        for _ in range(_MAX_REVISION_RETRIES):
            row = repo.get_single_flight(held.tenant_id, held.pipeline_id, held.gk)
            if row.waiter_execution != held.execution_name:
                return
            try:
                repo.set_waiter(
                    held.tenant_id,
                    held.pipeline_id,
                    row,
                    waiter_execution="",
                    waiter_sticky=False,
                )
                return
            except RevisionConflict:
                continue
    except Exception:  # noqa: BLE001 — bookkeeping; the next waiter replaces it anyway
        logger.warning(
            "Could not clear an expired start's waiter slot",
            extra={"group": held.gk, "execution_name": held.execution_name},
            exc_info=True,
        )


def _epoch_now() -> float:
    import time  # noqa: PLC0415

    return time.time()


def _lease_until_iso(seconds: int) -> str:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _take_start_lease(state: Any, *, owner: str) -> Any:
    """``eligible`` → ``pending_start`` under our lease, or raise :class:`StartLeaseHeld`."""
    from domain.trigger_conditions import TriggerStatus, acquire_start_lease  # noqa: PLC0415
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    repo = _get_trigger_state_repo()
    now = utc_iso()
    leased = acquire_start_lease(
        state,
        owner=owner,
        now_iso=now,
        lease_until_iso=_lease_until_iso(TRIGGER_START_LEASE_SECONDS),
    )
    if leased is None:
        if state.status is TriggerStatus.PENDING_START:
            raise StartLeaseHeld(state.pipeline_id, state.asset_id, state.lease_expires_at)
        return None  # not eligible (started / pending) — nothing to start
    try:
        return repo.put(leased, now_epoch=int(_epoch_now()))
    except RevisionConflict:
        # Someone else moved the row between our read and this put — most likely
        # they took the lease. Re-queue rather than race them.
        raise StartLeaseHeld(state.pipeline_id, state.asset_id, leased.lease_expires_at) from None


def _finish_start(state: Any) -> None:
    """``pending_start`` → ``started``. Best-effort after a successful start."""
    from domain.trigger_conditions import mark_started  # noqa: PLC0415
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    repo = _get_trigger_state_repo()
    try:
        repo.put(mark_started(state), now_epoch=int(_epoch_now()))
    except RevisionConflict:
        # A newer observation arrived while we were starting and moved the row to
        # eligible under a new generation. That generation will start on its own;
        # ours is already running under a name SFN will not reuse. Nothing to fix.
        logger.info(
            "Trigger state advanced during start; leaving the newer generation to start itself",
            extra={"asset_id": state.asset_id, "generation": state.generation},
        )


# ---------------------------------------------------------------------------
# Compound trigger: explicit starts (Re-run, run group, manual trigger)
# ---------------------------------------------------------------------------

#: Error class a run-group asset records when an explicit start is refused because
#: the trigger's conditions do not hold on the asset now.
CONDITIONS_NOT_SATISFIED = "ConditionsNotSatisfied"

#: The keys :func:`domain.trigger_conditions.snapshot` puts in the trigger output.
_SNAPSHOT_KEYS = (
    "conditions",
    "generation",
    "namespace",
    "metaVersion",
    "current",
    "previous",
    "previousVersion",
    "changed",
    "rerun",
)


def _is_explicit_start(event_payload: dict[str, Any], detail: dict[str, Any]) -> bool:
    """A start a person or the API asked for, rather than one an asset event caused.

    A Re-run replays the original constituent event (an assets event) with
    ``re_driven_from`` overlaid, so the directive is what marks it; a run group, a
    manual trigger, a Re-run with no replayable original and an invoke-pipeline child
    all arrive as ``PipelineTriggerRequested``. The reconciler's
    ``TriggerReconcileRequested`` is not one: it re-drives the row's own start.
    """
    if detail.get("re_driven_from") or detail.get("run_group_id"):
        return True
    return (
        event_payload.get("source") == "media-lake.pipelines"
        and event_payload.get("detail-type") == "PipelineTriggerRequested"
    )


def _original_trigger_snapshot(
    s3_client: Any, *, bucket: str, tenant_id: str, pipeline_id: str, execution_name: str, spec: Any
) -> dict[str, Any] | None:
    """The snapshot the original run of a Re-run started on, or ``None``.

    Read from that run's trigger output: for a compound trigger the snapshot IS the
    triggering fact, so this is the analogue of replaying the original event, and a
    Re-run reproduces the representation and metadata versions the original was
    decided on. ``None`` when that run wrote no snapshot, or one that does not cover
    every condition the trigger declares now (the trigger was edited since).
    """
    key = f"{_execution_prefix(tenant_id, pipeline_id, execution_name)}nodes/{TRIGGER_INSTANCE_ID}/output.json"
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        if _client_error_code(exc) in ("NoSuchKey", "404", "NotFound"):
            return None
        raise
    try:
        data = json.loads(body).get("data")
    except (ValueError, AttributeError):
        return None
    if not isinstance(data, dict):
        return None
    conditions = data.get("conditions")
    if not isinstance(conditions, dict) or not data.get("generation"):
        return None
    if any(cond.id not in conditions for cond in spec.conditions):
        return None
    return {k: data[k] for k in _SNAPSHOT_KEYS if k in data}


def _current_conditions(
    spec: Any, *, tenant_id: str, pipeline_id: str, asset_id: str
) -> dict[str, Any] | None:
    """What the asset's current state supports for each condition; ``None`` if it is gone.

    One read per condition kind the trigger declares. A 404 means the asset is gone,
    which is an answer; any other failure says nothing about the asset and is retried
    (:class:`ConditionsReadPending`).
    """
    from domain.trigger_conditions import (  # noqa: PLC0415
        ConditionKind,
        observation_from_asset_read,
    )

    from shared_utilities.service_urls import base_url_configured, get_base_url  # noqa: PLC0415

    if not base_url_configured():
        raise ConditionsReadPending(pipeline_id, asset_id, "PLATFORM_API_BASE_URL not configured")
    kinds = {cond.kind for cond in spec.conditions}
    base = f"{get_base_url()}/assets/{asset_id}"
    reads: dict[str, dict[str, Any]] = {}
    try:
        if ConditionKind.REPRESENTATION in kinds:
            reads["asset"] = _signed_get_json(
                f"{base}?include=representations", tenant_id=tenant_id
            )
        if ConditionKind.METADATA in kinds:
            reads["metadata"] = _signed_get_json(f"{base}/metadata", tenant_id=tenant_id)
    except SignedGetError as exc:
        if exc.status == 404:
            return None
        raise ConditionsReadPending(pipeline_id, asset_id, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — every other read failure is a retry
        raise ConditionsReadPending(pipeline_id, asset_id, str(exc)) from exc

    def data_of(body: dict[str, Any] | None) -> dict[str, Any] | None:
        data = body.get("data") if isinstance(body, dict) else None
        return data if isinstance(data, dict) else None

    now = utc_iso()
    return {
        cond.id: observation_from_asset_read(
            cond,
            asset=data_of(reads.get("asset")),
            metadata=data_of(reads.get("metadata")),
            seen_at=now,
            event_id="explicit-start",
        )
        for cond in spec.conditions
    }


def _pin_recorded_versions(
    spec: Any, state: Any, *, tenant_id: str, pipeline_id: str, asset_id: str
) -> Any:
    """``state`` with every unpinned representation observation given its version id.

    An event start builds its snapshot from the row's recorded observations. One
    recorded before representations had version ids carries ``versionId: ""``, and
    the consumer's pinning node then refuses ``representationId`` without it. Only
    such a row costs a read of the asset; a read that fails is retried
    (:class:`ConditionsReadPending`) rather than starting a run that cannot pin.
    """
    from domain.trigger_conditions import (  # noqa: PLC0415
        fill_unpinned_versions,
        unpinned_representations,
    )

    if not unpinned_representations(spec, state):
        return state
    current = _current_conditions(
        spec, tenant_id=tenant_id, pipeline_id=pipeline_id, asset_id=asset_id
    )
    if current is None:
        return state
    filled = fill_unpinned_versions(spec, state, current)
    metrics.add_metric(name="TriggerRecordedVersionsPinned", unit="Count", value=1)
    return filled


def _explicit_start_snapshot(
    spec: Any,
    *,
    s3_client: Any,
    bucket: str,
    tenant_id: str,
    pipeline_id: str,
    asset_id: str,
    re_driven_from: str,
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """``(snapshot, unmet)`` for an explicit start of a compound trigger.

    A Re-run replays its original run's snapshot when that run wrote one. Every other
    explicit start, and a Re-run of a run that wrote none, is decided on the asset's
    current state. ``snapshot`` is ``None`` when the conditions do not hold, and
    ``unmet`` then names what failed (``asset`` when the asset is gone).
    """
    from domain.trigger_conditions import evaluate_explicit_start, snapshot  # noqa: PLC0415

    if re_driven_from:
        original = _original_trigger_snapshot(
            s3_client,
            bucket=bucket,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            execution_name=re_driven_from,
            spec=spec,
        )
        if original is not None:
            metrics.add_metric(name="TriggerExplicitStartReplayed", unit="Count", value=1)
            return original, ()
    observed = _current_conditions(
        spec, tenant_id=tenant_id, pipeline_id=pipeline_id, asset_id=asset_id
    )
    if observed is None:
        return None, ("asset",)
    decision = evaluate_explicit_start(
        spec, tenant_id=tenant_id, pipeline_id=pipeline_id, asset_id=asset_id, observed=observed
    )
    if not decision.satisfied:
        return None, decision.unmet
    return snapshot(spec, decision.state), ()


def _retry_delay_seconds(attempt: int) -> int:
    """Seconds to wait before attempt ``attempt`` (1-based), with jitter.

    Exponential with EQUAL jitter: half the window is fixed, half is random, so the
    delay is drawn from ``[exp/2, exp]``.

    Equal jitter rather than full jitter (``random(0, exp)``) because the fixed half
    guarantees the backoff actually grows. Under full jitter a message can keep
    drawing near-zero delays and re-poll a still-full pipeline immediately, which
    burns invocations and ``ListExecutions`` quota to learn nothing. Rather than no
    jitter at all, because these messages arrive in one burst and would otherwise
    retry in lockstep forever — the herd has to be broken up, since they are all
    contending for the same ceiling.
    """
    window = min(TRIGGER_RETRY_MAX_SECONDS, TRIGGER_RETRY_BASE_SECONDS * (2 ** (attempt - 1)))
    delay = window / 2 + random.uniform(0, window / 2)  # noqa: S311 — spreading load, not crypto
    # SQS rejects DelaySeconds outside 0..900; the floor of 1 keeps a re-queue from
    # becoming an immediate hot loop when the configured base is tiny.
    return max(1, min(900, int(delay)))


def _queue_url_from_arn(queue_arn: str) -> str:
    """Build the queue URL from an SQS ARN (``arn:aws:sqs:region:account:name``).

    Derived rather than looked up because the trigger role is not granted
    ``sqs:GetQueueUrl`` — calling it would fail closed on exactly the path that
    exists to stop losing messages.
    """
    parts = queue_arn.split(":")
    if len(parts) < 6 or parts[2] != "sqs":
        raise ValueError(f"not an SQS queue ARN: {queue_arn!r}")
    _arn, _aws, _sqs, region, account, name = (
        parts[0],
        parts[1],
        parts[2],
        parts[3],
        parts[4],
        parts[5],
    )
    return f"https://sqs.{region}.amazonaws.com/{account}/{name}"


def _retry_attempt_of(record: dict[str, Any]) -> int:
    """This delivery's attempt number, read from our own message attribute.

    Attempt 1 means "never retried"; an absent or malformed attribute reads as 1 so a
    message that predates this mechanism, or one an operator replayed by hand, simply
    starts its backoff from the beginning instead of being discarded.
    """
    attrs = record.get("messageAttributes") or {}
    raw = (attrs.get(RETRY_ATTEMPT_ATTRIBUTE) or {}).get("stringValue")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def _requeue_with_backoff(record: dict[str, Any], attempt: int) -> bool:
    """Re-queue this record on its own queue with a jittered delay.

    Returns ``True`` when the copy is safely enqueued and the original may be acked.
    ``False`` means the caller must report the original as a batch-item failure —
    never ack a throttle we failed to reschedule, or the start is lost, which is the
    whole bug this function exists to close.

    Sends the body VERBATIM. ``_process_record`` reads only ``record["body"]``, so the
    copy is indistinguishable from the original apart from the retry counter.
    """
    queue_arn = record.get("eventSourceARN") or ""
    try:
        queue_url = _queue_url_from_arn(queue_arn)
    except ValueError:
        logger.exception("Cannot re-queue — unusable event source ARN", extra={"arn": queue_arn})
        return False

    delay = _retry_delay_seconds(attempt)
    try:
        send_message(
            queue_url,
            record.get("body", ""),
            tenant_id=_record_tenant(record),
            attributes={RETRY_ATTEMPT_ATTRIBUTE: str(attempt + 1)},
            delay_seconds=delay,
            client=_get_sqs_client(),
        )
    except Exception:
        logger.exception(
            "Failed to re-queue throttled trigger — falling back to SQS retry",
            extra={"queue_arn": queue_arn, "attempt": attempt},
        )
        return False

    logger.info(
        "Pipeline at concurrency ceiling — re-queued with backoff",
        extra={
            "pipeline_id": PIPELINE_ID,
            "attempt": attempt,
            "next_attempt": attempt + 1,
            "delay_seconds": delay,
            "max_attempts": TRIGGER_MAX_RETRY_ATTEMPTS,
        },
    )
    metrics.add_metric(name="ExecutionThrottleRequeued", unit="Count", value=1)
    return True


def _check_concurrent_executions(
    sfn_client: Any,
    state_machine_arn: str,
    max_concurrent: int,
    pipeline_id: str = "",
) -> bool:
    """Return True if the number of running executions is below the limit.

    Fails CLOSED. If the check itself cannot be completed the start must NOT
    proceed: a transient error raises :class:`ConcurrencyCheckUnavailable` (the
    re-queue-with-backoff path), and a definitive ``StateMachineDoesNotExist`` is
    re-raised as-is so the record follows the ordinary retry → DLQ path where a
    human sees a broken deployment.
    """
    running = _list_running_executions(sfn_client, state_machine_arn, max_concurrent, pipeline_id)
    return len(running) < max_concurrent


def _list_running_executions(
    sfn_client: Any,
    state_machine_arn: str,
    max_concurrent: int,
    pipeline_id: str,
) -> list[dict[str, Any]]:
    """The RUNNING executions ListExecutions reports (up to ``max_concurrent``).

    Fails closed exactly as :func:`_check_concurrent_executions` documents.
    """
    try:
        resp = sfn_client.list_executions(
            stateMachineArn=state_machine_arn,
            statusFilter="RUNNING",
            maxResults=max_concurrent,
        )
    except Exception as exc:
        code = _client_error_code(exc)
        metrics.add_metric(name="ConcurrencyCheckFailed", unit="Count", value=1)
        if code == "StateMachineDoesNotExist":
            logger.exception(
                "Concurrency check failed: state machine does not exist; not starting",
                extra={"pipeline_id": pipeline_id, "state_machine_arn": state_machine_arn},
            )
            raise
        logger.warning(
            "Concurrency check failed; failing closed and re-queueing the start",
            extra={"pipeline_id": pipeline_id, "error_code": code, "error": str(exc)},
        )
        raise ConcurrencyCheckUnavailable(pipeline_id, max_concurrent, code or str(exc)) from exc
    return list(resp.get("executions", []))


def _now_epoch() -> int:
    """Wall-clock seconds; a seam so tests can age reservations."""
    return int(time.time())


def _concurrency_key(tenant_id: str, pipeline_id: str) -> dict[str, str]:
    return {"PK": f"TENANT#{tenant_id}", "SK": f"CONC#{pipeline_id}"}


def _admit_start(
    sfn_client: Any,
    state_machine_arn: str,
    max_concurrent: int,
    *,
    tenant_id: str,
    pipeline_id: str,
    execution_name: str,
) -> bool:
    """Admit one start against the pipeline's ceiling, serialised across workers.

    ListExecutions lags a fresh StartExecution, and nothing used to serialise two
    workers' check-then-start, so a burst overshot the cap (43 running against 40).
    Each admitted start now writes a reservation to one ledger item per pipeline
    (``TRIGGER_STATE_TABLE``, ``PK=TENANT#{t}``, ``SK=CONC#{pipeline}``) under a
    conditional write on its ``revision``. In-flight is the listed RUNNING
    executions plus the reservations not yet listed; a reservation is dropped once
    ListExecutions shows it or after ``TRIGGER_RESERVATION_SECONDS``.

    Returns False when the pipeline is at its ceiling, or when
    ``_ADMISSION_MAX_ATTEMPTS`` conditional writes in a row lost to other
    admissions (the caller throttles; the start is re-queued, not lost). Fails
    closed on a ListExecutions error as :func:`_check_concurrent_executions` does.
    With no ``TRIGGER_STATE_TABLE`` it is that unserialised count.
    """
    if not TRIGGER_STATE_TABLE:
        return _check_concurrent_executions(
            sfn_client, state_machine_arn, max_concurrent, pipeline_id=pipeline_id
        )
    table = _get_dynamodb_resource().Table(TRIGGER_STATE_TABLE)
    key = _concurrency_key(tenant_id, pipeline_id)
    for _attempt in range(_ADMISSION_MAX_ATTEMPTS):
        running = _list_running_executions(
            sfn_client, state_machine_arn, max_concurrent, pipeline_id
        )
        names = {str(e.get("name", "")) for e in running}
        item = table.get_item(Key=key, ConsistentRead=True).get("Item")
        previous_revision = int(item.get("revision", 0)) if item else None
        now = _now_epoch()
        oldest_live = now - TRIGGER_RESERVATION_SECONDS
        reservations = {
            name: int(at)
            for name, at in ((item or {}).get("reservations") or {}).items()
            if name not in names and int(at) >= oldest_live
        }
        if execution_name in reservations:
            # A redelivery of a start already admitted: it holds its slot.
            return True
        if len(names) + len(reservations) >= max_concurrent:
            if item is not None and len(reservations) < len(item.get("reservations") or {}):
                # Persist the prune so a listed run that then finishes frees its slot
                # now rather than when its reservation ages out.
                _write_ledger(table, key, reservations, previous_revision, now)
            return False
        reservations[execution_name] = now
        if _write_ledger(table, key, reservations, previous_revision, now):
            return True
        metrics.add_metric(name="ExecutionAdmissionConflict", unit="Count", value=1)
    logger.warning(
        "Admission lost every conditional write; throttling the start",
        extra={"pipeline_id": pipeline_id, "execution_name": execution_name},
    )
    return False


def _write_ledger(
    table: Any,
    key: dict[str, str],
    reservations: dict[str, int],
    previous_revision: int | None,
    now: int,
) -> bool:
    """Conditionally replace the ledger item; False when another admission won."""
    from botocore.exceptions import ClientError

    new_item = {
        **key,
        "reservations": reservations,
        "revision": (previous_revision or 0) + 1,
        "ttl": now + 3600,
    }
    try:
        if previous_revision is None:
            table.put_item(Item=new_item, ConditionExpression="attribute_not_exists(PK)")
        else:
            table.put_item(
                Item=new_item,
                ConditionExpression="revision = :prev",
                ExpressionAttributeValues={":prev": previous_revision},
            )
    except ClientError as exc:
        if _client_error_code(exc) != "ConditionalCheckFailedException":
            raise
        return False
    return True


def _release_admission(*, tenant_id: str, pipeline_id: str, execution_name: str) -> None:
    """Best-effort: free the slot of a start whose StartExecution failed.

    Left in place, the reservation would only cost throughput until it ages out
    (``TRIGGER_RESERVATION_SECONDS``), so a failure here is logged, never raised.
    """
    if not TRIGGER_STATE_TABLE:
        return
    try:
        _get_dynamodb_resource().Table(TRIGGER_STATE_TABLE).update_item(
            Key=_concurrency_key(tenant_id, pipeline_id),
            UpdateExpression="REMOVE reservations.#n",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#n": execution_name},
        )
    except Exception:
        logger.warning(
            "Could not release the admission of a failed start",
            extra={"pipeline_id": pipeline_id, "execution_name": execution_name},
            exc_info=True,
        )


def _client_error_code(exc: BaseException) -> str:
    """Best-effort botocore error code (empty for non-ClientError exceptions)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "") or "")
    return ""


# ---------------------------------------------------------------------------
# Run-group state machine — this worker is the SOLE
# transition writer of per-asset start statuses. Inline boto3 (the trigger
# artifact is packaged standalone; it cannot import the service's infra/
# domain packages).
# ---------------------------------------------------------------------------


def _run_group_subject_key(tenant_id: str, run_group_id: str, subject_key: str) -> dict[str, str]:
    """One subject's own row (mirrors ``infra.run_group_repository.subject_sk``)."""
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"RUNGROUP#{run_group_id}#SUBJECT#{subject_key}",
    }


def _get_run_group_subject_status(
    tenant_id: str, run_group_id: str, subject_key: str
) -> str | None:
    """Read one subject's current start status from the run-group manifest."""
    if not RUN_GROUPS_TABLE:
        return None
    table = _get_dynamodb_resource().Table(RUN_GROUPS_TABLE)
    resp = table.get_item(
        Key=_run_group_subject_key(tenant_id, run_group_id, subject_key), ConsistentRead=True
    )
    item = resp.get("Item")
    return item.get("status") if item else None


def _transition_run_group_subject(
    tenant_id: str,
    run_group_id: str,
    subject_key: str,
    *,
    to_status: str,
    execution_id: str | None = None,
    error_class: str | None = None,
) -> bool:
    """Conditional ``pending→{started|failed_start}`` transition.

    Returns ``True`` when applied; ``False`` when the condition failed — the
    subject was no longer ``pending`` (duplicate delivery / lost race). Callers
    MUST drop the message on ``False``; nothing starts twice.
    """
    if not RUN_GROUPS_TABLE:
        logger.warning("RUN_GROUPS_TABLE not configured; skipping run-group transition")
        return True
    from botocore.exceptions import ClientError

    expr_parts = ["#status = :to"]
    names = {"#status": "status"}
    values: dict[str, Any] = {":to": to_status, ":pending": "pending"}
    if execution_id:
        expr_parts.append("#exec = :exec")
        names["#exec"] = "execution_id"
        values[":exec"] = execution_id
    if error_class:
        expr_parts.append("#err = :err")
        names["#err"] = "error_class"
        values[":err"] = error_class

    table = _get_dynamodb_resource().Table(RUN_GROUPS_TABLE)
    try:
        table.update_item(
            Key=_run_group_subject_key(tenant_id, run_group_id, subject_key),
            UpdateExpression="SET " + ", ".join(expr_parts),
            ConditionExpression="attribute_exists(SK) AND #status = :pending",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            logger.info(
                "Run-group transition dropped — subject not pending (duplicate delivery)",
                extra={
                    "run_group_id": run_group_id,
                    "subject_key": subject_key,
                    "to_status": to_status,
                },
            )
            metrics.add_metric(name="RunGroupDuplicateDropped", unit="Count", value=1)
            return False
        raise
    return True


def _dynamodb_numbers(value: Any) -> Any:
    """Recursively convert JSON floats to ``Decimal`` for DynamoDB resource writes."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {key: _dynamodb_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_dynamodb_numbers(item) for item in value]
    return value


#: Longest file name kept on a run. A name is a label for a list row, not the
#: locator (that stays in the trigger payload), so a pathological key is cut short.
_SUBJECT_NAME_MAX = 512


def _subject_name(detail: dict[str, Any]) -> str:
    """The file a run works on, by name — the base name of the announced object.

    Connector events carry ``storage_location.key`` (``folder/clip.mov``); the base
    name is what a person calls the file. Every other kind of start (manual, a bin
    launch, an upstream pipeline's event) names no single file, so the run records
    none and a reader falls back to the asset.
    """
    location = detail.get("storage_location")
    key = location.get("key") if isinstance(location, dict) else None
    if not isinstance(key, str):
        return ""
    name = key.rstrip("/").rsplit("/", 1)[-1].strip()
    return name[:_SUBJECT_NAME_MAX]


def _record_run_starter(tenant_id: str, execution_id: str, pipeline_id: str, user_id: str) -> None:
    """Write the person who started this run onto the execution row, BEFORE the start.

    The custom authorizer reads ``started_by_user_id`` to decide whose access a
    collections node of this run acts with (design: pipeline-run-as). It is written before
    ``StartExecution`` and its failure fails the start, so no node of a run a person
    started can ever make a call while the row says nobody started it: that call would be
    decided as the pipeline itself or its run-as, which is a different set of collections.

    Written once (``if_not_exists``), like every attribute this worker owns, so a
    redelivery cannot replace the starter. The identity keys are seeded so the row exists
    whichever writer arrives first.
    """
    if not EXECUTIONS_TABLE:
        raise RuntimeError("EXECUTIONS_TABLE not configured; cannot record who started the run")
    table = _get_dynamodb_resource().Table(EXECUTIONS_TABLE)
    table.update_item(
        Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"},
        UpdateExpression=(
            "SET #eid = if_not_exists(#eid, :eid), #tid = if_not_exists(#tid, :tid), "
            "#pid = if_not_exists(#pid, :pid), #type = if_not_exists(#type, :type), "
            "#sbu = if_not_exists(#sbu, :sbu)"
        ),
        ExpressionAttributeNames={
            "#eid": "execution_id",
            "#tid": "tenant_id",
            "#pid": "pipeline_id",
            "#type": "type",
            "#sbu": "started_by_user_id",
        },
        ExpressionAttributeValues={
            ":eid": execution_id,
            ":tid": tenant_id,
            ":pid": pipeline_id,
            ":type": "EXECUTION",
            ":sbu": user_id,
        },
    )


def _recorded_run_starter(
    event_payload: dict[str, Any], detail: dict[str, Any], *, parent_execution_id: str
) -> str:
    """The signed-in person who started this run, or ``""`` when nobody did.

    Only a start the Pipelines API asked for names a person (a manual run, a run group, a
    Re-run, an agent run for a user): those routes write ``triggered_by`` or
    ``initiator_user_id`` from the authenticated caller. An asset or service event that
    happens to carry such a field names nobody, and neither does a child an
    invoke-pipeline step started: no person started that run.
    """
    if parent_execution_id or not _is_explicit_start(event_payload, detail):
        return ""
    return str(detail.get("initiator_user_id") or detail.get("triggered_by") or "").strip()


def _stamp_execution_attributes(
    tenant_id: str,
    execution_id: str,
    pipeline_id: str,
    *,
    run_group_id: str = "",
    fan_out_group_id: str = "",
    subject_name: str = "",
    test_input_source: str = "",
    re_driven_from: str = "",
    input_subjects: list[dict[str, Any]] | None = None,
    parent_execution_id: str = "",
    parent_node_run_id: str = "",
    parent_pipeline_id: str = "",
    correlation_id: str = "",
    correlation_quality: str = "",
    cause: dict[str, str] | None = None,
    trigger_depth: int | None = None,
) -> None:
    """Write the trigger-worker-owned attributes onto the execution row.

    Conditional create-or-merge: every owned attribute is written through
    ``if_not_exists`` so it lands **exactly once** — a re-delivered message
    can never overwrite it, and ingestion (the execution event processor)
    merges around these attributes and never writes them. The upsert also
    seeds the identity keys so the row exists whichever writer arrives first.

    Every stamp carries ``correlation_id`` (the durable
    causation evidence ``workflow.event_chain_observed`` derives from — it was
    previously in-flight only) and ``trigger_recorded_at`` (the exact UTC
    moment the trigger worker recorded the execution; the precise-provenance
    anchor for the projection-level ``queued`` interval before RUNNING).
    """
    if not EXECUTIONS_TABLE:
        logger.warning("EXECUTIONS_TABLE not configured; skipping execution stamp")
        return

    expr_parts = [
        "#eid = if_not_exists(#eid, :eid)",
        "#tid = if_not_exists(#tid, :tid)",
        "#pid = if_not_exists(#pid, :pid)",
        "#type = if_not_exists(#type, :type)",
        # Exact trigger-write moment, first observation wins.
        "#tra = if_not_exists(#tra, :tra)",
    ]
    names = {
        "#eid": "execution_id",
        "#tid": "tenant_id",
        "#pid": "pipeline_id",
        "#type": "type",
        "#tra": "trigger_recorded_at",
    }
    values: dict[str, Any] = {
        ":eid": execution_id,
        ":tid": tenant_id,
        ":pid": pipeline_id,
        ":type": "EXECUTION",
        ":tra": utc_iso(),
    }
    if correlation_id:
        expr_parts.append("#cor = if_not_exists(#cor, :cor)")
        names["#cor"] = "correlation_id"
        values[":cor"] = correlation_id
    if correlation_quality:
        expr_parts.append("#corq = if_not_exists(#corq, :corq)")
        names["#corq"] = "correlation_quality"
        values[":corq"] = correlation_quality
    # Causal edge (what started the run), distinct from correlation (which story it
    # belongs to). Keys are the flat vocabulary of _resolve_cause; each is written
    # once so a re-delivery cannot rewrite history.
    for idx, (key, value) in enumerate(sorted((cause or {}).items())):
        if not value:
            continue
        name_token = f"#cz{idx}"
        value_token = f":cz{idx}"
        expr_parts.append(f"{name_token} = if_not_exists({name_token}, {value_token})")
        names[name_token] = key
        values[value_token] = value
    if trigger_depth is not None:
        # Hop guard bookkeeping: the next chained start reads this to compute its own.
        expr_parts.append("#tdp = if_not_exists(#tdp, :tdp)")
        names["#tdp"] = "trigger_depth"
        values[":tdp"] = int(trigger_depth)
    if run_group_id:
        expr_parts.append("#rg = if_not_exists(#rg, :rg)")
        names["#rg"] = "run_group_id"
        values[":rg"] = run_group_id
    if fan_out_group_id:
        expr_parts.append("#fog = if_not_exists(#fog, :fog)")
        names["#fog"] = "fan_out_group_id"
        values[":fog"] = fan_out_group_id
    if subject_name:
        expr_parts.append("#sbn = if_not_exists(#sbn, :sbn)")
        names["#sbn"] = "subject_name"
        values[":sbn"] = subject_name
    if test_input_source:
        expr_parts.append("#tis = if_not_exists(#tis, :tis)")
        names["#tis"] = "test_input_source"
        values[":tis"] = test_input_source
    if re_driven_from:
        expr_parts.append("#rdf = if_not_exists(#rdf, :rdf)")
        names["#rdf"] = "re_driven_from"
        values[":rdf"] = re_driven_from
    if input_subjects:
        expr_parts.append("#ia = if_not_exists(#ia, :ia)")
        names["#ia"] = "input_subjects"
        # This worker can win the race to create the EXEC# row. Region refs contain
        # fractional coordinates, which boto3 refuses unless represented as Decimal.
        values[":ia"] = _dynamodb_numbers(input_subjects)
    # SPAWNED lineage: a child execution started by an
    # invoke-pipeline node carries its parent linkage — written once, here,
    # by the trigger worker (the ownership model extended); ingestion
    # merges around these attributes.
    if parent_execution_id:
        expr_parts.append("#pex = if_not_exists(#pex, :pex)")
        names["#pex"] = "parent_execution_id"
        values[":pex"] = parent_execution_id
        expr_parts.append("#ib = if_not_exists(#ib, :ib)")
        names["#ib"] = "initiated_by"
        values[":ib"] = "parent"
    if parent_node_run_id:
        expr_parts.append("#pnr = if_not_exists(#pnr, :pnr)")
        names["#pnr"] = "parentNodeRunId"
        values[":pnr"] = parent_node_run_id
    if parent_pipeline_id:
        expr_parts.append("#ppl = if_not_exists(#ppl, :ppl)")
        names["#ppl"] = "parent_pipeline_id"
        values[":ppl"] = parent_pipeline_id

    table = _get_dynamodb_resource().Table(EXECUTIONS_TABLE)
    table.update_item(
        Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"},
        UpdateExpression="SET " + ", ".join(expr_parts),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


# ---------------------------------------------------------------------------
# S3 payload writers
# ---------------------------------------------------------------------------


def _execution_prefix(tenant_id: str, pipeline_id: str, execution_name: str) -> str:
    """Build the execution-scoped S3 key prefix."""
    return f"executions/{tenant_id}/{pipeline_id}/{execution_name}/"


def _normalize_trigger_output(event_payload: dict[str, Any]) -> dict[str, Any]:
    """Build the canonical trigger output referenced by ``{{nodes.<trigger>.output.*}}``.

    A trigger node has no executing Lambda, so it writes no ``output.json`` of its own —
    but pipeline node configs reference its output the same way they reference any
    upstream node's. This produces that document from the envelope.

    **It carries references, never locations.** No ``uri``, no ``s3_uri``, no
    ``storage_location``. The twelve-tier URI probe and the dual ``asset_id``/``assetId``
    publication this replaces existed to paper over producers that disagreed about what
    they were sending; ``trigger-output/3`` makes them agree instead, so there is nothing
    left to probe.

    ``origin.raw`` is deliberately NOT copied here. It lives in
    ``trigger/payload.json`` for Re-run, and nowhere a handler can reach — when it was
    on the node input, handlers learned to read ``_raw.detail.*`` and rebuilt the
    coupling this normalisation removes.
    """
    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}

    envelope = detail.get("envelope")
    envelope = envelope if isinstance(envelope, dict) else {}

    subjects = envelope.get("subjects")
    subjects = subjects if isinstance(subjects, list) else []
    subject = envelope.get("subject") if isinstance(envelope.get("subject"), dict) else None
    params = envelope.get("params")
    params = params if isinstance(params, dict) else {}
    origin = envelope.get("origin")
    origin = origin if isinstance(origin, dict) else {}

    out: dict[str, Any] = {
        "schema": envelope.get("schema") or TRIGGER_OUTPUT_SCHEMA,
        "subject": subject,
        "subjects": subjects,
        "params": params,
        "origin": {key: value for key, value in origin.items() if key != "raw"},
    }
    # A flat alias for the overwhelmingly common single-subject case, so a config can
    # say {{nodes.trigger.output.assetId}} without indexing into a list. An entity
    # subject gets the same courtesy under its own name — a node that consumes entities
    # reads `entityId`, and one that consumes assets still finds nothing here, which is
    # the honest answer for an entity-subject run.
    if subject and subject.get("assetId"):
        out["assetId"] = subject["assetId"]
    if subject and subject.get("entityId"):
        out["entityId"] = subject["entityId"]
    # A collection-subject run (a Collections event with no asset or entity) has no subject;
    # its input is the collection, under the same flat alias.
    if not subject and params.get("collectionId"):
        out["collectionId"] = params["collectionId"]
    return out


def _write_trigger_payload(
    s3_client: Any,
    *,
    bucket: str,
    prefix: str,
    event_payload: dict[str, Any],
    correlation_id: str,
) -> str:
    """Write the canonical trigger output to ``trigger/payload.json``.

    The body is the normalized trigger output (see
    :func:`_normalize_trigger_output`) so ``{{nodes.<trigger>.output.*}}``
    references resolve to flat, source-independent fields. Returns the S3 URI.
    """
    key = f"{prefix}trigger/payload.json"
    # The normalized output PLUS the untouched incoming event under ``_raw``.
    #
    # This is the ONE place the raw event survives, and Re-run is why: it replays the
    # byte-faithful original rather than a reconstruction. Node inputs deliberately do
    # NOT carry it — when they did, handlers learned to reach into ``_raw.detail.*`` and
    # rebuilt exactly the coupling normalisation exists to remove.
    body = {**_normalize_trigger_output(event_payload), "_raw": event_payload}
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(body, default=str).encode("utf-8"),
        ContentType="application/json",
        Metadata={"x-correlation-id": correlation_id},
    )
    return f"s3://{bucket}/{key}"


def _write_trigger_node_output(
    s3_client: Any,
    *,
    bucket: str,
    prefix: str,
    trigger_instance_id: str,
    event_payload: dict[str, Any],
    correlation_id: str,
    extra: dict[str, Any] | None = None,
) -> str:
    """Write the trigger node's ``output.json``.

    A trigger node runs no Lambda, but pipeline configs reference its output
    like any upstream node's (``{{nodes.<trigger_alias>.output.asset_id}}``).
    The middleware variable resolver looks up ``nodes/{instance_id}/output.json``
    uniformly, so the trigger writes the canonical normalized output here. Shape
    mirrors a real node output (``{data, source_instance_id, source_handle,
    artifacts}``) so ``output.<field>`` resolves against ``data.<field>``.

    ``extra`` is merged into ``data`` — the compound trigger uses it for the pinned
    generation snapshot (``conditions.*``, ``generation``).
    """
    key = f"{prefix}nodes/{trigger_instance_id}/output.json"
    data = _normalize_trigger_output(event_payload)
    if extra:
        data.update(extra)
    body = {
        "data": data,
        "source_instance_id": trigger_instance_id,
        "source_handle": "trigger",
        "artifacts": {},
    }
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(body, default=str).encode("utf-8"),
        ContentType="application/json",
        Metadata={"x-correlation-id": correlation_id},
    )
    return f"s3://{bucket}/{key}"


def _write_first_node_input(
    s3_client: Any,
    *,
    bucket: str,
    prefix: str,
    first_instance_id: str,
    event_payload: dict[str, Any],
    correlation_id: str,
) -> str:
    """Write the first node's ``input.json`` under the execution prefix.

    The shape matches :class:`~node_middleware.context.NodeInput` so the
    downstream middleware can deserialise it without special-casing the
    trigger path.

    Returns the S3 URI of the written object.
    """
    key = f"{prefix}nodes/{first_instance_id}/input.json"
    body = {
        # Canonical, flattened trigger output (same shape the trigger's own
        # {{nodes.<trigger>.output.*}} references resolve against), so the first
        # execution node reads flat fields (asset_id, asset, uri) regardless of
        # whether the trigger came from a connector, EventBridge, or the API.
        "data": _normalize_trigger_output(event_payload),
        "source_instance_id": "trigger",
        "source_handle": "trigger",
        "artifacts": {},
    }
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(body, default=str).encode("utf-8"),
        ContentType="application/json",
        Metadata={"x-correlation-id": correlation_id},
    )
    return f"s3://{bucket}/{key}"


# ---------------------------------------------------------------------------
# Execution starter
# ---------------------------------------------------------------------------


def _start_execution(
    sfn_client: Any,
    state_machine_arn: str,
    execution_name: str,
    execution_input: dict[str, Any],
    trigger_source: str,
    *,
    refuse_duplicate: bool = False,
) -> str | None:
    """Start a Step Functions execution. Returns execution ARN or ``None`` if duplicate.

    ``refuse_duplicate`` (gate mode) raises :class:`GateNameTaken` instead of returning
    ``None``: the gate must tell "already exists" from "started" to branch on it.
    """
    from botocore.exceptions import ClientError

    try:
        resp = sfn_client.start_execution(
            stateMachineArn=state_machine_arn,
            name=execution_name,
            input=json.dumps(execution_input),
        )
        execution_arn = resp["executionArn"]
        logger.info(
            "Started SFN execution",
            extra={
                "execution_arn": execution_arn,
                "execution_name": execution_name,
                "trigger_source": trigger_source,
            },
        )
        metrics.add_metric(name="ExecutionStarted", unit="Count", value=1)
        return execution_arn
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ExecutionAlreadyExists":
            if refuse_duplicate:
                raise GateNameTaken(execution_name) from exc
            logger.info(
                "Duplicate execution skipped (idempotent)",
                extra={"execution_name": execution_name},
            )
            metrics.add_metric(name="DuplicateExecutionSkipped", unit="Count", value=1)
            return None
        raise


# ---------------------------------------------------------------------------
# Record processor
# ---------------------------------------------------------------------------


#: The one producer whose events may opt out of triggering (see _process_record).
SUPPRESSIBLE_SOURCE = "media-lake.assets"


def _is_trigger_suppressed(event_payload: dict[str, Any], detail: dict[str, Any]) -> bool:
    """Whether the publishing registration asked for no pipeline to start."""
    return (
        event_payload.get("source") == SUPPRESSIBLE_SOURCE
        and detail.get("suppress_triggers") is True
    )


class GateNameTaken(Exception):
    """Gate mode: ``StartExecution`` answered ``ExecutionAlreadyExists`` for the name."""


def _process_record(record: dict[str, Any], *, gate: dict[str, Any] | None = None) -> bool | None:
    """Process a single SQS record containing an EventBridge event.

    Returns ``True`` when it started an execution and ``None`` otherwise (refused,
    acked, or a duplicate). ``gate`` (gate mode) pins the
    ``execution_name`` and adds ``superseded_ids`` to the execution input; a
    duplicate name then raises :class:`GateNameTaken`.

    Writes the trigger payload and the first-node ``input.json`` to S3
    before calling ``StartExecution`` with only S3 URI references in the
    SFN input.

    Start directives: API-authored events may carry
    ``execution_name`` / ``state_machine_arn_override`` / ``run_group_id`` /
    ``test_input_source`` / ``re_driven_from`` on the ``detail`` block —
    honoured only here, never by any API handler.
    """
    body_str = record.get("body", "{}")
    try:
        event_payload = json.loads(body_str)
    except json.JSONDecodeError:
        logger.error("Invalid JSON in SQS message body", extra={"body": body_str[:200]})
        return

    detail = event_payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}

    # A fan-out item event's detail is shaped by a pipeline author, not by a platform
    # domain: it may carry data, never a start directive or a pre-built envelope.
    if is_fan_out_event(event_payload):
        detail = sanitize_fan_out_detail(detail)
        event_payload = {**event_payload, "detail": detail}

    # A registration that opted out of pipelines (``suppressTriggers`` on POST
    # /assets, which requires assets:suppress_triggers) stamps every asset-domain event it
    # publishes. Acked here (not requeued, not failed) before anything else,
    # compound-trigger state included, so the record is catalogued and nothing
    # starts. Scoped to the assets source and a literal ``True``: no other
    # producer can switch triggers off, and a truthy string does not.
    if _is_trigger_suppressed(event_payload, detail):
        logger.info(
            "Trigger suppressed by the registration that published this event",
            extra={
                "source": event_payload.get("source"),
                "detail_type": event_payload.get("detail-type"),
                "asset_id": detail.get("asset_id"),
                "pipeline_id": PIPELINE_ID or detail.get("pipeline_id"),
            },
        )
        metrics.add_metric(name="TriggerSuppressed", unit="Count", value=1)
        return

    # Validate the canonical envelope at the door. Every PIPELINE-TRIGGER producer
    # (manual, run-group, connector, invoke-pipeline) emits ``detail.envelope`` in the
    # ``trigger-output/3`` shape; anything else is refused here rather than resolving to
    # an empty subject three layers down.
    #
    # This subsumes the asset-less-ObjectIngested guard that used to live here: a
    # connector event announcing nothing the pipeline can act on now fails envelope
    # validation for the same reason, in one place, for every producer.
    #
    # A DOMAIN event is the one thing that legitimately arrives without an envelope.
    # ``service-event-trigger`` / ``representation-registered-trigger`` subscribe
    # straight to ``media-lake.*`` events, which are published for every subscriber and
    # carry no pipelines-owned payload — so one is synthesized here rather than demanded
    # of the producing domain. See :func:`_synthesize_service_event_envelope`.
    #
    # The distinction is ABSENT vs MALFORMED, and it is what keeps the gate meaningful:
    # an envelope that is present but not ``trigger-output/3`` is still refused, because
    # that is an unmigrated trigger producer — a real bug the marker exists to surface.
    # Remembered BEFORE synthesis: row fan-out applies only to a bare domain event, and
    # the synthesized envelope must not be mistaken for a producer's.
    arrived_with_envelope = bool(detail.get("envelope"))
    if "envelope" not in detail:
        from domain.event_params import EventParamsError  # noqa: PLC0415 — lazy

        try:
            synthesized = _synthesize_service_event_envelope(
                event_payload, event_params=_event_params_declaration()
            )
        except EventParamsError as exc:
            # Refuse (ack) the start rather than run it on a truncated or missing fact.
            logger.error(
                "Refusing to start — event params invalid",
                extra={"code": exc.code, "reason": str(exc), "pipeline_id": PIPELINE_ID},
            )
            metrics.add_metric(name="TriggerEventParamsInvalid", unit="Count", value=1)
            return
        if synthesized is not None:
            detail = {**detail, "envelope": synthesized}
            event_payload = {**event_payload, "detail": detail}
            metrics.add_metric(name="ServiceEventEnvelopeSynthesized", unit="Count", value=1)

    try:
        parse_envelope(detail.get("envelope") or {})
    except TriggerEnvelopeError as exc:
        logger.error(
            "Rejecting trigger — envelope is not " + TRIGGER_OUTPUT_SCHEMA,
            extra={
                "reason": str(exc),
                "source": event_payload.get("source"),
                "detail_type": event_payload.get("detail-type"),
                "pipeline_id": detail.get("pipeline_id"),
            },
        )
        metrics.add_metric(name="TriggerEnvelopeRejected", unit="Count", value=1)
        _publish_trigger_rejected(event_payload, "envelope_invalid")
        return

    pipeline_id = PIPELINE_ID or str(detail.get("pipeline_id") or "")
    # Frozen-pin override (re-run as-ran / run-group version pin): the API
    # validated the target and pinned it in the message; the env-var alias ARN
    # is the default for plain event/manual starts.
    state_machine_arn = str(detail.get("state_machine_arn_override") or "") or STATE_MACHINE_ARN
    # The tenant comes from the triggering event (tenant-scoped at the
    # source); the env var is only a fallback for tenant-less triggers.
    tenant_id = _resolve_tenant_id(event_payload)
    data_bucket = DATA_BUCKET
    entry_instance_ids = ENTRY_INSTANCE_IDS

    if not state_machine_arn:
        logger.error("STATE_MACHINE_ARN not configured")
        return
    if not pipeline_id:
        logger.error("PIPELINE_ID not configured")
        return
    if not tenant_id:
        logger.error("TENANT_ID not configured")
        return
    if not data_bucket:
        logger.error("RUNTIME_DATA_BUCKET not configured")
        return
    if not entry_instance_ids:
        logger.error("ENTRY_INSTANCE_IDS not configured")
        return

    # A review this pipeline opened never starts it (Q28): the review events name the
    # opening pipeline in ``detail.pipeline_id``. Acked, not requeued; another pipeline's
    # review still starts a run. Needs the deployed PIPELINE_ID, so a bare ``detail``
    # fallback id never matches itself.
    if (
        PIPELINE_ID
        and event_payload.get("source") == REVIEWS_EVENT_SOURCE
        and detail.get("pipeline_id") == PIPELINE_ID
    ):
        logger.info(
            "Dropping review event: this pipeline opened the review",
            extra={"pipeline_id": PIPELINE_ID, "detail_type": event_payload.get("detail-type")},
        )
        metrics.add_metric(name="TriggerSelfReviewDropped", unit="Count", value=1)
        _publish_trigger_rejected(event_payload, "self_review")
        return

    trigger_source = _identify_trigger_source(event_payload)
    correlation_id, correlation_quality = _resolve_correlation(event_payload)
    cause = _resolve_cause(event_payload)
    _resolve_cause_execution_from_node_run(tenant_id, cause)
    trigger_depth = _resolve_trigger_depth(tenant_id, cause)
    if trigger_depth > TRIGGER_MAX_HOP_DEPTH:
        # Acked, not requeued: a deeper delivery of the same chain would only be
        # refused again. The metric is the alarm; the log names the chain.
        logger.error(
            "Refusing to start — trigger chain exceeds the hop limit",
            extra={
                "pipeline_id": pipeline_id,
                "correlation_id": correlation_id,
                "trigger_depth": trigger_depth,
                "max_hop_depth": TRIGGER_MAX_HOP_DEPTH,
                **cause,
            },
        )
        metrics.add_metric(name="TriggerHopLimitExceeded", unit="Count", value=1)
        _publish_trigger_rejected(event_payload, "hop_limit_exceeded")
        return
    input_subjects = _resolve_input_subjects(event_payload)
    # A trigger that opted into row fan-out starts one execution
    # per row, each with its own asset-segment subject; this delivery becomes N
    # starts and returns. Everything else is one start whose subjects get their
    # lane versions pinned.
    try:
        expanded = (
            None
            if arrived_with_envelope
            else _expand_segment_rows(event_payload, tenant_id=tenant_id)
        )
    except _FanOutRefused:
        logger.error(
            "Refusing to start — segment row fan-out exceeds the cap",
            extra={
                "pipeline_id": pipeline_id,
                "asset_id": detail.get("asset_id"),
                "namespace": detail.get("namespace"),
                "to_version": detail.get("to_version"),
                "max_segment_row_fanout": MAX_SEGMENT_ROW_FANOUT,
            },
        )
        metrics.add_metric(name="TriggerSegmentFanOutRejected", unit="Count", value=1)
        _publish_trigger_rejected(event_payload, _FanOutRefused.reason)
        return
    if expanded is not None:
        if not expanded:
            logger.info(
                "Segment row fan-out found no rows; nothing to start",
                extra={"pipeline_id": pipeline_id, "asset_id": detail.get("asset_id")},
            )
            return
        metrics.add_metric(name="TriggerSegmentFanOut", unit="Count", value=len(expanded))
        for subject in expanded:
            # Each row re-enters as its own event carrying its own envelope, named
            # deterministically per row so a redelivery of the same alias event cannot
            # start a row twice (StartExecution is idempotent on name). An event WITH an
            # envelope is never expanded again (see :func:`_expand_segment_rows`), so
            # this recursion is one level deep.
            row_envelope = build_envelope(
                origin=OriginKind.SERVICE_EVENT,
                subjects=[subject],
                params={},
                triggered_by=_identify_trigger_source(event_payload),
            )
            row_detail = {**detail, "envelope": row_envelope}
            row_name = _row_execution_name(pipeline_id, detail, subject)
            if row_name:
                row_detail["execution_name"] = row_name
            row_event = {**event_payload, "detail": row_detail}
            _process_record({"body": json.dumps(row_event)})
        return
    if is_fan_out_event(event_payload) and str(detail.get("fan_out_item_id") or ""):
        # Deterministic per item: a retried fan-out step re-publishes the same items,
        # and Step Functions refuses the duplicate name instead of starting twice.
        execution_name = fan_out_execution_name(pipeline_id, str(detail["fan_out_item_id"]))
    else:
        execution_name = str(detail.get("execution_name") or "") or generate_execution_name(
            pipeline_id, event_payload
        )
    if gate is not None:
        # Named after the group's FIRST record, whichever record's input it runs.
        execution_name = str(gate["execution_name"])

    # Run-group start directives.
    run_group_id = str(detail.get("run_group_id") or "")
    test_input_source = str(detail.get("test_input_source") or "")
    re_driven_from = str(detail.get("re_driven_from") or "")
    # The run-group manifest entry this start transitions: the
    # subject's canonical ref key, which the run-group route stamps on every message.
    run_group_subject_key = str(detail.get("subject_key") or "")
    # Initiator (the user who launched this run). Threaded through the SFN
    # context so terminal-event ingestion can stamp it onto ExecutionCompleted/
    # Failed for initiator-scoped notifications (agent-launched workflows).
    # Manual runs carry ``triggered_by``; the agent path carries ``initiator_user_id``.
    initiator_user_id = str(detail.get("initiator_user_id") or detail.get("triggered_by") or "")
    # SPAWNED lineage passthrough: an invoke-pipeline node's
    # trigger detail carries the parent linkage; this worker stamps it once.
    parent_execution_id = str(detail.get("parent_execution_id") or "")
    parent_node_run_id = str(detail.get("parent_node_run_id") or "")
    parent_pipeline_id = str(detail.get("parent_pipeline_id") or "")
    # invoke-pipeline "One per item, don't wait": no step waits for this child, so its
    # completion must not be bridged back (the router would only buffer it).
    parent_awaits = detail.get("parent_awaits") is not False
    # The run at the top of the chain: the Models Service counts generation spend against it,
    # so a child run cannot start a fresh budget. Read from the parent's own row, never from
    # the message, so a sender cannot name a fresh root or another run's. A top-level run
    # is its own root.
    root_execution_id = (
        _root_execution_id(tenant_id, parent_execution_id)
        if parent_execution_id
        else execution_name
    )

    # Compound trigger: fold the observation into the asset's durable row and only
    # continue when this delivery is the one that starts the run. Everything below
    # (S3 seed, StartExecution, stamp) is shared with the single-event path; the
    # only differences are the deterministic execution name and the pinned
    # snapshot written into the trigger output.
    #
    # An EXPLICIT start (Re-run, run group, manual trigger) is not an observation:
    # folding it in found nothing new and started nothing, so it is decided below,
    # after the run-group gate, from the asset's current state.
    compound_spec = _compound_spec()
    compound_state: Any = None
    trigger_output_extra: dict[str, Any] | None = None
    compound_asset_id = ""
    explicit_compound_start = False
    if compound_spec is not None:
        compound_asset_id = next(
            (str(s.get("assetId")) for s in input_subjects or [] if s.get("assetId")), ""
        )
        if not compound_asset_id:
            logger.warning("Compound trigger event names no asset; dropping")
            metrics.add_metric(name="TriggerEnvelopeRejected", unit="Count", value=1)
            return
        explicit_compound_start = _is_explicit_start(event_payload, detail)
    if compound_spec is not None and not explicit_compound_start:
        from domain.trigger_conditions import TriggerStatus, snapshot  # noqa: PLC0415

        if event_payload.get("detail-type") == RECONCILE_DETAIL_TYPE:
            # Re-drive from the reconciler: nothing new to observe, the row already
            # says what to do. Read it and fall through to the start path.
            compound_state = _get_trigger_state_repo().get(
                tenant_id,
                pipeline_id,
                compound_spec.trigger_instance_id,
                compound_asset_id,
                fingerprint=compound_spec.fingerprint(),
            )
            metrics.add_metric(name="TriggerReconcileReceived", unit="Count", value=1)
        else:
            compound_state = _advance_compound_state(
                compound_spec,
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                asset_id=compound_asset_id,
                event_payload=event_payload,
            )
        if compound_state is None or compound_state.status is TriggerStatus.PENDING:
            logger.info(
                "Compound trigger conditions pending; recorded, not started",
                extra={
                    "asset_id": compound_asset_id,
                    "observed": sorted((compound_state.observed if compound_state else {}).keys()),
                    "waiting_for": sorted(
                        c.id
                        for c in compound_spec.conditions
                        if compound_state is None or c.id not in compound_state.observed
                    ),
                },
            )
            metrics.add_metric(name="TriggerConditionsPending", unit="Count", value=1)
            return
        if compound_state.status is TriggerStatus.STARTED:
            # Duplicate delivery of an already-consumed fact.
            metrics.add_metric(name="TriggerGenerationAlreadyStarted", unit="Count", value=1)
            return
        execution_name = compound_state.execution_name
        compound_state = _pin_recorded_versions(
            compound_spec,
            compound_state,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            asset_id=compound_asset_id,
        )
        trigger_output_extra = snapshot(compound_spec, compound_state)
    if run_group_id and run_group_subject_key:
        # Dedup gate: only a pending asset may start. A message whose asset
        # already transitioned (duplicate SQS delivery, retry race) is dropped
        # here BEFORE any S3 write or StartExecution — nothing starts twice.
        current = _get_run_group_subject_status(tenant_id, run_group_id, run_group_subject_key)
        if current is not None and current != "pending":
            logger.info(
                "Dropping run-group message — asset not pending",
                extra={
                    "run_group_id": run_group_id,
                    "subject_key": run_group_subject_key,
                    "status": current,
                },
            )
            metrics.add_metric(name="RunGroupDuplicateDropped", unit="Count", value=1)
            return

    if explicit_compound_start:
        # The trigger's conditions are what the pipeline's first steps read (the
        # pinned WAV, the filmstrip), so an explicit start still has to satisfy them —
        # it just does so against the asset as it is now (or, for a Re-run, as it was
        # when the original started). The row is not touched: no lease, no started
        # generation, so the automatic path is exactly what it was.
        trigger_output_extra, unmet = _explicit_start_snapshot(
            compound_spec,
            s3_client=_get_s3_client(),
            bucket=data_bucket,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            asset_id=compound_asset_id,
            re_driven_from=re_driven_from,
        )
        if trigger_output_extra is None:
            logger.warning(
                "Refusing an explicit start: the trigger's conditions do not hold on the asset",
                extra={
                    "asset_id": compound_asset_id,
                    "execution_name": execution_name,
                    "unmet": list(unmet),
                    "run_group_id": run_group_id,
                    "re_driven_from": re_driven_from,
                },
            )
            metrics.add_metric(name="TriggerExplicitStartRefused", unit="Count", value=1)
            if run_group_id and run_group_subject_key:
                _transition_run_group_subject(
                    tenant_id,
                    run_group_id,
                    run_group_subject_key,
                    to_status="failed_start",
                    error_class=CONDITIONS_NOT_SATISFIED,
                )
                metrics.add_metric(name="RunGroupAssetFailedStart", unit="Count", value=1)
            return
        metrics.add_metric(name="TriggerExplicitStart", unit="Count", value=1)

    # The state group (pipeline), before single flight, the S3 seed
    # and StartExecution. A template that does not resolve refuses the start:
    # starting with an empty or default group would merge unrelated subjects' state.
    from domain.state_group import GroupUnresolved  # noqa: PLC0415

    try:
        state_group = _resolve_state_group(event_payload)
    except GroupUnresolved as unresolved:
        logger.warning(
            "Refusing to start — the state group key does not resolve",
            extra={
                "pipeline_id": pipeline_id,
                "template": unresolved.template,
                "path": unresolved.path,
                "reason": unresolved.reason,
                "origin_kind": _normalize_trigger_output(event_payload)
                .get("origin", {})
                .get("kind"),
            },
        )
        metrics.add_metric(name="TriggerStateGroupUnresolved", unit="Count", value=1)
        _publish_trigger_rejected(event_payload, STATE_GROUP_UNRESOLVED)
        if run_group_id and run_group_subject_key:
            _transition_run_group_subject(
                tenant_id,
                run_group_id,
                run_group_subject_key,
                to_status="failed_start",
                error_class="StateGroupUnresolved",
            )
        return None

    # Check concurrent execution limit (before any S3 writes — cheaper). Admission
    # reserves this start's slot so a burst cannot overshoot while ListExecutions lags.
    sfn_client = _get_sfn_client()
    if not _admit_start(
        sfn_client,
        state_machine_arn,
        MAX_CONCURRENT_EXECUTIONS,
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        execution_name=execution_name,
    ):
        metrics.add_metric(name="ExecutionThrottled", unit="Count", value=1)
        # Raised, not logged-and-returned: the caller re-queues this record with a
        # delay. Returning here would ack it and lose the start.
        raise ExecutionThrottled(pipeline_id, MAX_CONCURRENT_EXECUTIONS)

    # Single flight: one execution per state group at a time. After the
    # concurrency check, so a throttled start never claims the group; before the
    # compound lease and the S3 seed, so a held start writes nothing. Groupless
    # starts skip it.
    if state_group and _pipeline_state().get("single_flight"):
        _single_flight_gate(
            sfn_client,
            state_machine_arn=state_machine_arn,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            state_group=state_group,
            execution_name=execution_name,
            detail_type=str(event_payload.get("detail-type") or ""),
            was_held=_single_flight_deadline_of(record) is not None,
        )

    if compound_state is not None:
        # Lease AFTER the concurrency check so a throttled delivery never parks the
        # asset behind a lease it is not going to use.
        compound_state = _take_start_lease(compound_state, owner=execution_name)
        if compound_state is None:
            return

    # Lane-version pins, taken only once this delivery is known to
    # start: after the run-group dedup gate, the explicit-start decision and the
    # concurrency check, so a duplicate, refused or throttled delivery reads nothing.
    # A Re-run replays its original's pins instead of snapshotting production now.
    if re_driven_from:
        _replay_subject_versions(tenant_id, input_subjects, original_execution_id=re_driven_from)
    else:
        _snapshot_subject_versions(tenant_id, input_subjects)

    # Write the S3 payloads BEFORE StartExecution so the state machine
    # can read them on its first invocation. If either write fails the
    # exception propagates and SQS retries the record.
    prefix = _execution_prefix(tenant_id, pipeline_id, execution_name)
    s3_client = _get_s3_client()

    _write_trigger_payload(
        s3_client,
        bucket=data_bucket,
        prefix=prefix,
        event_payload=event_payload,
        correlation_id=correlation_id,
    )
    # Write the trigger node's canonical output.json: downstream
    # nodes reference {{nodes.<trigger_alias>.output.*}}; the resolver looks it
    # up at nodes/{trigger_instance_id}/output.json like any other node output.
    if TRIGGER_INSTANCE_ID:
        _write_trigger_node_output(
            s3_client,
            bucket=data_bucket,
            prefix=prefix,
            trigger_instance_id=TRIGGER_INSTANCE_ID,
            event_payload=event_payload,
            correlation_id=correlation_id,
            extra=trigger_output_extra,
        )

    # Seed EVERY entry node's input.json under the execution prefix. A graph may have
    # more than one root — a trigger fanning out to a proxy branch and a metadata
    # branch is ordinary — and seeding only one left the others reading an empty input.
    for entry_instance_id in entry_instance_ids:
        _write_first_node_input(
            s3_client,
            bucket=data_bucket,
            prefix=prefix,
            first_instance_id=entry_instance_id,
            event_payload=event_payload,
            correlation_id=correlation_id,
        )

    # SFN input — only execution context metadata. Node data is exchanged via
    # deterministic S3 keys (each node reads its own input.json and its
    # upstream nodes' output.json); nothing is threaded through SFN state.
    execution_input = {
        "context": {
            "tenant_id": tenant_id,
            "pipeline_id": pipeline_id,
            # ALWAYS present: every node's Parameters read both, and a JSONPath to a
            # missing field fails the state with States.Runtime.
            "pipeline_name": PIPELINE_NAME,
            "triggered_by": _run_starter(detail, initiator_user_id),
            "execution_id": execution_name,
            "data_bucket": data_bucket,
            "derived_bucket": DERIVED_BUCKET,
            "execution_prefix": prefix,
            "correlation_id": correlation_id,
            "correlation_quality": correlation_quality,
            # Causal edge for the correlation view: which event, and which upstream
            # node run / execution, started this run. Empty keys are omitted so a
            # manual start carries only what it knows.
            **cause,
            "trigger_depth": trigger_depth,
            "trigger_source": trigger_source,
            # The run's pipeline-state group: ``""`` when it has none. ALWAYS
            # present, because a state node's Parameters read ``$.context.state_group``
            # and a JSONPath to a missing field fails the state with States.Runtime.
            "state_group": state_group,
            # Pointer to this run's persisted trigger payload (written just
            # above). Re-run replays the ORIGINAL triggering event, so it needs
            # that event back; the executions projection copies this pointer
            # onto ``Execution.trigger_input_uri`` and the retry routes fetch
            # ``_raw`` from it.
            #
            # A POINTER, not the payload: the SFN input is deliberately
            # metadata-only (node data moves via deterministic S3 keys)
            # and a raw event can be arbitrarily large, so inlining it
            # here would risk the 256 KB StartExecution limit. A short URI
            # cannot.
            "trigger_input_uri": f"s3://{data_bucket}/{prefix}trigger/payload.json",
            # Subject asset(s) the run acts on — recorded on the execution as
            # involved_assets so the per-asset Pipelines history links back here
            # AND threaded into every node's context block as
            # ``subject_assets`` so each node resolves the SAME referent.
            #
            # ALWAYS present, empty for a subjectless run. The node task's
            # Parameters block references this path directly, and a JSONPath to a
            # missing field is a States.Runtime failure — so a conditional here
            # would break every node on any trigger that carries no asset.
            "input_subjects": input_subjects or [],
            **({"run_group_id": run_group_id} if run_group_id else {}),
            # Initiator flows through so terminal ingestion can stamp it on
            # the completion events (initiator-scoped notifications).
            **({"initiator_user_id": initiator_user_id} if initiator_user_id else {}),
            # SPAWNED lineage: flows into every node's context block
            # (parent_execution_id, parent_pipeline_id, root_execution_id on
            # NodeContext) and lineage events. ALWAYS present (the parent keys "" and
            # the root this run's own id for a top-level run): every node's Parameters
            # read the three, and a JSONPath to a missing field fails the state with
            # States.Runtime.
            "parent_execution_id": parent_execution_id,
            "parent_pipeline_id": parent_pipeline_id,
            "root_execution_id": root_execution_id,
            **(
                {
                    "parent_node_run_id": parent_node_run_id,
                    **({} if parent_awaits else {"parent_awaits": False}),
                }
                if parent_execution_id
                else {}
            ),
        },
    }

    if gate is not None:
        # Read back by the gate (DescribeExecution) when it finds this run finished:
        # the records it superseded are deleted with the one it was named after.
        execution_input["superseded_ids"] = list(gate.get("superseded_ids") or [])

    try:
        started_by = _recorded_run_starter(
            event_payload, detail, parent_execution_id=parent_execution_id
        )
        if started_by:
            # Before the start, and fatal to it: see :func:`_record_run_starter`.
            _record_run_starter(tenant_id, execution_name, pipeline_id, started_by)
        # Before the start, and fatal to it: a child of this run reads it (spend cap).
        _record_run_root(tenant_id, execution_name, pipeline_id, root_execution_id)
        execution_arn = _start_execution(
            sfn_client,
            state_machine_arn,
            execution_name,
            execution_input,
            trigger_source,
            # Only in gate mode, so the standard path's call is unchanged.
            **({"refuse_duplicate": True} if gate is not None else {}),
        )
    except Exception as exc:
        # The start did not happen, so its admission must not hold a slot.
        # (ExecutionAlreadyExists returns None above and keeps it: that run is live.)
        _release_admission(
            tenant_id=tenant_id, pipeline_id=pipeline_id, execution_name=execution_name
        )
        # Honest partial starts: a run-group asset whose start failed
        # reads failed_start (with an error class) — never silently pending.
        if run_group_id and run_group_subject_key:
            _transition_run_group_subject(
                tenant_id,
                run_group_id,
                run_group_subject_key,
                to_status="failed_start",
                error_class=type(exc).__name__,
            )
            metrics.add_metric(name="RunGroupAssetFailedStart", unit="Count", value=1)
        raise

    if execution_arn is None and run_group_id:
        # Duplicate execution name (ExecutionAlreadyExists) — the run already
        # started on a previous delivery; leave the manifest to that delivery's
        # transition and drop this message.
        return

    if compound_state is not None:
        # Either we started it or it already existed under our deterministic name
        # — both mean this generation is running. pending_start → started.
        _finish_start(compound_state)
        metrics.add_metric(name="TriggerCompoundStarted", unit="Count", value=1)

    # This worker exclusively owns run_group_id / test_input_source /
    # re_driven_from / subject-asset stamping on the execution row. Written
    # via if_not_exists so re-deliveries can never overwrite, and ingestion
    # merges around these attributes.
    #
    # Playback G9: the stamp is UNCONDITIONAL — every execution creation
    # persists correlation_id + trigger_recorded_at, not just runs with
    # group/test/redrive/parent context. The correlation id was previously
    # in-flight only (S3 metadata + SFN input), which left the canonical row
    # with no durable causation evidence to derive event-chain facts from.
    try:
        _stamp_execution_attributes(
            tenant_id,
            execution_name,
            pipeline_id,
            run_group_id=run_group_id,
            fan_out_group_id=(
                str(detail.get("fan_out_group_id") or "") if is_fan_out_event(event_payload) else ""
            ),
            subject_name=_subject_name(detail),
            test_input_source=test_input_source,
            re_driven_from=re_driven_from,
            input_subjects=input_subjects or None,
            parent_execution_id=parent_execution_id,
            parent_node_run_id=parent_node_run_id,
            parent_pipeline_id=parent_pipeline_id,
            correlation_id=correlation_id,
            correlation_quality=correlation_quality,
            cause=cause,
            trigger_depth=trigger_depth,
        )
    except Exception:
        # Stamping is best-effort after a successful start — the run is
        # already in flight and must not be retried (SQS redelivery would
        # hit the ExecutionAlreadyExists dedup anyway).
        logger.exception(
            "Failed to stamp execution attributes",
            extra={"execution_id": execution_name, "run_group_id": run_group_id},
        )

    if run_group_id and run_group_subject_key:
        _transition_run_group_subject(
            tenant_id,
            run_group_id,
            run_group_subject_key,
            to_status="started",
            execution_id=execution_name,
        )
        metrics.add_metric(name="RunGroupSubjectStarted", unit="Count", value=1)
    return True


# ---------------------------------------------------------------------------
# Ordered triggers: forwarding and gate mode
# ---------------------------------------------------------------------------


def _record_detail(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(event, detail)`` of a record's body; empty dicts for an unparseable one."""
    try:
        event = json.loads(record.get("body") or "{}")
    except ValueError:
        return {}, {}
    if not isinstance(event, dict):
        return {}, {}
    detail = event.get("detail")
    return event, detail if isinstance(detail, dict) else {}


def _ordered_key(value: Any) -> str:
    """An ordering key fit for SQS FIFO, or ``""``."""
    if not isinstance(value, str) or not value or len(value) > _ORDERED_KEY_MAX_CHARS:
        return ""
    return value if value.isprintable() and value.isascii() else ""


class OrderedKeysMissing(Exception):
    """An ordered trigger's record without ``event_group_id`` / ``deduplication_id``."""


def _forward_ordered(record: dict[str, Any], ordered_types: dict[str, bool]) -> bool:
    """Forward a standard-queue record to the FIFO queue when an ordered trigger owns it.

    Returns ``False`` for a record no ordered trigger lists (start it as before), and
    ``True`` when the record is handled here: forwarded, or (on EventsV2, where no
    forward queue is configured) acked because the ordered trigger's FIFO subscriber
    delivers it to the gate.
    Raises :class:`OrderedKeysMissing` for an ordered record without its keys: an
    ordered trigger accepts only enveloped events, so it is failed to the DLQ.
    """
    if not ordered_types:
        return False
    event, detail = _record_detail(record)
    detail_type = str(event.get("detail-type") or "")
    if detail_type not in ordered_types:
        return False
    if not ORDERED_QUEUE_URL:
        # Acked, not run: on the V2 route the FIFO subscriber delivers this type. A
        # record that reached ONLY the classic bus (a publisher not yet refreshed, or
        # a V2 put that fell back to classic) is lost here, so the log carries what an
        # operator needs to republish it, and the metric has an alarm
        # (pipeline-trigger-ordered-record-ignored).
        logger.warning(
            "Ordered trigger record on the standard queue was acked without a run; "
            "its FIFO subscriber delivers it, unless it was published to the classic bus only",
            extra={
                "detail_type": detail_type,
                "message_id": record.get("messageId"),
                "deduplication_id": detail.get("deduplication_id"),
                "event_group_id": detail.get("event_group_id"),
                "connector_id": detail.get("connector_id"),
                "source_ref": detail.get("source_ref"),
                "asset_id": detail.get("asset_id"),
                "event_id": event.get("id"),
            },
        )
        metrics.add_metric(name="TriggerOrderedRecordIgnored", unit="Count", value=1)
        return True
    group_id = _ordered_key(detail.get("event_group_id"))
    deduplication_id = _ordered_key(detail.get("deduplication_id"))
    if not group_id or not deduplication_id:
        raise OrderedKeysMissing(detail_type)
    send_message(
        ORDERED_QUEUE_URL,
        record.get("body") or "{}",
        tenant_id=_record_tenant(record),
        group_id=group_id,
        deduplication_id=deduplication_id,
        client=_get_sqs_client(),
    )
    metrics.add_metric(name="TriggerRecordForwardedOrdered", unit="Count", value=1)
    return True


def gate_execution_name(deduplication_id: str) -> str:
    """``g-`` + the first 40 hex of SHA-256(``deduplication_id``): 42 chars of ``[a-z0-9-]``."""
    return "g-" + hashlib.sha256(deduplication_id.encode("utf-8")).hexdigest()[:40]


def _gate_execution_arn(state_machine_arn: str, execution_name: str) -> str:
    """The execution ARN for ``execution_name`` on the (alias or bare) state machine."""
    parts = state_machine_arn.split(":")
    if len(parts) < 7 or parts[5] != "stateMachine":
        raise ValueError(f"not a state machine ARN: {state_machine_arn!r}")
    return ":".join([*parts[:5], "execution", parts[6], execution_name])


def gate_hold_seconds(age_seconds: float) -> int:
    """Visibility for a held record: the time left until the next hold boundary (≥ 1 s)."""
    age = max(0.0, age_seconds)
    boundary: float | None = next((b for b in GATE_HOLD_BOUNDARIES_SECONDS if b > age), None)
    if boundary is None:
        last = GATE_HOLD_BOUNDARIES_SECONDS[-1]
        steps = int((age - last) // GATE_HOLD_STEP_SECONDS) + 1
        boundary = last + steps * GATE_HOLD_STEP_SECONDS
    return max(1, math.ceil(boundary - age))


def _gate_dedup_id(record: dict[str, Any]) -> str:
    _event, detail = _record_detail(record)
    return _ordered_key(detail.get("deduplication_id")) or _ordered_key(
        (record.get("attributes") or {}).get("MessageDeduplicationId")
    )


def _gate_detail_type(record: dict[str, Any]) -> str:
    event, _detail = _record_detail(record)
    return str(event.get("detail-type") or "")


def _cumulative(record: dict[str, Any], field_name: str) -> int:
    """A record's cumulative nanosecond value (``head`` / ``available_from``), or -1."""
    _event, detail = _record_detail(record)
    value = detail.get(field_name)
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


def _supersede_choice(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The record whose input a superseding set runs with (step 3a).

    The greatest ``head`` (``TamsFlowSegmentsAdded``) or ``available_from``
    (``TamsFlowSegmentsDeleted``), ties to the later record; the last record for
    every other type.
    """
    by = _SUPERSEDE_BY.get(_gate_detail_type(records[0]))
    if by is None:
        return records[-1]
    best = records[0]
    for candidate in records[1:]:
        if _cumulative(candidate, by) >= _cumulative(best, by):
            best = candidate
    return best


def _describe_gate_execution(sfn_client: Any, execution_arn: str) -> dict[str, Any] | None:
    """``DescribeExecution``, or ``None`` when the execution does not exist."""
    from botocore.exceptions import ClientError  # noqa: PLC0415

    try:
        return sfn_client.describe_execution(executionArn=execution_arn)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ExecutionDoesNotExist":
            return None
        raise


def _superseded_ids_of(execution: dict[str, Any]) -> set[str]:
    try:
        parsed = json.loads(execution.get("input") or "{}")
    except ValueError:
        return set()
    ids = parsed.get("superseded_ids") if isinstance(parsed, dict) else None
    return {str(i) for i in ids} if isinstance(ids, list) else set()


def _execution_age_seconds(execution: dict[str, Any]) -> float:
    from datetime import UTC, datetime  # noqa: PLC0415

    started = execution.get("startDate")
    if isinstance(started, datetime):
        return (datetime.now(UTC) - started.astimezone(UTC)).total_seconds()
    return 0.0


def _hold(records: list[dict[str, Any]], seconds: int) -> list[dict[str, str]]:
    """Report ``records`` as batch item failures with ``seconds`` of visibility.

    The visibility change is best-effort: if it fails, the queue's own visibility
    timeout applies and the record is still redelivered in order.
    """
    by_queue: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        if record.get("receiptHandle") and record.get("eventSourceARN"):
            by_queue.setdefault(_queue_url_from_arn(record["eventSourceARN"]), []).append(record)
    for queue_url, held in by_queue.items():
        for start in range(0, len(held), 10):
            chunk = held[start : start + 10]
            try:
                _get_sqs_client().change_message_visibility_batch(
                    QueueUrl=queue_url,
                    Entries=[
                        {
                            "Id": str(i),
                            "ReceiptHandle": r["receiptHandle"],
                            "VisibilityTimeout": seconds,
                        }
                        for i, r in enumerate(chunk)
                    ],
                )
            except Exception:  # noqa: BLE001 — the redelivery still happens
                logger.warning(
                    "Could not set the hold visibility; the queue default applies",
                    extra={"records": len(chunk), "seconds": seconds},
                    exc_info=True,
                )
    return [{"itemIdentifier": str(r.get("messageId", "unknown"))} for r in records]


def _gate_group(
    records: list[dict[str, Any]], ordered_types: dict[str, bool]
) -> list[dict[str, str]]:
    """Run one FIFO group's records of the batch through the gate (step 3).

    Returns the batch item failures: the records held, which are always a suffix of
    the group's records (Lambda's FIFO rule: nothing succeeds after a failure).
    """
    sfn_client = _get_sfn_client()
    i = 0
    already_exists_for = ""
    while i < len(records):
        head = records[i]
        dedup = _gate_dedup_id(head)
        if not dedup:
            # Forwarded without a deduplication id: cannot be named, cannot be held
            # safely. Fail it and the rest of its group so it reaches the DLQ.
            logger.error("Ordered record carries no deduplication_id; failing it to the DLQ")
            metrics.add_metric(name="OrderedTriggerKeysMissing", unit="Count", value=1)
            return [{"itemIdentifier": str(r.get("messageId", "unknown"))} for r in records[i:]]
        name = gate_execution_name(dedup)
        execution = _describe_gate_execution(
            sfn_client, _gate_execution_arn(STATE_MACHINE_ARN, name)
        )
        if execution is not None:
            if str(execution.get("status") or "") in _GATE_HOLDING_STATUSES:
                metrics.add_metric(name="TriggerGroupHeld", unit="Count", value=1)
                return _hold(records[i:], gate_hold_seconds(_execution_age_seconds(execution)))
            # Finished: release the group at once. The record and the ones its run
            # superseded are reported successful; the group's next record is started
            # in this same invocation.
            superseded = _superseded_ids_of(execution)
            i += 1
            while i < len(records) and _gate_dedup_id(records[i]) in superseded:
                i += 1
            already_exists_for = ""
            continue

        # No execution: the head has never started.
        if already_exists_for == name:
            # StartExecution already said this name exists, and the describe after it
            # still finds nothing (a read racing the start): do not try again; the
            # next receive describes the record afresh.
            return _hold(records[i:], GATE_HOLD_BOUNDARIES_SECONDS[0])
        detail_type = _gate_detail_type(head)
        run = [head]
        if ordered_types.get(detail_type):
            j = i + 1
            while j < len(records) and _gate_detail_type(records[j]) == detail_type:
                run.append(records[j])
                j += 1
        chosen = _supersede_choice(run) if len(run) > 1 else head
        superseded_ids = [_gate_dedup_id(r) for r in run[1:]]
        try:
            started = _process_record(
                chosen, gate={"execution_name": name, "superseded_ids": superseded_ids}
            )
        except GateNameTaken:
            # Describe it again and branch on what it is (closed → finished, running
            # → held, still nothing → held with the first hold, above).
            already_exists_for = name
            continue
        except ExecutionThrottled:
            # Back-pressure in gate mode is a batch item failure, never a re-queue: a
            # new message would put this record behind later ones of its group.
            metrics.add_metric(name="ExecutionThrottled", unit="Count", value=1)
            return _hold(records[i:], GATE_THROTTLE_HOLD_SECONDS)
        except Exception:
            logger.exception(
                "Gate failed to start an ordered record", extra={"execution_name": name}
            )
            return [{"itemIdentifier": str(r.get("messageId", "unknown"))} for r in records[i:]]
        if not started:
            # Refused by the start path (an invalid envelope, a suppressed or
            # over-deep start, ...): nothing will run, so the set is acked.
            i += len(run)
            continue
        if superseded_ids:
            metrics.add_metric(
                name="TriggerRecordsSuperseded", unit="Count", value=len(superseded_ids)
            )
        # Started: hold the group behind its new run, with the first hold.
        return _hold(records[i:], gate_hold_seconds(0.0))
    return []


def _gate_batch(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Gate mode over a FIFO batch: each group in batch order, groups independent."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        group = str((record.get("attributes") or {}).get("MessageGroupId") or "")
        groups.setdefault(group, []).append(record)
    ordered_types = _ordered_types()
    failures: list[dict[str, str]] = []
    for group_records in groups.values():
        failures.extend(_gate_group(group_records, ordered_types))
    if failures:
        logger.info(
            "Gate batch outcome",
            extra={"total": len(records), "held": len(failures), "groups": len(groups)},
        )
    return failures


def _is_fifo_record(record: dict[str, Any]) -> bool:
    return str(record.get("eventSourceARN") or "").endswith(".fifo")


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS event handler — process EventBridge events routed via SQS.

    Returns a partial-batch response. Every record ends in exactly one of three
    places, and none of them is "silently gone":

    * **started** — acked;
    * **throttled** — a delayed copy is queued and the original is acked, so the
      start is still pending, just later (see :func:`_requeue_with_backoff`);
    * **failed** — reported in ``batchItemFailures`` so SQS redelivers it and, after
      the queue's ``maxReceiveCount``, dead-letters it where it can be seen.

    Non-retryable rejections (unparseable body, envelope that is not
    ``trigger-output/3``) are acked by ``_process_record`` returning normally.
    Retrying those forever would fill the DLQ with messages no redrive can fix.

    This REPLACES a loop that caught every exception, logged it, and returned
    ``None``. Because the mapping reports batch item failures, ``None`` meant total
    success and SQS deleted the message — so a throttle or a transient S3 error
    destroyed the start. That path lost 132 of 179 assets from one connector sync.

    Requires ``FunctionResponseTypes: ["ReportBatchItemFailures"]`` on the event
    source mapping; without it Lambda ignores this return value and deletes the
    message anyway. Both provisioners set it.
    """
    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return {"batchItemFailures": []}

    # Gate mode: the FIFO mapping's batches. A mapping reads one
    # queue, so a batch is wholly FIFO or wholly standard.
    if all(_is_fifo_record(record) for record in records):
        return {"batchItemFailures": _gate_batch(records)}

    failures: list[dict[str, str]] = []
    requeued = 0
    ordered_types = _ordered_types()

    for record in records:
        message_id = record.get("messageId", "unknown")
        try:
            # An ordered trigger's record goes to the FIFO queue; everything else
            # (an unordered trigger of the same pipeline) starts as before.
            if _forward_ordered(record, ordered_types):
                continue
            _process_record(record)
        except OrderedKeysMissing as missing:
            logger.error(
                "Ordered trigger record carries no event_group_id/deduplication_id; "
                "refusing it to the DLQ",
                extra={"detail_type": str(missing), "message_id": message_id},
            )
            metrics.add_metric(name="OrderedTriggerKeysMissing", unit="Count", value=1)
            failures.append({"itemIdentifier": message_id})
        except SingleFlightCoalesced as coalesced:
            # A newer start is the group's waiter and reads the stream to its head.
            logger.info(
                "Single flight: start superseded by the group's waiter",
                extra={
                    "pipeline_id": coalesced.pipeline_id,
                    "group": coalesced.gk,
                    "execution_name": coalesced.execution_name,
                    "waiter": coalesced.waiter,
                    "message_id": message_id,
                },
            )
            metrics.add_metric(name="TriggerSingleFlightCoalesced", unit="Count", value=1)
        except SingleFlightHeld as held:
            # Its own schedule and deadline, not the throttle attempt budget.
            if _requeue_single_flight_hold(record, held):
                requeued += 1
            else:
                failures.append({"itemIdentifier": message_id})
        except ExecutionThrottled as throttled:
            attempt = _retry_attempt_of(record)
            if attempt >= TRIGGER_MAX_RETRY_ATTEMPTS:
                # Out of patience. Fail it so SQS dead-letters it rather than
                # re-queueing forever: a pipeline still saturated after this many
                # attempts is a capacity problem a human needs to see, and the
                # message is preserved in the DLQ for redrive either way.
                logger.error(
                    "Giving up re-queueing a throttled trigger — dead-lettering",
                    extra={
                        "pipeline_id": throttled.pipeline_id,
                        "attempts": attempt,
                        "max_attempts": TRIGGER_MAX_RETRY_ATTEMPTS,
                        "message_id": message_id,
                    },
                )
                metrics.add_metric(name="ExecutionThrottleExhausted", unit="Count", value=1)
                with contextlib.suppress(ValueError):
                    _publish_trigger_rejected(
                        json.loads(record.get("body") or "{}"), "throttle_exhausted"
                    )
                failures.append({"itemIdentifier": message_id})
            elif _requeue_with_backoff(record, attempt):
                if isinstance(throttled, MetadataValuePending | ConditionsReadPending):
                    logger.warning(
                        "Re-queued: asset state not readable yet",
                        extra={
                            "pipeline_id": throttled.pipeline_id,
                            "attempt": attempt,
                            "reason": str(throttled),
                        },
                    )
                requeued += 1
            else:
                # Could not re-queue. Fall back to SQS's own redelivery instead of
                # acking, so the start survives a transient SendMessage failure.
                failures.append({"itemIdentifier": message_id})
        except Exception:
            logger.exception(
                "Failed to process trigger event",
                extra={"message_id": message_id},
            )
            failures.append({"itemIdentifier": message_id})

    if failures or requeued:
        logger.info(
            "Trigger batch outcome",
            extra={
                "total": len(records),
                "failed": len(failures),
                "requeued": requeued,
                "started": len(records) - len(failures) - requeued,
            },
        )

    return {"batchItemFailures": failures}
