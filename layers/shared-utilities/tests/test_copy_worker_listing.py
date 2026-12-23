"""The resumable listing: count, then copy; the re-list compare; resume; sync reports."""

from __future__ import annotations

import pytest
from copy_worker_world import SignInLost, make_aws, make_world
from moto import mock_aws
from shared_utilities.copy_worker import listing, syncjob
from shared_utilities.copy_worker.objects import consider
from shared_utilities.copy_worker.state import COPIED, REMOVED, file_id_of


@pytest.fixture
def world():
    with mock_aws():
        s3, table = make_aws()
        yield make_world(s3, table)


def run(world, mode, kind=listing.KIND_SYNC, sync_id="s1", remaining=lambda: 900.0):
    ctx = world.ctx()
    if sync_id:
        syncjob.create(world.rows, sync_id, mode)
    job = listing.start_job(ctx, mode, kind, sync_id=sync_id)
    return job, listing.run_job(ctx, world.platform, job, remaining, world.continued.append)


def mark_copied(world, name):
    """What the copy function leaves after a copy."""
    facts = world.store.describe(name)
    world.rows.update_file(
        file_id_of(name),
        {
            "status": COPIED,
            "name": name,
            "key": name,
            "copied_version_id": facts.version,
            "version_id": facts.version,
        },
    )


def test_count_reports_objects_and_bytes_and_writes_no_object_row(world):
    world.store.put("a/1.mov", b"12345")
    world.store.put("a/2.mov", b"123")
    world.store.put("dir/")
    result = run(world, "count")[1]
    assert result["done"] is True
    assert world.copies == []
    assert list(world.rows.query("FILE#")) == []
    final = world.platform.reports[-1]
    assert final["status"] == "completed"
    assert final["stats"]["total_objects_scanned"] == 2
    assert final["stats"]["total_bytes_scanned"] == 8
    assert final["stats"]["bytes_copied"] == 0
    assert (world.rows.stream() or {}).get("last_count_at")
    assert not (world.rows.stream() or {}).get("first_copy_at")


def test_count_leaves_every_object_new_for_the_copy_that_follows(world):
    world.store.put("a.mov")
    run(world, "count")
    run(world, "copy", sync_id="s2")
    assert [m["name"] for m, _ in world.copies] == ["a.mov"]
    assert world.copies[0][0]["kind"] == "new"
    assert world.copies[0][0]["syncId"] == "s2"


def test_count_does_not_count_what_the_patterns_exclude(world):
    world.settings = type(world.settings)(source="b", exclude=("*.tmp",))
    world.store.put("a.mov", b"1")
    world.store.put("a.tmp", b"22")
    run(world, "count")
    stats = world.platform.reports[-1]["stats"]
    assert (stats["total_objects_scanned"], stats["total_bytes_scanned"]) == (1, 1)
    assert stats["objects_skipped"] == 1


def test_copy_queues_new_and_changed_objects_and_leaves_copied_ones(world):
    world.store.put("a.mov")
    world.store.put("b.mov")
    world.store.put("c.mov")
    mark_copied(world, "a.mov")
    mark_copied(world, "b.mov")
    world.store.put("b.mov", b"new bytes")  # a new generation
    run(world, "copy")
    queued = {m["name"]: m["kind"] for m, _ in world.copies}
    assert queued == {"b.mov": "update", "c.mov": "new"}
    row = world.rows.sync_job("s1")
    assert row["outstanding"] == 2
    assert row["skipped"] == 1
    assert world.platform.reports[-1]["status"] == "running"  # copies are still out


def test_a_listing_copies_nothing_for_a_new_version_with_the_same_bytes(world):
    world.store.checksum_algorithm = "md5"
    world.store.put("a.mov", b"same")
    world.store.put("b.mov", b"other")
    for name in ("a.mov", "b.mov"):
        mark_copied(world, name)
        facts = world.store.describe(name)
        world.rows.update_file(
            file_id_of(name), {"size": facts.size, "copied_checksum": facts.checksum.encode()}
        )
    new = world.store.put("a.mov", b"same")  # a metadata change: a new version, the same bytes
    run(world, "copy")
    assert world.copies == []
    row = world.rows.sync_job("s1")
    assert (row["scanned"], row["skipped"]) == (2, 2)
    assert row.get("outstanding", 0) == 0
    assert world.rows.file(file_id_of("a.mov"))["copied_version_id"] == new
    assert [m["fileId"] for m, _ in world.reports] == [file_id_of("a.mov")]


def test_the_sync_finishes_when_the_last_copy_ends(world):
    world.store.put("a.mov", b"abc")
    run(world, "copy")
    assert not any(r["status"] == "completed" for r in world.platform.reports)
    syncjob.add(world.rows, "s1", outstanding=-1, processed=1, bytes=3, created=1)
    assert syncjob.try_finish(world.rows, world.platform, "s1") is True
    assert syncjob.try_finish(world.rows, world.platform, "s1") is False  # once only
    last = world.platform.reports[-1]
    assert last["status"] == "completed"
    assert last["stats"]["objects_created"] == 1
    assert last["stats"]["bytes_copied"] == 3


def test_a_copy_listing_marks_the_first_copy_and_the_last_full_check(world):
    world.store.put("a.mov")
    run(world, "copy")
    stream = world.rows.stream()
    assert stream["first_copy_at"] and stream["last_full_check_at"]


def test_an_object_gone_from_the_listing_is_confirmed_then_reported_removed(world):
    world.store.put("a.mov")
    world.store.put("b.mov")
    mark_copied(world, "a.mov")
    mark_copied(world, "b.mov")
    world.store.delete("b.mov")
    world.store.describes.clear()
    run(world, "copy")
    assert world.rows.file(file_id_of("b.mov"))["status"] == REMOVED
    assert world.rows.get(f"FACTS#{file_id_of('b.mov')}") is not None
    assert world.rows.file(file_id_of("a.mov"))["status"] == COPIED
    assert world.store.describes == ["b.mov"]  # asked about the one it did not see
    assert [m["fileId"] for m, _ in world.reports] == [file_id_of("b.mov")]


def test_a_row_the_listing_missed_but_the_store_still_has_is_not_removed(world):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.store.page_size = 1
    world.store.put("b.mov")
    mark_copied(world, "b.mov")
    # A listing that lost b.mov (eventual listing): the store still answers for it.
    original = world.store.list_page
    world.store.list_page = lambda token: (
        [f for f in original(token)[0] if f.name != "b.mov"],
        None,
    )
    run(world, "copy")
    assert world.rows.file(file_id_of("b.mov"))["status"] == COPIED


def test_a_listing_resumes_after_it_runs_out_of_time(world):
    for i in range(5):
        world.store.put(f"o{i}.mov")
    world.store.page_size = 2
    time_left = iter([900.0, 10.0, 900.0, 900.0, 900.0, 900.0, 900.0, 900.0])
    job, first = run(world, "copy", remaining=lambda: next(time_left))
    assert first["continued"] is True
    assert world.continued == [job]
    saved = world.rows.listing(job)
    assert saved["phase"] == "list" and saved["token"] == "4"
    second = listing.run_job(
        world.ctx(), world.platform, job, lambda: 900.0, world.continued.append
    )
    assert second["done"] is True
    assert sorted(m["name"] for m, _ in world.copies) == [f"o{i}.mov" for i in range(5)]
    assert world.rows.listing(job) is None


def test_a_page_of_1000_is_the_unit_of_work(world):
    for i in range(1200):
        world.store.put(f"o{i:04d}")
    world.store.page_size = 1000
    run(world, "count")
    assert world.store.listed_pages == 2
    assert world.platform.reports[-1]["stats"]["total_objects_scanned"] == 1200


def test_a_lost_sign_in_saves_the_place_and_raises(world):
    world.store.put("a.mov")
    world.store.fail_list = SignInLost("no", status=401)
    ctx = world.ctx()
    job = listing.start_job(ctx, "copy", listing.KIND_SYNC)
    with pytest.raises(SignInLost):
        listing.run_job(ctx, world.platform, job, lambda: 900.0, world.continued.append)
    assert world.rows.listing(job) is not None


def test_a_closing_connector_stops_the_listing_and_writes_nothing_more(world):
    world.store.put("a.mov")
    world.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    result = run(world, "copy")[1]
    assert result == {"stopped": "closing"}
    assert world.copies == [] and world.rows.listings() == []


def test_one_bad_object_does_not_stop_the_listing(world):
    world.store.put("a.mov")
    world.store.put("b.mov")
    calls = []

    def flaky(ctx_, name, facts, **kw):
        calls.append(name)
        if name == "a.mov":
            raise RuntimeError("boom")
        return consider(ctx_, name, facts, **kw)

    ctx = world.ctx()
    import shared_utilities.copy_worker.listing as mod

    original = mod.consider
    mod.consider = flaky
    try:
        syncjob.create(world.rows, "s1", "copy")
        job = listing.start_job(ctx, "copy", listing.KIND_SYNC, sync_id="s1")
        result = listing.run_job(ctx, world.platform, job, lambda: 900.0, world.continued.append)
    finally:
        mod.consider = original
    assert result["errors"] == 1
    assert [m["name"] for m, _ in world.copies] == ["b.mov"]
    failure = [f for r in world.platform.reports for f in r.get("failures") or []]
    assert failure and failure[0]["key"] == "a.mov"


def test_a_scheduled_listing_leaves_a_failed_version_parked_and_a_sync_forces_it(world):
    world.store.put("a.mov")
    facts = world.store.describe("a.mov")
    world.rows.update_file(
        file_id_of("a.mov"),
        {"status": "failed", "name": "a.mov", "failed_version_id": facts.version},
    )
    run(world, "copy", kind=listing.KIND_SCHEDULED, sync_id=None)
    assert world.copies == []
    run(world, "copy", kind=listing.KIND_SYNC, sync_id="s9")
    assert [m["name"] for m, _ in world.copies] == ["a.mov"]
