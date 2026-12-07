"""EventBridge publisher + lineage event contracts used by node handlers.

The publisher always stamps the active ``correlation_id`` onto the
``detail`` payload so downstream consumers can join events to logs and
S3 metadata without extra plumbing.

This module also defines the **NodeRun lineage events** —
:class:`NodeRunStarted` / :class:`NodeRunCompleted` — whose wire shape is
governed by the contract library:

* ``contracts/events/node-run-started.schema.json``
* ``contracts/events/node-run-completed.schema.json``
* ``contracts/events/common.defs.schema.json`` (pipeline identity, error)

Pipeline identity on lineage events is
``{pipelineId, manifestDigest, pipelineVersion? | draftId?}`` with
**exactly one** of the last two set (join invariant); see
:func:`build_pipeline_identity`.

Behaviour:

* ``ctx.events`` is one of the mandatory utility helpers on
  :class:`NodeContext`.
* Published events carry the same ``correlation_id``
  as the logs and S3 objects emitted during this execution.
* Structured cross-service tracing relies on the correlation
  id being present on every event detail.
* Self-contained NodeRun lineage events carrying
  ``node_run_id`` + pipeline identity.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any

from medialake_node_core import redaction

logger = logging.getLogger("node_middleware")


class LineagePublishError(RuntimeError):
    """EventBridge did not accept a lineage entry after the retry budget.

    ``PutEvents`` reports a rejected entry as ``FailedEntryCount > 0`` on an
    HTTP 200, so a discarded response read every rejection as success. Carries
    the EventBridge ``ErrorCode`` so the caller can log something actionable.
    """

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


#: Attempts for a lineage publish. ``NodeRunCompleted`` is the ONLY transport
#: for a step's metered units, so one rejected entry silently loses billing data.
LINEAGE_PUBLISH_ATTEMPTS = 3
_LINEAGE_RETRY_BASE_SECONDS = 0.1

__all__ = [
    "LINEAGE_EVENT_SOURCE",
    "EventPublisher",
    "NodeRunCompleted",
    "NodeRunStarted",
    "PipelineIdentity",
    "build_pipeline_identity",
]

#: EventBridge ``source`` for the NodeRun lineage family, per
#: ``contracts/events/node-run-*.schema.json`` (``const``).
LINEAGE_EVENT_SOURCE = "media-lake.pipelines"


# ---------------------------------------------------------------------------
# Pipeline identity (join invariant)
# ---------------------------------------------------------------------------


@dataclass
class PipelineIdentity:
    """Pipeline identity carried on lineage events.

    ``{pipelineId, manifestDigest, pipelineVersion? | draftId?}`` —
    exactly one of ``pipeline_version`` / ``draft_id`` is set. Use
    :func:`build_pipeline_identity` to construct instances so the
    constraint is enforced.
    """

    pipeline_id: str
    manifest_digest: str
    pipeline_version: int | str | None = None
    draft_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the camelCase wire shape from ``common.defs``."""
        out: dict[str, Any] = {
            "pipelineId": self.pipeline_id,
            "manifestDigest": self.manifest_digest,
        }
        if self.pipeline_version is not None:
            out["pipelineVersion"] = self.pipeline_version
        if self.draft_id is not None:
            out["draftId"] = self.draft_id
        return out


def _fallback_manifest_digest(pipeline_id: str) -> str:
    """Deterministic digest used when the execution context lacks one.

    The authoritative ``manifest_digest`` is computed at deploy-compile
    time over the canonical pipeline graph and threaded into the SFN
    context. Until every start path carries it, fall back to a
    deterministic digest of the pipeline id so ``OF_PIPELINE`` joins
    (``pipelineId + manifestDigest``) remain stable per pipeline.
    """
    return "sha256:" + hashlib.sha256(f"pipeline:{pipeline_id}".encode()).hexdigest()


def build_pipeline_identity(
    pipeline_id: str,
    *,
    manifest_digest: str | None = None,
    pipeline_version: int | str | None = None,
    draft_id: str | None = None,
) -> PipelineIdentity:
    """Build a contract-valid :class:`PipelineIdentity`.

    Enforces the invariant: exactly one of ``pipeline_version`` /
    ``draft_id``. When neither is known (legacy start paths that predate
    the identity threading), the version defaults to ``"unknown"`` so the
    emitted event stays schema-valid and honestly labeled.

    Raises:
        ValueError: If both ``pipeline_version`` and ``draft_id`` are set.
    """
    if pipeline_version is not None and draft_id is not None:
        msg = (
            "Pipeline identity must carry exactly one of pipeline_version / "
            "draft_id — a run executes either a published version or a "
            "draft, never both."
        )
        raise ValueError(msg)
    if pipeline_version is None and draft_id is None:
        pipeline_version = "unknown"
    return PipelineIdentity(
        pipeline_id=pipeline_id,
        manifest_digest=manifest_digest or _fallback_manifest_digest(pipeline_id),
        pipeline_version=pipeline_version,
        draft_id=draft_id,
    )


# ---------------------------------------------------------------------------
# NodeRun lineage events (contracts/events/node-run-*.schema.json)
# ---------------------------------------------------------------------------


def _put_optional(detail: dict[str, Any], **fields: Any) -> None:
    """Copy non-``None`` values into ``detail``."""
    for key, value in fields.items():
        if value is not None:
            detail[key] = value


@dataclass
class NodeRunStarted:
    """Emitted when a middleware-wrapped node invocation begins.

    Conforms to ``contracts/events/node-run-started.schema.json``. One
    ``NodeRunStarted`` per NodeRun; ``node_run_id`` is minted per
    invocation and is the lineage join key (``created_by_run_id ==
    produced_by.nodeRunId == node_run_id``).
    """

    tenant_id: str
    node_run_id: str
    node_instance_id: str
    pipeline_run_id: str
    node_id: str
    node_version: str
    pipeline: PipelineIdentity
    started_at: str
    correlation_id: str = ""
    #: The SFN state name this run executes (``$$.State.Name``). The step-I/O
    #: ingest consumer keys the step row on it; without it only the node-run
    #: pointer can be written and the step row never gets its log/artifact
    #: coordinates.
    step_name: str | None = None
    iteration_key: str | None = None
    parent_node_run_id: str | None = None
    execution_mode: str | None = None
    #: Redrive epoch (0 on a first run) — the attempt discriminator the step
    #: rows are keyed by. NOT the in-state SFN retry counter; see
    #: :attr:`retry_count` for that.
    attempt: int | None = None
    #: In-state SFN retry counter (``$$.State.RetryCount``), 0 on first try.
    retry_count: int | None = None
    #: CloudWatch log group + stream this invocation writes to. Reported on
    #: START so a RUNNING step's logs are reachable before it completes.
    log_group: str | None = None
    log_stream: str | None = None
    lambda_request_id: str | None = None
    #: Additive open-content field: asset inputs resolved for this run
    #: (``CONSUMED`` edge inputs) as ``[{kind, id, purpose?}]``.
    consumed: list[dict[str, Any]] | None = None
    source: str = field(default=LINEAGE_EVENT_SOURCE, init=False)
    detail_type: str = field(default="NodeRunStarted", init=False)

    def to_detail(self) -> dict[str, Any]:
        """Serialise the EventBridge ``detail`` block."""
        detail: dict[str, Any] = {
            "tenant_id": self.tenant_id,
            "node_run_id": self.node_run_id,
            "node_instance_id": self.node_instance_id,
            "pipeline_run_id": self.pipeline_run_id,
            "node_id": self.node_id,
            "node_version": self.node_version,
            "pipeline": self.pipeline.to_dict(),
            "started_at": self.started_at,
        }
        if self.correlation_id:
            detail["correlation_id"] = self.correlation_id
        _put_optional(
            detail,
            step_name=self.step_name,
            iteration_key=self.iteration_key,
            parent_node_run_id=self.parent_node_run_id,
            execution_mode=self.execution_mode,
            attempt=self.attempt,
            retry_count=self.retry_count,
            log_group=self.log_group,
            log_stream=self.log_stream,
            lambda_request_id=self.lambda_request_id,
            consumed=self.consumed,
        )
        return detail

    def to_envelope(self) -> dict[str, Any]:
        """Serialise the full ``{detail-type, source, detail}`` envelope."""
        return {
            "detail-type": self.detail_type,
            "source": self.source,
            "detail": self.to_detail(),
        }


@dataclass
class NodeRunCompleted:
    """Emitted when a middleware-wrapped node invocation finishes.

    Conforms to ``contracts/events/node-run-completed.schema.json``.
    ``status`` is one of ``succeeded | failed | reused``; when
    ``failed``, ``error`` carries a structured node error whose ``code``
    is one of the six canonical contract classes.
    """

    tenant_id: str
    node_run_id: str
    node_instance_id: str
    pipeline_run_id: str
    node_id: str
    node_version: str
    pipeline: PipelineIdentity
    status: str
    completed_at: str
    started_at: str | None = None
    correlation_id: str = ""
    error: dict[str, Any] | None = None
    generated: list[dict[str, Any]] | None = None
    consumed: list[dict[str, Any]] | None = None
    #: The SFN state name this run executes (``$$.State.Name``) — see
    #: :class:`NodeRunStarted`.
    step_name: str | None = None
    iteration_key: str | None = None
    parent_node_run_id: str | None = None
    #: Redrive epoch (0 on a first run) — the step-row attempt discriminator.
    attempt: int | None = None
    #: In-state SFN retry counter (``$$.State.RetryCount``), 0 on first try.
    retry_count: int | None = None
    #: CloudWatch coordinates for this invocation — see :class:`NodeRunStarted`.
    log_group: str | None = None
    log_stream: str | None = None
    lambda_request_id: str | None = None
    #: Documents this run persisted, keyed by role (``input`` / ``output`` /
    #: ``metadata`` / ``config`` / ``error``) → ``s3://`` URI. Only roles that
    #: were actually written appear, so a consumer never probes for absent keys.
    document_uris: dict[str, str] | None = None
    #: Output artifacts as ``{name, role, s3_uri, content_type?, size_bytes?}``.
    artifacts: list[dict[str, Any]] | None = None
    #: Billable units this run consumed, as
    #: ``{service, unit, quantity, source, resource?}``. UNITS, not dollars —
    #: units are facts that belong on an immutable row, while prices are policy
    #: that changes and is priced on the read path against a versioned book.
    metered_units: list[dict[str, Any]] | None = None
    #: Prompt/model attribution: ``{prompt_id, prompt_version?, prompt_alias?,
    #: provider_id?, model_id?, enforcement_mode?}`` per Models Service call.
    model_invocations: list[dict[str, Any]] | None = None
    #: Integrations whose credential this run read: ``{field, integration_id,
    #: version_id}``. Identifiers only — which key, and which version of it, a run
    #: used; never a value.
    integrations_used: list[dict[str, Any]] | None = None
    duration_ms: int | None = None
    reused: bool | None = None
    replay_decision: str | None = None
    side_effects_suppression_recommended: bool | None = None
    outputs_digest: str | None = None
    # Provenance of a reused completion:
    # the original producing run. Additive; absent for executed steps.
    reused_from_execution_id: str | None = None
    reused_from_node_run_id: str | None = None
    reused_from_step_manifest_uri: str | None = None
    #: Exact-timestamp policy. ``step_effects_recorded_at`` is
    #: the precise UTC moment the middleware recorded this run's step effects
    #: (documents, artifacts, metered units); ``reused_at`` is the precise
    #: moment a reuse decision was taken (reused completions only). These are
    #: ``middleware_recorded`` provenance — the durable alternative to a
    #: stream-approximate reconstruction, which is an alarmed defect.
    step_effects_recorded_at: str | None = None
    reused_at: str | None = None
    #: Chunk-first Map identity — present only on the
    #: map-items PREPARE completion; the step-I/O consumer persists these
    #: onto the map step row (the enrichment source).
    map_run_id: str | None = None
    map_manifest_uri: str | None = None
    chunk_count: int | None = None
    #: Pipeline-state writes this run made (``ctx.state``), at most 20 entries of
    #: ``{scope, name, group, revision, size_bytes, overflow}``, then
    #: ``state_writes_truncated``. Values are never copied into events.
    state_writes: list[dict[str, Any]] | None = None
    state_writes_truncated: bool | None = None
    source: str = field(default=LINEAGE_EVENT_SOURCE, init=False)
    detail_type: str = field(default="NodeRunCompleted", init=False)

    def to_detail(self) -> dict[str, Any]:
        """Serialise the EventBridge ``detail`` block."""
        detail: dict[str, Any] = {
            "tenant_id": self.tenant_id,
            "node_run_id": self.node_run_id,
            "node_instance_id": self.node_instance_id,
            "pipeline_run_id": self.pipeline_run_id,
            "node_id": self.node_id,
            "node_version": self.node_version,
            "pipeline": self.pipeline.to_dict(),
            "status": self.status,
            "completed_at": self.completed_at,
        }
        if self.correlation_id:
            detail["correlation_id"] = self.correlation_id
        _put_optional(
            detail,
            started_at=self.started_at,
            error=self.error,
            generated=self.generated,
            consumed=self.consumed,
            step_name=self.step_name,
            iteration_key=self.iteration_key,
            parent_node_run_id=self.parent_node_run_id,
            attempt=self.attempt,
            retry_count=self.retry_count,
            log_group=self.log_group,
            log_stream=self.log_stream,
            lambda_request_id=self.lambda_request_id,
            document_uris=self.document_uris or None,
            artifacts=self.artifacts or None,
            metered_units=self.metered_units or None,
            model_invocations=self.model_invocations or None,
            integrations_used=self.integrations_used or None,
            duration_ms=self.duration_ms,
            reused=self.reused,
            replay_decision=self.replay_decision,
            side_effects_suppression_recommended=self.side_effects_suppression_recommended,
            outputs_digest=self.outputs_digest,
            reused_from_execution_id=self.reused_from_execution_id,
            reused_from_node_run_id=self.reused_from_node_run_id,
            reused_from_step_manifest_uri=self.reused_from_step_manifest_uri,
            step_effects_recorded_at=self.step_effects_recorded_at,
            reused_at=self.reused_at,
            map_run_id=self.map_run_id,
            map_manifest_uri=self.map_manifest_uri,
            chunk_count=self.chunk_count,
            state_writes=self.state_writes or None,
            state_writes_truncated=self.state_writes_truncated or None,
        )
        return detail

    def to_envelope(self) -> dict[str, Any]:
        """Serialise the full ``{detail-type, source, detail}`` envelope."""
        return {
            "detail-type": self.detail_type,
            "source": self.source,
            "detail": self.to_detail(),
        }


def _v2_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """A classic entry as an EventsV2 entry: no bus name, plus group and dedup keys.

    Group: the pipeline run (``pipeline_run_id``, else ``execution_id``) within the
    tenant — the unit whose NodeRun order matters. Dedup:
    ``sha256(source|detail_type|node_run_id or event_id)``, so a retry of the same
    publish is suppressed while a different event of the same run is not.
    """
    detail = json.loads(entry.get("Detail") or "{}")
    tenant = str(detail.get("tenant_id") or "_")
    run = detail.get("pipeline_run_id") or detail.get("execution_id")
    unit = detail.get("node_run_id") or detail.get("event_id") or entry.get("Detail", "")
    source, detail_type = str(entry["Source"]), str(entry["DetailType"])
    group = f"{tenant}:pipeline_run:{run}" if run else f"{tenant}:event:{unit}"
    if len(group) > 128:
        group = f"{tenant[:40]}:pipeline_run:h:{hashlib.sha256(group.encode()).hexdigest()[:40]}"
    return {
        "Source": source,
        "DetailType": detail_type,
        "Detail": entry["Detail"],
        "SystemMetadata": {
            "EventGroupId": group,
            "DeduplicationId": hashlib.sha256(
                f"{source}|{detail_type}|{unit}".encode()
            ).hexdigest(),
        },
    }


class EventPublisher:
    """Thin wrapper over the EventBridge ``put_events`` API.

    **EventsV2.** When ``EVENT_BUS_ARN`` (or ``event_bus_arn``) names an EventsV2 bus
    and no classic client is injected, entries go there through the ``eventbridgev2``
    client. Each carries an ``EventGroupId`` — the pipeline run, so one run's
    NodeRun lifecycle reaches a FIFO subscriber in order — and a ``DeduplicationId``
    binding source, detail type and the node run, so a retried publish is suppressed
    by the bus rather than duplicated. ``DEDUPLICATED`` counts as accepted. The
    retry/raise contract is the same on both transports.

    Args:
        event_bus_name: Name of the EventBridge bus to publish onto.
        correlation_id: Correlation id stamped onto every detail
            payload.
        source: ``source`` attribute used on every ``put_events`` entry.
        events_client: Optional injected ``boto3`` EventBridge client
            for tests.  When ``None``, a lazy client is created on
            first use. Injecting one selects the classic transport.
        event_bus_arn: EventsV2 bus ARN; defaults to ``EVENT_BUS_ARN``.
        events_v2_client: Optional injected ``eventbridgev2`` client for tests.
    """

    def __init__(
        self,
        *,
        event_bus_name: str,
        correlation_id: str,
        source: str = "media-lake.nodes",
        events_client: Any = None,
        event_bus_arn: str | None = None,
        events_v2_client: Any = None,
    ) -> None:
        self.event_bus_name = event_bus_name
        self.correlation_id = correlation_id
        self.source = source
        self._events_client = events_client
        arn = event_bus_arn if event_bus_arn is not None else os.environ.get("EVENT_BUS_ARN", "")
        self.event_bus_arn = (
            arn if ":event-busv2/" in arn and (events_client is None or events_v2_client) else ""
        )
        self._events_v2_client = events_v2_client

    @property
    def v2_client(self) -> Any:
        """Return the injected EventsV2 client or a lazy ``boto3`` one."""
        if self._events_v2_client is None:
            import boto3

            self._events_v2_client = boto3.client("eventbridgev2")
        return self._events_v2_client

    @property
    def client(self) -> Any:
        """Return the injected EventBridge client or a lazy ``boto3`` one."""
        if self._events_client is None:
            import boto3

            self._events_client = boto3.client("events")
        return self._events_client

    def publish(self, detail_type: str, detail: dict[str, Any]) -> None:
        """Publish a single event to the configured bus.

        ``detail["correlation_id"]`` is populated with the instance's
        ``correlation_id`` when absent; existing values are preserved.

        Args:
            detail_type: The EventBridge ``DetailType`` attribute.
            detail: JSON-serialisable payload for the event detail.
                The middleware stamps the correlation id into this
                dict (without mutating the caller's copy).
        """
        stamped: dict[str, Any] = dict(detail)
        stamped.setdefault("correlation_id", self.correlation_id)
        # A credential this invocation holds never leaves in an event.
        stamped = redaction.redact(stamped)
        entry = {
            "Source": self.source,
            "DetailType": detail_type,
            "Detail": json.dumps(stamped, default=str),
            "EventBusName": self.event_bus_name,
        }
        self._put_entry_checked(entry)

    def publish_lineage(self, event: NodeRunStarted | NodeRunCompleted) -> None:
        """Publish a NodeRun lineage event with its contract-pinned source.

        Unlike :meth:`publish`, the ``Source`` comes from the event
        itself (``media-lake.pipelines`` per the contract schemas), not
        the publisher default.
        """
        detail = event.to_detail()
        detail.setdefault("correlation_id", self.correlation_id)
        # Error messages travel in this event; a credential never does.
        detail = redaction.redact(detail)
        entry = {
            "Source": event.source,
            "DetailType": event.detail_type,
            "Detail": json.dumps(detail, default=str),
            "EventBusName": self.event_bus_name,
        }
        self._put_entry_checked(entry)

    def _put_entry_checked(self, entry: dict[str, Any]) -> None:
        """Put one entry, retrying a rejection or transport error with jitter.

        Mirrors the Java and Rust middlewares, which already inspect
        ``FailedEntryCount``. A non-dict response (a test stub) is treated as
        accepted; only a real verdict can fail the publish. Raises
        :class:`LineagePublishError` once the attempts are exhausted.
        """
        last_error: str | None = None
        last_code: str | None = None
        for attempt in range(1, LINEAGE_PUBLISH_ATTEMPTS + 1):
            try:
                if self.event_bus_arn:
                    response = self.v2_client.put_events(
                        EventBusArn=self.event_bus_arn, Entries=[_v2_entry(entry)]
                    )
                else:
                    response = self.client.put_events(Entries=[entry])
            except Exception as exc:
                last_error, last_code = repr(exc), type(exc).__name__
            else:
                if not isinstance(response, dict):
                    return
                failed = next(iter(response.get("Entries") or []), {}) or {}
                if self.event_bus_arn:
                    # V2: a verdict per entry; DEDUPLICATED is a success.
                    if not failed.get("ErrorCode"):
                        return
                elif int(response.get("FailedEntryCount") or 0) == 0:
                    return
                last_code = failed.get("ErrorCode")
                last_error = failed.get("ErrorMessage") or "entry rejected"
            if attempt < LINEAGE_PUBLISH_ATTEMPTS:
                logger.warning(
                    "Lineage publish attempt %d/%d failed (%s: %s); retrying",
                    attempt,
                    LINEAGE_PUBLISH_ATTEMPTS,
                    last_code,
                    last_error,
                )
                time.sleep(
                    _LINEAGE_RETRY_BASE_SECONDS * (2 ** (attempt - 1)) * random.uniform(0.5, 1.5)
                )
        raise LineagePublishError(
            f"{entry.get('DetailType')} not accepted by EventBridge after "
            f"{LINEAGE_PUBLISH_ATTEMPTS} attempts ({last_code}: {last_error})",
            error_code=last_code,
        )
