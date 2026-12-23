"""The copy function: one file per message, through the real copy engine, into moto S3."""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from box_errors import BoxSignInLost
from config import load_settings
from copy_handler import MAX_ATTEMPTS, CopyRun
from shared_utilities.remote_copy.runner import CopyResult
from shared_utilities.source_copy_tags import parse_source_copy_tags
from state import Rows

from tests import world
from tests.world import BUCKET, NOW, PK, PREFIX, watch


@pytest.fixture
def s3(table):
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET)
    client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    return client


@pytest.fixture
def sent():
    return []


@pytest.fixture
def make_run(table, box, platform, s3, sent):
    def make(**kwargs: Any) -> CopyRun:
        config = kwargs.pop("config", world.CONFIG)
        return CopyRun(
            rows=Rows(table, PK),
            platform=platform,
            settings=load_settings(config),
            client=box,
            s3=s3,
            bucket=BUCKET,
            send=lambda message, delay: sent.append((message, delay)),
            connector_id=world.CONNECTOR_ID,
            remaining=lambda: 1800.0,
            now=lambda: NOW,
            **kwargs,
        )

    return make


def queue_file(table, box, *, content=b"x" * 100, sync_id=None, **extra):
    box.add_folder("10", "Marketing")
    box.add_file("100", "a.mov", "10", content=content)
    watch(table, "10")
    rows = Rows(table, PK)
    key = f"{PREFIX}100/a.mov"
    rows.update_file(
        "100",
        {
            "status": "queued",
            "key": key,
            "name": "a.mov",
            "version_id": "v1",
            "queued_version_id": "v1",
            "source_ref": "10",
            **extra,
        },
    )
    message = {"fileId": "100", "versionId": "v1", "key": key, "kind": "new", "attempt": 0}
    if sync_id:
        message["syncId"] = sync_id
    return rows, message


def test_a_file_is_copied_tagged_and_recorded(make_run, table, box, s3):
    rows, message = queue_file(table, box, content=b"hello box")
    assert make_run().run(message) == "done"
    key = message["key"]
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"hello box"
    tags = {t["Key"]: t["Value"] for t in s3.get_object_tagging(Bucket=BUCKET, Key=key)["TagSet"]}
    copy = parse_source_copy_tags(tags)
    assert copy.source_system == "box" and copy.connector_id == "c-1"
    assert copy.file_id == "100" and copy.version_id == "v1"
    assert copy.checksum is not None and copy.checksum.algorithm == "sha1"
    assert tags["medialake-copy-checksum"] == f"sha1:{copy.checksum.value}"
    row = rows.file("100")
    assert row["status"] == "copied" and row["copied_version_id"] == "v1"
    assert row["copied_sha1"] == copy.checksum.value
    assert rows.get("FACTS#100") is not None  # facts wait for the asset


def test_the_copy_key_is_the_file_id_and_the_name_with_no_prefix(make_run, table, box, s3):
    _rows, message = queue_file(table, box, content=b"x")
    make_run().run(message)
    assert message["key"] == "100/a.mov"
    assert [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]] == ["100/a.mov"]


def test_the_copy_tags_name_this_connector_and_no_other(make_run, table, box, s3):
    """The Assets service accepts the tags only when they name the registering worker's own
    connector (the ingest function's own id here): the tags carry this connector's id."""
    _rows, message = queue_file(table, box)
    make_run().run(message)
    tags = {
        t["Key"]: t["Value"]
        for t in s3.get_object_tagging(Bucket=BUCKET, Key=message["key"])["TagSet"]
    }
    assert parse_source_copy_tags(tags).connector_id == world.CONNECTOR_ID
    assert "s3-1" not in tags.values()


def test_the_standard_class_is_used(make_run, table, box, s3):
    _rows, message = queue_file(table, box)
    make_run().run(message)
    head = s3.head_object(Bucket=BUCKET, Key=message["key"])
    assert head.get("StorageClass", "STANDARD") == "STANDARD"


def test_a_new_version_lands_at_the_same_key_as_a_new_s3_version(make_run, table, box, s3):
    rows, message = queue_file(table, box, content=b"one")
    run = make_run()
    run.run(message)
    box.new_version("100", b"two!", "v2")
    run.run({**message, "versionId": "v2", "kind": "update"})
    versions = s3.list_object_versions(Bucket=BUCKET, Prefix=message["key"])["Versions"]
    assert len(versions) == 2
    assert s3.get_object(Bucket=BUCKET, Key=message["key"])["Body"].read() == b"two!"
    assert rows.file("100")["copied_version_id"] == "v2"


def test_the_engine_gets_the_slice_and_verify_settings(make_run, table, box, s3):
    from shared_utilities.remote_copy import copy_to_s3

    rows, message = queue_file(table, box, content=bytes(range(256)) * 40)
    seen = {}

    def small_parts(*args, **kwargs):
        seen.update(kwargs)
        return copy_to_s3(*args, **{**kwargs, "part_size": 5 * 1024 * 1024})

    # The engine's own tests cover slicing; here the call's arguments are what matter.
    make_run(copier=small_parts).run(message)
    assert seen["parallelism"] == 8 and seen["deep_verify"] is False
    assert seen["stop_margin_seconds"] == 300 and seen["remaining_seconds"] == 1800.0
    assert seen["content_type"] == "video/quicktime"


def test_deep_verify_is_passed_through(make_run, table, box):
    _rows, message = queue_file(table, box)
    seen = {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return CopyResult("done")

    make_run(config=world.config(deepVerify=True), copier=spy).run(message)
    assert seen["deep_verify"] is True


def test_a_run_out_of_time_queues_the_message_again(make_run, table, box, sent):
    rows, message = queue_file(table, box)
    outcome = make_run(copier=lambda *a, **k: CopyResult("running")).run(message)
    assert outcome == "requeued"
    assert sent[0][0]["fileId"] == "100" and sent[0][1] == 0
    assert rows.file("100")["status"] == "queued"


def test_a_slice_error_waits_before_the_next_run(make_run, table, box, sent):
    _rows, message = queue_file(table, box)
    make_run(copier=lambda *a, **k: CopyResult("running", "slice_error:x")).run(message)
    assert sent[0][1] == 30


def test_a_failed_copy_is_tried_three_times_then_listed(make_run, table, box, sent):
    rows, message = queue_file(table, box)
    run = make_run(copier=lambda *a, **k: CopyResult("failed", "checksum_mismatch"))
    assert run.run(message) == "requeued"
    assert sent[0][0]["attempt"] == 1 and sent[0][1] == 60
    assert run.run(sent[0][0]) == "requeued"
    assert sent[1][0]["attempt"] == 2 and sent[1][1] == 300
    assert run.run(sent[1][0]) == "failed"
    assert len(sent) == 2
    row = rows.file("100")
    assert row["status"] == "failed" and row["failed_version_id"] == "v1"
    assert row["error"]["code"] == "checksum_mismatch"
    assert MAX_ATTEMPTS == 3


def test_each_try_uses_its_own_ledger_row(make_run, table, box):
    rows, message = queue_file(table, box)
    ids = []

    def spy(*args, **kwargs):
        ids.append(kwargs["copy_id"])
        return CopyResult("failed", "x")

    run = make_run(copier=spy)
    run.run(message)
    run.run({**message, "attempt": 1})
    assert ids == ["100-v1", "100-v1-r1"]


def test_an_unexpected_error_is_a_failed_try(make_run, table, box, sent):
    _rows, message = queue_file(table, box)

    def boom(*a, **k):
        raise RuntimeError("s3 down")

    assert make_run(copier=boom).run(message) == "requeued"
    assert sent[0][0]["attempt"] == 1


def test_a_lost_sign_in_waits_and_does_not_count_against_the_file(make_run, table, box, sent):
    rows, message = queue_file(table, box)

    def lost(*a, **k):
        raise BoxSignInLost("no", status=401)

    assert make_run(copier=lost).run(message) == "requeued"
    assert sent[0][0]["attempt"] == 0 and sent[0][1] == 300


def test_a_file_that_left_box_is_marked_removed_not_failed(make_run, table, box, sent):
    rows, message = queue_file(table, box)
    rows.update_file("100", {"copied_version_id": "v0"})
    box.trash("100")
    assert make_run().run(message) == "gone"
    assert rows.file("100")["status"] == "removed" and sent == []


def test_a_version_already_copied_is_not_copied_again(make_run, table, box, s3):
    rows, message = queue_file(table, box)
    rows.update_file("100", {"status": "copied", "copied_version_id": "v1"})
    assert make_run().run(message) == "done"
    assert s3.list_objects_v2(Bucket=BUCKET).get("KeyCount") == 0


def test_a_message_for_a_swept_file_is_dropped(make_run, table, box):
    box.add_folder("10", "M")
    assert make_run().run({"fileId": "5", "versionId": "v1", "key": "k"}) == "skipped"


def test_the_copy_counts_against_its_sync_and_the_last_one_reports(make_run, table, box, platform):
    import syncjob

    rows, message = queue_file(table, box, sync_id="s1")
    syncjob.create(rows, "s1", None, NOW)
    syncjob.add(rows, "s1", outstanding=1, queued=1, scanned=1)
    syncjob.mark_walk_done(rows, "s1")
    make_run().run(message)
    final = platform.reports[-1]
    assert final["status"] == "completed"
    assert final["stats"]["objects_created"] == 1 and final["stats"]["bytes_copied"] == 100
    assert final["stats"]["total_objects_processed"] == 1


def test_a_failure_is_reported_with_its_key_and_reason(make_run, table, box, platform, sent):
    import syncjob

    rows, message = queue_file(table, box, sync_id="s1")
    syncjob.create(rows, "s1", None, NOW)
    syncjob.add(rows, "s1", outstanding=1, queued=1)
    syncjob.mark_walk_done(rows, "s1")
    run = make_run(copier=lambda *a, **k: CopyResult("failed", "size_mismatch"))
    for _ in range(3):
        run.run(sent.pop()[0] if sent else message)
    running = [r for r in platform.reports if r.get("failures")]
    assert running[0]["failures"] == [{"key": message["key"], "reason": "size_mismatch"}]
    assert platform.reports[-1]["status"] == "completed"
    assert platform.reports[-1]["stats"]["errors"] == 1


def test_a_retry_reports_its_own_key(make_run, table, box, platform):
    rows, message = queue_file(table, box, sync_id="s1")
    make_run().run({**message, "retryKey": message["key"]})
    assert platform.reports[-1]["succeeded"] == [message["key"]]
    assert rows.file("100")["status"] == "copied"


def test_a_copy_that_does_not_match_boxs_sha1_is_not_kept(make_run, table, box, s3, sent):
    rows, message = queue_file(table, box, content=b"hello box")
    real = box.download

    def corrupt(file_id, *, version_id=None, byte_range=None):
        resp = real(file_id, version_id=version_id, byte_range=byte_range)
        resp._data = b"X" * len(resp._data)
        return resp

    box.download = corrupt
    assert make_run().run(message) == "requeued"
    assert sent[0][0]["attempt"] == 1
    assert s3.list_objects_v2(Bucket=BUCKET).get("KeyCount") == 0
    assert rows.file("100")["status"] == "queued"


def test_a_version_that_changed_mid_copy_is_a_failed_try(make_run, table, box, sent):
    from shared_utilities.remote_copy import SourceChanged

    _rows, message = queue_file(table, box)

    def changed(*a, **k):
        raise SourceChanged("v2")

    assert make_run(copier=changed).run(message) == "requeued"
    assert sent[0][0]["attempt"] == 1


def test_a_box_failure_reason_names_boxs_status_and_code():
    from box_errors import BoxNoAccess
    from copy_handler import _copy_error_reason

    exc = BoxNoAccess("x", status=403, code="access_denied_insufficient_permissions")
    assert _copy_error_reason(exc) == (
        "copy_error:BoxNoAccess:403:access_denied_insufficient_permissions"
    )
    assert _copy_error_reason(ValueError("y")) == "copy_error:ValueError"
