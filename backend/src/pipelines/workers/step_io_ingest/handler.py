"""Node-middleware NodeRun* events → step I/O ingest.

The low-latency I/O path. Consumes node-middleware EventBridge events
(``NodeRunStarted`` / ``NodeRunSucceeded`` / ``NodeRunFailed``) that carry the
step-manifest reference + node identity as first-class fields, and writes ONLY
the I/O attributes of the corresponding step row via an attribute-scoped
``UpdateItem`` (:meth:`ExecutionRepository.write_step_io`).

Disjoint from the SFN-log lifecycle consumer: this writer never sets
``status``/timing, and initializes only the key skeleton, so the two writers
converge on one row without clobbering and a reader tolerates a status-absent
row (renders ``pending``). I/O is by reference only (``step_manifest_uri``);
secrets are never carried inline.

Event detail contract (``source = media-lake.pipelines``):
    {
      "pipelineRunId": "<executionId>",
      "stepName": "<sfn state name>",
      "attempt": 0,
      "nodeRunId": "...", "nodeInstanceId": "...", "nodeVersion": "1.0.0",
      "stepManifestUri": "s3://.../step-manifest.json"
    }
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_NODE_RUN_DETAIL_TYPES = {"NodeRunStarted", "NodeRunSucceeded", "NodeRunFailed"}

# NodeRun completion events — the first one on an execution closes the
# edit-to-first-node-result interval. "Completed" covers a
# possible future canonical alias; Succeeded/Failed are what middleware emits.
_NODE_RUN_COMPLETED_TYPES = {"NodeRunSucceeded", "NodeRunFailed", "NodeRunCompleted"}

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
_repo = None


def _get_execution_repository():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import ExecutionRepository

        _repo = ExecutionRepository(_EXECUTIONS_TABLE)
    return _repo


def parse_node_run_event(detail: dict[str, Any]) -> dict[str, Any] | None:
    """Extract the I/O write payload from a NodeRun* event detail.

    Accepts BOTH detail shapes: the camelCase contract sketched above and the
    snake_case shape the node middleware actually emits
    (``contracts/events/node-run-started.schema.json``: ``tenant_id`` /
    ``node_run_id`` / ``pipeline_run_id`` / ``node_instance_id`` / …).

    Returns a dict with ``tenant_id``/``execution_id``/``step_name`` and the
    I/O attributes, or ``None`` when required identity is missing.

    ``step_name`` is the SFN state name the middleware reads from
    ``$$.State.Name`` (baked into the ASL context block). It should always be
    present: a NodeRun event without it cannot be joined to a step row, so the
    step never receives its node identity or log/document coordinates and every
    per-step query for it silently returns nothing. A missing value is
    therefore treated as a defect and logged as such, not quietly tolerated —
    the NodeRun → execution pointer row is still written so the node-run verification trust
    boundary keeps working.
    """
    tenant_id = detail.get("tenantId") or detail.get("tenant_id")
    execution_id = (
        detail.get("pipelineRunId") or detail.get("pipeline_run_id") or detail.get("executionId")
    )
    step_name = detail.get("stepName") or detail.get("step_name")
    if not (tenant_id and execution_id):
        return None
    return {
        "tenant_id": tenant_id,
        "execution_id": execution_id,
        "step_name": step_name,
        "attempt": int(detail.get("attempt", 0) or 0),
        "node_run_id": detail.get("nodeRunId") or detail.get("node_run_id"),
        "node_instance_id": detail.get("nodeInstanceId") or detail.get("node_instance_id"),
        "node_version": detail.get("nodeVersion") or detail.get("node_version"),
        "node_id": detail.get("nodeId") or detail.get("node_id"),
        # Pipeline identity as the middleware saw it (manifest digest is authoritative).
        "pipeline_identity": (
            detail.get("pipeline") if isinstance(detail.get("pipeline"), dict) else {}
        ),
        "step_manifest_uri": detail.get("stepManifestUri") or detail.get("step_manifest_uri"),
        # Honest reuse labeling — the reuse track emits
        # the SAME event shape flagged reused=true with producing-run
        # provenance; persist it so the timeline API
        # returns it.
        "reused": bool(detail.get("reused")),
        "reused_from_execution_id": (
            detail.get("reused_from_execution_id") or detail.get("reusedFromExecutionId")
        ),
        "reused_from_step_manifest_uri": (
            detail.get("reused_from_step_manifest_uri") or detail.get("reusedFromStepManifestUri")
        ),
        # Exact middleware moments, both wire spellings.
        "step_effects_recorded_at": (
            detail.get("step_effects_recorded_at") or detail.get("stepEffectsRecordedAt")
        ),
        "reused_at": detail.get("reused_at") or detail.get("reusedAt"),
        # Chunk-first Map identity — prepare-completion only.
        "map_run_id": detail.get("map_run_id") or detail.get("mapRunId"),
        "map_manifest_uri": detail.get("map_manifest_uri") or detail.get("mapManifestUri"),
        "chunk_count": _optional_int(detail.get("chunk_count", detail.get("chunkCount"))),
        # Observability coordinates: where this run's logs and documents live.
        # The middleware is the only writer that knows them.
        "log_group": detail.get("logGroup") or detail.get("log_group"),
        "log_stream": detail.get("logStream") or detail.get("log_stream"),
        "lambda_request_id": (detail.get("lambdaRequestId") or detail.get("lambda_request_id")),
        "retry_count": _optional_int(detail.get("retryCount", detail.get("retry_count"))),
        "document_uris": _str_map(detail.get("documentUris") or detail.get("document_uris")),
        "artifacts": _dict_list(detail.get("artifacts")),
        # Metered units for cost attribution — quantities only. The middleware
        # is the only writer that can observe them, and they are never priced
        # here: pricing is versioned read-path policy, not a stored fact.
        "metered_units": _dict_list(detail.get("meteredUnits") or detail.get("metered_units")),
        "model_invocations": _dict_list(
            detail.get("modelInvocations") or detail.get("model_invocations")
        ),
        # Pipeline-state writes the step made (ctx.state): addresses
        # and sizes, never values. The step inspector lists them.
        "state_writes": _dict_list(detail.get("stateWrites") or detail.get("state_writes")),
        "state_writes_truncated": bool(
            detail.get("stateWritesTruncated") or detail.get("state_writes_truncated")
        ),
    }


def _optional_int(value: Any) -> int | None:
    """Coerce to ``int``, or ``None`` when absent/unparseable."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _str_map(value: Any) -> dict[str, str] | None:
    """Coerce an event map to ``{str: str}``, dropping empty values."""
    if not isinstance(value, dict):
        return None
    coerced = {str(k): str(v) for k, v in value.items() if v}
    return coerced or None


def _dict_list(value: Any) -> list[dict[str, Any]] | None:
    """Coerce an event list to a list of dicts, dropping non-dict entries."""
    if not isinstance(value, list):
        return None
    entries = [dict(item) for item in value if isinstance(item, dict)]
    return entries or None


def _pipeline_version_number(value: Any) -> int | None:
    """The pipeline version as a NUMBER, or None when the envelope did not know it.

    The node SDK's envelope carries ``pipelineVersion`` as whatever the runtime had,
    and a runtime that was not told writes the literal ``"unknown"``. The pointer is
    what the scope owners' verification turns into a provenance stamp's
    ``writerRun.pipeline.version`` (an integer in the contract), so anything that is
    not a whole number is recorded as absent — the verifier then falls back to the
    execution record, which does know.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _process_record(record: dict[str, Any]) -> bool:
    """Process one SQS record wrapping a NodeRun* EventBridge event."""
    body = json.loads(record.get("body", "{}"))
    detail_type = body.get("detail-type", "")
    if detail_type not in _NODE_RUN_DETAIL_TYPES and detail_type not in _NODE_RUN_COMPLETED_TYPES:
        return False

    payload = parse_node_run_event(body.get("detail", {}))
    if payload is None:
        logger.warning("NodeRun event missing identity; skipping")
        return False

    repo = _get_execution_repository()

    # NodeRun → execution join row: the scope owners'
    # verification read resolves created_by_run_id == node_run_id through
    # this pointer — written for EVERY NodeRun event, step name or not.
    if payload["node_run_id"]:
        identity = payload.get("pipeline_identity") or {}
        repo.write_node_run_pointer(
            payload["tenant_id"],
            payload["node_run_id"],
            payload["execution_id"],
            node_id=payload.get("node_id"),
            node_version=payload.get("node_version"),
            node_instance_id=payload.get("node_instance_id"),
            step_name=payload.get("step_name"),
            manifest_digest=identity.get("manifestDigest") or identity.get("manifest_digest"),
            pipeline_version=_pipeline_version_number(
                identity.get("pipelineVersion") or identity.get("pipeline_version")
            ),
        )

    if payload["step_name"]:
        repo.write_step_io(
            payload["tenant_id"],
            payload["execution_id"],
            payload["step_name"],
            payload["attempt"],
            node_run_id=payload["node_run_id"],
            node_instance_id=payload["node_instance_id"],
            node_version=payload["node_version"],
            step_manifest_uri=payload["step_manifest_uri"],
            reused=payload["reused"] or None,
            reused_from_execution_id=payload["reused_from_execution_id"],
            reused_from_step_manifest_uri=payload["reused_from_step_manifest_uri"],
            step_effects_recorded_at=payload["step_effects_recorded_at"],
            reused_at=payload["reused_at"],
            map_run_id=payload["map_run_id"],
            map_manifest_uri=payload["map_manifest_uri"],
            chunk_count=payload["chunk_count"],
            log_group=payload["log_group"],
            log_stream=payload["log_stream"],
            lambda_request_id=payload["lambda_request_id"],
            retry_count=payload["retry_count"],
            document_uris=payload["document_uris"],
            artifacts=payload["artifacts"],
            metered_units=payload["metered_units"],
            model_invocations=payload["model_invocations"],
            state_writes=payload["state_writes"],
            state_writes_truncated=payload["state_writes_truncated"] or None,
        )
    else:
        # A NodeRun event with no step name cannot be joined to a step row, so
        # that step will never carry node identity or log/document coordinates
        # and every per-step query for it returns an empty result. This is a
        # defect in the ASL context block (step_name.$ = $$.State.Name), not a
        # normal condition — surface it loudly rather than dropping silently.
        logger.warning(
            "NodeRun event carries no step_name; step row cannot be joined",
            extra={
                "execution_id": payload["execution_id"],
                "node_instance_id": payload["node_instance_id"],
                "node_run_id": payload["node_run_id"],
                "detail_type": detail_type,
            },
        )

    # The FIRST node-run completion on an execution closes
    # the edit-to-first-node-result interval. The repository write is
    # conditional (set-once), so at-least-once delivery and out-of-order
    # events can never move an already-closed baseline.
    if detail_type in _NODE_RUN_COMPLETED_TYPES:
        completed_at = body.get("detail", {}).get("completedAt") or body.get("time") or utc_iso()
        closed = repo.record_first_node_result(
            payload["tenant_id"], payload["execution_id"], completed_at
        )
        if closed:
            logger.info(
                "Interval closed at first node result",
                extra={
                    "execution_id": payload["execution_id"],
                    "first_node_result_at": completed_at,
                },
            )
    return True


def process_records(records: list[dict[str, Any]]) -> int:
    """Process a batch of SQS records; returns the count of I/O writes applied."""
    applied = 0
    for record in records:
        try:
            if _process_record(record):
                applied += 1
        except Exception:  # noqa: BLE001 — one bad record must not fail the batch
            logger.exception("Failed to process NodeRun event")
    return applied


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS entry point — ingest node-middleware NodeRun* I/O events."""
    applied = process_records(event.get("Records", []))
    logger.info("Ingested step I/O events", extra={"applied": applied})
    return {"applied": applied}
