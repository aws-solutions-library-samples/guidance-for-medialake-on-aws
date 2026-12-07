"""The scheduled backstop: re-check every published view, everywhere one exists.

Same asset as the event-driven worker, different entry point (``sweep.handler``) — the
hydration sweep's precedent, and for the same reason: the revalidation core, the
repositories and the metric names are already here and already exercised. A sweep with its
own copy would be a second drift plane, and a second place a flag could be computed
differently from the gate.

## What only the sweep can do

The worker is correct and lossy. Events get dropped, a Lambda gets throttled past its
retries, a queue gets purged, and a view whose event went missing keeps a FLAGS row that
says "clean" with a timestamp nobody reads. It is also the only thing that corrects the
worker's one deliberate blind spot — a race with the projections it reads, which can leave
a clean row where a stale binding exists (see ``handler.py``'s ordering note). The AC calls
the backstop out for exactly this, and it is the only mechanism here that is not itself
event-dependent.

Two jobs:

1. **Revalidate every published view** in every partition that holds one.
2. **Verify seed presence** — the hydration-gap detection half. A platform view that
   should exist and does not is a gap the tenant cannot see and cannot fix, so it is
   reported to the ops plane rather than to a tenant surface.

The workflow projection is deliberately NOT reconciled here. An earlier version stamped a
completeness marker from whatever events had accumulated, which was a claim it could not
support; the projection now records deletions as tombstones instead and needs no periodic
promotion. See ``domain/workflow_projection.py``.

## The sweep DISCOVERS its partitions

It scans the entity-views table for ACTIVE rows and sweeps the partitions that have them.
This is the one thing it cannot take from configuration: the AC's backstop is worthless if
it covers only the partitions somebody remembered to list, and its whole purpose is to
find views nothing else is watching. An earlier version took a declared list from the
EventBridge Input and, because the rule declared only ``SYSTEM``, swept exactly zero
tenant views — a backstop that was structurally incapable of backing anything up.

Tenant ENUMERATION is still avoided: the sweep does not ask another domain who the tenants
are (a new cross-domain dependency for a cron job). It asks its own table where the
published views are, which is both authoritative for this question and the only set that
matters — a partition with no ACTIVE row has nothing to re-check.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.view_definitions import SYSTEM_PARTITION_TENANT_ID
from domain.view_drift import TRIGGER_SWEEP
from infra.views_repository import ViewsRepository

try:
    from .revalidate import is_infrastructure_failure, revalidate_view
except ImportError:  # pragma: no cover - exercised only outside the package
    from revalidate import (  # type: ignore[no-redef]
        is_infrastructure_failure,
        revalidate_view,
    )

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: A platform view a deployment declares and the partition does not carry. The ops plane's
#: signal, because a tenant admin can neither see nor create a platform seed.
METRIC_SEED_GAPS = "EntityViewSeedGaps"
#: Views the sweep walked. Its liveness signal, and the reason it is a SUM rather than a
#: sample count: a sample count is 1 whenever the sweep ran at all, including a run that
#: found nothing, so it cannot distinguish a healthy empty deployment from a sweep whose
#: discovery is broken.
METRIC_SWEEP_VIEWS = "EntityViewSweepChecked"
#: Partitions discovered as holding at least one ACTIVE view. Published alongside the view
#: count because zero partitions is the signature of a broken discovery scan, and it looks
#: identical to a healthy brand-new deployment in every other metric.
METRIC_SWEEP_PARTITIONS = "EntityViewSweepPartitions"
#: A sweep that could not complete a job it was asked to do. Emitted so failing OPEN (the
#: seed check reporting no gaps when it could not look, a partition that could not be
#: listed) is visible instead of reading as health.
METRIC_SWEEP_FAILURES = "EntityViewSweepFailures"

_views = ViewsRepository()


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Scheduled entry point. See the module docstring for the two jobs.

    ``context`` is unused — the sweep's work is bounded by how many published views exist
    rather than by remaining time — but the parameter is part of the Lambda contract and
    ``background_middleware`` passes both through.

    Returns a summary rather than ``None`` so a manual invocation is legible and so a test
    has something to assert on besides side effects.
    """
    event = event or {}
    expected_seeds = [str(s) for s in (event.get("expectedSeeds") or []) if s]

    partitions, discovery_failed = _partitions()
    seed_gaps, seed_check_failed = _verify_seeds(expected_seeds)

    checked = 0
    listing_failures = 0
    for partition in partitions:
        partition_checked, failed = _revalidate_partition(partition)
        checked += partition_checked
        listing_failures += failed

    failures = listing_failures + int(discovery_failed) + int(seed_check_failed)
    metrics.add_metric(name=METRIC_SWEEP_VIEWS, unit=MetricUnit.Count, value=checked)
    metrics.add_metric(name=METRIC_SWEEP_PARTITIONS, unit=MetricUnit.Count, value=len(partitions))
    metrics.add_metric(name=METRIC_SEED_GAPS, unit=MetricUnit.Count, value=len(seed_gaps))
    metrics.add_metric(name=METRIC_SWEEP_FAILURES, unit=MetricUnit.Count, value=failures)
    logger.info(
        "Entity-view reconciliation sweep complete",
        extra={
            "partitions": partitions,
            "views_checked": checked,
            "seed_gaps": seed_gaps,
            "failures": failures,
        },
    )
    return {
        "partitions": partitions,
        "viewsChecked": checked,
        "seedGaps": seed_gaps,
        "failures": failures,
    }


def _partitions() -> tuple[list[str], bool]:
    """Every partition holding an ACTIVE view, SYSTEM first. Plus "discovery failed".

    SYSTEM is included unconditionally rather than only when the scan finds it, because
    the platform seeds live there and nobody else will ever ask for them to be checked: no
    tenant admin can see a platform view, so a drifted seed has no other route to anyone's
    attention. Including it also means a failed scan still sweeps something.

    A scan failure returns the flag so the caller can COUNT it. Returning SYSTEM alone
    with no signal would look exactly like a deployment that has no tenant views yet,
    which is the confusion the whole discovery change exists to remove.
    """
    try:
        discovered = _views.list_active_view_partitions()
    except Exception:
        logger.exception("Could not discover partitions holding published views")
        return [SYSTEM_PARTITION_TENANT_ID], True
    ordered = [
        SYSTEM_PARTITION_TENANT_ID,
        *sorted(p for p in discovered if p and p != SYSTEM_PARTITION_TENANT_ID),
    ]
    return ordered, False


def _verify_seeds(expected: list[str]) -> tuple[list[str], bool]:
    """Entity-type ids the deployment declares a platform view for, that have none.

    The hydration-gap detection half of the AC's backstop clause. Remediation is NOT
    attempted here: re-importing a seed is the Templates engine's job and the hydration
    sweep already does it idempotently, so a second mechanism would be a second installer
    identity (the design forbids that) and a second place a seed body could be written from.

    Returns the gaps AND whether the check could be performed. It fails OPEN — an
    unreadable partition reports no gaps rather than reporting every declared seed as
    missing — because the alternative is an ops alarm firing on every declared seed during
    a DynamoDB blip. But failing open silently would make "no gaps" and "could not look"
    the same datapoint, so the second value is counted into
    {@link METRIC_SWEEP_FAILURES} and the two are distinguishable after all.
    """
    if not expected:
        return [], False
    try:
        present = {
            str(row.get("entity_type_id"))
            for row in _views.list_active_views(SYSTEM_PARTITION_TENANT_ID)
        }
    except Exception:
        logger.exception("Seed presence check failed; reporting no gaps rather than false ones")
        return [], True
    return sorted(set(expected) - present), False


def _revalidate_partition(partition_tenant_id: str) -> tuple[int, int]:
    """Re-check every published view in one partition. Returns (checked, failures).

    Failure policy matches the event-driven worker's, via the shared
    ``is_infrastructure_failure``: a document this plane cannot read is isolated so the
    rest of the partition still gets checked, while an infrastructure failure aborts the
    partition rather than logging N identical exceptions as it walks into the same outage
    once per view. The sweep is scheduled, so aborting costs one cadence.
    """
    try:
        rows = _views.list_active_views(partition_tenant_id)
    except Exception:
        logger.exception(
            "Could not list published views; partition skipped",
            extra={"partition": partition_tenant_id},
        )
        return 0, 1

    checked = 0
    failures = 0
    for row in rows:
        try:
            revalidate_view(
                row,
                partition_tenant_id=partition_tenant_id,
                trigger=TRIGGER_SWEEP,
                checked_by=TRIGGER_SWEEP,
                # The sweep has no event, so it cannot tell deprecated from removed and
                # does not pretend to: an absent type row is reported as removed, the
                # weaker of the two claims.
                absent_type_state=None,
            )
            checked += 1
        except Exception as exc:
            failures += 1
            logger.exception(
                "Revalidation failed for one view; its previous flags stand",
                extra={
                    "partition": partition_tenant_id,
                    "entity_type_id": row.get("entity_type_id"),
                },
            )
            if is_infrastructure_failure(exc):
                logger.error(
                    "Infrastructure failure during sweep; abandoning this partition",
                    extra={"partition": partition_tenant_id},
                )
                break
    return checked, failures
