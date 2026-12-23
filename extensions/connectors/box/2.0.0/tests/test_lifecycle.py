"""Deleting a connector and unwatching a folder: open copies stop, rows are swept, assets stay."""

from __future__ import annotations

import inspect
from typing import Any

import boto3
import cleanup
import pytest
import state
from botocore.exceptions import ClientError
from copy_handler import CopyRun
from errors import WorkerError
from state import Rows

from tests import world
from tests.world import BUCKET, NOW, PK, PREFIX, watch

OTHER_PK = "TENANT#t-1#CONNECTOR#other"


@pytest.fixture
def s3(table):
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET)
    client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    return client


@pytest.fixture
def worker(make_worker, s3):
    return make_worker(s3_client=s3, landing_bucket=BUCKET)


def open_upload(s3, rows: Rows, file_id: str, *, name: str = "a.mov", **file_fields: Any) -> str:
    """A real open multipart upload at the file's key, and the ledger row that names it."""
    key = f"{PREFIX}{file_id}/{name}"
    upload_id = s3.create_multipart_upload(Bucket=BUCKET, Key=key)["UploadId"]
    s3.upload_part(Bucket=BUCKET, Key=key, UploadId=upload_id, PartNumber=1, Body=b"x" * 10)
    rows.update_file(file_id, {"key": key, "name": name, "status": "queued", **file_fields})
    rows.table.put_item(
        Item={
            "PK": PK,
            "SK": f"COPY#{file_id}-v1",
            "upload_id": upload_id,
            "part_size": 5,
            "size": 10,
            "version_id": "v1",
            "status": "running",
            "errors": 0,
            "parts": {},
            "claims": {},
        }
    )
    return upload_id


def open_uploads(s3) -> list[str]:
    return [u["UploadId"] for u in s3.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])]


def sks(table, pk: str = PK) -> set[str]:
    from boto3.dynamodb.conditions import Key

    out: set[str] = set()
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(pk)}
    while True:
        page = table.query(**kwargs)
        out.update(item["SK"] for item in page["Items"])
        if "LastEvaluatedKey" not in page:
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def seed_every_kind(table, s3) -> Rows:
    rows = Rows(table, PK)
    watch(table, "10")
    rows.update_file("100", {"status": "copied", "key": f"{PREFIX}100/a.mov", "name": "a.mov"})
    open_uploads_id = open_upload(s3, rows, "101", name="b.mov")
    assert open_uploads_id in open_uploads(s3)
    rows.mark_facts("100", NOW)
    rows.note_folder("10")
    rows.save_walk("job1", {"queue": [], "cursor": None, "updated_at": "2020-01-01T00:00:00Z"})
    table.put_item(Item={"PK": PK, "SK": "SYNCJOB#s1", "sync_id": "s1", "status": "running"})
    rows.set_source_state("10", {"observed_at": "2026-12-09T11:00:00Z"})
    rows.update_stream({"position": "5"})
    table.put_item(Item={"PK": PK, "SK": "COPY#100-v1", "status": "done", "upload_id": "gone"})
    # Another connector's rows in the same table must never be touched.
    table.put_item(Item={"PK": OTHER_PK, "SK": "FILE#900", "file_id": "900"})
    return rows


def cleanup_call(worker, **extra: Any) -> dict[str, Any]:
    return worker.dispatch({"action": "cleanup", **extra})


# ---------------------------------------------------------------------------- delete


def test_cleanup_aborts_open_uploads_and_sweeps_every_kind_of_row(worker, table, s3):
    seed_every_kind(table, s3)

    answer = cleanup_call(worker)

    assert answer["done"] is True and answer["phase"] == "done"
    assert open_uploads(s3) == []
    # Everything the worker wrote is gone; the Connectors API's own SOURCE# row is not (it
    # deletes its rows itself), and the STREAM# row stays as the closing marker.
    assert sks(table) == {"SOURCE#10", "STREAM#"}
    assert sks(table, OTHER_PK) == {"FILE#900"}
    stream = Rows(table, PK).stream()
    assert stream["closing_until"] > "2026-12-10" and stream["swept_at"]
    assert isinstance(stream["ttl"], int) and stream["ttl"] > int(NOW.timestamp())
    assert "position" in stream  # the marker keeps what it had; only the TTL removes it


def test_cleanup_leaves_the_copied_objects_alone(worker, table, s3):
    seed_every_kind(table, s3)
    s3.put_object(Bucket=BUCKET, Key=f"{PREFIX}100/a.mov", Body=b"kept")

    cleanup_call(worker)

    assert s3.get_object(Bucket=BUCKET, Key=f"{PREFIX}100/a.mov")["Body"].read() == b"kept"


def test_cleanup_is_idempotent(worker, table, s3):
    seed_every_kind(table, s3)
    cleanup_call(worker)
    again = cleanup_call(worker)
    assert again["done"] is True and again["removed"] == 0
    assert sks(table) == {"SOURCE#10", "STREAM#"}


def test_every_kind_of_row_the_package_writes_is_swept():
    assert set(state.SWEPT_PREFIXES) == {
        state.COPY_PREFIX,
        state.FILE_PREFIX,
        state.FACTS_PREFIX,
        state.FOLDER_PREFIX,
        state.WALK_PREFIX,
        state.JOB_PREFIX,
        state.STATE_PREFIX,
    }
    # The Connectors API's SOURCE# rows and the STREAM# marker are the only others.
    declared = {
        value
        for name, value in vars(state).items()
        if name.endswith(("_PREFIX", "_SK")) and isinstance(value, str)
    }
    assert declared - set(state.SWEPT_PREFIXES) == {
        state.SOURCE_PREFIX,
        state.STREAM_SK,
        state.WEBHOOK_SK,
    }


def test_the_copy_ledger_uses_the_swept_prefix():
    from shared_utilities.remote_copy import DynamoCopyLedger

    default = inspect.signature(DynamoCopyLedger.__init__).parameters["sk_prefix"].default
    assert default == state.COPY_PREFIX


def test_work_stops_while_the_connector_is_closing(worker, table, s3, box):
    watch(table, "10")
    box.add_folder("10", "Marketing")
    cleanup_call(worker)
    for action in ("tick", "sync", "sync_retry"):
        with pytest.raises(WorkerError) as refused:
            worker.dispatch({"action": action, "syncId": "s", "keys": []})
        assert refused.value.code == "CONNECTOR_CLOSING"
    with pytest.raises(WorkerError):
        worker.dispatch({"action": "observe", "sourceRef": "10"})
    with pytest.raises(WorkerError):
        worker.dispatch({"action": "walk", "jobId": "x"})
    # Answering the picker writes nothing, so it still answers.
    assert worker.dispatch({"action": "list_available_sources"})


def test_an_abandoned_delete_stops_holding_the_connector_closed(worker, table, s3):
    rows = Rows(table, PK)
    rows.update_stream({"closing_until": "2026-12-09T11:00:00Z"})  # before NOW
    assert rows.closing(NOW) is False
    rows.update_stream({"closing_until": "2026-12-09T12:30:00Z"})
    assert rows.closing(NOW) is True


def test_a_large_connector_takes_several_bounded_calls(table, s3):
    rows = Rows(table, PK)
    with table.batch_writer() as batch:
        for number in range(1200):
            batch.put_item(Item={"PK": PK, "SK": f"FILE#{number}", "file_id": str(number)})
        for number in range(300):
            batch.put_item(Item={"PK": PK, "SK": f"FACTS#{number}", "file_id": str(number)})
    ticks = {"n": 0}

    def clock() -> float:
        ticks["n"] += 1
        return float(ticks["n"])  # every look at the clock costs a second: a call gets 2 pages

    calls = 0
    while True:
        calls += 1
        answer = cleanup.run(
            rows,
            s3,
            bucket=BUCKET,
            now=lambda: NOW,
            budget_seconds=4,
            clock=clock,
        )
        assert calls < 100
        if answer["done"]:
            break
        assert answer["phase"] in {"file", "facts", "copies", "walks"}
    assert calls > 1
    assert sks(table) == {"STREAM#"}


def test_a_call_that_runs_out_of_time_in_the_ledger_resumes(table, s3):
    rows = Rows(table, PK)
    watch(table, "10")
    for number in range(5):
        open_upload(s3, rows, str(number))
    ticks = iter(range(10_000))
    first = cleanup.run(
        rows,
        s3,
        bucket=BUCKET,
        now=lambda: NOW,
        budget_seconds=5,
        clock=lambda: float(next(ticks)),  # the budget ends after a few rows
    )
    assert first["done"] is False and first["phase"] == "copies"
    second = cleanup.run(rows, s3, bucket=BUCKET, now=lambda: NOW, budget_seconds=60)
    assert second["done"] is True
    assert open_uploads(s3) == []


def test_a_failed_abort_leaves_the_delete_retryable_and_forgets_nothing(worker, table, s3):
    rows = seed_every_kind(table, s3)
    real = worker._s3
    denied = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "no"}}, "AbortMultipartUpload"
    )

    class Denying:
        def __getattr__(self, name):
            return getattr(real, name)

        def abort_multipart_upload(self, **_kw):
            raise denied

    worker._s3 = Denying()
    with pytest.raises(WorkerError) as failed:
        cleanup_call(worker)
    assert failed.value.status == 500

    # Nothing was swept, the upload is still open, and its ledger row still names it.
    assert len(open_uploads(real)) == 1
    assert {"FILE#100", "FILE#101", "COPY#101-v1"} <= sks(table)
    assert rows.get("COPY#101-v1")["reason"] == cleanup.CLOSING_REASON

    worker._s3 = real
    answer = cleanup_call(worker)
    assert answer["done"] is True
    assert open_uploads(real) == []
    assert sks(table) == {"SOURCE#10", "STREAM#"}


def test_an_upload_that_is_not_proven_gone_keeps_its_row_and_the_delete_open(table, s3):
    rows = Rows(table, PK)
    open_upload(s3, rows, "101")

    class StillThere:
        def abort_multipart_upload(self, **_kw):
            return {}

        def list_parts(self, **_kw):
            return {"Parts": [{"PartNumber": 1}]}

    answer = cleanup.run(rows, StillThere(), bucket=BUCKET, now=lambda: NOW, budget_seconds=30)
    assert answer["done"] is False and answer["pending"] == 1
    assert "COPY#101-v1" in sks(table) and "FILE#101" in sks(table)


def test_only_keys_of_the_form_the_connector_writes_are_aborted(table, s3):
    """A ledger row whose file's key is not ``{thatFileId}/{name}`` is never aborted: the
    key belongs to nothing this connector wrote (the old guard was a path prefix)."""
    rows = Rows(table, PK)
    upload = s3.create_multipart_upload(Bucket=BUCKET, Key="elsewhere/x.mov")["UploadId"]
    rows.update_file("7", {"key": "elsewhere/x.mov"})
    table.put_item(Item={"PK": PK, "SK": "COPY#7-v1", "upload_id": upload, "status": "running"})

    answer = cleanup.run(rows, s3, bucket=BUCKET, now=lambda: NOW, budget_seconds=30)

    assert answer["done"] is True  # as before: the foreign upload is simply not touched
    assert upload in open_uploads(s3)


def test_a_key_of_another_file_is_not_aborted_either(table, s3):
    rows = Rows(table, PK)
    upload = s3.create_multipart_upload(Bucket=BUCKET, Key="8/x.mov")["UploadId"]
    rows.update_file("7", {"key": "8/x.mov"})  # file 7's row names file 8's key
    table.put_item(Item={"PK": PK, "SK": "COPY#7-v1", "upload_id": upload, "status": "running"})

    cleanup.run(rows, s3, bucket=BUCKET, now=lambda: NOW, budget_seconds=30)

    assert upload in open_uploads(s3)


def test_a_key_of_the_connectors_own_form_is_aborted(table, s3):
    rows = Rows(table, PK)
    upload = s3.create_multipart_upload(Bucket=BUCKET, Key="7/x.mov")["UploadId"]
    rows.update_file("7", {"key": "7/x.mov"})
    table.put_item(Item={"PK": PK, "SK": "COPY#7-v1", "upload_id": upload, "status": "running"})

    answer = cleanup.run(rows, s3, bucket=BUCKET, now=lambda: NOW, budget_seconds=30)

    assert answer["done"] is True
    assert upload not in open_uploads(s3)


def test_a_walk_that_may_still_be_running_holds_the_sweep(worker, table, s3):
    rows = Rows(table, PK)
    rows.update_file("100", {"status": "queued"})
    rows.save_walk("live", {"queue": [], "cursor": None, "updated_at": "2026-12-09T11:59:30Z"})

    held = cleanup_call(worker)
    assert held["done"] is False and held["phase"] == "walks"
    assert "FILE#100" in sks(table)

    rows.save_walk("live", {"updated_at": "2026-12-09T11:50:00Z"})  # quiet for ten minutes
    assert cleanup_call(worker)["done"] is True
    assert sks(table) == {"STREAM#"}


def test_a_walk_in_flight_stops_at_its_next_page_when_the_connector_closes(worker, table, box, s3):
    box.add_folder("10", "Marketing")
    box.add_file("100", "a.mov", "10")
    watch(table, "10")
    rows = Rows(table, PK)
    rows.update_stream({"closing_until": "2026-12-09T12:30:00Z"})
    ctx = worker.ctx(worker.settings())
    import walker

    job = walker.start_job(ctx, walker.KIND_OBSERVE, [{"ref": "10", "folder": "10"}])
    result = walker.run_job(ctx, worker.platform, job, lambda: 900.0, lambda _id: None)

    assert result == {"stopped": "closing"}
    assert "FILE#100" not in sks(table) and f"WALK#{job}" not in sks(table)


def test_a_queued_copy_is_dropped_while_the_connector_closes(table, box, platform, s3):
    watch(table, "10")
    rows = Rows(table, PK)
    rows.update_file("100", {"status": "queued", "key": f"{PREFIX}100/a.mov", "source_ref": "10"})
    rows.update_stream({"closing_until": "2026-12-09T12:30:00Z"})
    run = copy_run(table, box, platform, s3)

    outcome = run.run(
        {"fileId": "100", "versionId": "v1", "key": f"{PREFIX}100/a.mov", "kind": "new"}
    )

    assert outcome == "skipped"
    assert s3.list_objects_v2(Bucket=BUCKET).get("KeyCount") == 0


# ---------------------------------------------------------------------------- unwatch


def copy_run(table, box, platform, s3, sent=None) -> CopyRun:
    from config import load_settings

    return CopyRun(
        rows=Rows(table, PK),
        platform=platform,
        settings=load_settings(world.CONFIG),
        client=box,
        s3=s3,
        bucket=BUCKET,
        send=(lambda message, delay: sent.append((message, delay)))
        if sent is not None
        else (lambda message, delay: None),
        connector_id=world.CONNECTOR_ID,
        remaining=lambda: 1800.0,
        now=lambda: NOW,
    )


def two_folders(box):
    box.add_folder("10", "Marketing")
    box.add_folder("20", "Sales")
    box.add_file("100", "a.mov", "10")
    box.add_file("200", "b.mov", "20")


def test_unwatching_stops_the_running_copy_of_a_file_only_that_folder_covered(
    worker, table, box, s3
):
    two_folders(box)
    rows = Rows(table, PK)
    watch(table, "20")  # folder 10 was just unwatched: its SOURCE# row is gone
    only_10 = open_upload(s3, rows, "100", ancestors=["10"], parent_id="10", source_ref="10")
    both = open_upload(
        s3, rows, "200", name="b.mov", ancestors=["20"], parent_id="20", source_ref="20"
    )

    answer = worker.dispatch({"action": "release", "sourceRef": "10"})

    assert answer["released"] is True and answer["stopped"] == 1
    assert open_uploads(s3) == [both]
    assert only_10 not in open_uploads(s3)
    assert rows.get("COPY#100-v1") is None and rows.get("COPY#200-v1") is not None
    # Never copied, so forgotten: watching the folder again copies it.
    assert rows.file("100") is None
    assert rows.file("200")["status"] == "queued"


def test_unwatching_keeps_the_record_of_an_earlier_copy(worker, table, box, s3):
    two_folders(box)
    rows = Rows(table, PK)
    open_upload(
        s3,
        rows,
        "100",
        ancestors=["10"],
        parent_id="10",
        source_ref="10",
        copied_version_id="v0",
        queued_version_id="v1",
        queued_at="2026-12-09T11:00:00Z",
    )

    worker.dispatch({"action": "release", "sourceRef": "10"})

    row = rows.file("100")
    assert row["status"] == "copied" and row["copied_version_id"] == "v0"
    assert "queued_version_id" not in row and row["key"] == f"{PREFIX}100/a.mov"


def test_unwatching_a_folder_inside_another_watched_one_leaves_its_files_copying(
    worker, table, box, s3
):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_file("102", "c.mov", "11")
    rows = Rows(table, PK)
    watch(table, "10")
    upload = open_upload(
        s3, rows, "102", name="c.mov", ancestors=["10", "11"], parent_id="11", source_ref="11"
    )

    answer = worker.dispatch({"action": "release", "sourceRef": "11"})

    assert answer["stopped"] == 0
    assert open_uploads(s3) == [upload]


def test_a_queued_message_for_an_unwatched_folders_file_makes_no_copy(table, box, platform, s3):
    two_folders(box)
    rows = Rows(table, PK)
    watch(table, "20")
    key = f"{PREFIX}100/a.mov"
    rows.update_file(
        "100",
        {
            "status": "queued",
            "key": key,
            "ancestors": ["10"],
            "parent_id": "10",
            "source_ref": "10",
        },
    )
    sent: list = []
    run = copy_run(table, box, platform, s3, sent)

    outcome = run.run({"fileId": "100", "versionId": "v1", "key": key, "kind": "new", "attempt": 0})

    assert outcome == "released"
    assert s3.list_objects_v2(Bucket=BUCKET).get("KeyCount") == 0
    assert rows.file("100") is None and sent == []


def test_a_released_copy_still_counts_against_its_sync(table, box, platform, s3):
    from tests.test_copy_function import queue_file

    rows, message = queue_file(table, box, sync_id="s1")
    rows.update_file("100", {"ancestors": ["10"], "parent_id": "10"})
    import syncjob

    syncjob.add(rows, "s1", outstanding=1, queued=1, scanned=1)
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})  # unwatched since it was queued
    watch(table, "99")

    outcome = copy_run(table, box, platform, s3).run(message)

    job = rows.sync_job("s1")
    assert outcome == "released"
    assert job["outstanding"] == 0 and job["processed"] == 1 and not job.get("errors")


def test_a_released_retry_reports_nothing_to_the_platform(table, box, platform, s3):
    from tests.test_copy_function import queue_file

    rows, message = queue_file(table, box, sync_id="s1")
    rows.update_file("100", {"ancestors": ["10"], "parent_id": "10"})
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})
    watch(table, "99")

    outcome = copy_run(table, box, platform, s3).run({**message, "retryKey": message["key"]})

    assert outcome == "released" and platform.reports == []


def test_a_requeued_message_aborts_the_upload_its_earlier_run_left_open(table, box, platform, s3):
    two_folders(box)
    rows = Rows(table, PK)
    watch(table, "20")
    upload = open_upload(s3, rows, "100", ancestors=["10"], parent_id="10", source_ref="10")

    outcome = copy_run(table, box, platform, s3).run(
        {
            "fileId": "100",
            "versionId": "v1",
            "key": f"{PREFIX}100/a.mov",
            "kind": "new",
            "attempt": 0,
        }
    )

    assert outcome == "released"
    assert upload not in open_uploads(s3) and rows.get("COPY#100-v1") is None
