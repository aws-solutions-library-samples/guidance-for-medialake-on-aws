"""``plan_rows`` and ``diff_rows``: the pure part of the renditions route.

add, update, remove, restore, drop and purge; purge only after the asset trash hold
(``ASSET_TRASH_RETENTION_DAYS``) and never under a legal hold; a hold of 0 collapses
remove and purge; the identity move and the intake retire; item counting.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from domain.services import ASSET_TRASH_RETENTION_DAYS, trash_hold_elapsed
from domain.source_renditions import (
    StoredRows,
    diff_rows,
    loc_key,
    plan_rows,
    rendition_representation_id,
    rep_key,
)

T, A, SRC, STORE = "t1", "asset-1", "src-1", "store.example.test"
URI = f"source://{STORE}/{SRC}"
NOW = "2026-11-11T12:00:00Z"
# The clock every write runs at. It must match NOW: with the real clock, rows
# stamped removed at NOW passed the trash hold once the calendar reached
# NOW + ASSET_TRASH_RETENTION_DAYS, and the tests began failing on that day.
NOW_DT = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)
NOW_EPOCH = NOW_DT.timestamp()


def rendition(external_id: str, *, playing: bool, state: str = "growing", members=None) -> dict:
    members = members or [external_id]
    return {
        "external_id": external_id,
        "purposes": ["source/original", "proxy/viewing"] if playing else ["source/original"],
        "state": state,
        "timerange": {"start": "1", "end": "2"},
        "technical": {"format": "mpegts"},
        "components": [{"external_id": m, "kind": "video"} for m in members],
    }


def snapshot(*renditions, playing="r1") -> dict:
    return {
        "provider": "tams",
        "source_ref": SRC,
        "store": STORE,
        "endpoint": "https://store.example.test/Prod",
        "observed_at": NOW,
        "playing_external_id": playing,
        "renditions": list(renditions),
    }


def intake_rows() -> list[dict]:
    return [
        {
            "entity_type": "representation",
            "representation_id": "rep-intake",
            "purposes": ["source/original"],
            "provenance": {"origin": "connector"},
            "group_key": "g",
        },
        {"entity_type": "component", "representation_id": "rep-intake", "component_id": "comp-1"},
        {
            "entity_type": "location",
            "representation_id": "rep-intake",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "provider": "source",
            "uri": URI,
            "locator": {"sourceRef": SRC, "endpoint": "https://store.example.test/Prod"},
            "updated_at": "2026-11-01T00:00:00Z",
        },
    ]


def write(rows: list[dict], snap: dict, **kw):
    stored = StoredRows(rows, source_ref=SRC)
    plan = plan_rows(
        snap,
        tenant_id=T,
        asset_id=A,
        stored=stored,
        produced_by_kind="source_observation",
        connector_id="conn-1",
        now_iso=NOW,
    )
    diff = diff_rows(
        stored,
        plan,
        now_iso=NOW,
        now_epoch=kw.pop("now_epoch", NOW_EPOCH),
        legal_hold=kw.pop("legal_hold", False),
        **kw,
    )
    return stored, plan, diff


def apply(rows: list[dict], diff) -> list[dict]:
    """The stored rows after the diff is written."""
    from domain.source_renditions import row_key

    by_key = {row_key(r): r for r in rows}
    deleted = set(diff.deletes) | set(diff.purge_deletes)
    if diff.identity_delete is not None:
        deleted.add(diff.identity_delete[0])
    for key in deleted:
        by_key.pop(key, None)
    entity = {"rep": "representation", "comp": "component", "loc": "location"}
    for key, row in diff.puts.items():
        by_key[key] = {**row, "entity_type": entity[key[0]]}
    return list(by_key.values())


def rid(external_id: str) -> str:
    return rendition_representation_id(T, A, external_id)


def test_the_first_snapshot_adds_retires_the_intake_and_moves_the_identity():
    stored, plan, diff = write(intake_rows(), snapshot(rendition("r1", playing=True)))
    assert diff.added == [rid("r1")]
    assert diff.retired_intake_id == "rep-intake"
    assert rep_key("rep-intake") in diff.deletes
    assert diff.identity_delete == (
        loc_key("rep-intake", "comp-1", "loc-1"),
        "2026-11-01T00:00:00Z",
    )
    moved = diff.puts[diff.identity_put]
    assert moved["identity"] is True and moved["uri"] == URI
    assert plan.rows[rep_key(rid("r1"))]["provenance"] == {"origin": "connector"}
    assert plan.rows[rep_key(rid("r1"))]["group_key"] == "g"
    # core + META + component + rendition location + identity put, two deletes
    # (intake META, component), and the identity delete + LOCPTR.
    assert diff.item_count() == 1 + 4 + 2 + 2


def test_the_same_snapshot_again_changes_nothing():
    rows = intake_rows()
    _, _, first = write(rows, snapshot(rendition("r1", playing=True)))
    after = apply(rows, first)
    _, _, again = write(after, snapshot(rendition("r1", playing=True)))
    assert not again.changed
    assert again.item_count() == 1


def test_update_remove_restore_and_drop():
    rows = intake_rows()
    snap = snapshot(
        rendition("r1", playing=True, members=["r1", "a1"]), rendition("r2", playing=False)
    )
    _, _, d1 = write(rows, snap)
    rows = apply(rows, d1)

    changed = rendition("r1", playing=True, members=["r1"])  # a1 dropped
    _, _, d2 = write(rows, snapshot(changed))
    assert d2.updated == [rid("r1")]
    assert d2.removed == [rid("r2")]
    dropped = [k for k in d2.deletes if k[0] == "comp"]
    assert len(dropped) == 1
    rows = apply(rows, d2)
    meta = next(
        r
        for r in rows
        if r.get("representation_id") == rid("r2") and r["entity_type"] == "representation"
    )
    assert meta["status"] == "removed" and meta["removed_at"] == NOW

    _, _, d3 = write(rows, snapshot(changed, rendition("r2", playing=False)))
    assert d3.restored == [rid("r2")] and d3.removed == []


def _removed_rows(days_ago: float) -> list[dict]:
    rows = intake_rows()
    _, _, d1 = write(rows, snapshot(rendition("r1", playing=True), rendition("r2", playing=False)))
    rows = apply(rows, d1)
    _, _, d2 = write(rows, snapshot(rendition("r1", playing=True)))
    rows = apply(rows, d2)
    stamp = (NOW_DT - timedelta(days=days_ago)).isoformat()
    for row in rows:
        if row.get("representation_id") == rid("r2") and row["entity_type"] == "representation":
            row["removed_at"] = stamp
    return rows


def test_a_removed_rendition_is_purged_only_after_the_hold():
    held = _removed_rows(ASSET_TRASH_RETENTION_DAYS - 1)
    _, _, kept = write(held, snapshot(rendition("r1", playing=True)))
    assert kept.purged == [] and not kept.changed

    expired = _removed_rows(ASSET_TRASH_RETENTION_DAYS + 1)
    _, _, purged = write(expired, snapshot(rendition("r1", playing=True)))
    assert purged.purged == [rid("r2")]
    assert {k[1] for k in purged.purge_deletes} == {rid("r2")}
    assert len(purged.purge_deletes) == 3  # META, component, rendition location


def test_nothing_is_purged_under_a_legal_hold():
    expired = _removed_rows(ASSET_TRASH_RETENTION_DAYS + 1)
    _, _, diff = write(expired, snapshot(rendition("r1", playing=True)), legal_hold=True)
    assert diff.purged == [] and not diff.purge_deletes


def test_a_hold_of_zero_purges_in_the_write_that_removes():
    rows = intake_rows()
    _, _, d1 = write(rows, snapshot(rendition("r1", playing=True), rendition("r2", playing=False)))
    rows = apply(rows, d1)
    _, _, d2 = write(rows, snapshot(rendition("r1", playing=True)), retention_days=0)
    assert d2.purged == [rid("r2")] and d2.removed == []
    assert not any(k[1] == rid("r2") for k in d2.puts)


def test_deferring_purges_keeps_the_rest_of_the_write():
    expired = _removed_rows(ASSET_TRASH_RETENTION_DAYS + 1)
    changed = rendition("r1", playing=True)
    changed["label"] = "renamed"
    _, _, diff = write(expired, snapshot(changed))
    before = diff.item_count()
    diff.defer_purges()
    assert diff.item_count() == before - 3 and diff.purged == []
    assert diff.updated == [rid("r1")]


def test_the_trash_hold_rule():
    now = datetime(2026, 11, 11, tzinfo=UTC).timestamp()
    old = (datetime(2026, 11, 11, tzinfo=UTC) - timedelta(days=30)).isoformat()
    assert trash_hold_elapsed(old, now_epoch=now, legal_hold=False)
    assert not trash_hold_elapsed(old, now_epoch=now, legal_hold=True)
    assert not trash_hold_elapsed(None, now_epoch=now, legal_hold=False)
    assert not trash_hold_elapsed("not a time", now_epoch=now, legal_hold=False)
    assert trash_hold_elapsed(None, now_epoch=now, legal_hold=False, retention_days=0)


def test_covers_range_is_open_ended_while_growing():
    from domain.source_renditions import covered_range, covers_range

    growing = {"source_rendition": {"state": "growing", "timerange": {"start": "10", "end": "20"}}}
    stopped = {"source_rendition": {"state": "stopped", "timerange": {"start": "10", "end": "20"}}}
    assert covers_range(growing, 15, 40)
    assert not covers_range(stopped, 15, 40)
    assert covered_range(stopped, 15, 40) == {"start": "15", "end": "20"}
    assert covered_range(stopped, 20, 40) is None
    assert covered_range({"source_rendition": {"state": "descriptive"}}, 0, 1) is None
