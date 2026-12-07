"""EventBridge Scheduler adapter — per-review timeout + SLA schedules.

Precedent: ``backend/src/schema/infra/scheduler.py`` (one-shot ``at(...)`` +
``ActionAfterCompletion: DELETE``). Two schedules per review, each with its
**own** opaque fencing ref stored on the review item (``timeout_schedule_ref``,
``sla_schedule_ref``). The worker no-ops unless the payload ref == the stored
ref for the payload's ``kind``. No unit may parse a ref.

Replace/delete matrix:
- resubmit + due-date update  → replace **both** schedules.
- reassign                    → replace the timeout schedule only if ``timeoutAt`` moves.
- decision / cancel / timeout → delete **both** schedules.

Creation is schedule-first and synchronous on every creation path: mint
refs → create schedules → write the item carrying the refs.
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.config_utils import get_env
from shared_utilities.time_utils import from_iso

logger = Logger(child=True)

SCHEDULER_ROLE_ARN_ENV = "REVIEWS_SCHEDULER_ROLE_ARN"
SCHEDULED_TARGET_ARN_ENV = "REVIEWS_SCHEDULED_TARGET_ARN"

# Per-review schedule name stem, appended to the deployment namespace
# (``{RESOURCE_PREFIX}-{ENVIRONMENT}-``) by :func:`_schedule_name`. Mirrors
# ``ReviewService.SCHEDULE_NAME_PREFIX``, which the infra side uses to build the
# same full stem for the scheduler control-plane IAM grant's ARN pattern.
SCHEDULE_NAME_PREFIX = "reviews-"

#: EventBridge Scheduler's ``Name`` limit.
SCHEDULE_NAME_MAX = 64
#: Shortest digest tail allowed (64 bits) before a stem is refused outright.
_MIN_DIGEST = 16

KIND_TIMEOUT = "timeout"
KIND_SLA = "sla"


def _client():
    """Lazy-create the EventBridge Scheduler client."""
    return boto3.client("scheduler")


def _schedule_name(review_id: str, kind: str) -> str:
    """Deterministic schedule name so replace/delete is idempotent.

    ``{resource_prefix}-{environment}-reviews-{kind}-{review_id}``. Both naming
    inputs are REQUIRED with no fallback, matching
    ``schema/infra/scheduler.py``: an unprefixed schedule name collides across
    environments that share an account AND escapes every prefix-scoped teardown
    sweep, so a review still pending when its deployment was destroyed left a
    live schedule that nothing would ever find. Failing loudly at name
    construction is preferable to minting one that cannot be swept.

    The IAM grant's ARN pattern is derived from the same stem via
    ``ReviewService.schedule_name_prefix`` (infra), so the two cannot drift.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    stem = f"{resource_prefix}-{environment}-{SCHEDULE_NAME_PREFIX}"
    name = f"{stem}{kind}-{review_id}"
    if len(name) <= SCHEDULE_NAME_MAX:
        return name
    # Scheduler names are capped at 64 characters. A legal deployment prefix
    # plus a 36-character agent review id exceeds it, and creation then failed for every
    # review. Keep the stem (the IAM grant and teardown sweeps match on it) and replace
    # the tail with a deterministic digest, so replace/delete still find the schedule.
    import hashlib

    tail = f"{kind[0]}-"
    room = SCHEDULE_NAME_MAX - len(stem) - len(tail)
    if room < _MIN_DIGEST:
        raise ValueError(
            f"schedule name stem {stem!r} leaves no room for a review id within "
            f"{SCHEDULE_NAME_MAX} characters"
        )
    digest = hashlib.sha256(f"{kind}:{review_id}".encode()).hexdigest()[:room]
    return f"{stem}{tail}{digest}"


def _new_ref() -> str:
    """Mint an opaque fencing ref (no unit may parse it)."""
    return uuid.uuid4().hex


def _register_schedule_for_teardown(*, tenant_id: str, review_id: str, schedule_name: str) -> None:
    """Record a per-review schedule so the sweeper deletes it on teardown.

    These schedules self-delete via ``ActionAfterCompletion: DELETE`` once they
    fire, so the exposure is bounded — but an SLA schedule can be weeks out, and a
    review still pending when its deployment is destroyed leaves a live schedule
    pointed at a Lambda that no longer exists. Registering closes that window
    instead of waiting for the fire.

    Best-effort: the schedule is the load-bearing artifact and it already exists,
    so a bookkeeping failure must not fail the review write. Note the reverse
    ordering from most producers — the fencing-ref contract requires the schedule
    to exist before the item is written, so registration follows the create.
    """
    table_name = os.environ.get("REVIEWS_TABLE_NAME", "")
    if not table_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).register(
            tenant_id=tenant_id,
            service="reviews",
            resource_type=ResourceType.SCHEDULER_SCHEDULE,
            physical_id=schedule_name,
            parent_entity_id=review_id,
            # Recorded explicitly even though it is the default group: the
            # sweeper's deleter falls back to "default", so an unrecorded group
            # would silently address the wrong one if these ever move.
            extra={"group_name": "default"},
        )
    except Exception:  # noqa: BLE001 — never fail a review write
        logger.exception(
            "Could not record the review schedule for teardown",
            extra={"schedule_name": schedule_name, "review_id": review_id},
        )


def _deregister_schedule_for_teardown(*, tenant_id: str, schedule_name: str) -> None:
    """Drop the registry row after a schedule is deleted (best-effort)."""
    table_name = os.environ.get("REVIEWS_TABLE_NAME", "")
    if not table_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).deregister(
            tenant_id=tenant_id,
            service="reviews",
            resource_type=ResourceType.SCHEDULER_SCHEDULE,
            physical_id=schedule_name,
        )
    except Exception:  # noqa: BLE001 — best-effort bookkeeping
        logger.exception(
            "Could not deregister the review schedule",
            extra={"schedule_name": schedule_name},
        )


def _at_expression(iso_instant: str) -> str:
    """``at(YYYY-MM-DDTHH:MM:SS)`` expression in UTC from an ISO instant."""
    from datetime import UTC

    dt = from_iso(iso_instant)
    if dt.tzinfo is None:
        raise ValueError(f"schedule instant {iso_instant!r} has no timezone")
    # The expression is evaluated in ScheduleExpressionTimezone=UTC, so convert first:
    # formatting the local wall-clock time fired an offset instant hours early or late.
    return f"at({dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S')})"


class ReviewScheduler:
    """Adapter for per-review timeout + SLA-breach schedules."""

    def __init__(self, *, role_arn: str | None = None, target_arn: str | None = None) -> None:
        self.role_arn = role_arn or os.environ.get(SCHEDULER_ROLE_ARN_ENV, "")
        self.target_arn = target_arn or os.environ.get(SCHEDULED_TARGET_ARN_ENV, "")

    # ------------------------------------------------------------------ create
    def create_review_schedules(
        self, *, tenant_id: str, review_id: str, timeout_at: str | None, due_at: str | None
    ) -> tuple[str | None, str | None]:
        """Mint refs and create both schedules (schedule-first).

        Returns ``(timeout_schedule_ref, sla_schedule_ref)`` for the review item.
        An orphaned schedule from a failed item write is safe (the worker
        re-fetches, finds nothing, no-ops; auto-delete-after-fire cleans up).
        """
        timeout_ref = None
        sla_ref = None
        if timeout_at:
            timeout_ref = _new_ref()
            self._put_schedule(
                tenant_id=tenant_id,
                review_id=review_id,
                kind=KIND_TIMEOUT,
                fire_at=timeout_at,
                ref=timeout_ref,
            )
        if due_at:
            sla_ref = _new_ref()
            self._put_schedule(
                tenant_id=tenant_id,
                review_id=review_id,
                kind=KIND_SLA,
                fire_at=due_at,
                ref=sla_ref,
            )
        return timeout_ref, sla_ref

    # ------------------------------------------------------------------ replace
    def replace_timeout_schedule(self, *, tenant_id: str, review_id: str, timeout_at: str) -> str:
        """Replace the timeout schedule, minting a fresh fencing ref."""
        ref = _new_ref()
        self._put_schedule(
            tenant_id=tenant_id,
            review_id=review_id,
            kind=KIND_TIMEOUT,
            fire_at=timeout_at,
            ref=ref,
            replace=True,
        )
        return ref

    def replace_sla_schedule(self, *, tenant_id: str, review_id: str, due_at: str) -> str:
        """Replace the SLA schedule, minting a fresh fencing ref."""
        ref = _new_ref()
        self._put_schedule(
            tenant_id=tenant_id,
            review_id=review_id,
            kind=KIND_SLA,
            fire_at=due_at,
            ref=ref,
            replace=True,
        )
        return ref

    def replace_both(
        self, *, tenant_id: str, review_id: str, timeout_at: str, due_at: str
    ) -> tuple[str, str]:
        """Replace both schedules (resubmit + due-date update)."""
        timeout_ref = self.replace_timeout_schedule(
            tenant_id=tenant_id, review_id=review_id, timeout_at=timeout_at
        )
        sla_ref = self.replace_sla_schedule(tenant_id=tenant_id, review_id=review_id, due_at=due_at)
        return timeout_ref, sla_ref

    # ------------------------------------------------------------------ restore
    def restore(self, review: Any, *, now: Any = None) -> None:
        """Re-point the live schedules at the review's STORED instants and refs.

        Schedule-first writers (due-date edit, resubmit, standalone deferral) replace the
        schedule before their version-guarded write. A writer that loses the race has
        already overwritten the live schedule with a ref nobody stored, so the review
        would never time out. The loser calls this with a fresh read to
        put back what the winner stored.

        A stored instant that passed meanwhile is NOT skipped: the overwrite may have
        replaced it before it fired, so nothing valid would ever fire for it. It is
        re-put a minute from now; the worker's own checks (stored ref, elapsed stored
        instant, open status) then apply it or no-op exactly as an on-time fire would.
        """
        from datetime import UTC, datetime, timedelta

        current = now or datetime.now(UTC)
        soon = (current + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        for kind, fire_at, ref in (
            (KIND_TIMEOUT, review.timeout_at, review.timeout_schedule_ref),
            (KIND_SLA, review.due_at, review.sla_schedule_ref),
        ):
            if not fire_at or not ref:
                continue
            if from_iso(fire_at) <= current:
                fire_at = soon
            self._put_schedule(
                tenant_id=review.tenant_id,
                review_id=review.review_id,
                kind=kind,
                fire_at=fire_at,
                ref=ref,
                replace=True,
            )

    # ------------------------------------------------------------------ delete
    def delete_both(self, *, review_id: str, tenant_id: str = "") -> None:
        """Delete both schedules (decision / cancel / timeout).

        ``tenant_id`` is optional only so existing callers keep working; supply it
        where available so the registry rows are dropped alongside the schedules.
        Omitting it leaves two rows the sweeper will later find already-absent and
        treat as deleted, which is harmless but noisier than necessary.

        Only the namespaced name is deleted. The pre-rename ``reviews-{kind}-{id}``
        name was outside the scoped IAM grant, so deleting it raised AccessDenied
        after the status write; no such schedule exists in a fresh
        deployment.
        """
        for kind in (KIND_TIMEOUT, KIND_SLA):
            name = _schedule_name(review_id, kind)
            self._delete_schedule(name)
            if tenant_id:
                _deregister_schedule_for_teardown(tenant_id=tenant_id, schedule_name=name)

    # ------------------------------------------------------------------ private
    def _put_schedule(
        self,
        *,
        tenant_id: str,
        review_id: str,
        kind: str,
        fire_at: str,
        ref: str,
        replace: bool = False,
    ) -> None:
        name = _schedule_name(review_id, kind)
        payload = {
            "kind": kind,
            "tenant_id": tenant_id,
            "review_id": review_id,
            "schedule_ref": ref,
        }
        params = {
            "Name": name,
            "ScheduleExpression": _at_expression(fire_at),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": self.target_arn,
                "RoleArn": self.role_arn,
                "Input": json.dumps(payload),
            },
            "ActionAfterCompletion": "DELETE",
        }
        client = _client()
        try:
            if replace:
                client.update_schedule(**params)
            else:
                client.create_schedule(**params)
                _register_schedule_for_teardown(
                    tenant_id=tenant_id, review_id=review_id, schedule_name=name
                )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if not replace and code == "ConflictException":
                # Idempotent create — a prior create already exists; update it.
                client.update_schedule(**params)
                return
            if replace and code == "ResourceNotFoundException":
                # Replace after the schedule already fired/was deleted (e.g.
                # resubmit after a decision deleted both schedules) —
                # fall back to create so the new cycle gets its schedules.
                client.create_schedule(**params)
                _register_schedule_for_teardown(
                    tenant_id=tenant_id, review_id=review_id, schedule_name=name
                )
                return
            logger.exception(
                "Failed to write review schedule",
                extra={"schedule_name": name, "kind": kind, "review_id": review_id},
            )
            raise

    def _delete_schedule(self, name: str) -> None:
        try:
            _client().delete_schedule(Name=name)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ResourceNotFoundException":
                return  # already deleted / fired — idempotent.
            logger.exception("Failed to delete review schedule", extra={"schedule_name": name})
            raise
