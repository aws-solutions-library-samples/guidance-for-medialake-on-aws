"""The baseline deploy custom resource of one family (design 7.4, 7.9).

Its properties carry a fingerprint of the family's baseline file, so it re-runs whenever the
baseline changes. Each run:

1. creates the ``default`` tenant's row and index if they are absent;
2. applies baseline additions to every live tenant index (``PUT _mapping`` only adds);
3. enqueues a reconcile for every ``CONTENTINDEX`` row.

**Delete is a no-op.** Indexes go with tenant erasure or with the domain.

**It raises on failure**, so a baseline addition that failed fails the deploy instead of
leaving indexes that cannot hold the fields their writers send.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from infra.content_index_baselines import BASELINE_REVISION, baseline_properties

from shared_utilities import content_indexes
from shared_utilities.tenant_index import (
    ContentIndexRow,
    IndexState,
    ReconcileMessage,
    ensure_index,
)

try:  # Lambda runtime: the handler's directory is the import root
    import router
    import wiring
except ModuleNotFoundError:  # tests import the worker as a package
    from workers.content_index_reconcile import router, wiring

__all__ = ["DEFAULT_TENANT", "apply_baseline", "handler", "physical_resource_id"]

logger = Logger()

#: The tenant every deployment has, which is never erased.
DEFAULT_TENANT = os.environ.get("DEFAULT_TENANT_ID") or "default"


def physical_resource_id() -> str:
    return f"{wiring.family().value}-content-index-baseline"


def _is_missing_index(exc: BaseException) -> bool:
    """Whether ``exc`` is ``index_not_found_exception``, matched on the engine's text."""
    text = f"{getattr(exc, 'error', '') or ''} {getattr(exc, 'info', '') or ''} {exc}"
    return "index_not_found_exception" in text


def apply_baseline(*, client: Any | None = None, store: Any | None = None) -> dict[str, Any]:
    """The three steps, in order; the counts for the resource's ``Data``."""
    family = wiring.family()
    search = client or wiring.opensearch()
    rows = store or wiring.row_store(family)
    body = {"properties": baseline_properties(family)}

    created_default = False
    if rows.get(DEFAULT_TENANT) is None:
        rows.put(ContentIndexRow(tenant=DEFAULT_TENANT, state=IndexState.PROVISIONING))
        created_default = True
    outcome = ensure_index(search, family, DEFAULT_TENANT, wiring.index_body_of_record(family))

    tenants = list(rows.tenants())
    applied = 0
    skipped: list[str] = []
    for tenant in tenants:
        # A row can exist without its index (``provisioning``, a capacity refusal). The
        # reconcile enqueued below creates that index from a body that already carries
        # this baseline, so skipping it loses nothing; failing would roll the stack back.
        try:
            with wiring.hold_mapping_token():
                content_indexes.put_mapping(search, family, tenant, body)
        except Exception as exc:
            if not _is_missing_index(exc):
                raise
            skipped.append(tenant)
            continue
        applied += 1

    sent = router.send(
        [
            ReconcileMessage(
                family=family.value,
                tenant=tenant,
                event_id=f"baseline-r{BASELINE_REVISION}",
                trigger="deploy",
            )
            for tenant in tenants
        ]
    )
    result = {
        "baselineRevision": BASELINE_REVISION,
        "defaultRowCreated": created_default,
        "defaultIndex": outcome.outcome.value,
        "baselineApplied": applied,
        "baselineSkippedNoIndex": len(skipped),
        "reconcilesEnqueued": sent,
    }
    logger.info("Applied a content index baseline", extra={"family": family.value, **result})
    return result


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    """CDK Provider ``on_event`` handler. Delete is a no-op."""
    if event.get("RequestType", "") == "Delete":
        logger.info("Delete is a no-op; indexes go with tenant erasure or with the domain")
        return {"PhysicalResourceId": physical_resource_id()}
    return {"PhysicalResourceId": physical_resource_id(), "Data": apply_baseline()}
