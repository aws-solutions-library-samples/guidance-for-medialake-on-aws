"""Batch settlement — knowing when EVERY run of a bin action has finished.

A run group (the record of one Asset Bin action, ``domain.run_group``) tracks
only whether each of its runs STARTED. Anything that must happen after the whole
set finishes — one zip of everything the runs produced, a notification, a
follow-up pipeline — needs to know when the last run reached a terminal state.
That is settlement, and this module is the pure part of it.

Vocabulary
----------
* **Batch** — a set of members that settles when every member is terminal. In this
  release a batch is a run group (``kind: run_group``); the shape is kept general
  so an upload batch can use the same ledger and the same trigger later.
* **Member outcome** — ``succeeded`` | ``failed`` | ``failed_start`` (the run never
  started). Written once per member; a repeat is ignored.
* **Settled** — every member has an outcome. ``settled`` when all succeeded,
  ``settled_with_failures`` otherwise.

What the consumer does with an event
------------------------------------
``outcome_from_event`` turns an ``ExecutionCompleted`` / ``ExecutionFailed`` domain
event into ``(run_group_id, execution_id, outcome)`` or ``None`` when the event
is not a run-group run. The repository then records the outcome on the member
row conditionally (first writer wins) and bumps the header's terminal count only
when it did; when the count reaches the member total, settlement is claimed —
also conditionally, so exactly one ``BatchSettled`` is published.

The published event
-------------------
``build_batch_settled_detail`` composes the event detail: the batch's identity,
creator and permissions snapshot, the per-member outcomes, everything the runs
produced (from each execution's ``produced_assets``), and a canonical trigger
envelope (``trigger-output/3``) whose subjects are every member ref, so the
trigger worker can start a ``batch-settled-trigger`` pipeline from the event
without synthesizing anything.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from shared_utilities.trigger_envelope import OriginKind, build_envelope

__all__ = [
    "BATCH_KIND_RUN_GROUP",
    "BATCH_KIND_UPLOAD",
    "BATCH_SETTLED",
    "ORIGIN_BATCH",
    "BatchState",
    "MemberOutcome",
    "build_batch_settled_detail",
    "outcome_from_event",
    "settlement_state",
]

BATCH_SETTLED = "BatchSettled"
BATCH_KIND_RUN_GROUP = "run_group"
BATCH_KIND_UPLOAD = "upload_batch"
#: ``origin.kind`` of a run a settled batch starts.
ORIGIN_BATCH = str(OriginKind.BATCH)

_TERMINAL_DETAIL_TYPES = {"ExecutionCompleted": "succeeded", "ExecutionFailed": "failed"}


class MemberOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    FAILED_START = "failed_start"


class BatchState(StrEnum):
    OPEN = "open"
    SETTLED = "settled"
    SETTLED_WITH_FAILURES = "settled_with_failures"


def outcome_from_event(event: dict[str, Any]) -> tuple[str, str, str, MemberOutcome] | None:
    """``(tenant_id, run_group_id, execution_id, outcome)`` for a run-group run's terminal event.

    ``None`` for any other event: a run that was not part of a run group, a
    non-terminal detail-type, a malformed detail.
    """
    outcome = _TERMINAL_DETAIL_TYPES.get(str(event.get("detail-type") or ""))
    if outcome is None:
        return None
    detail = event.get("detail")
    if not isinstance(detail, dict):
        return None
    run_group_id = str(detail.get("run_group_id") or "")
    execution_id = str(detail.get("execution_id") or "")
    tenant_id = str(detail.get("tenant_id") or "")
    if not (run_group_id and execution_id and tenant_id):
        return None
    return tenant_id, run_group_id, execution_id, MemberOutcome(outcome)


def settlement_state(outcomes: list[str]) -> BatchState:
    """``settled`` when every member succeeded, ``settled_with_failures`` otherwise."""
    if all(o == MemberOutcome.SUCCEEDED for o in outcomes):
        return BatchState.SETTLED
    return BatchState.SETTLED_WITH_FAILURES


def _member_view(subject: dict[str, Any]) -> dict[str, Any]:
    """One member as the event carries it: ref, key, outcome and the run that did it."""
    return {
        "ref": dict(subject.get("ref") or {}),
        "ref_key": str(subject.get("ref_key") or ""),
        "asset_type": subject.get("asset_type"),
        "outcome": str(subject.get("outcome") or subject.get("status") or ""),
        "execution_id": subject.get("execution_id"),
        "error_class": subject.get("error_class"),
    }


def build_batch_settled_detail(
    *,
    tenant_id: str,
    batch_id: str,
    kind: str,
    created_by: str,
    permissions_snapshot: list[str],
    source: dict[str, Any],
    members: list[dict[str, Any]],
    produced: list[dict[str, Any]],
    settled_at: str,
    trigger_form_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``BatchSettled`` event detail (see ``contracts/events/batch-settled.schema.json``).

    ``members`` are the run group's subject rows with their recorded outcome;
    ``produced`` is the union of the member executions' ``produced_assets``
    (``{asset_id, representation_id, version, purposes, kind, execution_id}``).
    The envelope's subjects are every member ref, in manifest order, so the
    downstream run acts on the same set the bin action did.
    """
    views = [_member_view(m) for m in members]
    outcomes = [v["outcome"] for v in views]
    state = settlement_state(outcomes)
    counts = {
        "total": len(views),
        "succeeded": sum(o == MemberOutcome.SUCCEEDED for o in outcomes),
        "failed": sum(o == MemberOutcome.FAILED for o in outcomes),
        "failed_start": sum(o == MemberOutcome.FAILED_START for o in outcomes),
    }
    batch = {
        "batch_id": batch_id,
        "kind": kind,
        "state": str(state),
        "created_by": created_by,
        # The creator's scopes at creation ride INSIDE params: the trigger worker hands a
        # node only the envelope, so a top-level detail field would never reach
        # request-download, which asserts exactly these on the creator's behalf.
        "permissions_snapshot": list(permissions_snapshot),
        "batch_source": dict(source),
        "counts": counts,
        "members": views,
        "produced": list(produced),
        "settled_at": settled_at,
        "trigger_form_values": dict(trigger_form_values or {}),
    }
    envelope = build_envelope(
        origin=ORIGIN_BATCH,
        subjects=[v["ref"] for v in views if v["ref"]],
        params={"batch": batch},
        triggered_by=created_by,
    )
    return {
        "tenant_id": tenant_id,
        "batch_id": batch_id,
        "kind": kind,
        "state": str(state),
        "created_by": created_by,
        # The creator's permission scopes at creation. A node acting on the creator's
        # behalf asserts these; the authorizer intersects them with the service ceiling.
        "permissions_snapshot": list(permissions_snapshot),
        "batch_source": dict(source),
        "counts": counts,
        "members": views,
        "produced": list(produced),
        "settled_at": settled_at,
        # Pipeline-trigger shape so the trigger worker starts a run from this event
        # as-is (``batch-settled-trigger``), with the creator as initiator.
        "initiator_user_id": created_by,
        "triggered_by": created_by,
        "envelope": envelope,
    }
