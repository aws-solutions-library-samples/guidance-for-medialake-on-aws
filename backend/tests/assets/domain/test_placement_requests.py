"""Placement / retrieval requests: derived completion, stall, conflicts."""

from __future__ import annotations

import pytest
from domain import placement_requests as pr
from domain.restore_requests import iso_before
from domain.storage_tier import classify_head
from domain.tier_sweep import Action, decide, decide_from_head
from domain.tiering_followups import followups_for

NOW = "2026-11-26T12:00:00Z"


def _loc(cls="STANDARD", status="available", **extra):
    return {"representation_id": "rep-1", "storage_class": cls, "storage_status": status, **extra}


def _tier_request(target="DEEP_ARCHIVE", **extra):
    return {
        "request_id": "tp-1",
        "kind": "tier",
        "target_class": target,
        "requested_at": NOW,
        "requested_by": "u1",
        "status": "requested",
        **extra,
    }


def _retrieve_request(**extra):
    return {
        "request_id": "tr-1",
        "kind": "retrieve",
        "requested_at": NOW,
        "requested_by": "u1",
        "status": "requested",
        "retrieval_tier": "Standard",
        "days": 7,
        **extra,
    }


class TestDerivedState:
    def test_a_tier_request_completes_when_every_current_location_has_the_class(self):
        req = _tier_request()
        assert pr.request_view(req, [_loc("STANDARD")], now_iso=NOW).status == "requested"
        assert (
            pr.request_view(req, [_loc("DEEP_ARCHIVE"), _loc("STANDARD")], now_iso=NOW).status
            == "requested"
        )
        assert (
            pr.request_view(req, [_loc("DEEP_ARCHIVE"), _loc("DEEP_ARCHIVE")], now_iso=NOW).status
            == "completed"
        )

    def test_a_retrieve_request_completes_on_an_unexpired_restore(self):
        req = _retrieve_request()
        restored = _loc("GLACIER", "restore_completed", restore_expiry="2999-01-01T00:00:00Z")
        gone = _loc("GLACIER", "restore_completed", restore_expiry="2000-01-01T00:00:00Z")
        assert pr.request_view(req, [restored], now_iso=NOW).status == "completed"
        assert pr.request_view(req, [gone], now_iso=NOW).status == "requested"
        assert pr.request_view(req, [_loc("GLACIER", "restore_initiated")], now_iso=NOW).status == (
            "requested"
        )

    def test_no_current_location_is_not_completion(self):
        assert pr.request_view(_tier_request(), [], now_iso=NOW).status == "requested"

    def test_a_request_stalls_after_seventy_two_hours(self):
        old = _tier_request(requested_at=iso_before(NOW, pr.PLACEMENT_STALL_SECONDS + 1))
        fresh = _tier_request(requested_at=iso_before(NOW, pr.PLACEMENT_STALL_SECONDS - 1))
        assert pr.request_view(old, [_loc()], now_iso=NOW).status == "stalled"
        assert pr.request_view(fresh, [_loc()], now_iso=NOW).status == "requested"
        # Completed beats stalled: the bytes moved, late.
        assert pr.request_view(old, [_loc("DEEP_ARCHIVE")], now_iso=NOW).status == "completed"

    def test_failed_and_expired_are_stored_states(self):
        failed = pr.request_view(
            _tier_request(status="failed", error="AccessDenied"),
            [_loc("DEEP_ARCHIVE")],
            now_iso=NOW,
        )
        assert (failed.status, failed.error) == ("failed", "AccessDenied")
        expired = pr.request_view(_retrieve_request(status="expired"), [_loc()], now_iso=NOW)
        assert expired.status == "expired"

    def test_the_view_names_the_target_tier(self):
        view = pr.request_view(_tier_request("GLACIER_IR"), [_loc()], now_iso=NOW)
        assert view.as_dict()["target_tier"] == "nearline"
        assert "error" not in view.as_dict()


class _Repo:
    """A repository fake that honours the claim contract."""

    def __init__(self, existing=None, locations=None):
        self.row = existing
        self.locations = locations or [_loc()]

    def get_placement_request(self, *_):
        return self.row

    def list_locations(self, *_):
        return self.locations

    def claim_placement_request(self, _t, _a, _r, request, *, replace_requested_at, stale_before):
        row = self.row
        free = (
            row is None
            or row.get("status") != "requested"
            or row["requested_at"] < stale_before
            or (replace_requested_at and row["requested_at"] == replace_requested_at)
        )
        if not free:
            return False
        self.row = dict(request)
        return True


class TestClaim:
    def test_a_free_slot_is_claimed_and_sent(self):
        repo = _Repo()
        claim = pr.claim(
            repo, tenant_id="t", asset_id="a", rep_id="rep-1", request=_tier_request(), now_iso=NOW
        )
        assert claim.send and claim.request_id == "tp-1"
        assert repo.row["status"] == "requested" and repo.row["requested_at"] == NOW

    def test_the_same_change_is_answered_from_the_row(self):
        repo = _Repo(existing=_tier_request(requested_at="2026-11-26T11:00:00Z"))
        claim = pr.claim(
            repo,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            request=_tier_request(request_id="tp-2"),
            now_iso=NOW,
        )
        assert not claim.send and claim.request_id == "tp-1"
        assert claim.requested_at == "2026-11-26T11:00:00Z"

    def test_a_different_change_conflicts(self):
        repo = _Repo(existing=_tier_request())
        with pytest.raises(pr.TierChangeConflictError) as info:
            pr.claim(
                repo,
                tenant_id="t",
                asset_id="a",
                rep_id="rep-1",
                request=_tier_request("GLACIER", request_id="tp-2"),
                now_iso=NOW,
            )
        assert info.value.view.target_class == "DEEP_ARCHIVE"
        with pytest.raises(pr.TierChangeConflictError):
            pr.claim(
                repo,
                tenant_id="t",
                asset_id="a",
                rep_id="rep-1",
                request=_retrieve_request(),
                now_iso=NOW,
            )

    def test_a_completed_row_is_replaced(self):
        """The stored status is still `requested`; the Locations say it finished."""
        repo = _Repo(existing=_tier_request(), locations=[_loc("DEEP_ARCHIVE")])
        claim = pr.claim(
            repo,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            request=_tier_request("GLACIER", request_id="tp-2"),
            now_iso=NOW,
        )
        assert claim.send and repo.row["request_id"] == "tp-2"

    def test_an_object_moved_out_of_band_supersedes_the_request(self):
        """Found live: a move to STANDARD_IA was queued, then another tool put the object
        in GLACIER. The request could never complete, held the slot for the 72 h stall
        window, and a Retrieve of the (now offline) file was refused TIER_CHANGE_CONFLICT."""
        req = _tier_request("STANDARD_IA", from_storage_class="STANDARD")
        assert pr.request_view(req, [_loc("GLACIER")], now_iso=NOW).status == "superseded"
        # Still pending while the bytes are where the request started, or done at the target.
        assert pr.request_view(req, [_loc("STANDARD")], now_iso=NOW).status == "requested"
        assert pr.request_view(req, [_loc("STANDARD_IA")], now_iso=NOW).status == "completed"
        # A request that does not record its source cannot be judged: stall window applies.
        assert (
            pr.request_view(_tier_request("STANDARD_IA"), [_loc("GLACIER")], now_iso=NOW).status
            == "requested"
        )

    def test_the_sweep_closes_a_superseded_request(self):
        req = _tier_request("STANDARD_IA", from_storage_class="STANDARD")
        assert decide(req, [_loc("GLACIER")], now_iso=NOW).action is Action.CLOSE

    def test_a_superseded_request_ends_its_bulk_item(self):
        from domain.tier_bulk import STALLED, item_status_from_request

        assert item_status_from_request("superseded") == STALLED

    def test_a_superseded_request_frees_the_slot_for_a_retrieval(self):
        repo = _Repo(
            existing=_tier_request("STANDARD_IA", from_storage_class="STANDARD"),
            locations=[_loc("GLACIER")],
        )
        claim = pr.claim(
            repo,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            request=_retrieve_request(request_id="tr-2"),
            now_iso=NOW,
        )
        assert claim.send and repo.row["request_id"] == "tr-2"

    def test_completion_is_sticky_once_stamped(self):
        """Found live: a warmer placement to STANDARD completed (the sweep stamped
        ``completed_at``), the object was then copied to STANDARD_IA by hand, and the
        request flipped back to ``requested`` because the Locations no longer matched
        its target. The next identical request was deduped against it and never sent."""
        done = _tier_request(target="STANDARD", completed_at="2026-11-26T11:30:00Z")
        moved_again = [_loc("STANDARD_IA")]
        assert pr.request_view(done, moved_again, now_iso=NOW).status == "completed"

        repo = _Repo(existing=done, locations=moved_again)
        claim = pr.claim(
            repo,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            request=_tier_request("STANDARD", request_id="tp-2"),
            now_iso=NOW,
        )
        assert claim.send and repo.row["request_id"] == "tp-2"

    def test_any_retrieval_is_the_same_wish_whatever_the_speed(self):
        repo = _Repo(existing=_retrieve_request(), locations=[_loc("GLACIER")])
        claim = pr.claim(
            repo,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            request=_retrieve_request(request_id="tr-2", retrieval_tier="Bulk"),
            now_iso=NOW,
        )
        assert not claim.send and claim.request_id == "tr-1"


class TestSweepDecisions:
    def test_terminal_states_close(self):
        assert decide(_tier_request(), [_loc("DEEP_ARCHIVE")], now_iso=NOW).action is Action.CLOSE
        assert decide(_tier_request(status="failed"), [_loc()], now_iso=NOW).action is Action.CLOSE
        old = _tier_request(requested_at=iso_before(NOW, pr.PLACEMENT_STALL_SECONDS + 1))
        assert decide(old, [_loc()], now_iso=NOW).action is Action.CLOSE

    def test_a_tier_request_in_flight_waits(self):
        assert decide(_tier_request(), [_loc()], now_iso=NOW).action is Action.WAIT

    def test_a_retrieval_is_headed_only_past_its_estimated_wait(self):
        waiting = _retrieve_request(wait_minutes_high=720, requested_at=iso_before(NOW, 60 * 60))
        due = _retrieve_request(wait_minutes_high=720, requested_at=iso_before(NOW, 721 * 60))
        offline = [_loc("DEEP_ARCHIVE", "restore_initiated")]
        assert decide(waiting, offline, now_iso=NOW).action is Action.WAIT
        assert decide(due, offline, now_iso=NOW).action is Action.HEAD
        assert decide(_retrieve_request(), offline, now_iso=NOW).action is Action.WAIT

    def test_what_the_head_says(self):
        view = pr.request_view(_retrieve_request(), [_loc("GLACIER")], now_iso=NOW)
        done = classify_head(
            "GLACIER",
            restore_header='ongoing-request="false", expiry-date="Fri, 21 Dec 2026 00:00:00 GMT"',
        )
        d = decide_from_head(view, done)
        assert (
            d.action is Action.RECORD_RESTORED
            and d.restore_expiry == "Fri, 21 Dec 2026 00:00:00 GMT"
        )
        assert (
            decide_from_head(
                view, classify_head("GLACIER", restore_header='ongoing-request="true"')
            ).action
            is Action.WAIT
        )
        assert decide_from_head(view, classify_head("STANDARD")).action is Action.RECORD_AVAILABLE
        failed = decide_from_head(view, classify_head("GLACIER"))
        assert (failed.action, failed.error) == (Action.FAIL, "RESTORE_NOT_IN_PROGRESS")


class TestFollowups:
    def _plan(self, request, locations, change, status=None):
        return followups_for(
            request,
            tenant_id="t",
            asset_id="a",
            rep_id="rep-1",
            rep_locations=locations,
            change=change,
            status=status,
            now_iso=NOW,
        )

    def test_a_completed_placement_announces_once_and_closes(self):
        plan = self._plan(_tier_request(), [_loc("DEEP_ARCHIVE")], "storage-class")
        assert [type(e).__name__ for e in plan.events] == ["StorageTierChanged"]
        assert plan.events[0].storage_tier == "offline"
        assert plan.close and plan.settle == {"completed_at": NOW}
        again = self._plan(_tier_request(completed_at=NOW), [_loc("DEEP_ARCHIVE")], "storage-class")
        assert again.settle is None

    def test_an_incomplete_placement_does_nothing(self):
        plan = self._plan(_tier_request(), [_loc("STANDARD")], "storage-class")
        assert plan.events == [] and not plan.close

    def test_a_completed_retrieval_carries_the_expiry(self):
        restored = _loc("GLACIER", "restore_completed", restore_expiry="2999-01-01T00:00:00Z")
        plan = self._plan(_retrieve_request(), [restored], "storage-status", "restore_completed")
        assert type(plan.events[0]).__name__ == "ArchiveRetrievalCompleted"
        assert plan.events[0].restore_expiry == "2999-01-01T00:00:00Z"
        assert plan.close

    def test_an_expiry_settles_the_retrieval_as_expired(self):
        plan = self._plan(
            _retrieve_request(),
            [_loc("GLACIER", "restore_expired")],
            "storage-status",
            "restore_expired",
        )
        assert type(plan.events[0]).__name__ == "ArchiveRetrievalExpired"
        assert plan.settle["status"] == "expired" and plan.close

    def test_a_warmer_placement_resends_the_copy_when_its_restore_lands(self):
        warmer = _tier_request("STANDARD", direction="warmer")
        plan = self._plan(
            warmer,
            [_loc("DEEP_ARCHIVE", "restore_completed")],
            "storage-status",
            "restore_completed",
        )
        assert plan.resend_copy and plan.events == []

    def test_a_settled_row_is_left_alone(self):
        plan = self._plan(_tier_request(status="failed"), [_loc("DEEP_ARCHIVE")], "storage-class")
        assert plan.events == [] and not plan.close
