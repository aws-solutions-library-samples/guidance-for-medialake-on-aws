"""What a real Box account does to the change list: duplicated events (same event_id),
events out of order within a page, a new version as a plain ITEM_UPLOAD, a folder created as
ITEM_CREATE. The worker judges the item's current state, never the order of the events."""

from __future__ import annotations

from tests.test_worker_tick import setup, tick
from tests.world import PREFIX


def test_duplicated_events_with_one_event_id_cause_one_look_up(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "10", event="ITEM_UPLOAD")
    for _ in range(3):
        box.events.append(dict(box.events[-1]))  # same event_id, 2-4 times
    before = len([c for c in box.calls if c == ("get_file", "103")])
    result = tick(worker)
    assert result["changes"]["events"] == 1
    assert len([c for c in box.calls if c == ("get_file", "103")]) - before == 1
    assert [m["fileId"] for m in sqs.messages] == ["103"]


def test_replaying_the_same_events_changes_nothing(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "10", event="ITEM_UPLOAD")
    tick(worker)
    sqs.sent.clear()
    worker.rows.update_stream({"position": str(len(box.events) - 1)})  # read it again
    tick(worker)
    assert sqs.sent == []  # the file is already queued: not queued twice
    assert worker.rows.file("103")["status"] == "queued"


def test_out_of_order_events_are_judged_by_the_current_state(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    # rename -> new version -> trash -> restore, but the page lists them scrambled.
    box.rename("100", "b.mov")
    box.new_version("100", b"second", "v2")
    box.trash("100")
    box.restore("100")
    first = box.events[len(box.events) - 4 :]
    box.events[-4:] = [first[0], first[2], first[3], first[1], first[1], first[1]]
    tick(worker)
    row = worker.rows.file("100")
    assert row["name"] == "b.mov" and row["status"] == "queued"  # active, new version queued
    assert [(m["versionId"], m["kind"]) for m in sqs.messages] == [("v2", "update")]
    assert sqs.messages[0]["key"] == f"{PREFIX}100/a.mov"


def test_trash_listed_after_restore_does_not_remove_a_restored_file(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.trash("100")
    box.restore("100")
    box.events.reverse()  # restore first, trash last
    tick(worker)
    assert worker.rows.file("100")["status"] == "copied"


def test_trash_listed_before_restore_of_a_file_that_ended_trashed(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.restore("100")
    box.trash("100")
    box.events.reverse()
    tick(worker)
    assert worker.rows.file("100")["status"] == "removed"


def test_an_upload_of_a_file_with_a_row_is_a_version_and_one_without_is_new(
    make_worker, table, box, sqs
):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.new_version("100", b"v2 bytes", "v2")  # ITEM_UPLOAD, new file_version.id
    box.add_file("103", "brand-new.mov", "10", event="ITEM_UPLOAD")  # ITEM_UPLOAD too
    tick(worker)
    kinds = {m["fileId"]: m["kind"] for m in sqs.messages}
    assert kinds == {"100": "update", "103": "new"}


def test_a_created_folder_is_walked_when_it_is_in_a_watched_folder(
    make_worker, table, box, sqs, lam
):
    worker = setup(make_worker, table, box, sqs)
    box.add_folder("50", "Fresh", parent="10")
    box.add_file("500", "f.mov", "50")
    box.event("ITEM_CREATE", "50")
    tick(worker)
    worker.dispatch(lam.invoked[-1])
    assert [m["fileId"] for m in sqs.messages] == ["500"]


def test_a_created_folder_elsewhere_is_ignored(make_worker, table, box, sqs, lam):
    worker = setup(make_worker, table, box, sqs)
    before = len(lam.invoked)
    box.add_folder("51", "Elsewhere2", parent="20")
    box.event("ITEM_CREATE", "51")
    tick(worker)
    assert len(lam.invoked) == before


# ---------------------------------------------------------------- event snapshots


def snap_setup(make_worker, table, box, sqs):
    box.snapshots = True
    worker = setup(make_worker, table, box, sqs)
    box.calls.clear()
    return worker


def gets(box, kind="get_file"):
    return [c for c in box.calls if c[0] == kind]


def test_a_burst_listed_out_of_order_is_applied_by_sequence_without_a_get(
    make_worker, table, box, sqs
):
    worker = snap_setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1", "seq": 0})
    box.rename("100", "b.mov")  # seq 1
    box.new_version("100", b"second", "v2")  # seq 2
    box.trash("100")  # seq 3
    box.restore("100")  # seq 4
    rename, upload, trash, restore = box.events[-4:]
    # TRASH (3) is listed before UPLOAD (2), as a live account did.
    box.events[-4:] = [rename, trash, restore, upload, upload, upload]
    tick(worker)
    assert gets(box) == []  # the snapshots were applied as they came
    row = worker.rows.file("100")
    # The highest snapshot is the restore: active, v2, named b.mov. v2 is queued.
    assert row["seq"] == 4 and row["name"] == "b.mov" and row["status"] == "queued"
    assert [(m["versionId"], m["kind"]) for m in sqs.messages] == [("v2", "update")]


def test_a_stale_snapshot_is_skipped_by_the_stored_sequence(make_worker, table, box, sqs):
    worker = snap_setup(make_worker, table, box, sqs)
    worker.rows.update_file(
        "100", {"status": "copied", "copied_version_id": "v1", "seq": 5, "name": "a.mov"}
    )
    box.rename("100", "old-news.mov")  # seq 1: older than what the row has applied
    tick(worker)
    assert worker.rows.file("100")["name"] == "a.mov"
    assert worker.rows.get("FACTS#100") is None


def test_a_snapshot_seen_again_on_a_later_page_does_nothing(make_worker, table, box, sqs):
    worker = snap_setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "10", event="ITEM_UPLOAD")
    tick(worker)
    sqs.sent.clear()
    box.events.append(dict(box.events[-1], event_id="again"))  # a late repeat, new id
    tick(worker)
    assert sqs.sent == []
    assert worker.rows.file("103")["seq"] == 0


def test_a_trashed_snapshot_is_applied_without_a_get(make_worker, table, box, sqs):
    worker = snap_setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1", "seq": 0})
    box.trash("100")
    tick(worker)
    assert gets(box) == []  # a trashed file answers 404 on GET: the snapshot is trusted
    assert worker.rows.file("100")["status"] == "removed"
    assert worker.rows.get("FACTS#100") is not None


def test_an_event_without_a_sequence_is_read_again(make_worker, table, box, sqs):
    worker = snap_setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "10")
    box.events.append(
        {"event_id": "x", "event_type": "ITEM_UPLOAD", "source": {"type": "file", "id": "103"}}
    )
    tick(worker)
    assert gets(box) == [("get_file", "103")]
    assert [m["fileId"] for m in sqs.messages] == ["103"]


def test_a_new_file_in_scope_is_applied_from_its_snapshot(make_worker, table, box, sqs):
    worker = snap_setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "11", event="ITEM_UPLOAD")
    tick(worker)
    assert gets(box) == []
    row = worker.rows.file("103")
    assert row["folder_path"] == "/Marketing/Spring" and row["status"] == "queued"


def test_a_folder_rename_refreshes_the_subtree_paths_from_its_snapshot(
    make_worker, table, box, sqs, lam
):
    worker = snap_setup(make_worker, table, box, sqs)
    worker.rows.update_file(
        "102", {"status": "copied", "copied_version_id": "v1", "name": "c.mov", "seq": 0}
    )
    box.items["11"]["name"] = "Summer"
    box._bump("11")
    box.event("ITEM_RENAME", "11")
    tick(worker)
    assert gets(box, "get_folder") == []  # the event told what the folder is now
    job = lam.invoked[-1]
    assert job["action"] == "walk"
    stored = worker.rows.walk(job["jobId"])
    assert stored["queue"] == [{"ref": "10", "folder": "11"}]  # that subtree only
    worker.dispatch(job)
    assert worker.rows.file("102")["folder_path"] == "/Marketing/Summer"
    assert worker.rows.get("FACTS#102") is not None
    assert worker.rows.walk(job["jobId"]) is None


def test_a_trashed_folder_snapshot_marks_its_files_removed_without_a_get(
    make_worker, table, box, sqs
):
    worker = snap_setup(make_worker, table, box, sqs)
    worker.rows.update_file("102", {"status": "copied", "copied_version_id": "v1"})
    box.trash("11")
    tick(worker)
    assert gets(box, "get_folder") == []
    assert worker.rows.file("102")["status"] == "removed"
