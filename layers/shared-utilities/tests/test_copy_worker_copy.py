"""The copy function core with the real copy engine, moto S3 and DynamoDB."""

from __future__ import annotations

import functools

import pytest
from copy_worker_world import CONNECTOR_ID, LANDING, SignInLost, make_aws, make_world
from moto import mock_aws
from shared_utilities.copy_worker import syncjob
from shared_utilities.copy_worker.copy_run import MAX_ATTEMPTS, CopyRun, ledger_id
from shared_utilities.copy_worker.objects import consider
from shared_utilities.copy_worker.state import COPIED, FAILED, REMOVED, file_id_of
from shared_utilities.remote_copy import DynamoCopyLedger, copy_to_s3
from shared_utilities.remote_copy.ledger import CopyState
from shared_utilities.source_copy_tags import parse_source_copy_tags

MIB = 1024 * 1024
PART = 5 * MIB


@pytest.fixture
def world():
    with mock_aws():
        s3, table = make_aws()
        yield make_world(s3, table)


def runner(world, **kw) -> CopyRun:
    args = {
        "rows": world.rows,
        "platform": world.platform,
        "settings": world.settings,
        "store": world.store,
        "s3": world.s3,
        "bucket": LANDING,
        "send": lambda m, d: world.copies.append((m, d)),
        "connector_id": CONNECTOR_ID,
        "source_system": "gcs",
        "remaining": lambda: 1800.0,
        "now": world.clock,
        "send_report": lambda m, d: world.reports.append((m, d)),
        # The smallest part S3 takes, so a few MiB make a multipart copy.
        "copier": functools.partial(copy_to_s3, part_size=PART, parallelism=2),
    }
    args.update(kw)
    return CopyRun(**args)


def queue(world, name, **kw) -> dict:
    """Judge the object and answer the message the control worker would have queued."""
    world.copies.clear()
    consider(world.ctx(), name, world.store.describe(name), **kw)
    assert world.copies, "nothing was queued"
    return world.copies.pop()[0]


def body(world, key) -> bytes:
    return world.s3.get_object(Bucket=LANDING, Key=key)["Body"].read()


def test_a_small_object_is_copied_to_a_key_that_is_its_name_with_the_tags(world):
    name = "raw/2026/a b/ünï.mov"
    world.store.put(name, b"hello world")
    message = queue(world, name)
    assert message["key"] == name and message["fileId"] == file_id_of(name)
    assert runner(world).run(message) == "done"
    assert body(world, name) == b"hello world"
    head = world.s3.get_object_tagging(Bucket=LANDING, Key=name)["TagSet"]
    tags = parse_source_copy_tags({t["Key"]: t["Value"] for t in head})
    assert tags.source_system == "gcs"
    assert tags.connector_id == CONNECTOR_ID
    assert tags.file_id == file_id_of(name)
    assert tags.version_id == message["versionId"]
    assert tags.checksum.algorithm == "crc32c" and len(tags.checksum.value) == 8
    row = world.rows.file(file_id_of(name))
    assert row["status"] == COPIED and row["copied_version_id"] == message["versionId"]
    assert world.rows.get(f"FACTS#{file_id_of(name)}") is not None
    assert world.reports == [({"fileId": file_id_of(name), "attempt": 0}, 15)]


def test_a_sync_counts_the_copy_and_finishes(world):
    world.store.put("a.mov", b"abc")
    syncjob.create(world.rows, "s1", "copy")
    message = queue(world, "a.mov", sync_id="s1")
    syncjob.mark_listing_done(world.rows, "s1")
    runner(world).run(message)
    last = world.platform.reports[-1]
    assert last["status"] == "completed"
    assert last["stats"]["objects_created"] == 1 and last["stats"]["bytes_copied"] == 3


def test_an_overwrite_makes_a_new_version_at_the_same_key(world):
    world.store.put("a.mov", b"one")
    runner(world).run(queue(world, "a.mov"))
    world.store.put("a.mov", b"two!")
    message = queue(world, "a.mov")
    assert message["kind"] == "update"
    assert runner(world).run(message) == "done"
    assert body(world, "a.mov") == b"two!"
    assert world.rows.file(file_id_of("a.mov"))["copied_version_id"] == message["versionId"]


def test_a_message_for_a_version_already_copied_does_nothing(world):
    world.store.put("a.mov", b"one")
    message = queue(world, "a.mov")
    runner(world).run(message)
    world.s3.delete_object(Bucket=LANDING, Key="a.mov")
    assert runner(world).run(message) == "done"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)


def test_an_object_deleted_before_its_copy_makes_no_asset(world):
    world.store.put("a.mov", b"one")
    message = queue(world, "a.mov")
    world.store.delete("a.mov")
    assert runner(world).run(message) == "gone"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)
    assert world.rows.file(file_id_of("a.mov"))["status"] == REMOVED
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is None  # nothing to report


def test_an_object_that_changes_during_the_copy_is_dropped_and_the_newer_one_is_queued(world):
    world.store.put("a.mov", b"x" * (PART + 10))
    message = queue(world, "a.mov")
    real = world.store.read_range

    def changing(facts, start, end):
        if not world.store.objects["a.mov"][1].startswith(b"NEW"):
            world.store.put("a.mov", b"NEW" + b"y" * (PART + 10))
        return real(facts, start, end)

    world.store.read_range = changing
    assert runner(world).run(message) == "changed"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)
    assert not world.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    newer = world.copies[-1][0]
    assert newer["versionId"] != message["versionId"] and newer["kind"] == "new"
    world.store.read_range = real
    assert runner(world).run(newer) == "done"
    assert body(world, "a.mov").startswith(b"NEW")


def test_an_old_versions_copy_that_lands_after_a_newer_ones_has_the_newest_copied_again(world):
    """E49: a store that keeps versions lets the old version be read to its end."""
    world.store.keeps_versions = True
    world.store.put("a.mov", b"old bytes")
    first = queue(world, "a.mov")
    real = world.store.read_range
    newer: list[dict] = []

    def overtaken(facts, start, end):
        if not newer:
            world.store.put("a.mov", b"new!")  # a newer version arrives during the read...
            newer.append(queue(world, "a.mov"))
            world.store.read_range = real
            assert runner(world).run(newer[0]) == "done"  # ...and its copy ends first
            world.copies.clear()
        return real(facts, start, end)

    world.store.read_range = overtaken
    assert runner(world).run(first) == "done"  # the old version was read to its end
    assert body(world, "a.mov") == b"old bytes"  # and its copy is on top
    again = [m for m, _ in world.copies]
    assert [(m["versionId"], m["kind"]) for m in again] == [(newer[0]["versionId"], "update")]
    assert runner(world).run(again[0]) == "done"
    assert body(world, "a.mov") == b"new!"
    row = world.rows.file(file_id_of("a.mov"))
    assert row["status"] == COPIED and row["copied_version_id"] == newer[0]["versionId"]


def test_an_old_versions_copy_that_ends_before_the_newer_ones_queues_nothing_more(world):
    world.store.keeps_versions = True
    world.store.put("a.mov", b"old bytes")
    first = queue(world, "a.mov")
    real = world.store.read_range
    newer: list[dict] = []

    def overwritten(facts, start, end):
        if not newer:
            world.store.put("a.mov", b"new!")  # queued, and still waiting when this copy ends
            newer.append(queue(world, "a.mov"))
            world.copies.clear()
        return real(facts, start, end)

    world.store.read_range = overwritten
    assert runner(world).run(first) == "done"
    assert world.copies == []
    world.store.read_range = real
    assert runner(world).run(newer[0]) == "done"
    assert body(world, "a.mov") == b"new!"
    assert world.copies == []


def test_a_checksum_mismatch_fails_after_three_tries_and_leaves_no_object(world):
    world.store.put("a.mov", b"abc" * 10)
    world.store.wrong_checksum = True
    syncjob.create(world.rows, "s1", "copy")
    message = queue(world, "a.mov", sync_id="s1")
    for attempt in range(MAX_ATTEMPTS):
        outcome = runner(world).run(message)
        if attempt < MAX_ATTEMPTS - 1:
            assert outcome == "requeued"
            message = world.copies.pop()[0]
            assert message["attempt"] == attempt + 1
    assert outcome == "failed"
    row = world.rows.file(file_id_of("a.mov"))
    assert row["status"] == FAILED and row["error"]["code"] == "checksum_mismatch"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)
    failure = [f for r in world.platform.reports for f in r.get("failures") or []]
    assert failure[-1]["key"] == "a.mov" and "checksum_mismatch" in failure[-1]["reason"]


def test_a_multipart_checksum_mismatch_aborts_the_upload(world):
    world.store.put("a.mov", b"x" * (2 * PART + 1))
    world.store.wrong_checksum = True
    message = queue(world, "a.mov")
    runner(world).run(message)
    assert not world.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)


def test_a_large_object_is_copied_across_several_runs_with_crc32c_checked(world):
    data = bytes(range(256)) * (3 * PART // 256 + 1)
    data = data[: 2 * PART + 1000]
    world.store.put("big.mxf", data)
    message = queue(world, "big.mxf")
    file_id = message["fileId"]
    copy_id = ledger_id(file_id, message["versionId"], 0)
    ledger = DynamoCopyLedger(world.table, world.rows.pk)
    upload = world.s3.create_multipart_upload(Bucket=LANDING, Key="big.mxf")
    assert ledger.init(
        CopyState(
            copy_id=copy_id,
            upload_id=upload["UploadId"],
            part_size=PART,
            size=len(data),
            version_id=message["versionId"],
        )
    )
    outcomes = []

    def one_part_a_run(source, ref, **kw):
        state = ledger.get(copy_id)
        held = [n for n in range(1, 4) if n not in state.parts][1:]
        for n in held:
            assert ledger.claim(copy_id, n, "other", 1e12)
        try:
            return copy_to_s3(source, ref, **{**kw, "part_size": PART, "parallelism": 1})
        finally:
            for n in held:
                ledger.release(copy_id, n, "other")

    run = runner(world, copier=one_part_a_run)
    for _ in range(5):
        outcomes.append(run.run(message))
        if outcomes[-1] == "done":
            break
        message = world.copies.pop()[0]
    assert outcomes == ["requeued", "requeued", "done"]
    assert body(world, "big.mxf") == data
    assert world.rows.file(file_id)["status"] == COPIED


def test_a_lost_sign_in_waits_and_is_not_the_objects_failure(world):
    world.store.put("a.mov", b"abc")
    message = queue(world, "a.mov")
    world.store.fail_describe = SignInLost("no", status=401)
    assert runner(world).run(message) == "requeued"
    assert world.copies[-1][1] == 300
    assert world.rows.file(file_id_of("a.mov"))["status"] == "queued"


def test_a_message_for_another_name_than_its_file_id_is_not_ours(world):
    world.store.put("a.mov", b"abc")
    message = queue(world, "a.mov")
    assert runner(world).run({**message, "name": "b.mov", "key": "b.mov"}) == "skipped"
    assert runner(world).run({**message, "key": "other"}) == "skipped"


def test_nothing_is_copied_while_the_connector_is_closing(world):
    world.store.put("a.mov", b"abc")
    message = queue(world, "a.mov")
    world.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    assert runner(world).run(message) == "skipped"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)
