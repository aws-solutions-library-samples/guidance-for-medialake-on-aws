"""Trash purge: the sweeper, the job resumer and Empty trash.

Every path claims an entity the same way (``EntityRepository.claim_purge``: ``CORE``
to ``purging`` plus the job/tombstone row, one transaction) and runs the same saga
(``handler.purge_identity``). Jobs are durable, so a worker that stops mid-purge is
resumed by :func:`resume` once its lease runs out; that resumer runs whether or not
automatic purge is enabled.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.activity import ActivityContext
from infra.identity_repository import (
    PURGE_REASON_EMPTY_TRASH,
    PURGE_REASON_PERMANENT_DELETE,
    PURGE_REASON_TRASH_EXPIRED,
    IdentityRepository,
)
from infra.repositories import EntityRepository

logger = Logger(child=True)

_entities = EntityRepository()
_identity = IdentityRepository()

#: Claims per sweep run, so one run stays well inside the Lambda timeout.
SWEEP_BATCH = int(os.environ.get("ENTITY_PURGE_SWEEP_BATCH") or 200)

#: Stop starting purges when less than this much time is left.
_RESERVE_MS = 120_000

SYSTEM_ACTOR = {"type": "system", "id": "trash-sweeper"}


def _now_sk(now: datetime) -> str:
    """An upper bound for ``{purgeAt}#{entityId}`` sort keys due at *now*."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ") + "#~"


def claim(tenant_id: str, entity_id: str, *, reason: str, requested_by: dict[str, str]) -> bool:
    """Claim one Trash entry for purge. ``False`` if restored, gone or already claimed."""
    return _entities.claim_purge(
        tenant_id,
        entity_id,
        ctx=ActivityContext.system("purge-worker"),
        job=_identity.purge_job_item(
            tenant_id, entity_id, reason=reason, requested_by=requested_by
        ),
        from_trash=True,
    )


def sweep(*, now: datetime | None = None) -> dict[str, int]:
    """Claim every Trash entry whose ``purgeAt`` has passed, across tenants.

    Returns counts, including ``oldest_overdue_seconds`` (the overdue alarm's metric):
    how late the oldest due entry is at the start of this run.
    """
    now = now or datetime.now(UTC)
    counts = {"tenants": 0, "claimed": 0, "skipped": 0, "oldest_overdue_seconds": 0}
    budget = SWEEP_BATCH
    for tenant_id in _entities.trash_tenants():
        counts["tenants"] += 1
        due = _entities.list_trash(tenant_id, limit=budget, until=_now_sk(now))
        if due:
            purge_at = datetime.fromisoformat(due[0].split("#", 1)[0].replace("Z", "+00:00"))
            counts["oldest_overdue_seconds"] = max(
                counts["oldest_overdue_seconds"], int((now - purge_at).total_seconds())
            )
        for sort_key in due:
            entity_id = sort_key.split("#", 1)[1]
            if claim(
                tenant_id, entity_id, reason=PURGE_REASON_TRASH_EXPIRED, requested_by=SYSTEM_ACTOR
            ):
                counts["claimed"] += 1
            else:
                counts["skipped"] += 1
            budget -= 1
        if budget <= 0:
            break
    return counts


def resume(
    run: Callable[[str, str], Any], *, remaining_ms: Callable[[], int], now: float | None = None
) -> dict[str, int]:
    """Run due jobs (new claims and stalled ones) until time runs short."""
    counts = {"started": 0, "completed": 0, "failed": 0}
    for tenant_id, entity_id in _identity.due_purge_jobs(now=now):
        if remaining_ms() < _RESERVE_MS:
            break
        counts["started"] += 1
        try:
            record = run(tenant_id, entity_id)
        except Exception:  # noqa: BLE001 - one job's failure must not stop the others
            counts["failed"] += 1
            logger.exception(
                "purge job failed; it resumes after its lease", extra={"entity_id": entity_id}
            )
            continue
        if (record or {}).get("status") == "completed":
            counts["completed"] += 1
    return counts


def empty_trash(
    tenant_id: str, *, until: str, requested_by: dict[str, str], limit: int = 1000
) -> dict[str, int]:
    """Claim every Trash entry up to *until* (the previewed cutoff). Restored ones are skipped."""
    counts = {"claimed": 0, "skipped": 0}
    after: str | None = None
    while counts["claimed"] + counts["skipped"] < limit:
        page = _entities.list_trash(tenant_id, limit=100, after=after, until=until)
        if not page:
            break
        for sort_key in page:
            ok = claim(
                tenant_id,
                sort_key.split("#", 1)[1],
                reason=PURGE_REASON_EMPTY_TRASH,
                requested_by=requested_by,
            )
            counts["claimed" if ok else "skipped"] += 1
        after = page[-1]
    return counts


def permanent_delete(tenant_id: str, entity_id: str, *, requested_by: dict[str, str]) -> bool:
    return claim(
        tenant_id, entity_id, reason=PURGE_REASON_PERMANENT_DELETE, requested_by=requested_by
    )
