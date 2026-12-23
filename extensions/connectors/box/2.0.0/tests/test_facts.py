"""Reporting what only Box knows to the asset."""

from __future__ import annotations

from datetime import timedelta

from tests import world
from tests.world import NOW, PREFIX, watch

KEY = f"{PREFIX}100/a.mov"


def copied(make_worker, table, box):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_file("100", "a.mov", "11")
    watch(table, "10")
    worker = make_worker()
    worker.rows.update_file(
        "100",
        {
            "status": "copied",
            "copied_version_id": "v1",
            "key": KEY,
            "name": "a.mov",
            "source_ref": "10",
        },
    )
    worker.rows.mark_facts("100", NOW)
    return worker


def run(worker):
    from facts import report_pending

    return report_pending(worker.ctx(worker.settings()), worker.platform)


def test_facts_wait_until_the_asset_is_registered(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    assert run(worker) == {"reported": 0, "waiting": 1, "dropped": 0}
    marker = worker.rows.get("FACTS#100")
    assert marker["attempts"] == 1 and marker["next_at"]
    assert platform.facts == []
    # Not tried again before its time.
    assert run(worker)["waiting"] == 1 and marker["attempts"] == 1


def test_facts_are_reported_once_the_asset_exists(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"
    assert run(worker)["reported"] == 1
    # The asset is found under this connector's own root (the landing bucket's), by the
    # copy's key, never another connector's.
    assert platform.lookups == [(world.CONNECTOR_ID, KEY)]
    asset_id, body = platform.facts[0]
    assert asset_id == "asset-1"
    assert body["fileId"] == "100" and body["name"] == "a.mov"
    assert body["path"] == "/Marketing/Spring" and body["versionId"] == "v1"
    assert body["owner"] == "Ada" and body["description"] == "a file"
    assert body["sequence"] == 0 and body["followName"] is True
    assert body["sourceCreatedAt"] and body["sourceModifiedAt"]
    assert "removedAtSource" not in body
    # The Original location: files/{fileId}, the Box file version, available.
    assert body["location"] == {"key": "files/100", "versionId": "v1", "state": "available"}
    assert worker.rows.get("FACTS#100") is None
    assert worker.rows.file("100")["asset_id"] == "asset-1"


def test_an_asset_registered_under_another_root_is_not_found(make_worker, table, box, platform):
    """Deny: the lookup names this connector's own id; an asset under any other root (an
    S3 connector's, say) is not this connector's copy and nothing is reported to it."""
    worker = copied(make_worker, table, box)
    platform.registered_root = "s3-1"  # the same key, registered under another connector
    platform.assets[KEY] = "asset-1"
    assert run(worker) == {"reported": 0, "waiting": 1, "dropped": 0}
    assert platform.facts == []
    assert platform.lookups == [(world.CONNECTOR_ID, KEY)]


def test_keep_rename_does_not_follow_the_name(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.connector_config = world.config(onSourceRename="keep")
    platform.assets[KEY] = "asset-1"
    run(worker)
    assert platform.facts[0][1]["followName"] is False
    assert platform.facts[0][1]["name"] == "a.mov"  # still recorded


def test_a_removal_is_reported_with_the_deletion_choice(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.connector_config = world.config(onSourceDelete="trash")
    worker.rows.update_file("100", {"status": "removed", "asset_id": "asset-1"})
    run(worker)
    assert platform.facts == [
        (
            "asset-1",
            {
                "fileId": "100",
                "removedAtSource": True,
                "onRemoved": "trash",
                # Box removed the file: the Original location is deleted, at the version copied.
                "location": {"key": "files/100", "versionId": "v1", "state": "deleted"},
            },
        )
    ]
    assert worker.rows.file("100")["removed_reported"] is True


def test_a_restored_file_clears_the_mark(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.rows.update_file("100", {"asset_id": "asset-1", "removed_reported": True})
    run(worker)
    assert platform.facts[0][1]["removedAtSource"] is False
    assert platform.facts[0][1]["location"]["state"] == "available"  # back in Box
    assert "removed_reported" not in worker.rows.file("100")


def test_a_file_gone_from_box_is_reported_removed(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.rows.update_file("100", {"asset_id": "asset-1"})
    box.delete("100")
    run(worker)
    assert platform.facts[0][1]["removedAtSource"] is True
    assert platform.facts[0][1]["location"] == {
        "key": "files/100",
        "versionId": "v1",
        "state": "deleted",
    }


def test_a_stale_report_is_done(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"
    platform.facts_result = "stale"
    assert run(worker)["reported"] == 1


def test_a_vanished_asset_is_tried_again(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"
    platform.facts_result = "missing"
    assert run(worker)["waiting"] == 1


def test_a_marker_with_no_asset_after_two_days_is_dropped(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.rows.update(
        "FACTS#100", sets={"since": (NOW - timedelta(days=3)).isoformat().replace("+00:00", "Z")}
    )
    assert run(worker)["dropped"] == 1
    assert worker.rows.get("FACTS#100") is None


def test_a_marker_for_a_file_never_copied_is_dropped(make_worker, table, box):
    worker = copied(make_worker, table, box)
    worker.rows.update_file("100", {"status": "queued"}, removes=("copied_version_id",))
    assert run(worker)["dropped"] == 1


def test_the_tick_reports_what_is_waiting_and_a_failure_is_retried(
    make_worker, table, box, platform
):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"

    def boom(asset_id, body):
        raise RuntimeError("api down")

    platform.put_source_facts = boom
    assert run(worker)["waiting"] == 1
    assert worker.rows.get("FACTS#100") is not None


def test_at_most_fifty_markers_are_worked_per_tick(make_worker, table, box, platform):
    from facts import MAX_PER_TICK

    worker = copied(make_worker, table, box)
    for n in range(MAX_PER_TICK + 5):
        fid = str(500 + n)
        worker.rows.update_file(fid, {"status": "copied", "copied_version_id": "v1", "key": "k"})
        worker.rows.mark_facts(fid, NOW)
    counts = run(worker)
    assert counts["reported"] + counts["waiting"] + counts["dropped"] == MAX_PER_TICK
