"""Lane Maintenance Worker — the SQS backstops of the chunk-keyed segment lane.

Consumes ``infra.lane_maintenance`` messages (live-source-read-efficiency, design
§"Split commits" and):

* ``finish_split_commit`` — a write larger than one transaction was staged and the
  request that staged it may have died mid-apply. ``LaneRepository.finish_split_commit``
  resumes from the version's ``applied`` list, or finds it already ``production`` (the
  usual case) and does nothing. When the worker is the one that completes it, it owes
  what the request would have done next: the chunk summaries and the ``written``
  event, so search and the lineage projector learn of the version.
* ``sweep_purged_lanes`` — the second pass over an asset's purged lanes, 15 minutes
  after the first, deleting any chunk a straggling writer put back between the purge
  mark and the delete.

Every message is idempotent; a failure is reported per item so SQS redelivers only
that message.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import make_metadata_event
from domain.lane_time import chunk_start_ms, ns_to_ms
from infra.lane_maintenance import FINISH_SPLIT_COMMIT, SWEEP_PURGED_LANES, enqueue_split_finish
from infra.lane_repository import LaneRepository, SplitCommitRef
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


#: How long to wait before looking again at a version that is not done.
_RECHECK_SECONDS = 300


def _retention_ms(core: dict | None) -> int | None:
    seconds = (core or {}).get("analysis_retention_seconds")
    return None if seconds in (None, "", 0) else int(seconds) * 1000


def _finish(body: dict[str, Any]) -> str:
    tenant_id, asset_id = str(body["tenantId"]), str(body["assetId"])
    namespace, version = str(body["namespace"]), int(body["version"])
    before = _lanes.get_version(tenant_id, asset_id, namespace, version)
    try:
        outcome = _lanes.finish_split_commit(tenant_id, asset_id, namespace, version, now=utc_iso())
    except Exception:
        # The resume itself broke. Look again later rather than leave it to SQS's retry
        # count: the stale limit, not a redelivery budget, decides when it is given up on.
        logger.exception("split commit resume failed", extra={"version": version})
        outcome = "staging"
    if outcome == "staging":
        if enqueue_split_finish(
            SplitCommitRef(tenant_id, asset_id, namespace, version),
            delay_seconds=_RECHECK_SECONDS,
        ):
            return outcome
        raise RuntimeError("split commit is not finished and no queue is configured to retry")
    if outcome == "failed":
        metrics.add_metric(name="SplitCommitsStale", unit=MetricUnit.Count, value=1)
        logger.warning(
            "stale split commit rolled back",
            extra={"asset_id": asset_id, "namespace": namespace, "version": version},
        )
        return outcome
    if outcome == "production" and (before or {}).get("outcome") == "applying":
        # This worker completed it, so the request did not: do what it would have done.
        record = _lanes.get_version(tenant_id, asset_id, namespace, version) or {}
        state = _lanes.get_state(tenant_id, asset_id, namespace)
        core = _repository.find_meta_core(tenant_id, asset_id)
        chunks = [int(c) for c in record.get("span") or []]
        _lanes.after_production_change(
            tenant_id, asset_id, namespace, chunks, retention_ms=_retention_ms(core)
        )
        origin_ms = 0 if state is None or state.origin_ns is None else ns_to_ms(state.origin_ns)
        rng = record.get("range")
        author = record.get("author") or {}
        # the lane's author is {id, type}: a workflow's id IS its run id (route `_author`)
        run_id = author.get("id") if author.get("type") == "workflow" else None
        publish_event(
            make_metadata_event(
                "written",
                {
                    "tenant_id": tenant_id,
                    "scope": "asset",
                    "grain": "segment",
                    "resource_id": namespace,
                    "asset_id": asset_id,
                    "namespace": namespace,
                    "meta_version": version,
                    "alias": "production",
                    "segment_count": int(record.get("segment_count") or 0),
                    "created_by_run_id": run_id or None,
                    "created_by": None if run_id else author.get("id"),
                    "created_by_type": author.get("type"),
                    "provenance": record.get("provenance") or None,
                    "ranges": (
                        None
                        if not rng
                        else [
                            {"from_ms": int(rng[0]) - origin_ms, "to_ms": int(rng[1]) - origin_ms}
                        ]
                    ),
                    "at": utc_iso(),
                },
            )
        )
        metrics.add_metric(name="SplitCommitsFinished", unit=MetricUnit.Count, value=1)
        logger.info(
            "split commit finished by the worker",
            extra={
                "asset_id": asset_id,
                "namespace": namespace,
                "version": version,
                "chunks": len(chunks),
                "first_chunk_ms": (
                    chunk_start_ms(chunks[0], state.chunk_ms)
                    if chunks and state and state.chunk_ms
                    else None
                ),
            },
        )
    elif outcome == "conflicted":
        metrics.add_metric(name="SplitCommitsConflicted", unit=MetricUnit.Count, value=1)
    return outcome


def _sweep(body: dict[str, Any]) -> int:
    tenant_id, asset_id = str(body["tenantId"]), str(body["assetId"])
    namespaces = [str(ns) for ns in body.get("namespaces") or [] if ns]
    deleted = _lanes.purge_lanes(tenant_id, asset_id, now=utc_iso(), namespaces=namespaces)
    if deleted:
        metrics.add_metric(name="PurgeSweepStragglers", unit=MetricUnit.Count, value=deleted)
        logger.warning(
            "purge sweep deleted chunks written after the first pass",
            extra={"asset_id": asset_id, "lanes": namespaces, "deleted": deleted},
        )
    return deleted


def _process(body: dict[str, Any]) -> None:
    kind = body.get("type")
    if kind == FINISH_SPLIT_COMMIT:
        outcome = _finish(body)
        logger.info(
            "finish_split_commit", extra={"outcome": outcome, "version": body.get("version")}
        )
    elif kind == SWEEP_PURGED_LANES:
        _sweep(body)
    else:
        # Unknown shapes are dropped, not retried: a redelivery would fail the same way.
        logger.warning("unknown lane maintenance message", extra={"type": kind})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            _process(json.loads(record.get("body") or "{}"))
        except Exception:
            logger.exception("lane maintenance message failed", extra={"message_id": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
