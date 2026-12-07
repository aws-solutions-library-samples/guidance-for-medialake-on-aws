"""Pure tests for the asset lifecycle model (domain/lifecycle.py)."""

import pytest
from domain.lifecycle import (
    HOLD_RELEASE_GRACE_SECONDS,
    MAX_HOLDS,
    HoldKind,
    HoldLimitReached,
    HoldNotFound,
    LifecycleRefused,
    LifecycleState,
    TrashCause,
    lifecycle_view,
    plan_archive,
    plan_place_hold,
    plan_release_hold,
    plan_restore,
    plan_trash,
    plan_unarchive,
    purge_at_for,
    state_of,
)

NOW = "2026-11-12T00:00:00Z"
EPOCH = 1_800_000_000
DAY = 86_400


def _apply(core, transition):
    out = {**core}
    for key, value in transition.updates.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def _trash(core, **kw):
    return plan_trash(core, actor="u1", now_iso=NOW, now_epoch=EPOCH, **kw)


# -- purge TTL is derived, never stored independently -------------------------


@pytest.mark.parametrize(
    ("state", "holds", "purge_after", "expected"),
    [
        (LifecycleState.TRASHED, {}, 10, 10),
        (LifecycleState.TRASHED, {"h": {}}, 10, None),
        (LifecycleState.TRASHED, {}, None, None),
        (LifecycleState.ACTIVE, {}, 10, None),
        (LifecycleState.ARCHIVED, {}, 10, None),
        (LifecycleState.PURGING, {}, 10, None),
    ],
)
def test_purge_at_is_set_only_for_an_unheld_trashed_asset(state, holds, purge_after, expected):
    assert purge_at_for(state, holds, purge_after) == expected


# -- transitions ---------------------------------------------------------------


def test_trash_from_active_schedules_purge_after_retention():
    t = _trash({"status": "active"}, reason="duplicate")
    assert (t.before, t.after) == ("active", "trashed")
    assert t.updates["purge_at"] == EPOCH + 30 * DAY
    assert t.updates["lifecycle"] == {
        "from": "active",
        "at": NOW,
        "by": "u1",
        "cause": "user",
        "reason": "duplicate",
        "purge_after": EPOCH + 30 * DAY,
    }


def test_trash_by_delete_marker_never_schedules_purge():
    t = _trash({"status": "active"}, cause=TrashCause.SOURCE_DELETE_MARKER)
    assert t.updates["purge_at"] is None
    assert "purge_after" not in t.updates["lifecycle"]


def test_trash_of_a_held_asset_does_not_schedule_purge():
    """ML-AST-005: a hold placed earlier keeps a later trash from arming the TTL."""
    t = _trash({"status": "active", "holds": {"h1": {"kind": "legal"}}})
    assert t.updates["purge_at"] is None
    assert t.updates["lifecycle"]["purge_after"] == EPOCH + 30 * DAY


def test_trash_again_is_a_noop_except_upgrading_a_delete_marker_trash():
    trashed = _apply({"status": "active"}, _trash({"status": "active"}))
    assert _trash(trashed).noop

    marker = _apply(
        {"status": "active"}, _trash({"status": "active"}, cause=TrashCause.SOURCE_DELETE_MARKER)
    )
    upgrade = _trash(marker, cause=TrashCause.USER)
    assert not upgrade.noop
    assert upgrade.updates["purge_at"] == EPOCH + 30 * DAY
    assert upgrade.updates["lifecycle"]["cause"] == "user"


@pytest.mark.parametrize("origin", ["active", "archived"])
def test_restore_returns_to_the_state_it_was_trashed_from(origin):
    trashed = _apply({"status": origin}, _trash({"status": origin}))
    restored = plan_restore(trashed, actor="u2", now_iso=NOW)
    assert restored.after == origin
    assert restored.updates["purge_at"] is None


def test_automatic_restore_undoes_only_a_delete_marker_trash():
    user_trash = _apply({"status": "active"}, _trash({"status": "active"}))
    assert plan_restore(
        user_trash, actor="sys", now_iso=NOW, only_cause=TrashCause.SOURCE_DELETE_MARKER
    ).noop

    marker = _apply(
        {"status": "active"}, _trash({"status": "active"}, cause=TrashCause.SOURCE_DELETE_MARKER)
    )
    t = plan_restore(marker, actor="sys", now_iso=NOW, only_cause=TrashCause.SOURCE_DELETE_MARKER)
    assert t.after == "active"


def test_archive_and_unarchive():
    archived = _apply(
        {"status": "active"}, plan_archive({"status": "active"}, actor="u", now_iso=NOW)
    )
    assert archived["status"] == "archived"
    assert archived.get("purge_at") is None
    assert plan_unarchive(archived, actor="u", now_iso=NOW).after == "active"


@pytest.mark.parametrize(
    ("command", "state"),
    [
        (lambda c: plan_archive(c, actor="u", now_iso=NOW), "trashed"),
        (lambda c: plan_unarchive(c, actor="u", now_iso=NOW), "trashed"),
        (lambda c: plan_restore(c, actor="u", now_iso=NOW), "active"),
        (lambda c: _trash(c), "purging"),
        (lambda c: plan_restore(c, actor="u", now_iso=NOW), "purging"),
    ],
)
def test_disallowed_transitions_are_refused_with_the_state(command, state):
    with pytest.raises(LifecycleRefused) as exc:
        command({"status": state})
    assert exc.value.state == state


def test_an_unknown_stored_state_is_read_only_not_editable():
    assert state_of({"status": "published"}) is LifecycleState.ARCHIVED
    assert state_of({}) is LifecycleState.ACTIVE


# -- holds ---------------------------------------------------------------------


def _hold(core, hold_id="h1"):
    return plan_place_hold(
        core,
        hold_id=hold_id,
        kind=HoldKind.LEGAL,
        reason="litigation",
        reference="CASE-1",
        actor="admin",
        now_iso=NOW,
    )


def test_a_hold_on_a_trashed_asset_clears_the_purge_ttl():
    """ML-AST-005: the TTL used to survive a hold and delete the held asset."""
    trashed = _apply({"status": "active"}, _trash({"status": "active"}))
    assert trashed["purge_at"]
    t = _hold(trashed)
    assert t.updates["purge_at"] is None
    assert t.hold_row["reason"] == "litigation"
    assert t.updates["holds"] == {"h1": {"kind": "legal", "placed_at": NOW}}


def test_releasing_the_last_hold_rearms_purge_no_sooner_than_24h():
    trashed = _apply({"status": "active"}, _trash({"status": "active"}))
    held = _apply(trashed, _hold(trashed))
    later = EPOCH + 40 * DAY  # well past the original purge_after
    t = plan_release_hold(held, hold_id="h1", actor="admin", now_iso=NOW, now_epoch=later)
    assert t.updates["purge_at"] == later + HOLD_RELEASE_GRACE_SECONDS


def test_releasing_one_of_two_holds_keeps_the_asset_unpurgeable():
    trashed = _apply({"status": "active"}, _trash({"status": "active"}))
    held = _apply(trashed, _hold(trashed, "h1"))
    held = _apply(held, _hold(held, "h2"))
    t = plan_release_hold(held, hold_id="h1", actor="a", now_iso=NOW, now_epoch=EPOCH)
    assert t.updates["purge_at"] is None
    assert set(t.updates["holds"]) == {"h2"}


def test_hold_limit_and_missing_hold():
    core = {"status": "active", "holds": {f"h{i}": {"kind": "legal"} for i in range(MAX_HOLDS)}}
    with pytest.raises(HoldLimitReached):
        _hold(core, "extra")
    with pytest.raises(HoldNotFound):
        plan_release_hold({"status": "active"}, hold_id="nope", actor="a", now_iso=NOW, now_epoch=0)


def test_placing_the_same_hold_twice_is_a_noop():
    held = _apply({"status": "active"}, _hold({"status": "active"}))
    assert _hold(held).noop


# -- response view ---------------------------------------------------------------


def test_view_hides_hold_reasons_unless_allowed():
    trashed = _apply({"status": "active"}, _trash({"status": "active"}))
    t = _hold(trashed)
    core = {**_apply(trashed, t), "rev": 4}
    plain = lifecycle_view(core, hold_rows=[t.hold_row])
    assert plain["holds"] == [{"holdId": "h1", "kind": "legal", "placedAt": NOW}]
    assert plain["purgeEligible"] is False
    assert plain["rev"] == 4
    assert plain["lifecycle"]["state"] == "trashed"
    full = lifecycle_view(core, include_hold_details=True, hold_rows=[t.hold_row])
    assert full["holds"][0]["reason"] == "litigation"
