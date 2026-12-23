"""``sync`` and ``sync_retry``: the platform's sync, run by this worker and reported."""

from __future__ import annotations

import pytest
from errors import WorkerError

from tests import world
from tests.world import PREFIX, watch


def prepared(make_worker, table, box):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_folder("20", "Other")
    box.add_file("100", "a.mov", "10")
    box.add_file("102", "c.mov", "11")
    box.add_file("200", "o.mov", "20")
    watch(table, "10")
    watch(table, "20")
    worker = make_worker()
    for ref in ("10", "20"):
        worker.rows.set_source_state(ref, {"initial_walk_at": "2026-12-01T00:00:00Z"})
    return worker


def last(platform):
    return platform.reports[-1]


def test_a_sync_queues_every_file_and_waits_for_the_copies(make_worker, table, box, sqs, platform):
    worker = prepared(make_worker, table, box)
    result = worker.dispatch({"action": "sync", "syncId": "s1"})
    assert result["folders"] == 2 and result["done"] is True
    assert {m["fileId"] for m in sqs.messages} == {"100", "102", "200"}
    assert all(m["syncId"] == "s1" for m in sqs.messages)
    # Walked, but three copies are still out: the job is still running.
    assert last(platform)["status"] == "running"
    assert last(platform)["stats"]["total_objects_scanned"] == 3
    assert last(platform)["stats"]["total_objects_to_process"] == 3
    job = worker.rows.sync_job("s1")
    assert job["walk_done"] is True and job["outstanding"] == 3 and job["status"] == "running"


def test_one_folder_sync_walks_only_that_folder(make_worker, table, box, sqs):
    worker = prepared(make_worker, table, box)
    worker.dispatch({"action": "sync", "syncId": "s1", "sourceRef": "20"})
    assert {m["fileId"] for m in sqs.messages} == {"200"}
    assert worker.rows.sync_job("s1")["scope"] == "20"


def test_a_sync_of_nothing_completes_at_once(make_worker, platform):
    worker = make_worker()
    assert worker.dispatch({"action": "sync", "syncId": "s1"}) == {"syncId": "s1", "folders": 0}
    assert last(platform)["status"] == "completed"


def test_a_sync_skips_files_already_copied(make_worker, table, box, sqs, platform):
    worker = prepared(make_worker, table, box)
    for file_id in ("100", "102", "200"):
        worker.rows.update_file(file_id, {"status": "copied", "copied_version_id": "v1"})
    worker.dispatch({"action": "sync", "syncId": "s1"})
    assert sqs.sent == []
    # Nothing was queued, so the job ends with its walk.
    assert last(platform)["status"] == "completed"
    assert last(platform)["stats"]["objects_skipped"] == 3


def test_a_sync_queues_failed_files_again_but_not_copies_in_flight(make_worker, table, box, sqs):
    worker = prepared(make_worker, table, box)
    worker.rows.update_file(
        "100", {"status": "failed", "failed_version_id": "v1", "version_id": "v1"}
    )
    worker.rows.update_file(
        "102",
        {
            "status": "queued",
            "queued_version_id": "v1",
            "queued_at": world.NOW.isoformat().replace("+00:00", "Z"),
        },
    )
    worker.dispatch({"action": "sync", "syncId": "s1"})
    assert {m["fileId"] for m in sqs.messages} == {"100", "200"}


def test_a_queued_copy_whose_message_was_lost_is_queued_again(make_worker, table, box, sqs):
    worker = prepared(make_worker, table, box)
    worker.rows.update_file(
        "100",
        {"status": "queued", "queued_version_id": "v1", "queued_at": "2026-12-09T09:00:00Z"},
    )
    worker.dispatch({"action": "sync", "syncId": "s1"})
    assert "100" in {m["fileId"] for m in sqs.messages}


def test_the_last_copy_to_end_sends_the_final_report(make_worker, table, box, sqs, platform):
    import syncjob

    worker = prepared(make_worker, table, box)
    worker.dispatch({"action": "sync", "syncId": "s1", "sourceRef": "20"})
    syncjob.add(worker.rows, "s1", outstanding=-1, processed=1, created=1, bytes=9)
    assert syncjob.try_finish(worker.rows, platform, "s1") is True
    final = last(platform)
    assert final["status"] == "completed"
    assert final["stats"]["bytes_copied"] == 9 and final["stats"]["objects_created"] == 1
    # Sent once only.
    assert syncjob.try_finish(worker.rows, platform, "s1") is False


def test_a_failed_walk_ends_the_platforms_job(make_worker, table, box, platform):
    worker = prepared(make_worker, table, box)

    def boom(*a, **k):
        raise RuntimeError("down")

    box.list_folder_page = boom
    with pytest.raises(WorkerError):
        worker.dispatch({"action": "sync", "syncId": "s1"})
    assert last(platform)["status"] == "failed"


def test_a_file_that_cannot_be_queued_is_listed_and_the_walk_goes_on(
    make_worker, table, box, sqs, platform
):
    worker = prepared(make_worker, table, box)
    original = worker._send_copy

    def flaky(message, delay=0):
        if message["fileId"] == "100":
            raise RuntimeError("sqs down")
        original(message, delay)

    worker._send_copy = flaky
    worker.dispatch({"action": "sync", "syncId": "s1"})
    failures = [f for r in platform.reports for f in r.get("failures") or []]
    assert failures == [
        {"key": f"{PREFIX}100/a.mov", "reason": "Could not be queued (RuntimeError)"}
    ]
    assert {m["fileId"] for m in sqs.messages} == {"102", "200"}


def test_sync_retry_queues_the_named_files_again(make_worker, table, box, sqs, platform):
    worker = prepared(make_worker, table, box)
    worker.rows.update_file("100", {"status": "failed", "failed_version_id": "v1"})
    result = worker.dispatch(
        {
            "action": "sync_retry",
            "syncId": "s1",
            "keys": [f"{PREFIX}100/a.mov", "not-a-key", f"{PREFIX}999/gone.mov"],
        }
    )
    assert result == {"syncId": "s1", "queued": 1, "failed": 2}
    message = sqs.messages[0]
    assert message["fileId"] == "100" and message["retryKey"] == f"{PREFIX}100/a.mov"
    reasons = {f["key"]: f["reason"] for f in last(platform)["failures"]}
    assert reasons["not-a-key"] == "The key does not name a Box file"
    assert reasons[f"{PREFIX}999/gone.mov"] == "The file is not in Box any more"


def test_sync_retry_needs_keys(make_worker):
    with pytest.raises(WorkerError):
        make_worker().dispatch({"action": "sync_retry", "syncId": "s1", "keys": "x"})
