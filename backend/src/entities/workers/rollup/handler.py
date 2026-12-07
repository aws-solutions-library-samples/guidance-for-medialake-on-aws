"""Rollup worker — project an identity lane into per-entity aggregates.

Triggered by committed writes to the identity lane and by entity merges. Writes
the per-run contribution, then re-folds the affected aggregates from the ledger.

**It never trusts the event payload.** Segment events are identifiers-only by
design, so the worker re-reads the named lane through the Asset Service API. That
is not a workaround — it is what makes duplicate and out-of-order delivery
harmless, because every invocation derives its answer from current state rather
than from the message that woke it.

Failure handling is deliberately blunt: anything that cannot be read raises, the
SQS record is reported as a batch item failure, and the aggregate keeps its
previous value. The alternative — folding a partial read — would overwrite a
correct total with a smaller one, and nothing downstream could tell.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext

try:  # Lambda runtime: the handler's directory is the import root
    import logic
    import segments_client
except ModuleNotFoundError:  # tests import as a package
    from workers.rollup import logic, segments_client

from infra.identity_repository import (
    IdentityRepository,
    StaleAggregateError,
)

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)
_repository = IdentityRepository()

#: A concurrent worker folding the same aggregate wins the conditional write and
#: this one re-reads. Bounded because the contention window is one round trip: a
#: third attempt means something other than contention is wrong, and retrying
#: forever inside a Lambda invocation burns the SQS visibility timeout instead of
#: surfacing the problem.
_MAX_FOLD_ATTEMPTS = 3


def _fold(tenant_id: str, entity_id: str, dimension_type: str, dimension_id: str) -> dict[str, Any]:
    """Re-fold one aggregate from the ledger, retrying a lost conditional write."""
    for attempt in range(1, _MAX_FOLD_ATTEMPTS + 1):
        contributions = _repository.list_contributions(
            tenant_id, entity_id, dimension_type, dimension_id
        )
        existing = _repository.get_aggregate(tenant_id, entity_id, dimension_type, dimension_id)
        expected = str(existing.get("contributions_hash")) if existing else None
        try:
            return _repository.write_aggregate(
                tenant_id,
                entity_id,
                dimension_type=dimension_type,
                dimension_id=dimension_id,
                contributions=contributions,
                expected_hash=expected,
            )
        except StaleAggregateError:
            if attempt == _MAX_FOLD_ATTEMPTS:
                raise
            logger.info(
                "Aggregate folded concurrently; re-reading the ledger",
                extra={"entity_id": entity_id, "dimension": dimension_type, "attempt": attempt},
            )
    raise AssertionError("unreachable")  # pragma: no cover


def process_segment_commit(tenant_id: str, detail: dict[str, Any]) -> None:
    """Aggregate one committed identity-lane version."""
    asset_id = str(detail.get("asset_id") or "")
    namespace = str(detail.get("namespace") or "")
    run_id = str(detail.get("created_by_run_id") or detail.get("run_id") or "")
    lane_version = int(detail.get("meta_version") or 0)
    if not asset_id:
        raise ValueError("segment event carries no asset_id")
    if not run_id:
        # Without a run id there is no ledger key, so a rerun could not replace
        # this contribution and would double it. Refusing is the safe answer: a
        # hand-written lane has no run to attribute anyway.
        logger.warning(
            "Segment commit has no run id; skipping rollup",
            extra={"asset_id": asset_id, "namespace": namespace},
        )
        return

    rows = segments_client.fetch_segment_rows(tenant_id, asset_id, namespace)
    appearances = logic.extract_appearances(rows)
    now = utc_iso()
    per_person = logic.summarize_by_person(appearances, fallback_timestamp=now)

    metrics.add_metric(name="RollupLaneRows", unit=MetricUnit.Count, value=len(rows))
    metrics.add_metric(name="RollupIdentities", unit=MetricUnit.Count, value=len(per_person))

    # Identities that USED to contribute to this asset and no longer do — because
    # the lane was rewritten with a different cast, or because erasure redacted
    # them. Their contribution has to be removed or their totals keep screen time
    # from a version that no longer exists.
    previously = {
        str(row.get("entity_id"))
        for row in _repository.list_asset_rollups(tenant_id, asset_id)
        if row.get("entity_id")
    }

    for entity_id, summary in per_person.items():
        existing = _repository.list_contributions(
            tenant_id, entity_id, logic.DIMENSION_ASSET, asset_id
        )
        for dimension_type, dimension_id in (
            (logic.DIMENSION_ASSET, asset_id),
            (logic.DIMENSION_TENANT, tenant_id),
        ):
            scoped = (
                existing
                if dimension_type == logic.DIMENSION_ASSET
                else _repository.list_contributions(
                    tenant_id, entity_id, logic.DIMENSION_TENANT, tenant_id
                )
            )
            _repository.replace_contribution(
                tenant_id,
                entity_id,
                dimension_type=dimension_type,
                dimension_id=dimension_id,
                run_id=run_id,
                asset_id=asset_id,
                segment_namespace_version=lane_version,
                appearance_count=summary["appearance_count"],
                screen_time_ms=summary["screen_time_ms"],
                first_seen_at=summary["first_seen_at"] or now,
                last_seen_at=summary["last_seen_at"] or now,
                superseded_run_ids=logic.superseded_run_ids(
                    scoped, asset_id=asset_id, run_id=run_id
                ),
            )
            _fold(tenant_id, entity_id, dimension_type, dimension_id)

        _repository.put_asset_rollup(
            tenant_id,
            asset_id=asset_id,
            entity_id=entity_id,
            appearance_count=summary["appearance_count"],
            screen_time_ms=summary["screen_time_ms"],
            first_seen_at=summary["first_seen_at"] or now,
            last_seen_at=summary["last_seen_at"] or now,
        )

    for entity_id in previously - set(per_person):
        logger.info(
            "Identity no longer appears in this asset; withdrawing its contribution",
            extra={"asset_id": asset_id, "entity_id": entity_id},
        )
        _withdraw(tenant_id, entity_id, asset_id)


def _withdraw(tenant_id: str, entity_id: str, asset_id: str) -> None:
    """Remove an identity's contribution for one asset and re-fold.

    Written as "replace with nothing" rather than as a delete path of its own: the
    same transaction that would have written a contribution deletes the superseded
    runs, so passing an empty summary drops the asset's rows and the fold then
    recomputes the tenant total without them.
    """
    for dimension_type, dimension_id in (
        (logic.DIMENSION_ASSET, asset_id),
        (logic.DIMENSION_TENANT, tenant_id),
    ):
        rows = _repository.list_contributions(tenant_id, entity_id, dimension_type, dimension_id)
        stale = [
            str(row.get("run_id"))
            for row in rows
            if str(row.get("asset_id") or "") == asset_id and row.get("run_id")
        ]
        if not stale:
            continue
        _repository.replace_contribution(
            tenant_id,
            entity_id,
            dimension_type=dimension_type,
            dimension_id=dimension_id,
            # A tombstone run id keyed to the asset: the write is a transaction that
            # must contain a Put, and a zero-valued contribution folds to nothing
            # while leaving a visible record that the withdrawal happened.
            run_id=f"withdrawn:{asset_id}",
            asset_id=asset_id,
            segment_namespace_version=0,
            appearance_count=0,
            screen_time_ms=0,
            first_seen_at=utc_iso(),
            last_seen_at=utc_iso(),
            superseded_run_ids=stale,
        )
        _fold(tenant_id, entity_id, dimension_type, dimension_id)
    _repository.put_asset_rollup(
        tenant_id,
        asset_id=asset_id,
        entity_id=entity_id,
        appearance_count=0,
        screen_time_ms=0,
        first_seen_at=utc_iso(),
        last_seen_at=utc_iso(),
    )


def process_entity_merged(tenant_id: str, detail: dict[str, Any]) -> None:
    """Re-parent the loser's ledger rows onto the survivor and re-fold both.

    Only possible because the ledger exists. With aggregates alone there would be
    two totals and no way to combine them without either double-counting the
    overlap or discarding one — the rows are what make the arithmetic recoverable.
    """
    loser = str(detail.get("merged_entity_id") or "")
    winner = str(detail.get("canonical_entity_id") or "")
    if not (loser and winner):
        raise ValueError("EntityMerged carries no merged/canonical entity id")

    moved = _repository.reparent_contributions(
        tenant_id, loser_entity_id=loser, winner_entity_id=winner
    )
    logger.info(
        "Re-parented rollup contributions after a merge",
        extra={"loser": loser, "winner": winner, "rows": moved},
    )
    metrics.add_metric(name="RollupContributionsReparented", unit=MetricUnit.Count, value=moved)

    # Re-fold every aggregate on both sides. The loser's aggregates are re-folded
    # from an emptied ledger so they read zero rather than lingering with the old
    # total — the row survives (an id ever handed out still resolves) and it must
    # not keep claiming screen time that now belongs to the survivor.
    for entity_id in (winner, loser):
        for aggregate in _repository.list_aggregates(tenant_id, entity_id):
            dimension_type = str(aggregate.get("dimension_type") or "")
            dimension_id = str(aggregate.get("dimension_id") or "")
            if dimension_type and dimension_id:
                _fold(tenant_id, entity_id, dimension_type, dimension_id)


def process_event(event_id: str, tenant_id: str, detail_type: str, detail: dict[str, Any]) -> None:
    if detail_type == "EntityMerged":
        process_entity_merged(tenant_id, detail)
        return
    if not logic.should_process(detail):
        return
    logger.info(
        "Aggregating identity lane",
        extra={
            "event_id": event_id,
            "asset_id": detail.get("asset_id"),
            "namespace": detail.get("namespace"),
        },
    )
    process_segment_commit(tenant_id, detail)


def record_handler(record: SQSRecord) -> None:
    envelope = json.loads(record.body)
    detail = envelope.get("detail") or {}
    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError(f"Missing tenant identifier in event {envelope.get('id')}")
    process_event(envelope.get("id", ""), tenant_id, envelope.get("detail-type", ""), detail)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler — SQS batch, partial failures reported per record."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
