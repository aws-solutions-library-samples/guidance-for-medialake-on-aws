"""The ``@node_handler`` decorator — the Lambda-tier of the middleware.

The decorator implements the full node-execution lifecycle:

1. Parse the SFN event (``{context, ...}``) and resolve the
   correlation id. Mint a ``node_run_id`` — the
   NodeRun grain of the lineage graph.
2. Build a fully-wired :class:`NodeContext` with helpers for S3,
   assets, time, events, HTTP, and a Powertools logger.
3. Resolve ``{{secrets.X}}`` placeholders in the config in-memory, then emit a ``NodeRunStarted`` lineage event carrying the
   pipeline identity + consumed asset refs.
4. Install a ``SIGALRM`` timeout guard that fires 30 seconds before
   Lambda would kill the runtime. The guard is Lambda-tier by
   design — the runtime-agnostic core lives in
   :mod:`medialake_node_core`.
5. Read ``input.json`` from the execution prefix and call the
   user function with ``(ctx, inputs)``.
6. On success: write ``output.json`` + ``metadata.json`` + any byte
   artifacts under the execution prefix, emit EMF metrics, publish the
   lineage ``NodeRunCompleted``
   events, and return ``{payload_uri, status, correlation_id}`` to SFN.
7. On **any** exception (no-swallow): classify the error
   into the contract taxonomy (``contracts/errors/error-classes.json``),
   write ``error.json`` with ``{class, message, context, classified}``,
   emit metrics + ``NodeRunCompleted(status=failed)`` on best effort,
   and **re-raise a class-named error** so Step Functions ``Retry`` /
   ``Catch`` blocks can match on the contract class name. No exception
   path can exit with a success status.

Module-level names ``logger``, ``_emit_metrics`` and
``_publish_lineage_event`` are
preserved so ``unittest.mock`` patches keep working.

Behaviour:

* ``input.json`` is fetched before the user handler runs.
* The handler receives a fully-wired :class:`NodeContext`.
* Secrets are resolved in-memory only.
* Outputs, metadata, and artifacts are written under
  the execution prefix; only ``{payload_uri, status}`` is returned.
* ``SIGALRM`` timeout guard raises ``NodeTimeoutError`` 30 s
  before Lambda timeout, after writing ``error.json``.
* Raw payload data never flows through SFN state.
* Every exception is classified and re-raised
  class-named; ``error.json`` carries the ``classified`` flag.
* Self-contained ``NodeRunStarted`` /
  ``NodeRunCompleted`` lineage events per ``contracts/events/``.
"""

from __future__ import annotations

import functools
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from medialake_node_core import call_recorder, log_context, redaction
from medialake_node_core.asset_preflight import collect_asset_refs, preflight_resolve_assets
from medialake_node_core.assets import AssetAccessor
from medialake_node_core.context import NodeContext, NodeError, NodeInput, NodeOutput
from medialake_node_core.correlation import resolve_correlation_id
from medialake_node_core.credentials import CredentialStore
from medialake_node_core.errors import (
    CONTRACT_ERROR_CLASSES,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
    build_contract_error,
)
from medialake_node_core.events import (
    EventPublisher,
    NodeRunCompleted,
    NodeRunStarted,
    PipelineIdentity,
    build_pipeline_identity,
)
from medialake_node_core.external_http import ExternalHttp
from medialake_node_core.http_client import HttpClient
from medialake_node_core.metering import (
    CostMeter,
    batch_compute_meters,
    fargate_compute_meters,
    lambda_compute_meters,
)
from medialake_node_core.models import ModelsClient
from medialake_node_core.node_manifest import lineage_output_policy, required_parameter_defaults
from medialake_node_core.provenance import envelope_generation, output_generation
from medialake_node_core.s3_helpers import S3Helpers, is_missing_object
from medialake_node_core.secrets import redact_secret_values, resolve_secrets
from medialake_node_core.state import StateStore
from medialake_node_core.subject_refs import resolve_subject_refs
from medialake_node_core.time_helpers import TimeHelpers

__all__ = ["node_handler"]

#: Module-level logger.  Kept as a stdlib logger so ``logging.getLogger``
#: consumers can silence it and so existing ``patch("node_middleware.logger")``
#: fixtures still work.
logger = logging.getLogger("node_middleware")

#: Maximum safety margin (ms) between the SIGALRM fire time and the actual
#: Lambda deadline.
_TIMEOUT_SAFETY_MARGIN_MS = 30_000

#: Floor for the safety margin (ms) — always leave at least this much room to
#: write the structured error/output before the hard Lambda kill.
_TIMEOUT_SAFETY_MARGIN_MIN_MS = 5_000


def _safety_margin_ms(remaining_ms: int) -> int:
    """Adaptive SIGALRM margin: 25% of the remaining budget, clamped to
    [5s, 30s].

    A flat 30s margin was tuned for BACKGROUND/HEAVY nodes (5-15 min) but is
    pathological for the API profile (35s): the alarm fired ~4s after start,
    killing attempt 0 of every service-calling node mid-HTTP-call — AFTER the
    server-side write landed — so the SFN retry duplicated the side effect
    (observed as duplicate entity creates). 25% keeps HEAVY/BACKGROUND at the
    full 30s while giving a 35s API node a ~26s working budget.
    """
    return min(_TIMEOUT_SAFETY_MARGIN_MS, max(_TIMEOUT_SAFETY_MARGIN_MIN_MS, remaining_ms // 4))


#: Compiled regex for the bounded ``routing_key`` control scalar (CB-1).
#: Allowed: lowercase letters, digits, underscore, hyphen; length 1-64.
def _chunk_outputs_generation(ctx: NodeContext) -> tuple[list[dict[str, Any]], bool]:
    """Every contribution the map's chunk iterations recorded, from their envelopes.

    Reads the manifest the prepare phase wrote and each chunk's ``output.json``
    (a failed chunk has none and contributes nothing). Stops reading once the
    envelope cap is reached and reports the truncation rather than guessing.
    """
    from medialake_node_core.provenance import MAX_ENVELOPE_GENERATION, envelope_generation

    manifest_uri = str((ctx.map_block or {}).get("manifest_uri") or "")
    if not manifest_uri:
        return [], False
    try:
        manifest = ctx.s3.get_json(manifest_uri)
    except Exception:
        return [], False
    records: list[dict[str, Any]] = []
    truncated = False
    for chunk in manifest.get("chunks", []) if isinstance(manifest, dict) else []:
        output_uri = chunk.get("output_uri") if isinstance(chunk, dict) else None
        if not output_uri:
            continue
        try:
            env = ctx.s3.get_json(output_uri)
        except Exception:
            continue
        if not isinstance(env, dict):
            continue
        chunk_records, chunk_truncated = envelope_generation(env)
        truncated = truncated or chunk_truncated
        records.extend(chunk_records)
        if len(records) >= MAX_ENVELOPE_GENERATION:
            truncated = True
            break
    return records, truncated


def _union_generation(
    first: list[dict[str, Any]], second: list[dict[str, Any]], truncated: bool
) -> tuple[list[dict[str, Any]], bool]:
    """``first`` then ``second``, de-duplicated by invocation, capped, in order."""
    from medialake_node_core.provenance import MAX_ENVELOPE_GENERATION, normalize_contribution

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in [*first, *second]:
        record = normalize_contribution(raw) or (dict(raw) if isinstance(raw, dict) else None)
        if record is None:
            continue
        key = str(record.get("invocationId") or json.dumps(record, sort_keys=True, default=str))
        if key in seen:
            continue
        seen.add(key)
        merged.append(record)
    if len(merged) > MAX_ENVELOPE_GENERATION:
        return merged[:MAX_ENVELOPE_GENERATION], True
    return merged, truncated


def _map_chunk_prefix(ctx: NodeContext) -> str | None:
    """The map-run S3 prefix when this invocation is a chunk iteration.

    A processor iteration carries ``map_block`` (from the compiled Map's
    ItemSelector) + ``chunk_index``; its canonical I/O lives under the
    immutable map run — ``chunks/{index}/input.json`` in,
    ``chunks/{index}/output.json`` / ``failure.json`` out — NEVER the node's
    shared ``output.json`` (concurrent chunks would clobber it, and finalize
    probes the chunk keys).
    """
    if ctx.map_block is None or ctx.chunk_index is None:
        return None
    manifest_uri = str(ctx.map_block.get("manifest_uri") or "")
    if not manifest_uri.endswith("manifest.json"):
        return None
    return manifest_uri[: -len("manifest.json")]


_ROUTING_KEY_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_-]{1,64}$")

#: Absolute Inline Map chunk ceiling — the map_control
#: index array may never exceed it (mirrors domain/map_config.py).
_MAP_CONTROL_MAX_CHUNKS = 5_000


def _validate_map_control(control: dict[str, Any]) -> str | None:
    """Validate a prepare-phase map control block; returns an error or None.

    Bounded by contract: ``chunk_indexes`` is a bare, contiguous,
    zero-based int array (item/ref payloads never transit SFN state), capped
    at the absolute Inline ceiling; identity + manifest fields are required
    strings so downstream enrichment can never receive a half-formed block.
    """
    if not isinstance(control, dict):
        return "map_control must be a dict"
    indexes = control.get("chunk_indexes")
    if not isinstance(indexes, list) or not all(isinstance(i, int) for i in indexes):
        return "map_control.chunk_indexes must be a list of ints"
    if len(indexes) > _MAP_CONTROL_MAX_CHUNKS:
        return (
            f"map_control.chunk_indexes has {len(indexes)} entries; "
            f"the Inline ceiling is {_MAP_CONTROL_MAX_CHUNKS}"
        )
    if indexes != list(range(len(indexes))):
        return "map_control.chunk_indexes must be contiguous zero-based indexes"
    if control.get("chunk_count") != len(indexes):
        return "map_control.chunk_count must equal len(chunk_indexes)"
    for key in ("map_run_id", "manifest_uri"):
        if indexes and not (isinstance(control.get(key), str) and control[key]):
            return f"map_control.{key} is required"
    extra = set(control) - {"chunk_indexes", "chunk_count", "map_run_id", "manifest_uri"}
    if extra:
        return f"map_control has unsupported keys: {sorted(extra)}"
    return None


#: Valid ``execution_mode`` values per the NodeRunStarted contract.
_EXECUTION_MODES: frozenset[str] = frozenset({"production", "dry_run", "test"})


def _utc_now_iso() -> str:
    """Return the current UTC time as an RFC 3339 timestamp."""
    return datetime.now(tz=UTC).isoformat(timespec="milliseconds")


#: Libraries whose INFO output is noise in a node's log. Raising the ROOT level to INFO also
#: un-silences these, and ``botocore`` alone can put several lines per API call into the log —
#: on a node that makes hundreds of S3 calls that is real ingestion cost for nothing. Pinned at
#: WARNING or the configured level, whichever is higher.
#:
#: ``aws_lambda_powertools`` is deliberately NOT in this list: the middleware's own structured
#: logger is a Powertools ``Logger``, and pinning that namespace risks silencing the one set of
#: node logs that already worked.
NOISY_LIBRARY_LOGGERS: Final = ("boto3", "botocore", "urllib3", "s3transfer", "nose")


def configure_node_logging(env: dict[str, str] | None = None) -> str:
    """Make a node's own ``logging.getLogger(__name__)`` reach CloudWatch. Returns the level set.

    **THE DEFECT THIS FIXES, measured rather than assumed.** The Lambda Python runtime installs
    its handler on the ROOT logger and sets root's level to WARNING. 83 of this repo's node
    handlers log through a module-level ``logging.getLogger(__name__)``, so every ``log.info``
    in them was dropped before it reached a handler. Verified on a completed run: the
    ``align-words`` log group contained ``INIT_START``, ``START``, one EMF metric line, ``END``
    and ``REPORT`` — and not one of the node's own two INFO lines. The middleware's OWN logs
    were visible throughout, which is what made this invisible for so long: the log group is
    not empty, it just has nothing from the node in it.

    So the fix belongs here rather than in 83 handlers. This is also what the ECS tier already
    does in :mod:`ecs_entrypoint` (``basicConfig(level=LOG_LEVEL)``); the Lambda tier simply
    never had an equivalent, and the two tiers now agree.

    Root's LEVEL is what changes. A handler is added only when there is none — outside Lambda,
    where nothing has configured logging — because adding one under Lambda would duplicate every
    line.

    Idempotent: safe to call on every invocation, though import time is enough.
    """
    source = os.environ if env is None else env
    requested = (source.get("LOG_LEVEL") or source.get("POWERTOOLS_LOG_LEVEL") or "INFO").upper()
    level = logging.getLevelNamesMapping().get(requested)
    if level is None:
        level = logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:  # pragma: no cover - Lambda always has one; tests and ECS do not
        logging.basicConfig(level=level)
    for name in NOISY_LIBRARY_LOGGERS:
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
    return logging.getLevelName(level)


# Applied at IMPORT, because that is the last moment before a node's own module-level
# ``logging.getLogger(__name__)`` starts being used. Every node imports this module, so this one
# call is what makes 83 handlers' INFO logs reach CloudWatch.
configure_node_logging()
# And the moment to put the credential scrubber, the run-identity stamp and JSON
# formatting on the handlers those logs go through. Re-applied per invocation, for
# handlers created since.
redaction.install_log_filter()
log_context.install_json_logging()


# ---------------------------------------------------------------------------
# Powertools fallback logger
# ---------------------------------------------------------------------------


def _build_logger(correlation_id: str, context_fields: dict[str, str]) -> Any:
    """Return a Powertools logger with correlation keys injected.

    Falls back to a stdlib logger when Powertools is unavailable so unit
    tests don't depend on the layer bundle being installed.
    """
    try:
        from aws_lambda_powertools import Logger as PowertoolsLogger

        # ``service`` is the node TYPE, so a Logs Insights query can group or filter
        # by node across every pipeline; "node_middleware" on every line said
        # nothing a reader did not already know.
        service = context_fields.get("node_id") or "node_middleware"
        # On a warm start Powertools reuses the stdlib logger named ``service`` and
        # takes its FIRST handler as its own. When the node id is also a library's
        # logger name (``s3transfer`` adds a NullHandler at import), that first
        # handler is the library's, and ``append_keys`` fails on its formatter.
        # Handing Powertools back the handler it installed avoids the guess.
        own_handler = getattr(logging.getLogger(service), "powertools_handler", None)
        structured = PowertoolsLogger(service=service, logger_handler=own_handler)
        structured.append_keys(correlation_id=correlation_id, **context_fields)
        return structured
    except ImportError:  # pragma: no cover - only hits on stripped test envs
        fallback = logging.getLogger(f"node_middleware.{context_fields.get('node_id', 'node')}")
        return fallback


# ---------------------------------------------------------------------------
# Metric emission (preserves module-level name for test patching)
# ---------------------------------------------------------------------------


def _emf_is_auto_parsed() -> bool:
    """Whether writing EMF to stdout will actually produce CloudWatch metrics.

    EMF-on-stdout is not a CloudWatch Logs feature — it is a **Lambda platform**
    feature: the Lambda log ingestion path recognises the embedded-metric
    format and extracts metrics from it. Under the ECS ``awslogs`` driver the
    identical JSON line is stored as an ordinary log event and no metric is
    ever created. Worse, nothing errors, so the failure is completely silent:
    verified live, where every Lambda-tier node in a pipeline reported to
    ``MediaLake/Nodes`` and the ecs_fargate-tier node reported nothing at all.

    ``AWS_LAMBDA_FUNCTION_NAME`` is set by the Lambda runtime and by nothing
    else, so it is the reliable discriminator.
    """
    return bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


#: Emitted once per FAILED run, with ``{NodeId, ErrorClass}``. A separate metric
#: rather than a third dimension on ``NodeExecutionCount``: adding a dimension
#: changes a metric's identity, so every consumer of ``{NodeId, Status}`` would
#: stop matching. ``ErrorClass`` is one of the seven contract names, so this adds at
#: most seven streams per node type. Alarm on ``ErrorClass=NodeExecutionError`` for
#: failures the classifier could not attribute.
FAILURE_METRIC = "NodeFailureCount"


def _put_metric_data(
    namespace: str,
    node_id: str,
    status: str,
    duration_ms: float,
    error_class: str | None = None,
) -> None:
    """Publish node metrics through the CloudWatch API (non-Lambda runtimes).

    Used when EMF auto-parsing is unavailable (see ``_emf_is_auto_parsed``).
    Emits the same two metric names and the same ``NodeId``/``Status``
    dimensions as the EMF path, so dashboards and alarms are tier-agnostic and
    an ecs_fargate node is indistinguishable from a Lambda node at the metric
    level.

    ``correlation_id`` is deliberately dropped rather than promoted to a
    dimension: it is unique per invocation, so it would mint a new metric
    stream on every run — cardinality explosion with no aggregate value. It
    remains available on the log line and on the NodeRun events.

    Requires ``cloudwatch:PutMetricData``, which the per-pipeline task role
    grants conditioned on this namespace.
    """
    import boto3  # lazy: keeps cold start off the import path

    dimensions = [
        {"Name": "NodeId", "Value": node_id},
        {"Name": "Status", "Value": status},
    ]
    metric_data: list[dict[str, Any]] = [
        {
            "MetricName": "NodeExecutionDuration",
            "Dimensions": dimensions,
            "Value": float(duration_ms),
            "Unit": "Milliseconds",
        },
        {
            "MetricName": "NodeExecutionCount",
            "Dimensions": dimensions,
            "Value": 1,
            "Unit": "Count",
        },
    ]
    if error_class:
        metric_data.append(
            {
                "MetricName": FAILURE_METRIC,
                "Dimensions": [
                    {"Name": "NodeId", "Value": node_id},
                    {"Name": "ErrorClass", "Value": error_class},
                ],
                "Value": 1,
                "Unit": "Count",
            }
        )
    boto3.client("cloudwatch").put_metric_data(Namespace=namespace, MetricData=metric_data)


def _emit_metrics(
    node_id: str,
    status: str,
    duration_ms: float,
    correlation_id: str = "",
    error_class: str | None = None,
) -> None:
    """Emit metrics for a node invocation.  Best-effort, never raises.

    Two transports, one contract: EMF-to-stdout on Lambda (free, no API call,
    no IAM) and the CloudWatch API elsewhere. See ``_emf_is_auto_parsed`` for
    why the transport cannot be the same in both places. ``error_class`` (a
    failed run's contract class) adds one :data:`FAILURE_METRIC` datum.
    """
    try:
        namespace = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Nodes")

        if not _emf_is_auto_parsed():
            # Deliberately BEFORE any Powertools import: the API transport must
            # not depend on Powertools being installed. Container images that
            # lack it would otherwise raise ImportError here and be silently
            # swallowed by the handler below — which is exactly how the first
            # attempt at this fix still produced no metrics.
            _put_metric_data(namespace, node_id, status, duration_ms, error_class)
            return

        from aws_lambda_powertools import Metrics
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = Metrics(namespace=namespace)
        # Powertools Metrics is a singleton — clear dimensions from any
        # previous invocation before stamping new ones so we don't
        # surface a spurious "already added" warning per call.
        try:
            metrics.clear_metrics()
        except AttributeError:
            pass
        metrics.add_dimension(name="NodeId", value=node_id)
        metrics.add_dimension(name="Status", value=status)
        if correlation_id:
            metrics.add_metadata(key="correlation_id", value=correlation_id)
        metrics.add_metric(
            name="NodeExecutionDuration",
            unit=MetricUnit.Milliseconds,
            value=duration_ms,
        )
        metrics.add_metric(
            name="NodeExecutionCount",
            unit=MetricUnit.Count,
            value=1,
        )
        output = metrics.serialize_metric_set()
        # Emit EMF to stdout for the Lambda platform to extract.
        print(json.dumps(output))
        if error_class:
            # Its own EMF document: a Powertools metric set shares one dimension
            # set across all its metrics, and this one is {NodeId, ErrorClass}.
            print(json.dumps(_failure_emf(namespace, node_id, error_class)))
    except Exception:
        logger.debug("Metrics emission skipped", exc_info=True)


def _failure_emf(namespace: str, node_id: str, error_class: str) -> dict[str, Any]:
    """The EMF document for one :data:`FAILURE_METRIC` datum."""
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": [["NodeId", "ErrorClass"]],
                    "Metrics": [{"Name": FAILURE_METRIC, "Unit": "Count"}],
                }
            ],
        },
        "NodeId": node_id,
        "ErrorClass": error_class,
        FAILURE_METRIC: 1,
    }


# ---------------------------------------------------------------------------
# Event publishing (preserves module-level names for test patching)
# ---------------------------------------------------------------------------


def _publish_lineage_event(
    ctx: NodeContext,
    event: NodeRunStarted | NodeRunCompleted,
) -> None:
    """Publish a NodeRun lineage event via ``ctx.events``.  Never raises.

    A failure is logged at ERROR, not DEBUG: ``NodeRunCompleted`` is the
    only carrier of the step's metered units, so a silently dropped event reads
    downstream as "this node meters nothing" and the execution cost shows
    complete. The publisher already retried; what is left is making the loss
    visible. The node run itself is not failed — the same posture as the Java
    and Rust middlewares.
    """
    try:
        publisher: EventPublisher = ctx.events
        publisher.publish_lineage(event)
    except Exception as exc:
        logger.error(
            "Lineage event publish failed",
            extra={
                "detail_type": getattr(event, "detail_type", None),
                "node_run_id": getattr(event, "node_run_id", None),
                "error_code": getattr(exc, "error_code", None) or type(exc).__name__,
                "error": str(exc),
            },
        )


# ---------------------------------------------------------------------------
# Lineage event builders (pure — unit/conformance-testable without AWS)
# ---------------------------------------------------------------------------


def _build_pipeline_identity_from_context(
    ctx_dict: dict[str, Any],
    pipeline_id: str,
) -> PipelineIdentity:
    """Build the pipeline identity from the SFN context block.

    ``manifest_digest`` / ``pipeline_version`` / ``draft_id`` are read
    when the start path threads them; otherwise
    :func:`~medialake_node_core.events.build_pipeline_identity` falls
    back to a deterministic digest + ``pipelineVersion: "unknown"`` so
    the event stays schema-valid (exactly one of version/draft).
    """
    return build_pipeline_identity(
        pipeline_id,
        manifest_digest=str(ctx_dict.get("manifest_digest") or "") or None,
        pipeline_version=ctx_dict.get("pipeline_version"),
        draft_id=ctx_dict.get("draft_id"),
    )


def _build_node_run_started(
    ctx: NodeContext,
    ctx_dict: dict[str, Any],
    *,
    started_at: str,
    consumed: list[dict[str, Any]] | None,
) -> NodeRunStarted:
    """Build the ``NodeRunStarted`` event for this invocation."""
    execution_mode = ctx_dict.get("execution_mode")
    if execution_mode not in _EXECUTION_MODES:
        execution_mode = None
    return NodeRunStarted(
        tenant_id=ctx.tenant_id,
        node_run_id=ctx.node_run_id,
        node_instance_id=ctx.instance_id,
        pipeline_run_id=ctx.execution_id,
        node_id=ctx.node_id,
        node_version=ctx.version,
        pipeline=_build_pipeline_identity_from_context(ctx_dict, ctx.pipeline_id),
        started_at=started_at,
        correlation_id=ctx.correlation_id,
        step_name=ctx.step_name or None,
        iteration_key=ctx_dict.get("iteration_key"),
        parent_node_run_id=ctx_dict.get("parent_node_run_id"),
        execution_mode=execution_mode,
        log_group=ctx.log_group or None,
        log_stream=ctx.log_stream or None,
        lambda_request_id=ctx.lambda_request_id or None,
        # ``attempt`` is the REDRIVE EPOCH — the step-row ATTEMPT# key the
        # lifecycle writer also uses. The in-state SFN retry counter travels
        # separately as ``retry_count`` so neither meaning is lost.
        attempt=ctx.redrive_epoch,
        retry_count=ctx.retry_attempt,
        consumed=consumed,
    )


def _build_node_run_completed(
    ctx: NodeContext,
    ctx_dict: dict[str, Any],
    *,
    status: str,
    started_at: str,
    duration_ms: float,
    error: dict[str, Any] | None = None,
    consumed: list[dict[str, Any]] | None = None,
    map_control: dict[str, Any] | None = None,
) -> NodeRunCompleted:
    """Build the ``NodeRunCompleted`` event for this invocation."""
    generated: list[dict[str, Any]] | None = None
    registered = getattr(ctx.assets, "registered_representations", None)
    if registered:
        generated = list(registered)
    # One moment for completion + effects recording: the
    # middleware assembles the effects into this event NOW, so the two
    # timestamps are the same observed instant, not two separate clock reads
    # that could disagree by a millisecond.
    now = _utc_now_iso()
    return NodeRunCompleted(
        tenant_id=ctx.tenant_id,
        node_run_id=ctx.node_run_id,
        node_instance_id=ctx.instance_id,
        pipeline_run_id=ctx.execution_id,
        node_id=ctx.node_id,
        node_version=ctx.version,
        pipeline=_build_pipeline_identity_from_context(ctx_dict, ctx.pipeline_id),
        status=status,
        completed_at=now,
        started_at=started_at,
        correlation_id=ctx.correlation_id,
        error=error,
        generated=generated,
        consumed=consumed,
        step_name=ctx.step_name or None,
        iteration_key=ctx_dict.get("iteration_key"),
        parent_node_run_id=ctx_dict.get("parent_node_run_id"),
        attempt=ctx.redrive_epoch,
        retry_count=ctx.retry_attempt,
        log_group=ctx.log_group or None,
        log_stream=ctx.log_stream or None,
        lambda_request_id=ctx.lambda_request_id or None,
        document_uris=dict(ctx.document_uris) or None,
        artifacts=list(ctx.artifact_records) or None,
        metered_units=_collect_metered_units(ctx, duration_ms) or None,
        model_invocations=list(ctx.model_invocations) or None,
        integrations_used=_integrations_used(ctx) or None,
        duration_ms=round(duration_ms),
        step_effects_recorded_at=now,
        # Chunk-first Map identity — present only on prepare
        # completions; the step-I/O consumer persists it onto the step row.
        map_run_id=(map_control or {}).get("map_run_id"),
        map_manifest_uri=(map_control or {}).get("manifest_uri"),
        chunk_count=(map_control or {}).get("chunk_count"),
        state_writes=list(getattr(ctx.state, "writes", None) or []) or None,
        state_writes_truncated=bool(getattr(ctx.state, "writes_truncated", False)) or None,
    )


def _state_emf(namespace: str, node_id: str, pipeline_id: str, counters: dict[str, int]) -> dict:
    """One EMF document of the run's ``PipelineState*`` counters.

    Dimension ``NodeId`` only; the pipeline id rides as a property so the metric
    cardinality stays bounded by node types.
    """
    names = sorted(counters)
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": [["NodeId"]],
                    "Metrics": [
                        {
                            "Name": n,
                            "Unit": "Bytes" if n == "PipelineStateBytesWritten" else "Count",
                        }
                        for n in names
                    ],
                }
            ],
        },
        "NodeId": node_id,
        "pipeline_id": pipeline_id,
        **{n: counters[n] for n in names},
    }


def _emit_state_metrics(ctx: NodeContext) -> None:
    """EMF for the run's state counters, on Lambda only. Best effort, never raises."""
    counters = getattr(ctx.state, "counters", None)
    if not counters or not _emf_is_auto_parsed():
        return
    try:
        namespace = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Nodes")
        print(json.dumps(_state_emf(namespace, ctx.node_id, ctx.pipeline_id, dict(counters))))
    except Exception:
        logger.debug("State metrics emission skipped", exc_info=True)


def _log_node_failure(
    ctx: NodeContext,
    *,
    error_class: type[Exception],
    classified: bool,
    message: str,
    error_context: dict[str, Any],
    original: BaseException | None,
) -> None:
    """One ERROR line per failed run, carrying the classification as fields.

    The line every failure query and metric filter keys on
    (``event = "node_run_failed"``, then ``error_class`` / ``classified`` /
    ``retryable``). Before this a handler failure logged a WARNING with no
    classification and no traceback, and a failure before the handler logged
    nothing at all, so the logs could not answer "which class failed, and why".

    The traceback rides ``exc_info``; the redacting log filter scrubs it. Never
    raises: logging must not change the outcome of a run.
    """
    try:
        extra: dict[str, Any] = {
            "event": "node_run_failed",
            "error_class": error_class.__name__,
            "classified": classified,
            "retryable": bool(getattr(error_class, "retryable", False)),
            "original_error": error_context.get("original_error")
            or (type(original).__name__ if original is not None else None),
        }
        for key in ("aws_error_code", "http_status", "models_error_code", "timeout_guard"):
            if key in error_context:
                extra[key] = error_context[key]
        error_uri = ctx.document_uris.get("error")
        if error_uri:
            extra["error_uri"] = error_uri
        exc_info: Any = None
        if original is not None:
            exc_info = (type(original), original, original.__traceback__)
        ctx.logger.error(
            f"Node run failed: {error_class.__name__}: {redaction.scrub(message)}",
            extra=extra,
            exc_info=exc_info,
        )
    except Exception:  # pragma: no cover - a log line must never fail a run
        logger.debug("Failure log line skipped", exc_info=True)


def _integrations_used(ctx: NodeContext) -> list[dict[str, Any]]:
    """Which bound credentials this run read — ids and versions, never values."""
    store = getattr(ctx, "credentials", None)
    try:
        used = list(getattr(store, "used", None) or [])
    except Exception:  # lineage must never fail a run
        return []
    return [u for u in used if isinstance(u, dict) and u.get("field") and u.get("integration_id")]


def _collect_metered_units(ctx: NodeContext, duration_ms: float) -> list[dict[str, Any]]:
    """Everything this run consumed: node-reported units plus compute.

    Compute is added HERE rather than by the handler because the handler cannot
    know its own duration, and because a node author forgetting to meter compute
    would silently make their step look free. Node-reported units come first so
    the authoritative numbers lead the list.
    """
    meter = getattr(ctx, "cost", None)
    units: list[dict[str, Any]] = []
    if meter is not None:
        try:
            units.extend(meter.to_wire())
        except Exception:  # metering must never fail a run
            pass
    for compute in _compute_meters(duration_ms):
        units.append(compute.to_dict())
    return units


def _compute_meters(duration_ms: float) -> list[Any]:
    """Compute meters for whichever runtime is executing this node.

    The two tiers are priced on different resources, so the meter has to match
    the runtime: Lambda bills GB-seconds plus a request, Fargate bills vCPU-
    seconds and GB-seconds separately. Reporting container consumption under
    the ``aws-lambda`` service token would produce a confidently wrong number
    rather than an honest absence, which is why the tier is resolved from the
    environment instead of defaulted.

    A container whose task definition did not inject its sizing yields no
    compute meters at all — the step is then shown as unattributed, which is
    the same failure mode as a Lambda without its memory env var.
    """
    if os.environ.get("NODE_COMPUTE_TIER", "") == "aws_batch":
        # The GPU tier's job definition injects its own sizing; priced from the
        # EC2 GPU book, never the Fargate one.
        vcpu, memory_mb, gpus = _batch_sizing()
        return list(batch_compute_meters(duration_ms, vcpu, memory_mb, gpus))
    vcpu, memory_mb = _fargate_sizing()
    if vcpu > 0 and memory_mb > 0:
        return list(fargate_compute_meters(duration_ms, vcpu, memory_mb))
    return list(lambda_compute_meters(duration_ms, _memory_limit_mb()))


def _batch_sizing() -> tuple[float, int, int]:
    """This Batch job's reserved vCPU, memory and GPUs, from the job definition's env."""

    def _num(name: str, cast: Any) -> Any:
        try:
            return cast(os.environ.get(name, "") or 0)
        except (TypeError, ValueError):
            return cast(0)

    return (
        _num("NODE_BATCH_VCPU", float),
        _num("NODE_BATCH_MEMORY_MB", int),
        _num("NODE_BATCH_GPU", int),
    )


def _fargate_sizing() -> tuple[float, int]:
    """This task's vCPU + memory, injected by the provisioner's task definition.

    Read from env rather than the ECS metadata endpoint deliberately: the values
    are fixed at task-definition registration time, so an env var is exact,
    free, and cannot fail on a slow metadata agent mid-run.

    Returns ``(0.0, 0)`` when either is absent or unparseable, which routes the
    caller to the Lambda meter (and, on Lambda, is simply the normal case).
    """
    try:
        vcpu = float(os.environ.get("NODE_FARGATE_VCPU", "") or 0)
    except (TypeError, ValueError):
        vcpu = 0.0
    try:
        memory_mb = int(os.environ.get("NODE_FARGATE_MEMORY_MB", "") or 0)
    except (TypeError, ValueError):
        memory_mb = 0
    return vcpu, memory_mb


def _memory_limit_mb() -> int:
    """Configured memory for this function, from the reserved Lambda env var.

    Returns 0 when absent (non-Lambda runtime), which suppresses the compute
    meter entirely — a fabricated default memory size would produce a
    confidently wrong GB-second figure.
    """
    raw = os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _build_event_error(
    error_class: type[Exception],
    classified: bool,
    message: str,
    error_context: dict[str, Any],
) -> dict[str, Any]:
    """Build the ``nodeError`` block for ``NodeRunCompleted(status=failed)``.

    The wire contract pins ``error.code`` to the six canonical classes. The
    retryable catch-all (``NodeExecutionError``) is transient-capped,
    so it goes on the wire as ``NodeTransientError`` with ``detail.class``
    preserving the honest label. An unclassified failure that is NOT retried
    (``KeyError`` and friends) goes on the wire under the class it was raised as
    (``NodePermanentError``). ``detail.classified`` says which was a guess.
    """
    if error_class in CONTRACT_ERROR_CLASSES:
        code = error_class.__name__
    else:
        code = "NodeTransientError"
    detail: dict[str, Any] = {"classified": classified, **error_context}
    if error_class is NodeExecutionError:
        detail["class"] = NodeExecutionError.__name__
    return {
        "code": code,
        "message": redaction.scrub(message),
        "retryable": bool(getattr(error_class, "retryable", False)),
        "detail": redaction.redact(detail),
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_REQUIRED_CONTEXT_FIELDS = (
    "pipeline_id",
    "execution_id",
    "tenant_id",
    "node_id",
    "instance_id",
    "version",
)


class _TimeoutGuardError(BaseException):
    """Raised by the SIGALRM handler to unwind the user function.

    A ``BaseException`` (like ``KeyboardInterrupt``) on purpose: handlers commonly
    wrap work in ``except Exception``, and a guard that one of those caught would
    be swallowed — the handler then ran on until Lambda killed it outright, leaving
    no ``error.json`` and no failed ``NodeRunCompleted``.
    """


def _extract_context(
    event: dict[str, Any],
) -> dict[str, Any]:
    """Pull the ``context`` block out of the SFN event.

    Args:
        event: The raw Lambda event. The wave-based ASL always invokes a node
            with ``{"context": {...}}`` (plus ``taskToken``/``input`` for
            token/approval states). A flat shape — where identity fields sit at
            the top level — is also accepted for direct/manual invocation.

    Returns:
        The context dict.

    Raises:
        NodeContractError: If the event is malformed or required identity fields
            are missing — the invocation broke the execution contract.
    """
    if not isinstance(event, dict):
        msg = "Event must be a dict"
        raise NodeContractError(msg)

    if "context" in event and isinstance(event["context"], dict):
        ctx_dict = dict(event["context"])
    else:
        # Flat shape (direct/manual invoke) — the event is the context block.
        ctx_dict = dict(event)

    missing = [f for f in _REQUIRED_CONTEXT_FIELDS if not ctx_dict.get(f)]
    if missing:
        msg = f"Missing required context fields: {', '.join(missing)}"
        raise NodeContractError(msg)

    return ctx_dict


def _subject_asset_ids(ctx_dict: dict[str, Any]) -> list[str]:
    """Extract the run's subject asset ids from the SFN context block.

    The compiler stamps ``subject_assets`` as the trigger worker's
    ``[{"assetId": ...}]`` list. Malformed or missing entries are skipped rather
    than raising: an empty subject is legitimate (a schedule or a webhook trigger
    that acts on no particular asset), and the failure that matters — a node that
    NEEDS a subject and has none — is raised where the need is declared, in
    :func:`_resolve_declared_subject`, with the node's own name attached.
    """
    ids: list[str] = []
    for ref in _subject_inputs(ctx_dict):
        if ref.get("assetId"):
            ids.append(str(ref["assetId"]))
    return ids


def _subject_inputs(ctx_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's subjects as refs, in order.

    The trigger worker stamps ``subject_assets`` as a list of platform refs. A bare
    string is read as an asset id so a hand-built direct invocation keeps working.
    """
    raw = ctx_dict.get("subject_assets")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for ref in raw:
        if isinstance(ref, dict) and (ref.get("assetId") or ref.get("entityId")):
            out.append(dict(ref))
        elif isinstance(ref, str) and ref:
            out.append({"kind": "asset", "assetId": ref})
    return out


class SubjectResolutionError(Exception):
    """A node declared it consumes a subject and the subject could not be produced."""


def _resolve_declared_subject(ctx: NodeContext, ctx_dict: dict[str, Any]) -> Any:
    """Resolve the run's subject per the node's declared ``consumes`` contract.

    Returns a :class:`medialake_node_core.assets.ResolvedSubject`, or ``None``.

    The three declarations, from ``nodes.domain.asset_contract.SubjectRequirement``:

    ``none``
        The node never touches asset bytes (send-email, conditional-branch). No
        resolve is attempted.
    ``required``
        The node cannot run without one. A missing subject, or a refusal from the
        Asset Service, fails the run.
    ``optional``
        The node uses the subject when it can get one and has another way when it
        cannot. ``document-proxy`` is the case: behind ``office-to-pdf`` it renders
        the intermediate PDF that step just produced, and the asset that PDF belongs
        to has no PDF representation of its own — so the resolve legitimately
        refuses. Both "no subject on the run" and "the service refused" yield
        ``None`` here and the node proceeds to its own source.

    Raises:
        SubjectResolutionError: Only for ``required``. Every underlying refusal is a
            distinct typed error from the accessor, and the message names which one
            it was, the asset, the accepts list and the node. The alternative —
            handing the handler an empty subject — is how a pipeline used to report
            success having processed nothing.
    """
    consumes = ctx_dict.get("consumes")
    if not isinstance(consumes, dict) or not consumes:
        return None

    subject_mode = str(consumes.get("subject") or "none")
    if subject_mode == "none":
        return None
    required = subject_mode == "required"

    if not ctx.subject_asset_ids:
        if not required:
            return None
        raise SubjectResolutionError(
            f"Node {ctx.node_id!r} (instance {ctx.instance_id!r}) declares "
            f"consumes.subject={subject_mode!r} but this execution has no subject asset. "
            "The trigger that started it supplied no asset reference — check the "
            "trigger's envelope."
        )

    accepts = [str(a) for a in (consumes.get("accepts") or []) if a]
    components = str(consumes.get("components") or "primary")
    constraints = consumes.get("constraints")

    # More than one subject and NO node contract that can express "I handle many".
    # `SubjectRequirement` is required|optional|none, so a declaring node consumes
    # exactly one — and a manual trigger accepts `assetIds` (plural), producing one
    # execution with several. Resolving `[0]` and dropping the rest is the precise
    # failure this refactor exists to remove: the node processes one asset, every
    # downstream step succeeds, and the run reports success having silently ignored
    # the others.
    #
    # Refused rather than fanned out here, because fanning out is a decision about
    # execution topology that belongs to the trigger (run groups already do it: one
    # execution per asset) and cannot be made inside a single node's invocation.
    if len(ctx.subject_asset_ids) > 1:
        raise SubjectResolutionError(
            f"Node {ctx.node_id!r} (instance {ctx.instance_id!r}) declares "
            f"consumes.subject={subject_mode!r}, which consumes ONE subject, but this "
            f"execution carries {len(ctx.subject_asset_ids)}: "
            f"{', '.join(ctx.subject_asset_ids)}. Refusing rather than silently "
            "processing only the first. Start one execution per asset (a run group "
            "does this) instead of passing 'assetIds' to a single run."
        )

    asset_id = ctx.subject_asset_ids[0]
    subject_input = next(
        (ref for ref in ctx.subject_inputs if str(ref.get("assetId") or "") == asset_id), {}
    )
    source_pin = _source_pin(subject_input, consumes)
    resolve_constraints = dict(constraints) if isinstance(constraints, dict) else {}
    if source_pin is not None:
        # The run reads the source version it was started for (or
        # the derivative made from it), not whatever is current when this node runs.
        resolve_constraints["sourcePin"] = source_pin
    try:
        resolved = ctx.assets.resolve_subject(
            asset_id,
            accepts=accepts,
            components=components,
            constraints=resolve_constraints or None,
        )
        resolved.source_pin = source_pin
        # The representation is the owning asset's; what the subject
        # ADDS is the extent, where it came from, and the lane versions pinned at start.
        if subject_input.get("kind") == "asset_segment" and isinstance(
            subject_input.get("extent"), dict
        ):
            resolved.segment = dict(subject_input["extent"])
        provenance = subject_input.get("provenance")
        if isinstance(provenance, list):
            resolved.provenance = [dict(p) for p in provenance if isinstance(p, dict)]
        metadata = subject_input.get("metadata")
        versions = metadata.get("versions") if isinstance(metadata, dict) else None
        if isinstance(versions, dict):
            resolved.pinned_versions = {
                str(k): int(v) for k, v in versions.items() if isinstance(v, int)
            }
        return resolved
    except Exception as exc:
        if not required:
            ctx.logger.info(
                "Optional subject not resolved; the node has another source",
                extra={
                    "asset_id": asset_id,
                    "accepts": accepts,
                    "reason": f"{type(exc).__name__}: {exc}",
                },
            )
            return None
        raise SubjectResolutionError(
            f"Node {ctx.node_id!r} (instance {ctx.instance_id!r}) could not resolve its "
            f"declared subject: asset {asset_id!r}, accepts={accepts or ['<any>']}, "
            f"components={components!r} — {type(exc).__name__}: {exc}"
        ) from exc


def _run_source_pin(ctx: NodeContext, ctx_dict: dict[str, Any]) -> dict[str, Any] | None:
    """The pin on the run's one subject, unless the node declares ``consumes.pin: false``."""
    if len(ctx.subject_asset_ids) != 1:
        return None
    consumes = ctx_dict.get("consumes")
    asset_id = ctx.subject_asset_ids[0]
    subject_input = next(
        (ref for ref in ctx.subject_inputs if str(ref.get("assetId") or "") == asset_id), {}
    )
    return _source_pin(subject_input, consumes if isinstance(consumes, dict) else {})


def _source_pin(subject_input: dict[str, Any], consumes: dict[str, Any]) -> dict[str, Any] | None:
    """The representation version pinned on the run's subject, unless the node opts out.

    A node that must read the newest bytes whatever the run was started for declares
    ``consumes.pin: false``. A pin a producer stamped wrongly (no version id) is ignored
    rather than failing the run.
    """
    if consumes.get("pin") is False:
        return None
    metadata = subject_input.get("metadata")
    representation = metadata.get("representation") if isinstance(metadata, dict) else None
    if not isinstance(representation, dict) or not representation.get("representationId"):
        return None
    version_id = representation.get("versionId")
    if not isinstance(version_id, str) or not version_id.strip():
        return None
    return {
        "representationId": str(representation["representationId"]),
        "versionId": version_id.strip(),
    }


def _resolve_cross_node_refs(
    ctx: NodeContext, ctx_dict: dict[str, Any], config: dict[str, Any]
) -> dict[str, Any]:
    """Substitute ``{{nodes.<alias>.output.*}}`` references in *config*.

    Node outputs live in S3 under the execution prefix, not in SFN state, so these can only resolve at runtime: fetch the upstream
    ``output.json``, walk the dotted path, substitute.

    ``{{prev.*}}`` is gone — :func:`resolve_node_variables` raises
    ``PrevReferenceError`` for it. It named a node by GRAPH POSITION, so
    inserting a node upstream silently repointed every reference; ``{{nodes.
    <alias>.*}}`` names the node itself.
    """
    from medialake_node_core.node_variable_resolver import resolve_node_variables

    # Deliberately NOT gated on `aliases` being non-empty. The resolver is also what
    # REFUSES `{{prev.*}}`, so skipping it when a graph happens to have no aliases
    # would let a stale `{{prev.*}}` reference through to the handler as a literal
    # string — reinstating, in one code path, exactly the silent passthrough this
    # refactor removed. Substitution itself no-ops when there is nothing to match.
    return resolve_node_variables(
        config,
        aliases=ctx_dict.get("aliases") or {},
        execution_prefix=ctx.execution_prefix,
        s3_helpers=ctx.s3,
        logger=ctx.logger,
        trigger_instances=ctx_dict.get("trigger_instances") or (),
    )


def _pin_prompt_references(
    ctx: NodeContext, ctx_dict: dict[str, Any], config: dict[str, Any]
) -> dict[str, Any]:
    """Pin the node's prompt references to the execution's versions.

    The first step that needs a binding resolves it once and records it under the
    execution prefix; every later step, Map iteration, retry and collect reads that
    record, so one execution never mixes prompt versions. A config with no prompt
    reference costs nothing here.
    """
    from medialake_node_core.prompt_pins import pin_prompt_references, references_in

    if not references_in(config):
        return config
    return pin_prompt_references(
        config,
        s3=ctx.s3,
        http=ctx.http,
        tenant_id=ctx.tenant_id,
        execution_prefix=ctx.execution_prefix,
        data_bucket=str(ctx_dict.get("data_bucket") or ""),
        node_run_id=ctx.node_run_id,
        log=ctx.logger,
    )


def _build_node_context(
    ctx_dict: dict[str, Any],
    *,
    correlation_id: str,
    node_run_id: str,
    content_bucket: str | None,
    event_bus_name: str,
    chunk_index: int | None = None,
    secrets_client: Any = None,
    s3_client: Any = None,
    events_client: Any = None,
    deadline: float | None = None,
) -> NodeContext:
    """Build a fully-wired :class:`NodeContext` from a context dict.

    ``deadline`` (on :func:`time.monotonic`'s scale) bounds ``ctx.external_http``,
    so a slow third party cannot run the invocation into its timeout guard.
    """
    raw_config = ctx_dict.get("config") or {}
    if not isinstance(raw_config, dict):
        msg = "context.config must be a dict"
        raise NodeContractError(msg)

    # ``{{secrets.*}}`` are resolved in the prepare phase (``_resolve_config_secrets``),
    # not here: a failure here raises before anything can be persisted, and a
    # missing secret used to leave a step with no error.json.
    resolved_config = dict(raw_config)
    # A required parameter left unset runs with the default the node declares, not a
    # refusal: see required_parameter_defaults. An explicit value (even a falsy one such
    # as 0 or false) always wins; only an absent, null or empty-string value is filled.
    for name, default in required_parameter_defaults().items():
        if resolved_config.get(name) in (None, ""):
            resolved_config[name] = default
    secret_redactions: dict[str, str] = {}

    data_bucket = str(ctx_dict.get("data_bucket") or "")
    derived_bucket = str(ctx_dict.get("derived_bucket") or "")
    execution_prefix = str(ctx_dict.get("execution_prefix") or "")
    tenant_id = str(ctx_dict["tenant_id"])
    pipeline_id = str(ctx_dict["pipeline_id"])
    execution_id = str(ctx_dict["execution_id"])

    if not execution_prefix:
        execution_prefix = f"executions/{tenant_id}/{pipeline_id}/{execution_id}/"

    s3 = S3Helpers(
        bucket=data_bucket,
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        execution_id=execution_id,
        correlation_id=correlation_id,
        s3_client=s3_client,
        # Authoritative prefix from the SFN context block — the trigger worker
        # seeds input.json under this exact prefix. Deriving it from
        # pipeline_id is wrong when the ASL carries the state-machine *name*
        # rather than the pipeline UUID.
        execution_prefix=execution_prefix or None,
    )

    http_client_instance = HttpClient(
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        execution_id=execution_id,
    )
    credentials = CredentialStore(secrets_client=secrets_client)
    external_http = ExternalHttp(credentials=credentials, deadline=deadline)

    from medialake_node_core.locations import StorageRoots

    assets = AssetAccessor(
        storage_roots=StorageRoots.from_environment(
            derived_bucket=derived_bucket, data_bucket=data_bucket
        ),
        content_bucket=content_bucket or data_bucket,
        tenant_id=tenant_id,
        s3_client=s3_client,
        http_client=http_client_instance,
        asset_service_url=os.environ.get("ASSET_SERVICE_URL", "") or None,
        # Auto-attribute every representation this node registers to the run
        # — the observability consumer keys produced_assets off this.
        pipeline_run_id=execution_id,
        # Join invariant: produced_by.nodeRunId == node_run_id.
        node_run_id=node_run_id,
    )

    events = EventPublisher(
        event_bus_name=event_bus_name,
        correlation_id=correlation_id,
        events_client=events_client,
    )

    logger_instance = _build_logger(
        correlation_id=correlation_id,
        context_fields={
            "pipeline_id": pipeline_id,
            "execution_id": execution_id,
            "tenant_id": tenant_id,
            "node_id": str(ctx_dict["node_id"]),
            "instance_id": str(ctx_dict["instance_id"]),
            "node_run_id": node_run_id,
        },
    )
    # The Powertools logger owns a non-propagating handler of its own.
    redaction.install_log_filter(logger_instance)

    return NodeContext(
        pipeline_id=pipeline_id,
        execution_id=execution_id,
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        node_id=str(ctx_dict["node_id"]),
        instance_id=str(ctx_dict["instance_id"]),
        version=str(ctx_dict["version"]),
        # From the start input via the ASL context block. Absent only on a
        # direct/manual invocation with no ASL, like ``step_name``.
        pipeline_name=str(ctx_dict.get("pipeline_name") or ""),
        triggered_by=str(ctx_dict.get("triggered_by") or ""),
        # SFN state name + redrive epoch (baked into the ASL context block by
        # SfnDefinitionGenerator._build_node_context). ``step_name`` is what the
        # step-I/O ingest consumer keys the step row on; ``redrive_epoch`` is the
        # ATTEMPT# discriminator both the lifecycle and I/O writers must agree on.
        step_name=str(ctx_dict.get("step_name") or ""),
        # `$$.Execution.Id` — the ARN, so a node can read its own execution history.
        # Absent on a direct/manual invocation, which is why it defaults to "" rather
        # than being required: a node that needs it must say so itself.
        execution_arn=str(ctx_dict.get("execution_arn") or ""),
        redrive_epoch=int(ctx_dict.get("redrive_epoch") or 0),
        retry_attempt=int(ctx_dict.get("retry_attempt") or 0),
        # "" (a top-level run: every start path writes the keys) reads as None.
        parent_pipeline_id=ctx_dict.get("parent_pipeline_id") or None,
        parent_execution_id=ctx_dict.get("parent_execution_id") or None,
        root_execution_id=ctx_dict.get("root_execution_id") or None,
        # The run's subject, threaded from the StartExecution input by the ASL
        # compiler (``subject_assets``). Every node sees the same referent, so a
        # node never has to reconstruct one from an upstream payload.
        subject_asset_ids=_subject_asset_ids(ctx_dict),
        subject_inputs=_subject_inputs(ctx_dict),
        node_run_id=node_run_id,
        config=resolved_config,
        assets=assets,
        s3=s3,
        time=TimeHelpers(),
        events=events,
        http=http_client_instance,
        credentials=credentials,
        external_http=external_http,
        models=ModelsClient(
            base_url=os.environ.get("MODELS_SERVICE_URL", ""),
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            # So the Models Service records WHICH node invoked a model, not just
            # that some node did. Without these, `X-Source-Service:
            # pipeline-node` is a flat label and per-node spend is unattributable.
            caller_context={
                "pipeline_id": ctx_dict.get("pipeline_id") or "",
                "node_id": ctx_dict.get("node_id") or "",
                "execution_id": ctx_dict.get("execution_id") or "",
                # The run at the top of the chain; empty for a top-level run. The
                # Models Service counts generation spend against it.
                "root_execution_id": ctx_dict.get("root_execution_id") or "",
                # The step within the run (E-3): lets the Pipelines model-cost
                # ledger join an invocation to the node run that made it, not just
                # to the execution.
                "node_run_id": node_run_id,
                # The node INSTANCE (`n_detect_submit`). Keys the idempotency header
                # only — it is not sent as attribution. `node_id` is the node TYPE,
                # so two instances of one node in one pipeline keyed on it presented
                # the same key and the second was handed the first one's job (an
                # identification submit received the detection job and hung on it).
                "instance_id": ctx_dict.get("instance_id") or "",
                # The Map ITERATION, when this invocation is one.
                #
                # Load-bearing for correctness, not attribution. The client derives its
                # idempotency key from execution_id + node_id + a per-invocation call
                # index, which is exactly right for a retry of one node and exactly WRONG
                # under a Map: every iteration shares the execution and the node id, and
                # each is a fresh Lambda so the call index restarts at 0. All N iterations
                # therefore presented the SAME key, the Models Service deduplicated them,
                # and every iteration was handed the FIRST iteration's job.
                #
                # Measured on an 11-window transcription fan-out: all 11 chunk outputs were
                # byte-identical, every one carrying job 84f5a9f0cf76 and window 2's cues,
                # while their inputs were 11 different windows. The run then "succeeded"
                # into a transcript that was one window repeated eleven times.
                #
                # The chunk index is the right discriminator because it is STABLE: a Step
                # Functions retry of the same iteration presents the same key again and
                # still rejoins the job already in flight, which is the whole point of the
                # key. Empty string when not in a Map, so a non-Map node's key is unchanged.
                "chunk_index": "" if chunk_index is None else str(chunk_index),
            },
        ),
        logger=logger_instance,
        # Pipeline state (spec pipeline-state-live-entities): the compiled
        # ``state`` block is the only source of key values, the run's group comes
        # from ``state_group``. Built for every node; a call on a node without the
        # block raises StateNotEnabled.
        state=StateStore(
            ctx_dict.get("state"),
            run_group=str(ctx_dict.get("state_group") or ""),
            ctx_tenant_id=tenant_id,
            execution_id=execution_id,
            instance_id=str(ctx_dict["instance_id"]),
            node_id=str(ctx_dict["node_id"]),
            version=str(ctx_dict["version"]),
            node_run_id=node_run_id,
            subject_asset_ids=_subject_asset_ids(ctx_dict),
            trigger_instance_ids=list(ctx_dict.get("trigger_instances") or []),
            logger=logger_instance,
        ),
        # Usage metering. A node records what a metered service reported it
        # consumed; the middleware adds compute at completion. Units only.
        cost=CostMeter(logger=logger_instance),
        data_bucket=data_bucket,
        derived_bucket=derived_bucket,
        execution_prefix=execution_prefix,
        # Inbound-edge aliases first, then every other node's alias from the full map the
        # generator bakes as ``aliases``. ``node_output(alias)`` is documented to reach a
        # NON-adjacent upstream; with only the edge map an alias like ``routing_evidence``
        # two hops back fell through as a raw instance id and read a key that never exists.
        alias_map={**(ctx_dict.get("aliases") or {}), **(ctx_dict.get("alias_map") or {})},
        secret_redactions=secret_redactions,
    )


def _normalise_output(result: Any) -> NodeOutput:
    """Coerce a handler return value into a :class:`NodeOutput`."""
    if isinstance(result, NodeOutput):
        return result
    if result is None:
        return NodeOutput()
    if isinstance(result, dict):
        return NodeOutput(data=result)
    # Fallback: wrap scalars/lists into a dict under ``value``.
    return NodeOutput(data={"value": result})


def _raise_contract_error(
    error_class: type[Exception],
    message: str,
    original: BaseException | None,
) -> None:
    """Re-raise ``original`` as a class-named contract error.

    The raised exception's class name is what Lambda reports as
    ``errorType`` and what Step Functions matches in ``ErrorEquals``.
    When the original exception already *is* the target class it is
    re-raised untouched to preserve its traceback.
    """
    if original is not None and type(original) is error_class:
        raise original
    contract_exc = error_class(message)
    if original is not None:
        raise contract_exc from original
    raise contract_exc


#: Content types the stdlib misses or maps unhelpfully for media work.
_CONTENT_TYPE_OVERRIDES = {
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".opus": "audio/opus",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".exr": "image/x-exr",
    ".dpx": "image/x-dpx",
    ".vtt": "text/vtt",
    ".srt": "application/x-subrip",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    # Deep-Zoom descriptor written by the image tiling node — an XML document
    # a viewer opens to discover the pyramid.
    ".dzi": "application/xml",
}


def guess_content_type(name: str) -> str:
    """Best-effort content type for an artifact name.

    Falls back to ``application/octet-stream`` — honest "unknown binary" —
    rather than mislabelling. The overrides cover media types the stdlib's
    ``mimetypes`` table either omits or maps inconsistently across platforms.
    """
    lowered = name.lower()
    for suffix, content_type in _CONTENT_TYPE_OVERRIDES.items():
        if lowered.endswith(suffix):
            return content_type
    guessed, _ = mimetypes.guess_type(lowered)
    return guessed or "application/octet-stream"


def resolve_log_location(lambda_context: Any) -> tuple[str, str, str]:
    """Return ``(log_group, log_stream, request_id)`` for this invocation.

    Prefers the reserved Lambda environment variables, which the runtime always
    sets and which are also settable by non-Lambda runtimes (ECS/Fargate task
    definitions), then falls back to the ``LambdaContext`` attributes. Reporting
    these on the NodeRun events is what lets a per-step log query target the
    exact group + stream instead of reverse-engineering a log group from the
    pipeline's deploy manifest — a manifest that only ever covers Lambda-backed
    nodes, so container and external-SFN steps could never resolve one.

    Never raises: an unavailable value yields an empty string, and the reader
    renders the honest "no logs located for this step" state.
    """
    group = os.environ.get("AWS_LAMBDA_LOG_GROUP_NAME", "") or _safe_attr(
        lambda_context, "log_group_name"
    )
    stream = os.environ.get("AWS_LAMBDA_LOG_STREAM_NAME", "") or _safe_attr(
        lambda_context, "log_stream_name"
    )
    request_id = _safe_attr(lambda_context, "aws_request_id")
    return group, stream, request_id


def _safe_attr(obj: Any, name: str) -> str:
    """Read ``obj.name`` as a plain string, tolerating mocks and absence."""
    value = getattr(obj, name, None)
    if value is None or not isinstance(value, str):
        return ""
    return value


def _remaining_millis(lambda_context: Any) -> int | None:
    """Return the Lambda remaining-time value, or ``None`` if unavailable."""
    get = getattr(lambda_context, "get_remaining_time_in_millis", None)
    if get is None:
        return None
    try:
        value = get()
    except Exception:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


#: Seconds ``ctx.external_http`` stops short of the timeout guard, so a call in flight
#: returns (or fails cleanly) before SIGALRM interrupts it mid-request.
_EXTERNAL_CALL_MARGIN_S = 2.0


def _external_call_deadline(lambda_context: Any) -> float | None:
    """The ``time.monotonic()`` instant third-party calls must finish by, or ``None``."""
    remaining_ms = _remaining_millis(lambda_context)
    if remaining_ms is None or remaining_ms <= 0:
        return None
    usable_ms = remaining_ms - _safety_margin_ms(remaining_ms)
    return time.monotonic() + max(usable_ms / 1000.0 - _EXTERNAL_CALL_MARGIN_S, 0.0)


# ---------------------------------------------------------------------------
# Pre-handler preparation
# ---------------------------------------------------------------------------

#: Contract classes a resolution failure keeps rather than being collapsed to
#: permanent: they say something about a DEPENDENCY at this moment, not about the
#: config, so a Step Functions retry can succeed.
_RETRYABLE_RESOLUTION_CLASSES: tuple[type[Exception], ...] = (
    NodeThrottledError,
    NodeTransientError,
    NodeTimeoutError,
)


class _PreHandlerFailureError(Exception):
    """A failure before the handler ran, already classified.

    Carried out of :func:`_prepare_inputs` so the caller can route it through the
    same persistence + event path as a handler failure instead of raising past it.
    """

    def __init__(
        self,
        error_class: type[Exception],
        message: str,
        original: BaseException,
        *,
        classified: bool = True,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.message = message
        self.original = original
        self.classified = classified
        self.context = context or {"original_error": type(original).__name__}


def _classified_failure(exc: BaseException, message: str) -> _PreHandlerFailureError:
    """Classify ``exc`` with the ordinary classifier (a read that failed for a reason)."""
    error_class, classified, context = build_contract_error(exc)
    return _PreHandlerFailureError(
        error_class, message, exc, classified=classified, context=context
    )


def _resolution_failure(
    exc: BaseException, message: str, default: type[Exception]
) -> _PreHandlerFailureError:
    """Classify a resolution failure: ``default`` unless the cause is retryable.

    A reference that does not resolve, or a subject the Asset Service refuses, fails
    the same way on every attempt, so ``default`` (permanent/contract) is right for
    those. A throttle, a 5xx (``SubjectServiceError``) or a timeout underneath is a
    fact about a dependency at this moment — ``errors.py`` maps them to retryable
    classes for exactly that reason — and collapsing them to permanent failed a run
    on a blip that one retry would have cleared.
    """
    candidates = [c for c in (exc.__cause__, exc) if c is not None]
    for candidate in candidates:
        error_class, _, context = build_contract_error(candidate)
        if error_class in _RETRYABLE_RESOLUTION_CLASSES:
            return _PreHandlerFailureError(error_class, message, exc, context=context)
    _, _, context = build_contract_error(candidates[0])
    return _PreHandlerFailureError(default, message, exc, context=context)


def _resolve_config_secrets(ctx: NodeContext) -> None:
    """Substitute ``{{secrets.*}}`` in ``ctx.config`` and register every value for redaction.

    ``ctx.secret_redactions`` records value -> ``secret://NAME`` so the resolved
    config is persisted in reference form (``_persist_resolved_config``); the
    active redactor covers every other sink (logs, error text, events, documents).
    """
    resolved = resolve_secrets(
        ctx.config,
        secrets_client=getattr(ctx.credentials, "_client", None),
        record_redactions=ctx.secret_redactions,
    )
    active_redactor = redaction.current()
    if active_redactor is not None:
        for secret_value, reference in ctx.secret_redactions.items():
            active_redactor.register(secret_value, label=reference)
    ctx.config = resolved


def _prepare_inputs(ctx: NodeContext, ctx_dict: dict[str, Any]) -> NodeInput:
    """Resolve the subject and config references, then assemble the handler's input.

    Raises:
        _PreHandlerFailureError: Any failure, already classified. Never anything else.
    """
    # First, because a secret can appear anywhere a reference can. A throttle or
    # outage under the lookup stays retryable; anything else is a credential failure.
    try:
        _resolve_config_secrets(ctx)
    except Exception as exc:
        raise _resolution_failure(exc, str(exc), NodeCredentialError) from exc

    # ---- resolve the subject, then every config reference
    #
    # ONE pass, in dependency order, and every failure is fatal.
    #
    # This replaces three separate best-effort phases (asset preflight,
    # {{nodes.*}}/{{prev.*}}, and each handler's own payload probing) that
    # each logged a warning and continued. Continuing meant the handler
    # received an un-substituted "{{assets.x.url}}" STRING and failed later
    # somewhere unrelated — or worse, fabricated a bucket path and read the
    # wrong object with no error at all. A node that cannot get what it
    # declared it needs has failed; it says so here, naming the reference.
    #
    # Order matters: the subject must resolve before config, because config
    # may reference {{subject.*}}.
    try:
        # The run's source version pin reaches every node,
        # not only one that declares a subject: a node that resolves the source itself
        # (``ctx.assets.resolve_subject``) or registers a derivative reads and records
        # the version the run was started for, not the version current when it runs.
        run_pin = _run_source_pin(ctx, ctx_dict)
        if run_pin is not None:
            ctx.assets.source_pin = run_pin
            ctx.assets.source_pin_asset_id = ctx.subject_asset_ids[0]
        subject = _resolve_declared_subject(ctx, ctx_dict)
        ctx.subject = subject
        if subject is not None and getattr(subject, "source_pin", None):
            ctx.assets.source_pin = dict(subject.source_pin)
            ctx.assets.source_pin_asset_id = subject.asset_id
    except SubjectResolutionError as exc:
        raise _resolution_failure(exc, str(exc), NodePermanentError) from exc

    try:
        resolved_config = resolve_subject_refs(ctx.config, subject=subject)
        resolved_config = preflight_resolve_assets(
            resolved_config,
            http_client=ctx.http,
            asset_service_url=ctx.assets._asset_service_url
            or os.environ.get("ASSET_SERVICE_URL", "")
            or None,
        )
        resolved_config = _resolve_cross_node_refs(ctx, ctx_dict, resolved_config)
        resolved_config = _pin_prompt_references(ctx, ctx_dict, resolved_config)
        # NodeContext is a plain (non-frozen) dataclass — mutate config field.
        ctx.config = resolved_config
    except Exception as exc:
        # Includes PrevReferenceError ({{prev.*}} is gone) and every asset
        # preflight failure. Permanent unless the cause was a dependency blip:
        # a retry re-reads the same config and resolves the same references.
        raise _resolution_failure(
            exc, f"Could not resolve node config references: {exc}", NodePermanentError
        ) from exc

    # ---- read this node's own input.json
    # Wave-1 nodes read the input.json the trigger worker seeded; downstream
    # nodes have none here (the input-assembly stage assembles their input from upstream
    # outputs). A MISSING file defaults to an empty NodeInput; any other read
    # failure (AccessDenied, throttling) is raised — reading it as "absent" let a
    # node succeed having processed nothing.
    inputs = NodeInput(source_instance_id="trigger")
    input_uri = ctx.s3.node_input_uri(ctx.instance_id)
    try:
        raw_input = ctx.s3.get_json(input_uri)
    except Exception as exc:
        if not is_missing_object(exc):
            raise _classified_failure(
                exc, f"Could not read input.json at {input_uri}: {exc}"
            ) from exc
        # For a wave-1 node (no input_sources) a missing seeded input.json
        # almost always means an execution-prefix mismatch or a trigger
        # seeding failure — surface it; downstream nodes legitimately have
        # no input.json, keep those at debug.
        if not ctx_dict.get("input_sources"):
            ctx.logger.warning(
                "Wave-1 node found no seeded input.json at %s — proceeding "
                "with an empty NodeInput (check trigger worker seeding and "
                "context.execution_prefix)",
                input_uri,
            )
        else:
            ctx.logger.debug("input.json not found at %s, using empty NodeInput", input_uri)
        raw_input = None
    if isinstance(raw_input, dict):
        # Only an ENTRY node has its own input.json (the trigger worker
        # seeds it). Downstream nodes assemble their input from upstream
        # output.json documents in the input-assembly stage, so they legitimately have no
        # input document — recording the role only when the read succeeded
        # is what lets the reader omit the Input tab instead of 404ing.
        ctx.document_uris["input"] = input_uri
        seeded_generation, seeded_truncated = envelope_generation(raw_input)
        inputs = NodeInput(
            data=dict(raw_input.get("data") or {}),
            source_instance_id=str(raw_input.get("source_instance_id") or "trigger"),
            source_handle=str(raw_input.get("source_handle") or ""),
            artifacts=dict(raw_input.get("artifacts") or {}),
            generation=seeded_generation,
            generation_truncated=seeded_truncated,
        )

    # ---- fan-in — assemble inputs keyed by upstream alias
    # Wave-based S3 input assembly: read each inbound edge's upstream
    # output.json from its deterministic key. The PRIMARY source (index 0)
    # also drives ``inputs.data`` so single-input handlers see their immediate
    # predecessor's output. An upstream that wrote nothing (a skipped branch) is
    # left out; an upstream whose output could not be READ fails the run.
    input_sources = ctx_dict.get("input_sources")
    if isinstance(input_sources, list) and input_sources:
        assembled: dict[str, NodeInput] = {}
        for idx, src in enumerate(input_sources):
            if not isinstance(src, dict):
                continue
            src_instance = str(src.get("instance_id") or "")
            if not src_instance:
                continue
            src_alias = str(src.get("alias") or src_instance)
            upstream_uri = ctx.s3.node_output_uri(src_instance)
            try:
                env = ctx.s3.get_json(upstream_uri)
            except Exception as exc:
                if not is_missing_object(exc):
                    raise _classified_failure(
                        exc, f"Could not read upstream output {upstream_uri}: {exc}"
                    ) from exc
                ctx.logger.debug("upstream output.json missing for %s", src_instance)
                continue
            if not isinstance(env, dict):
                continue
            env_generation, env_truncated = envelope_generation(env)
            node_in = NodeInput(
                data=dict(env.get("data") or {}),
                source_instance_id=src_instance,
                source_handle=str(src.get("handle") or env.get("source_handle") or ""),
                artifacts=dict(env.get("artifacts") or {}),
                generation=env_generation,
                generation_truncated=env_truncated,
            )
            assembled[src_alias] = node_in
            if idx == 0:
                inputs = NodeInput(
                    data=node_in.data,
                    source_instance_id=node_in.source_instance_id,
                    source_handle=node_in.source_handle,
                    artifacts=node_in.artifacts,
                    generation=node_in.generation,
                    generation_truncated=node_in.generation_truncated,
                )
        if assembled:
            inputs.inputs = assembled

    # ---- chunk input
    # A Map chunk iteration reads its immutable chunk document from the
    # map run — NOT the node's seeded/fan-in input. This is what lets any
    # eligible node process a chunk unmodified: ``inputs.data`` carries
    # {items, chunk_key, chunk_id, chunk_index, item_range, map_run_id}.
    chunk_prefix = _map_chunk_prefix(ctx)
    if chunk_prefix is not None:
        chunk_input_uri = f"{chunk_prefix}chunks/{ctx.chunk_index}/input.json"
        try:
            chunk_doc = ctx.s3.get_json(chunk_input_uri)
        except Exception as exc:
            if not is_missing_object(exc):
                raise _classified_failure(
                    exc, f"Could not read chunk input at {chunk_input_uri}: {exc}"
                ) from exc
            # A missing chunk input is a broken map run — prepare wrote the
            # manifest before any iteration could start, so this is a
            # contract failure, never an empty default.
            raise _PreHandlerFailureError(
                NodeContractError, f"chunk input missing at {chunk_input_uri}", exc
            ) from exc
        ctx.document_uris["input"] = chunk_input_uri
        source_instance = ""
        match = re.search(r"/nodes/([^/]+)/map-runs/", chunk_input_uri)
        if match:
            source_instance = match.group(1)
        # The chunk's lineage is the MAP node's: its output envelope carries
        # every contribution that reached the items (the map node makes no
        # calls of its own, so its `generation` is what it inherited). Without
        # this an iteration started from a bare chunk and every entity or
        # relationship it created recorded no contribution — the fan-out lost
        # the prompts. The map node finished before any iteration started, so
        # its envelope is there to read; a missing one means no lineage, not a
        # failure.
        map_generation: list[dict[str, Any]] = []
        map_truncated = False
        if source_instance:
            try:
                map_env = ctx.s3.get_json(ctx.s3.node_output_uri(source_instance))
            except Exception:
                map_env = None
            if isinstance(map_env, dict):
                map_generation, map_truncated = envelope_generation(map_env)
        inputs = NodeInput(
            data=dict(chunk_doc) if isinstance(chunk_doc, dict) else {},
            source_instance_id=source_instance or "map",
            generation=map_generation,
            generation_truncated=map_truncated,
        )

    return inputs


# ---------------------------------------------------------------------------
# SIGALRM timeout guard (Lambda-tier by design)
# ---------------------------------------------------------------------------


class _TimeoutGuard:
    """Context manager that installs a SIGALRM alarm if supported.

    On non-POSIX platforms (Windows / Lambda-unsupported environments)
    the guard degrades to a no-op so the middleware still works.
    """

    def __init__(self, *, remaining_ms: int | None, logger_instance: Any) -> None:
        self.remaining_ms = remaining_ms
        self.logger = logger_instance
        self._installed = False
        self._previous_handler: Any = None

    def __enter__(self) -> _TimeoutGuard:
        if self.remaining_ms is None:
            return self
        try:
            import signal
        except ImportError:  # pragma: no cover - signal always available
            return self
        if not hasattr(signal, "SIGALRM") or not hasattr(signal, "alarm"):
            return self
        margin_ms = _safety_margin_ms(self.remaining_ms)
        deadline_s = max(1, (self.remaining_ms - margin_ms) // 1000)

        def _on_alarm(signum: int, frame: Any) -> None:
            raise _TimeoutGuardError(
                f"Node approaching Lambda timeout (< {margin_ms // 1000}s remaining)",
            )

        self._previous_handler = signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(deadline_s)
        self._installed = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self._installed:
            return
        try:
            import signal

            signal.alarm(0)
            if self._previous_handler is not None:
                signal.signal(signal.SIGALRM, self._previous_handler)
        except Exception:
            self.logger.debug("Failed to tear down SIGALRM guard", exc_info=True)


# ---------------------------------------------------------------------------
# The node run, one function per phase
# ---------------------------------------------------------------------------
#
# ``_run_node`` is the whole lifecycle; each ``_phase_*`` does one step and
# records what it learned on the shared :class:`_Run`. A phase that fails sets
# ``run.failure`` and returns; it never raises past the run (the only phases that
# raise are the two that run before a context exists, where nothing can be
# persisted). That is what guarantees every failure reaches the same
# persistence + event path: there is no other way out of the middle phases.


@dataclass
class _Failure:
    """A classified failure, wherever in the run it happened."""

    error_class: type[Exception]
    message: str
    classified: bool = True
    context: dict[str, Any] = field(default_factory=dict)
    original: BaseException | None = None

    @classmethod
    def from_exception(cls, exc: BaseException, message: str | None = None) -> _Failure:
        error_class, classified, context = build_contract_error(exc)
        return cls(
            error_class=error_class,
            message=str(exc) if message is None else message,
            classified=classified,
            context=context,
            original=exc,
        )


@dataclass
class _Run:
    """Everything one invocation knows, accumulated phase by phase."""

    event: dict[str, Any]
    lambda_context: Any
    start: float
    started_at: str
    #: The NodeRun grain of the lineage graph — minted per invocation, never
    #: equal to the SFN execution id.
    node_run_id: str
    ctx_dict: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = ""
    ctx: NodeContext | None = None
    consumed: list[dict[str, Any]] | None = None
    inputs: NodeInput = field(default_factory=lambda: NodeInput(source_instance_id="trigger"))
    output: NodeOutput | None = None
    failure: _Failure | None = None
    replay_identity: Any = None
    duration_ms: float = 0.0
    status: str = "failed"
    output_uri: str | None = None
    routed_to: str | None = None
    map_control: dict[str, Any] | None = None

    @property
    def context(self) -> NodeContext:
        """The built context. Only valid after :func:`_phase_build_context`."""
        assert self.ctx is not None
        return self.ctx


def _phase_parse_event(run: _Run) -> None:
    """Extract the SFN context block and resolve the correlation id.

    Raises a class-named contract error on a malformed event: with no context
    there is no execution prefix, so nothing can be persisted.
    """
    try:
        run.ctx_dict = _extract_context(run.event)
        run.correlation_id = resolve_correlation_id(run.ctx_dict)
    except Exception as exc:
        error_class, _, _ = build_contract_error(exc)
        logger.warning("Node event rejected before context build: %s", exc)
        _raise_contract_error(error_class, str(exc), exc)


def _phase_build_context(run: _Run) -> None:
    """Build the fully-wired :class:`NodeContext`.

    Raises a class-named contract error when the context cannot be built.
    """
    event = run.event
    try:
        # Parsed BEFORE the context is built, because the Models client's
        # idempotency key is derived at construction time and must already know
        # which Map iteration this is — see the caller_context note in
        # _build_node_context.
        raw_chunk_index = event.get("chunk_index")
        chunk_index: int | None = None
        if raw_chunk_index is not None:
            try:
                chunk_index = int(raw_chunk_index)
            except (TypeError, ValueError):
                chunk_index = None

        ctx = _build_node_context(
            run.ctx_dict,
            correlation_id=run.correlation_id,
            node_run_id=run.node_run_id,
            content_bucket=os.environ.get("CONTENT_BUCKET"),
            event_bus_name=os.environ.get("EVENT_BUS_NAME", ""),
            chunk_index=chunk_index,
            deadline=_external_call_deadline(run.lambda_context),
        )
        # ``.waitForTaskToken`` states inject taskToken at the top level of the
        # event (see sfn_generator._build_task_token_state). Exposed on the
        # context so external-async nodes can register pending jobs via
        # ``medialake_node_core.async_jobs.submit_async_job``.
        ctx.task_token = str(event.get("taskToken") or "")
        # Map/Reduce coordinates: the compiled Map chain passes
        # phase (prepare/finalize) or chunk identity (iteration).
        ctx.invocation_phase = str(event.get("phase") or "")
        ctx.chunk_index = chunk_index
        map_block = event.get("map")
        ctx.map_block = dict(map_block) if isinstance(map_block, dict) else None
        # Observability coordinates — recorded on the step row via the NodeRun
        # events so a per-step log query never has to guess.
        ctx.log_group, ctx.log_stream, ctx.lambda_request_id = resolve_log_location(
            run.lambda_context
        )
    except Exception as exc:
        error_class, _, _ = build_contract_error(exc)
        logger.warning("NodeContext build failed: %s", exc)
        _raise_contract_error(error_class, str(exc), exc)
    run.ctx = ctx


def _phase_publish_started(run: _Run) -> None:
    """``NodeRunStarted`` (best-effort).

    Consumed refs come from the pre-substitution config so the event carries
    the declared asset inputs even if resolution later fails.
    """
    ctx = run.context
    try:
        run.consumed = collect_asset_refs(ctx.config) or None
    except Exception:
        run.consumed = None
    _publish_lineage_event(
        ctx,
        _build_node_run_started(
            ctx, run.ctx_dict, started_at=run.started_at, consumed=run.consumed
        ),
    )


def _phase_prepare_inputs(run: _Run) -> None:
    """Resolve subject + config references, read the inputs.

    A failure here goes through the same persistence + event path as a handler
    failure. Raising straight out of this phase used to leave a step with a
    ``NodeRunStarted`` and nothing explaining why it stopped.
    """
    try:
        run.inputs = _prepare_inputs(run.context, run.ctx_dict)
    except _PreHandlerFailureError as failure:
        run.failure = _Failure(
            error_class=failure.error_class,
            message=failure.message,
            classified=failure.classified,
            context=failure.context,
            original=failure.original,
        )


def _phase_replay_recheck(run: _Run) -> Any:
    """Defensive replay re-check (decision C).

    Runs AFTER fan-in so the reuse identity is computed against the same
    assembled inputs the handler would see. This is the reuse decision: the
    compiled ASL gives every reuse-eligible Task (allow_reuse) a ``replay``
    block, and a hit completes the step by reference without the handler. FAILS
    OPEN, at WARNING: any error here means "execute". Returns the hit, or ``None``.
    """
    replay_block = run.event.get("replay") or {}
    if not replay_block:
        return None
    if run.event.get("phase") == "prepare":
        # A map orchestrator's prepare phase is never reused. Its answer is the map control
        # block (``chunk_indexes``, ``chunk_count``, ``map_run_id``, ``manifest_uri``), which the
        # compiled ResultSelector lifts from the RESPONSE, and a reused response carries none of
        # it: the state failed with States.Runtime "The JSONPath '$.Payload.chunk_indexes' ...
        # could not be found" (Transcription-and-Diarization on a dev environment, n_map_vad). Even with the
        # block restored, the historical manifest belongs to another execution and its chunk
        # outputs are not this run's. Planning the chunks is cheap; reuse the chunk work.
        return None
    try:
        from medialake_node_core.replay import build_step_identity, defensive_recheck

        run.replay_identity = build_step_identity(
            ctx=run.context,
            replay_block=replay_block,
            inputs_data=run.inputs.data,
            extra_inputs={key: value.data for key, value in (run.inputs.inputs or {}).items()},
            subject=_replay_anchor_subject(run.context),
        )
        if run.replay_identity is None:
            run.context.logger.info(
                "Step is not reusable on this run (no content anchor); executing",
                extra={"subject_asset_ids": list(run.context.subject_asset_ids or [])},
            )
            return None
        return defensive_recheck(run.replay_identity)
    except Exception as exc:
        # FAILS OPEN — but say why. A reuse check that silently stops working
        # (table unreachable, a permission missing) is invisible at debug level.
        run.context.logger.warning(
            "Step replay check failed; executing instead",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )
    return None


def _replay_anchor_subject(ctx: NodeContext) -> Any:
    """The subject whose content anchors this step's replay identity.

    A node that declares ``consumes`` already resolved its subject (``ctx.subject``):
    the anchor is the content hash of exactly what it reads. A node that declares
    nothing reads no asset bytes itself, but its run is still about one asset, so the
    anchor is that asset's original. Anything else (no subject, several) has no
    single anchor and the step is not reusable on this run.
    """
    if getattr(ctx, "subject", None) is not None:
        return ctx.subject
    asset_ids = list(getattr(ctx, "subject_asset_ids", None) or [])
    if len(asset_ids) != 1:
        return None
    return ctx.assets.resolve_subject(
        asset_ids[0], accepts=["source/original"], components="primary"
    )


def _phase_execute(run: _Run, func: Callable[..., Any]) -> None:
    """Run the handler under the SIGALRM guard, recording its calls.

    Every outbound call the handler makes (models, HTTP, AWS SDK) is recorded —
    only the handler's: the middleware's own reads and writes happen outside
    this window. Persisted as ``calls.json`` on success AND failure; a failed
    step is when "what did it send, what came back" matters most.
    """
    ctx = run.context
    remaining_ms = _remaining_millis(run.lambda_context)
    call_recorder.start(ctx.secret_redactions)
    try:
        with _TimeoutGuard(remaining_ms=remaining_ms, logger_instance=ctx.logger):
            user_result = func(ctx, run.inputs)
        run.output = _normalise_output(user_result)
    except _TimeoutGuardError as exc:
        run.failure = _Failure(
            error_class=NodeTimeoutError,
            message=str(exc),
            context={"original_error": type(exc).__name__, "timeout_guard": True},
            original=exc,
        )
    except Exception as exc:
        run.failure = _Failure.from_exception(exc)
    _persist_calls(ctx, call_recorder.stop())


def _phase_validate_output(run: _Run) -> None:
    """The bounded control values a handler may put into SFN state.

    CB-1: an invalid ``routing_key`` is a clean non-retryable contract error
    rather than being silently dropped or crashing downstream. A Map prepare
    control block is bounded and validated before it may enter
    SFN state — indexes are a bare int array, capped at the Inline ceiling.
    """
    output = run.output
    if run.failure is not None or output is None:
        return
    if output.status == "failed":
        # A handler that returns ``status="failed"`` instead of raising has
        # decided, deterministically, that this run failed. It fails like any
        # other failure: error.json, a failed NodeRunCompleted, and a
        # class-named raise Step Functions' Catch can route. Returning success
        # to Step Functions with a failed status in the payload left the ASL to
        # route on a field it never inspected.
        run.failure = _Failure(
            error_class=NodePermanentError,
            message=output.error or "Handler returned status=failed",
            context={"original_error": "HandlerDeclaredFailure", "declared": True},
        )
        return
    if output.routing_key is not None:
        if not _ROUTING_KEY_RE.fullmatch(output.routing_key):
            run.failure = _Failure(
                error_class=NodeContractError,
                message=(
                    f"routing_key {output.routing_key!r} is invalid. "
                    "Must match ^[a-z0-9_-]{1,64}$."
                ),
                context={
                    "original_error": "InvalidRoutingKey",
                    "routing_key": output.routing_key,
                },
            )
            return
        run.routed_to = output.routing_key
    if output.map_control is not None:
        control_error = _validate_map_control(output.map_control)
        if control_error:
            run.failure = _Failure(
                error_class=NodeContractError,
                message=control_error,
                context={"original_error": "InvalidMapControl"},
            )
            return
        run.map_control = output.map_control


def _phase_persist_output(run: _Run) -> None:
    """``resolved-config.json`` always, then ``output.json`` on success.

    The resolved config is persisted on BOTH paths — it is most valuable
    precisely when the step failed ("what did this parameter resolve to?").
    """
    ctx = run.context
    _persist_resolved_config(ctx)
    if run.failure is not None or run.output is None:
        return
    run.status = run.output.status or "completed"
    try:
        run.output_uri = _persist_output(ctx, run.output, run.duration_ms, inputs=run.inputs)
    except Exception as exc:
        run.failure = _Failure.from_exception(exc)
        run.status = "failed"


def _phase_replay_bookkeeping(run: _Run) -> None:
    """On SUCCESS only, write the step manifest and advance the pointer.

    Reference-form step manifest (canonical URIs, no copies), pointer
    advanced conditionally. Failed steps never write pointers.
    Best-effort: a broken pointer write must never fail a successful run.
    """
    if run.replay_identity is None or run.failure is not None or run.status == "failed":
        return
    ctx = run.context
    output = run.output
    assert output is not None
    try:
        import medialake_node_core.replay as _replay_module

        artifact_refs = {
            name: uri for name, uri in (output.artifacts or {}).items() if isinstance(uri, str)
        }
        manifest_generation, manifest_truncated = output_generation(
            model_invocations=ctx.model_invocations,
            inputs=run.inputs,
            step_name=ctx.step_name or None,
            node_run_id=ctx.node_run_id or None,
            policy=lineage_output_policy(),
        )
        manifest_uri = _replay_module.write_step_manifest(
            ctx=ctx,
            identity=run.replay_identity,
            artifacts=artifact_refs,
            data=dict(output.data),
            completed_at=_utc_now_iso(),
            generation=manifest_generation,
            generation_truncated=manifest_truncated,
        )
        # Reported through the generic document map so it lands on the step row.
        ctx.document_uris["step_manifest"] = manifest_uri
        _replay_module.advance_replay_pointer(
            identity=run.replay_identity,
            ctx=ctx,
            manifest_uri=manifest_uri,
            completed_at=_utc_now_iso(),
            pipeline_digest=str(run.ctx_dict.get("manifest_digest") or ""),
        )
    except Exception:
        ctx.logger.warning("Replay bookkeeping skipped", exc_info=True)


def _phase_record_failure(run: _Run) -> None:
    """Scrub the failure, then write ``error.json``, the failed step
    manifest and the failure log line.

    Everything downstream writes the message and context somewhere durable
    (error.json, the lineage event, the raised exception), so they are scrubbed
    once, here.
    """
    failure = run.failure
    if failure is None:
        return
    ctx = run.context
    failure.message = redaction.scrub(failure.message or "Node execution failed")
    failure.context = redaction.redact(failure.context)
    run.status = "failed"
    error_obj = NodeError(
        code=failure.error_class.__name__,
        message=failure.message,
        retryable=bool(getattr(failure.error_class, "retryable", False)),
    )
    try:
        _persist_error(
            ctx,
            error_obj,
            run.duration_ms,
            failure.message,
            classified=failure.classified,
            error_context=failure.context,
        )
    except Exception:
        ctx.logger.debug("Failed to persist error.json", exc_info=True)

    # Failure-path step record (status=FAILED): the same document shape
    # a successful step writes, so a reader has ONE shape for every step.
    # Deliberately does NOT advance the replay pointer — only success may.
    if run.replay_identity is not None:
        try:
            import medialake_node_core.replay as _replay_module

            ctx.document_uris["step_manifest"] = _replay_module.write_step_manifest(
                ctx=ctx,
                identity=run.replay_identity,
                artifacts={},
                data={},
                completed_at=_utc_now_iso(),
                status="FAILED",
                error_uri=ctx.document_uris.get("error", ""),
            )
        except Exception:
            ctx.logger.warning("Failed step manifest skipped", exc_info=True)

    _log_node_failure(
        ctx,
        error_class=failure.error_class,
        classified=failure.classified,
        message=failure.message,
        error_context=failure.context,
        original=failure.original,
    )


def _phase_publish_completed(run: _Run) -> None:
    """Metrics and ``NodeRunCompleted``."""
    ctx = run.context
    try:
        _emit_metrics(
            ctx.node_id,
            run.status,
            run.duration_ms,
            run.correlation_id,
            error_class=run.failure.error_class.__name__ if run.failure is not None else None,
        )
    except Exception:
        ctx.logger.debug("Metrics emission failed", exc_info=True)
    _emit_state_metrics(ctx)

    failure = run.failure
    if failure is not None:
        event_status = "failed"
        event_error: dict[str, Any] | None = _build_event_error(
            failure.error_class, failure.classified, failure.message, failure.context
        )
    else:
        event_status = "succeeded"
        event_error = None
    _publish_lineage_event(
        ctx,
        _build_node_run_completed(
            ctx,
            run.ctx_dict,
            status=event_status,
            started_at=run.started_at,
            duration_ms=run.duration_ms,
            error=event_error,
            consumed=_with_subject_ref(run.consumed, ctx.subject),
            map_control=run.map_control,
        ),
    )


def _with_subject_ref(
    consumed: list[dict[str, Any]] | None, subject: Any
) -> list[dict[str, Any]] | None:
    """``consumed`` plus the resolved subject's representation.

    The subject is the input a subject-declaring node actually read, and the lineage
    projector turns a ``representation`` entry into CONSUMED + PROCESSED edges.
    Before this, ``consumed`` carried only ``{{assets.*}}`` references, so the
    commonest input of all — the run's own asset — never reached the graph.
    """
    representation_id = getattr(subject, "representation_id", None)
    if not representation_id:
        return consumed
    ref = {
        "kind": "representation",
        "id": representation_id,
        "asset_id": getattr(subject, "asset_id", None),
        "purpose": getattr(subject, "purpose", None),
    }
    return [*(consumed or []), {k: v for k, v in ref.items() if v}]


def _phase_respond(run: _Run) -> dict[str, Any]:
    """Raise the class-named contract error (no-swallow) or return."""
    failure = run.failure
    if failure is not None:
        _raise_contract_error(failure.error_class, failure.message, failure.original)
    response: dict[str, Any] = {
        "payload_uri": run.output_uri,
        "status": run.status,
        "correlation_id": run.correlation_id,
    }
    # CB-1: surface the bounded control scalar only when present + valid.
    if run.routed_to is not None:
        response["routed_to"] = run.routed_to
    # Map prepare control: the compiled Map state iterates
    # response["chunk_indexes"] — a bare index array, nothing more.
    if run.map_control is not None:
        response.update(run.map_control)
    return response


def _run_node(
    func: Callable[..., Any], event: dict[str, Any], lambda_context: Any
) -> dict[str, Any]:
    """The node-execution lifecycle, phase by phase (see the module docstring)."""
    run = _Run(
        event=event,
        lambda_context=lambda_context,
        start=time.perf_counter(),
        started_at=_utc_now_iso(),
        node_run_id=str(uuid.uuid4()),
    )
    _phase_parse_event(run)
    _phase_build_context(run)
    ctx = run.context
    # Every log line from here on — the middleware's, the handler's
    # ``ctx.logger`` and any ``logging.getLogger(__name__)`` — carries the run's
    # identity, so the per-step log reader (which filters on node_run_id) sees it.
    with log_context.bind_run_identity(
        service=ctx.node_id,
        correlation_id=ctx.correlation_id,
        node_run_id=ctx.node_run_id,
        pipeline_id=ctx.pipeline_id,
        execution_id=ctx.execution_id,
        tenant_id=ctx.tenant_id,
        node_id=ctx.node_id,
        instance_id=ctx.instance_id,
        step_name=ctx.step_name,
    ):
        return _run_bound(func, run)


def _run_bound(func: Callable[..., Any], run: _Run) -> dict[str, Any]:
    """Run every step after context construction, with the run identity bound for logging."""
    _phase_publish_started(run)
    _phase_prepare_inputs(run)
    if run.failure is None:
        hit = _phase_replay_recheck(run)
        if hit is not None:
            # Reuse path: no business logic; outputs attach BY REFERENCE
            # (decision E); same-shaped events flagged reused=true.
            try:
                return _complete_reused(
                    ctx=run.context,
                    ctx_dict=run.ctx_dict,
                    identity=run.replay_identity,
                    hit=hit,
                    started_at=run.started_at,
                    start=run.start,
                    consumed=run.consumed,
                    correlation_id=run.correlation_id,
                )
            except Exception as exc:
                # Replay FAILS OPEN: a reuse that could not be recorded (its
                # output.json write failed) executes instead. Raising here sent a
                # raw error name to Step Functions, which no Catch matches.
                run.context.logger.warning(
                    "Step reuse could not be completed; executing instead",
                    extra={"error": f"{type(exc).__name__}: {exc}"},
                )
        _phase_execute(run, func)
    run.duration_ms = (time.perf_counter() - run.start) * 1000
    _phase_validate_output(run)
    _phase_persist_output(run)
    _phase_replay_bookkeeping(run)
    _phase_record_failure(run)
    _phase_publish_completed(run)
    return _phase_respond(run)


# ---------------------------------------------------------------------------
# The decorator itself
# ---------------------------------------------------------------------------


def node_handler(
    func: Callable[..., Any],
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Wrap a node handler with the S3 URI payload protocol middleware.

    The decorated callable accepts the Lambda ``(event, context)`` pair.
    On success it returns a ``{payload_uri, status, correlation_id}``
    dict — raw payload data never flows through SFN state.  On **any** failure it classifies the exception into the
    contract error taxonomy, writes ``error.json``, and re-raises a
    class-named error for Step Functions (no-swallow) —
    an exception can never exit with a success status.

    Args:
        func: A user handler with signature ``(ctx, inputs) -> Any``.

    Returns:
        The wrapped Lambda handler.
    """

    def _invoke(event: dict[str, Any], lambda_context: Any) -> dict[str, Any]:
        return _run_node(func, event, lambda_context)

    @functools.wraps(func)
    def wrapper(event: dict[str, Any], lambda_context: Any = None) -> dict[str, Any]:
        # One redactor per invocation: every credential the run reads is registered
        # with it, and every sink scrubs against it (see medialake_node_core.redaction).
        redaction.activate()
        redaction.install_log_filter()
        log_context.install_json_logging()
        scrubbed: BaseException | None = None
        try:
            return _invoke(event, lambda_context)
        except Exception as exc:
            # The raised exception becomes Lambda's errorMessage and the Step
            # Functions Cause. Same class (ErrorEquals matches on it), clean text.
            clean = redaction.scrubbed_exception(exc)
            if clean is exc:
                raise
            scrubbed = clean
        finally:
            redaction.deactivate()
        # Raised OUTSIDE the except block, so the original (which carries the value)
        # is not attached as ``__context__``.
        raise scrubbed

    return wrapper


# ---------------------------------------------------------------------------
# Reuse completion (the middleware-owned reuse path)
# ---------------------------------------------------------------------------


def _complete_reused(
    *,
    ctx: NodeContext,
    ctx_dict: dict[str, Any],
    identity: Any,
    hit: Any,
    started_at: str,
    start: float,
    consumed: list[dict[str, Any]] | None,
    correlation_id: str,
) -> dict[str, Any]:
    """Complete a defensively re-checked reused step.

    Writes this execution's ``output.json`` and reference-form step
    manifest pointing at the ORIGINAL artifacts (decision E — zero byte
    copies), emits metrics + the same-shaped ``NodeRunCompleted`` flagged
    ``reused=true`` with the producing run referenced, and returns
    the standard SFN response with ``status="reused"`` (honest labeling).
    """
    duration_ms = (time.perf_counter() - start) * 1000

    # 1. Reference-form output.json — downstream nodes read the historical
    #    artifacts at their canonical URIs (no execution-scoped copies).
    output_uri = ctx.s3.node_output_uri(ctx.instance_id)
    ctx.s3.put_json(
        output_uri,
        {
            "data": dict(hit.data),
            "source_instance_id": ctx.instance_id,
            "source_handle": "",
            "artifacts": dict(hit.artifacts),
            "reused": True,
            "reused_from_execution_id": hit.execution_id,
            "reused_from_step_manifest_uri": hit.step_manifest_uri,
            # The historical output's lineage: a reused output was produced by
            # the original run's calls, and a writer downstream must still see them.
            **({"generation": list(hit.generation)} if hit.generation else {}),
            **({"generation_truncated": True} if hit.generation_truncated else {}),
        },
    )

    # 2. Reference-form step manifest for THIS execution (self-describing
    #    lineage — reused form). Best-effort.
    try:
        from medialake_node_core.replay import write_step_manifest

        write_step_manifest(
            ctx=ctx,
            identity=identity,
            artifacts=dict(hit.artifacts),
            data=dict(hit.data),
            completed_at=_utc_now_iso(),
            reused=True,
            reused_from_manifest_uri=hit.step_manifest_uri,
            reused_from_execution_id=hit.execution_id,
            generation=list(hit.generation),
            generation_truncated=hit.generation_truncated,
        )
    except Exception:
        ctx.logger.warning("Reused step-manifest write skipped", exc_info=True)

    # 3. Metrics + events — SAME shapes as an executed step.
    try:
        _emit_metrics(ctx.node_id, "reused", duration_ms, correlation_id)
    except Exception:
        ctx.logger.debug("Metrics emission failed", exc_info=True)

    event = _build_reused_node_run_completed(
        ctx=ctx,
        ctx_dict=ctx_dict,
        hit=hit,
        started_at=started_at,
        duration_ms=duration_ms,
        consumed=consumed,
    )
    _publish_lineage_event(ctx, event)

    ctx.logger.info(
        "Step reused via defensive re-check — handler not invoked",
        extra={
            "reused_from_execution_id": hit.execution_id,
            "step_manifest_uri": hit.step_manifest_uri,
        },
    )
    return {
        "payload_uri": output_uri,
        "status": "reused",
        "correlation_id": correlation_id,
        "reused": True,
        "reused_from_execution_id": hit.execution_id,
    }


def _build_reused_node_run_completed(
    *,
    ctx: NodeContext,
    ctx_dict: dict[str, Any],
    hit: Any,
    started_at: str,
    duration_ms: float,
    consumed: list[dict[str, Any]] | None,
) -> NodeRunCompleted:
    """Build the reused-shaped ``NodeRunCompleted`` — pure, testable.

    Same event shape as an executed completion; ``reused=true``,
    ``replay_decision=STEP_REUSED``, side-effect suppression recommended,
    and the producing run referenced (open-content contract).
    """
    # One clock read for the reuse decision, the completion, and the effects
    # record — three names for the same observed instant.
    now = _utc_now_iso()
    return NodeRunCompleted(
        tenant_id=ctx.tenant_id,
        node_run_id=ctx.node_run_id,
        node_instance_id=ctx.instance_id,
        pipeline_run_id=ctx.execution_id,
        node_id=ctx.node_id,
        node_version=ctx.version,
        pipeline=_build_pipeline_identity_from_context(ctx_dict, ctx.pipeline_id),
        status="succeeded",
        completed_at=now,
        started_at=started_at,
        correlation_id=ctx.correlation_id,
        consumed=consumed,
        step_name=ctx.step_name or None,
        attempt=ctx.redrive_epoch,
        retry_count=ctx.retry_attempt,
        log_group=ctx.log_group or None,
        log_stream=ctx.log_stream or None,
        lambda_request_id=ctx.lambda_request_id or None,
        document_uris=dict(ctx.document_uris) or None,
        artifacts=list(ctx.artifact_records) or None,
        # A reused step is metered for what IT consumed — the reuse check's own
        # brief invocation — and NOT for the work the original run did. That is
        # what makes reuse visible as the saving it is, instead of double-billing
        # the same work to two runs.
        metered_units=_collect_metered_units(ctx, duration_ms) or None,
        duration_ms=round(duration_ms),
        reused=True,
        replay_decision="STEP_REUSED",
        side_effects_suppression_recommended=True,
        reused_from_execution_id=hit.execution_id or None,
        reused_from_node_run_id=hit.node_run_id or None,
        reused_from_step_manifest_uri=hit.step_manifest_uri or None,
        step_effects_recorded_at=now,
        reused_at=now,
    )


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def _persist_output(
    ctx: NodeContext,
    output: NodeOutput,
    duration_ms: float,
    inputs: NodeInput | None = None,
) -> str:
    """Write output.json, metadata.json, and any byte artifacts to S3.

    Also records this run's document URIs and per-artifact metadata onto the
    context (``ctx.document_uris`` / ``ctx.artifact_records``) so the
    ``NodeRunCompleted`` event can report exactly what exists and what type it
    is. The content type matters: it is what lets the UI pick a viewer by what
    an artifact actually IS instead of guessing from a filename extension.

    Chunk iterations: output goes to the map run's
    ``chunks/{index}/output.json`` — the key finalize probes — never the
    node's shared ``output.json``, which concurrent chunks would clobber.
    """
    chunk_prefix = _map_chunk_prefix(ctx)
    if chunk_prefix is not None:
        output_uri = f"{chunk_prefix}chunks/{ctx.chunk_index}/output.json"
    else:
        output_uri = ctx.s3.node_output_uri(ctx.instance_id)

    # Upload bytes artifacts; URI artifacts are recorded as-is.
    recorded_artifacts: dict[str, str] = {}
    for name, value in output.artifacts.items():
        if isinstance(value, bytes | bytearray):
            uri = ctx.s3.node_artifact_uri(ctx.instance_id, name)
            payload = bytes(value)
            # Type the object at write time from the artifact name. Writing
            # everything as application/octet-stream made every generated
            # image/audio/video artifact unclassifiable downstream.
            content_type = guess_content_type(name)
            ctx.s3.put_bytes(uri, payload, content_type)
            recorded_artifacts[name] = uri
            ctx.artifact_records.append(
                {
                    "name": name,
                    "role": "artifact",
                    "s3_uri": uri,
                    "content_type": content_type,
                    "size_bytes": len(payload),
                }
            )
        elif isinstance(value, str):
            recorded_artifacts[name] = value
            # A by-reference artifact: the bytes were written elsewhere (a
            # canonical Representation location), so type and size are resolved
            # by the reader with a HeadObject rather than guessed here.
            ctx.artifact_records.append({"name": name, "role": "artifact", "s3_uri": value})

    # Merge artifacts the publish helpers staged (publish_managed_bytes /
    # publish_managed_file). Without this, published essence never reached the
    # step row's ``artifacts`` and was only discoverable via the step-evidence
    # route's opt-in ``discover=true`` prefix sweep. getattr: test fakes and
    # older injected helpers may not carry the attribute.
    already_recorded = {a.get("s3_uri") for a in ctx.artifact_records}
    for record in getattr(ctx.s3, "published_artifacts", []) or []:
        if record.get("s3_uri") not in already_recorded:
            ctx.artifact_records.append(dict(record))

    # output.json MUST be the node-IO envelope so the downstream node reads our
    # payload via ``inputs.data`` (the reader builds NodeInput from
    # ``{data, source_instance_id, source_handle, artifacts}``). Writing
    # ``output.data`` at the top level silently dropped all node-to-node data.
    envelope: dict[str, Any] = {
        "data": dict(output.data),
        "source_instance_id": ctx.instance_id,
        "source_handle": output.routing_key or "",
        "artifacts": recorded_artifacts,
    }
    # Generation contributions travel with the payload: this node's own model
    # calls and/or its inputs' one hop further, as its manifest's
    # lineage.outputPolicy says (see medialake_node_core.provenance).
    # Omitted when empty so an unattributed pipeline's envelopes are unchanged.
    generation, truncated = output_generation(
        model_invocations=ctx.model_invocations,
        inputs=inputs,
        step_name=ctx.step_name or None,
        node_run_id=ctx.node_run_id or None,
        policy=lineage_output_policy(),
    )
    # A Map's finalize is where the fan-out comes back together: the calls its
    # iterations made live in the chunk output envelopes, not in this node's
    # inputs, so without this union a prompt answered under a Map vanished from
    # everything downstream (the lower-third reads under the test deployment's map did).
    if ctx.invocation_phase == "finalize":
        chunk_generation, chunk_truncated = _chunk_outputs_generation(ctx)
        generation, truncated = _union_generation(
            generation, chunk_generation, truncated or chunk_truncated
        )
    if generation:
        envelope["generation"] = generation
    if truncated:
        envelope["generation_truncated"] = True
    ctx.s3.put_json(output_uri, envelope)

    metadata = {
        "instance_id": ctx.instance_id,
        "node_id": ctx.node_id,
        "version": ctx.version,
        "correlation_id": ctx.correlation_id,
        "node_run_id": ctx.node_run_id,
        "duration_ms": round(duration_ms, 2),
        "artifact_count": len(recorded_artifacts),
        "artifacts": recorded_artifacts,
        "status": output.status,
    }
    metadata_uri = ctx.s3.node_metadata_uri(ctx.instance_id)
    ctx.s3.put_json(metadata_uri, metadata)
    ctx.document_uris["output"] = output_uri
    ctx.document_uris["metadata"] = metadata_uri
    return output_uri


def _persist_calls(ctx: NodeContext, document: dict[str, Any] | None) -> None:
    """Write ``calls.json`` — the outbound calls the handler made.

    Nothing is written when recording was off or the handler made no calls, so
    a step only grows a Calls tab when there is something to show. Chunk
    iterations write under their own ``chunks/{index}/`` key, like their output,
    so concurrent chunks never overwrite each other. Best-effort: a failed write
    never fails the node.
    """
    if not document or (not document.get("calls") and not document.get("omitted")):
        return
    try:
        # Scrubbed against the invocation's redactor, as resolved-config.json is: a
        # credential the handler read can surface in a recorded call (a query string,
        # an echoed body), and S3Helpers refuses — rather than scrubs — a write that
        # carries one, which would drop the whole document.
        document = redaction.redact(document)
        chunk_prefix = _map_chunk_prefix(ctx)
        if chunk_prefix is not None:
            uri = f"{chunk_prefix}chunks/{ctx.chunk_index}/calls.json"
        else:
            uri = ctx.s3.node_calls_uri(ctx.instance_id)
        ctx.s3.put_json(uri, document)
        ctx.document_uris["calls"] = uri
    except Exception:
        ctx.logger.debug("Failed to persist calls.json", exc_info=True)


def _persist_resolved_config(ctx: NodeContext) -> None:
    """Write ``resolved-config.json`` — the config the handler actually ran with.

    This is the answer to "what value did this parameter ACTUALLY get at
    runtime", which is otherwise unanswerable: the config the handler sees is
    the authored template after ``{{secrets.*}}``, ``{{subject.*}}``,
    ``{{assets.*}}`` and ``{{nodes.*}}`` substitution, and none of that was
    persisted anywhere.

    Secrets are written in **reference** form (``secret://NAME``) — the
    resolved plaintext never reaches S3. Best-effort: a write failure must
    never fail the node.
    """
    try:
        document = redaction.redact(redact_secret_values(dict(ctx.config), ctx.secret_redactions))
        config_uri = ctx.s3.node_resolved_config_uri(ctx.instance_id)
        ctx.s3.put_json(config_uri, document)
        ctx.document_uris["config"] = config_uri
    except Exception:
        ctx.logger.debug("Failed to persist resolved-config.json", exc_info=True)


def _persist_error(
    ctx: NodeContext,
    error: NodeError,
    duration_ms: float,
    cause: str,
    *,
    classified: bool = True,
    error_context: dict[str, Any] | None = None,
) -> None:
    """Write error.json under the execution prefix.

    Shape: ``{class, message, context, classified}`` — ``class`` is the
    contract error class name that Step Functions matches on, ``context``
    carries the execution identity + classifier evidence, and
    ``classified: false`` flags a failure the classifier could not attribute.
    """
    context_block: dict[str, Any] = {
        "instance_id": ctx.instance_id,
        "node_id": ctx.node_id,
        "version": ctx.version,
        "correlation_id": ctx.correlation_id,
        "node_run_id": ctx.node_run_id,
        "pipeline_id": ctx.pipeline_id,
        "execution_id": ctx.execution_id,
        "tenant_id": ctx.tenant_id,
        "retry_attempt": ctx.retry_attempt,
        "duration_ms": round(duration_ms, 2),
        **(error_context or {}),
    }
    payload = {
        "class": error.code,
        "message": error.message,
        "context": context_block,
        "classified": classified,
    }
    # The middleware composed this document from exception text, so it is scrubbed
    # rather than refused by the S3 write guard.
    payload = redaction.redact(payload)
    chunk_prefix = _map_chunk_prefix(ctx)
    if chunk_prefix is not None:
        # Each failed chunk writes durable failure.json under the
        # map run — what finalize's tolerance accounting probes.
        error_uri = f"{chunk_prefix}chunks/{ctx.chunk_index}/failure.json"
    else:
        error_uri = ctx.s3.node_error_uri(ctx.instance_id)
    ctx.s3.put_json(error_uri, payload)
    ctx.document_uris["error"] = error_uri
