"""Review decision worker: an approved review publishes the version it reviewed (plan).

The hold lives on the lane's ``STATE`` and names a pending version; an approval promotes
that pending version through the lane store and clears the hold.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from domain.review_hold import ReviewPin
from infra.lane_repository import LaneTransactionTooLarge, NotPending, PendingConflict


class _Lanes:
    """In-memory lane states and versions for one tenant (the lanes port the worker uses)."""

    def __init__(self):
        self.states: dict[tuple[str, str], SimpleNamespace] = {}
        self.versions: dict[tuple[str, str, int], dict] = {}
        self.calls: list[tuple] = []
        self.promote_error: Exception | None = None

    def lane(self, asset_id, namespace, *, pending=(2,), applied=(1,), hold=None):
        self.states[(asset_id, namespace)] = SimpleNamespace(review_hold=hold)
        for v in applied:
            self.versions[(asset_id, namespace, v)] = {"version": v, "outcome": "production"}
        for v in pending:
            self.versions[(asset_id, namespace, v)] = {"version": v, "outcome": "pending"}

    def get_state(self, tenant_id, asset_id, namespace):
        return self.states.get((asset_id, namespace))

    def get_version(self, tenant_id, asset_id, namespace, version):
        return self.versions.get((asset_id, namespace, version))

    def promote(self, tenant_id, asset_id, namespace, pending, *, author, now):
        if self.promote_error is not None:
            raise self.promote_error
        self.calls.append(("promote", asset_id, namespace, pending, author["id"]))
        self.versions[(asset_id, namespace, pending)]["outcome"] = "production"
        return SimpleNamespace(version=pending, changed=True, chunks=[0])

    def after_production_change(self, tenant_id, asset_id, namespace, chunks, *, retention_ms):
        self.calls.append(("after", asset_id, namespace, tuple(chunks), retention_ms))

    def clear_review_hold(self, tenant_id, asset_id, namespace, review_id):
        state = self.states[(asset_id, namespace)]
        if (state.review_hold or {}).get("review_id") == review_id:
            state.review_hold = None


class _Assets:
    def find_meta_core(self, tenant_id, asset_id):
        return {"asset_id": asset_id, "analysis_retention_seconds": 60}


class _Reviews:
    def __init__(self, pin):
        self.pin = pin

    def get(self, tenant_id, review_id):
        return self.pin if self.pin and self.pin.review_id == review_id else None


NS = "reframe.crop.9x16"


@pytest.fixture(autouse=True)
def _context(lambda_context, monkeypatch):
    monkeypatch.setattr(_Ctx, "value", lambda_context)


class _Ctx:
    """The Lambda context handed to the handler (the middleware needs a real-looking one)."""

    value = None


def _run(lanes, pin, detail):
    published = []
    with (
        patch("workers.review_decision.handler._lanes", lanes),
        patch("workers.review_decision.handler._repository", _Assets()),
        patch("workers.review_decision.handler._reviews", _Reviews(pin)),
        patch("workers.review_decision.handler.publish_event", published.append),
    ):
        from workers.review_decision.handler import handler

        result = handler(
            {"Records": [{"messageId": "m1", "body": json.dumps({"detail": detail})}]}, _Ctx.value
        )
    return result, published


def _detail(decision="approve", status="approved"):
    """The real ReviewDecisionSubmitted shape: the verb, and what the review became."""
    return {
        "tenant_id": "t1",
        "review_id": "r1",
        "decision": decision,
        "status": status,
        "decided_by": "u9",
    }


def _hold(review_id="r1", version=2):
    return {"review_id": review_id, "version": version}


def test_an_approval_publishes_the_held_version():
    lanes = _Lanes()
    lanes.lane("a1", NS, hold=_hold())
    result, published = _run(lanes, ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert result == {"batchItemFailures": []}
    assert lanes.versions[("a1", NS, 2)]["outcome"] == "production"
    assert ("promote", "a1", NS, 2, "u9") in lanes.calls
    assert ("after", "a1", NS, (0,), 60_000) in lanes.calls
    assert lanes.states[("a1", NS)].review_hold is None
    [event] = published
    assert event.detail_type == "MetadataAliasUpdated"
    assert (event.from_version, event.to_version, event.action) == (None, 2, "promoted")
    assert event.actor["id"] == "u9"
    assert event.reason == "review r1 approved"


def test_a_lane_held_for_a_newer_review_is_left_alone():
    lanes = _Lanes()
    lanes.lane("a1", NS, pending=(2, 3), hold=_hold("r2", 3))
    _, published = _run(lanes, ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert not lanes.calls and not published
    assert lanes.states[("a1", NS)].review_hold["review_id"] == "r2"


@pytest.mark.parametrize(
    ("decision", "event_status", "review_status"),
    [
        ("reject", "rejected", "rejected"),
        ("request_changes", "changes_requested", "changes_requested"),
        # A replayed or forged "approved" event: the review itself was not approved.
        ("approve", "approved", "in_progress"),
    ],
)
def test_nothing_moves_unless_the_review_itself_is_approved(decision, event_status, review_status):
    lanes = _Lanes()
    lanes.lane("a1", NS, hold=_hold())
    pin = ReviewPin("r1", review_status, ("a1",), {NS: 2})
    _, published = _run(lanes, pin, _detail(decision, event_status))
    assert not lanes.calls and not published
    assert lanes.states[("a1", NS)].review_hold["review_id"] == "r1"


def test_already_published_versions_just_release_the_hold():
    lanes = _Lanes()
    lanes.lane("a1", NS, pending=(), applied=(1, 2), hold=_hold())
    _, published = _run(lanes, ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert not published and not lanes.calls
    assert lanes.states[("a1", NS)].review_hold is None


def test_a_version_promoted_meanwhile_just_releases_the_hold():
    lanes = _Lanes()
    lanes.lane("a1", NS, hold=_hold())
    lanes.promote_error = NotPending("applied meanwhile")
    _, published = _run(lanes, ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert not published
    assert lanes.states[("a1", NS)].review_hold is None


@pytest.mark.parametrize(
    "error", [PendingConflict("rows moved", [(0, 1000)]), LaneTransactionTooLarge("too big")]
)
def test_a_version_that_cannot_apply_keeps_the_hold(error):
    """A retry cannot succeed, so the record is not failed; a person promotes it."""
    lanes = _Lanes()
    lanes.lane("a1", NS, hold=_hold())
    lanes.promote_error = error
    result, published = _run(lanes, ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert result == {"batchItemFailures": []} and not published
    assert lanes.states[("a1", NS)].review_hold["review_id"] == "r1"


def test_a_failing_record_is_reported_for_retry():
    class _Broken(_Lanes):
        def get_state(self, *a):
            raise RuntimeError("boom")

    result, _ = _run(_Broken(), ReviewPin("r1", "approved", ("a1",), {NS: 2}), _detail())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
