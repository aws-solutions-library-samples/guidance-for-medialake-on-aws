"""``tick``: the change list, the safety nets and the folder stamps."""

from __future__ import annotations

from datetime import timedelta

import pytest
from box_errors import BoxSignInLost
from errors import WorkerError

from tests import world
from tests.world import NOW, watch


def setup(make_worker, table, box, sqs, **config):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_folder("20", "Elsewhere")
    box.add_file("100", "a.mov", "10")
    box.add_file("102", "c.mov", "11")
    watch(table, "10")
    worker = make_worker(config=world.config(**config)) if config else make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    sqs.sent.clear()
    return worker


def tick(worker):
    return worker.dispatch({"action": "tick"})


def test_the_first_tick_follows_from_now_and_copies_nothing(make_worker, table, box, sqs):
    box.add_folder("10", "Marketing")
    box.add_file("100", "old.mov", "10", event="ITEM_UPLOAD")
    watch(table, "10")
    worker = make_worker()
    result = tick(worker)
    assert result["changes"] == {"started": True}
    assert worker.rows.stream()["position"] == "1"
    assert sqs.sent == []


def test_a_tick_with_nothing_watched_does_nothing(make_worker):
    assert tick(make_worker()) == {"watched": 0}


def test_a_new_file_is_copied(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.add_file("103", "new.mov", "11", event="ITEM_CREATE")
    result = tick(worker)
    assert result["changes"]["files"] == 1
    assert [m["fileId"] for m in sqs.messages] == ["103"]
    assert worker.rows.file("103")["folder_path"] == "/Marketing/Spring"
    # The same event is not applied twice: the position moved.
    sqs.sent.clear()
    tick(worker)
    assert sqs.sent == []


def test_a_file_outside_the_watched_folders_is_ignored(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.add_file("200", "x.mov", "20", event="ITEM_UPLOAD")
    tick(worker)
    assert sqs.sent == [] and worker.rows.file("200") is None


def test_a_new_version_is_copied_again_at_the_same_key(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.new_version("100", b"second", "v2")
    tick(worker)
    message = sqs.messages[0]
    assert message["fileId"] == "100" and message["versionId"] == "v2"
    assert message["kind"] == "update"
    assert message["key"] == f"{world.PREFIX}100/a.mov"


def test_a_rename_is_reported_as_facts_and_never_moves_the_key(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.rename("100", "renamed.mov")
    tick(worker)
    row = worker.rows.file("100")
    assert row["name"] == "renamed.mov" and row["key"] == f"{world.PREFIX}100/a.mov"
    assert worker.rows.get("FACTS#100") is not None
    assert sqs.sent == []


def test_a_move_between_folders_updates_the_path(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.move("100", "11")
    tick(worker)
    assert worker.rows.file("100")["folder_path"] == "/Marketing/Spring"
    assert worker.rows.get("FACTS#100") is not None


def test_a_trashed_file_is_marked_removed_and_restore_clears_it(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.trash("100")
    tick(worker)
    assert worker.rows.file("100")["status"] == "removed"
    assert worker.rows.get("FACTS#100") is not None
    worker.rows.delete("FACTS#100")
    box.restore("100")
    tick(worker)
    assert worker.rows.file("100")["status"] == "copied"
    assert worker.rows.get("FACTS#100") is not None
    assert sqs.sent == []  # the version is already copied


def test_a_permanently_deleted_file_is_removed(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.delete("100")
    tick(worker)
    assert worker.rows.file("100")["status"] == "removed"


def test_a_file_moved_out_of_every_watched_folder_counts_as_deleted(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    box.move("100", "20")
    tick(worker)
    assert worker.rows.file("100")["status"] == "removed"


def test_a_file_never_copied_is_removed_without_a_report(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.trash("100")
    tick(worker)
    assert worker.rows.file("100")["status"] == "removed"
    assert worker.rows.get("FACTS#100") is None


def test_files_of_an_unwatched_folder_are_left_alone(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    worker.rows.delete("SOURCE#10")
    watch(table, "20")
    box.trash("100")
    tick(worker)
    assert worker.rows.file("100")["status"] == "copied"


def test_a_trashed_folder_removes_the_files_under_it(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("102", {"status": "copied", "copied_version_id": "v1"})
    box.trash("11")
    tick(worker)
    assert worker.rows.file("102")["status"] == "removed"
    assert worker.rows.get("FACTS#102") is not None


def test_a_folder_moved_out_removes_its_files_and_one_moved_in_is_walked(
    make_worker, table, box, sqs, lam
):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("102", {"status": "copied", "copied_version_id": "v1"})
    box.move("11", "20")
    tick(worker)
    assert worker.rows.file("102")["status"] == "removed"
    box.add_folder("30", "Fresh", parent="20")
    box.add_file("300", "f.mov", "30")
    box.move("30", "10")
    tick(worker)
    walk = lam.invoked[-1]
    assert walk["action"] == "walk"
    worker.dispatch(walk)
    assert "300" in [m["fileId"] for m in sqs.messages]


def test_a_renamed_folder_walks_to_refresh_its_paths(make_worker, table, box, sqs, lam):
    worker = setup(make_worker, table, box, sqs)
    worker.rows.update_file("102", {"status": "copied", "copied_version_id": "v1", "name": "c.mov"})
    box.items["11"]["name"] = "Summer"
    box.event("ITEM_RENAME", "11")
    tick(worker)
    worker.dispatch(lam.invoked[-1])
    assert worker.rows.file("102")["folder_path"] == "/Marketing/Summer"
    assert worker.rows.get("FACTS#102") is not None


def test_an_unrelated_folder_event_costs_no_scan(make_worker, table, box, sqs, monkeypatch):
    worker = setup(make_worker, table, box, sqs)
    box.add_folder("40", "Unrelated")
    box.event("ITEM_RENAME", "40")
    scanned = []
    monkeypatch.setattr(
        type(worker.rows), "files_under", lambda self, folder: scanned.append(folder) or iter(())
    )
    tick(worker)
    assert scanned == []


def test_an_expired_position_takes_a_new_one_and_walks_everything(
    make_worker, table, box, sqs, lam
):
    worker = setup(make_worker, table, box, sqs)
    box.add_file("104", "missed.mov", "10")  # no event: it happened in the gap
    box.expired = True
    result = tick(worker)
    assert result["changes"]["expired"] is True
    assert worker.rows.stream()["position"] == str(len(box.events))
    worker.dispatch(lam.invoked[-1])
    assert "104" in [m["fileId"] for m in sqs.messages]


def test_irrelevant_events_are_ignored(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    box.events.append(
        {"event_id": "x", "event_type": "COMMENT_CREATE", "source": {"type": "file", "id": "100"}}
    )
    result = tick(worker)
    assert result["changes"]["files"] == 0


def test_every_tick_stamps_the_folders_observed(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    tick(worker)
    state = worker.rows.source_state("10")
    assert state["observed_at"] == "2026-12-09T12:00:00Z"
    assert state["report_interval"] == 60 and state["failure_count"] == 0
    assert "error" not in state and state["succeeded_at"]


def test_a_lost_sign_in_is_recorded_on_the_folders_not_raised(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)

    def boom(*args, **kwargs):
        raise BoxSignInLost("no", status=401)

    box.get_events = boom
    result = tick(worker)
    assert result["error"]["code"] == "BOX_SIGN_IN_LOST"
    state = worker.rows.source_state("10")
    assert state["error"]["code"] == "BOX_SIGN_IN_LOST" and state["failure_count"] == 1
    assert worker.platform.forgotten == ["int-1"]
    # The lock is released: the next tick runs.
    box.get_events = type(box).get_events.__get__(box)
    assert "error" not in tick(worker)


def test_two_ticks_never_run_together(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    assert worker._lock() is True
    assert tick(worker)["skipped"] == "another tick is running"
    worker._unlock()
    assert "skipped" not in tick(worker)


def test_a_folder_without_a_first_walk_gets_one(make_worker, table, box, sqs, lam):
    box.add_folder("10", "Marketing")
    watch(table, "10")
    worker = make_worker()
    result = tick(worker)
    assert result["walks"] == {"started": 1, "resumed": 0}
    assert lam.invoked == [{"action": "observe", "sourceRef": "10"}]


def test_a_walk_that_went_quiet_is_resumed(make_worker, table, box, sqs, lam):
    worker = setup(make_worker, table, box, sqs)
    stale = (NOW - timedelta(hours=1)).isoformat()
    worker.rows.save_walk(
        "job1", {"kind": "folder", "queue": [], "cursor": None, "updated_at": stale}
    )
    result = tick(worker)
    assert result["walks"]["resumed"] == 1
    assert lam.invoked[-1] == {"action": "walk", "jobId": "job1"}


def test_the_scheduled_full_sync_runs_when_due(make_worker, table, box, sqs, lam):
    worker = setup(make_worker, table, box, sqs, fullSyncSchedule="daily")
    assert tick(worker)["scheduled"] is False  # the first tick starts the count
    worker.rows.update_stream({"full_sync_at": (NOW - timedelta(days=2)).isoformat()})
    assert tick(worker)["scheduled"] is True
    walk = lam.invoked[-1]
    assert walk["action"] == "walk"
    assert worker.rows.walk(walk["jobId"])["kind"] == "scheduled"
    assert tick(worker)["scheduled"] is False  # not due again


def test_a_misconfigured_worker_answers_an_error(make_worker):
    worker = make_worker(config="{}")
    with pytest.raises(WorkerError) as err:
        worker.dispatch({"action": "tick"})
    assert err.value.code == "CONNECTOR_MISCONFIGURED"


# ------------------------------------------------------------ stale queued files (Q5)

HOUR = timedelta(hours=1)


def _queued(worker, file_id, *, age, version="v1", **extra):
    stamp = (NOW - age).isoformat().replace("+00:00", "Z")
    worker.rows.update_file(
        file_id,
        {
            "status": "queued",
            "name": f"{file_id}.mov",
            "size": 3,
            "key": f"{world.PREFIX}{file_id}/{file_id}.mov",
            "queued_version_id": version,
            "version_id": version,
            "queued_at": stamp,
            "source_ref": "10",
            "ancestors": ["10"],
            "parent_id": "10",
            "folder_path": "/Marketing",
            "attempts": 0,
            **extra,
        },
    )


def test_a_file_queued_over_an_hour_is_queued_again_by_the_check(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    _queued(worker, "900", age=HOUR + timedelta(minutes=1))
    _queued(worker, "901", age=timedelta(minutes=30))
    result = tick(worker)
    assert result["stale"] == {"requeued": 1, "busy": 0}
    assert [m["fileId"] for m in sqs.messages] == ["900"]
    assert sqs.messages[0]["versionId"] == "v1" and sqs.messages[0]["kind"] == "new"
    # queued_at restarted, so the next check leaves it alone
    sqs.sent.clear()
    assert tick(worker)["stale"]["requeued"] == 0 and sqs.sent == []


def test_the_check_queues_at_most_fifty_oldest_first(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    for n in range(60):
        _queued(worker, str(1000 + n), age=HOUR + timedelta(minutes=60 - n))
    assert tick(worker)["stale"]["requeued"] == 50
    sent = [m["fileId"] for m in sqs.messages]
    assert sent == [str(1000 + n) for n in range(50)]  # the 50 oldest
    sqs.sent.clear()
    assert tick(worker)["stale"]["requeued"] == 10


def test_a_file_a_copy_run_is_working_on_is_not_queued_again(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    _queued(worker, "900", age=HOUR * 3, version="v7")
    _queued(worker, "901", age=HOUR * 3, version="v7")
    worker.rows.table.put_item(Item={"PK": world.PK, "SK": "COPY#900-v7-r1", "status": "running"})
    worker.rows.table.put_item(Item={"PK": world.PK, "SK": "COPY#901-v7", "status": "done"})
    result = tick(worker)
    assert result["stale"] == {"requeued": 1, "busy": 1}
    assert [m["fileId"] for m in sqs.messages] == ["901"]


def test_a_failed_file_stays_parked(make_worker, table, box, sqs):
    worker = setup(make_worker, table, box, sqs)
    _queued(worker, "900", age=HOUR * 5, status="failed", failed_version_id="v1")
    assert tick(worker)["stale"]["requeued"] == 0 and sqs.sent == []
