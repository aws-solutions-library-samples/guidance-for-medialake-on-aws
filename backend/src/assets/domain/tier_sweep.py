"""Storage-tier sweep decisions — pure.

Every open placement or retrieval request is re-read on a schedule. Most are settled by
the Worker's Location PATCHes long before the sweep sees them; the sweep exists for the
cases where no event arrives: a ``RestoreObject`` whose ``ObjectRestore:Completed``
notification was lost, a lifecycle rule that never fired (stalled after 72 h), a copy that
failed without a report. :func:`decide` turns one request plus what is known about its
Locations (and, for a retrieval past its estimated wait, a fresh ``HeadObject``) into one
action; the worker performs it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from domain.placement_requests import (
    COMPLETED,
    EXPIRED,
    FAILED,
    REQUESTED,
    STALLED,
    SUPERSEDED,
    RequestKind,
    RequestView,
    request_view,
)
from domain.restore_requests import iso_before
from domain.storage_tier import Tier, TierInfo


class Action(StrEnum):
    #: Nothing to do yet.
    WAIT = "wait"
    #: The request reached a terminal state: take it off the open index.
    CLOSE = "close"
    #: A retrieval past its estimated wait: HEAD the object and decide from the answer.
    HEAD = "head"
    #: The HEAD says the copy is readable: record ``restore_completed`` (+ expiry).
    RECORD_RESTORED = "record_restored"
    #: The HEAD says the object is not archived at all: record ``available``.
    RECORD_AVAILABLE = "record_available"
    #: The HEAD says nothing is restoring and nothing is restored: the request failed.
    FAIL = "fail"


@dataclass(frozen=True)
class Decision:
    action: Action
    view: RequestView | None = None
    error: str | None = None
    restore_expiry: str | None = None


def decide(request: dict, rep_locations: list[dict], *, now_iso: str) -> Decision:
    """The sweep's action for ``request`` from the catalog alone (no HEAD yet)."""
    view = request_view(request, rep_locations, now_iso=now_iso)
    if view is None:
        return Decision(Action.CLOSE)
    if view.status in (COMPLETED, FAILED, STALLED, EXPIRED, SUPERSEDED):
        return Decision(Action.CLOSE, view)
    if view.status != REQUESTED:
        return Decision(Action.WAIT, view)
    if view.kind != RequestKind.RETRIEVE:
        return Decision(Action.WAIT, view)
    high = request.get("wait_minutes_high")
    if high is None:
        return Decision(Action.WAIT, view)
    due_before = iso_before(now_iso, int(high) * 60)
    if view.requested_at <= due_before:
        return Decision(Action.HEAD, view)
    return Decision(Action.WAIT, view)


def decide_from_head(view: RequestView, info: TierInfo) -> Decision:
    """What a fresh ``HeadObject`` says about a retrieval past its wait."""
    if info.tier is Tier.RESTORED:
        return Decision(Action.RECORD_RESTORED, view, restore_expiry=info.restore_expiry)
    if info.tier is Tier.RESTORING:
        return Decision(Action.WAIT, view)
    if info.tier in (Tier.HOT, Tier.INSTANT):
        return Decision(Action.RECORD_AVAILABLE, view)
    return Decision(Action.FAIL, view, error="RESTORE_NOT_IN_PROGRESS")
