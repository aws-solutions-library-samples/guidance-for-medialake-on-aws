"""Tests for the remote copy engine (S3 and DynamoDB under moto, a fake byte source)."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws
from shared_utilities.remote_copy import (
    DynamoCopyLedger,
    PartRecord,
    SourceChanged,
    SourceObject,
    copy_to_s3,
    plan_copy,
)
from shared_utilities.remote_copy import runner as runner_mod
from shared_utilities.remote_copy.ledger import _pack

MIB = 1024 * 1024
PART = 5 * MIB  # the smallest part size S3 accepts
BUCKET = "dest"
KEY = "files/1/data.bin"


class FakeSource:
    def __init__(self, data: bytes, *, version: str = "v1", sha1: bool = True) -> None:
        self.data = data
        self.version = version
        self.with_sha1 = sha1
        self.sha1_override: str | None = None
        self.reads: list[tuple[int, int]] = []
        self.change_on_read: int | None = None  # raise SourceChanged on the Nth read
        self._lock = threading.Lock()

    def describe(self, ref: str) -> SourceObject:
        sha = self.sha1_override or hashlib.sha1(self.data).hexdigest()
        return SourceObject(
            ref=ref,
            version_id=self.version,
            size=len(self.data),
            name="data.bin",
            sha1=sha if self.with_sha1 else None,
        )

    def read_range(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]:
        with self._lock:
            self.reads.append((start, end))
            n = len(self.reads)
        if self.change_on_read is not None and n >= self.change_on_read:
            raise SourceChanged("changed")
        for i in range(start, end, MIB):
            yield self.data[i : min(i + MIB, end)]


class _AtomicTable:
    """The ledger table with every call serialized, as DynamoDB applies it.

    DynamoDB checks a write's condition and applies it as one step per item, which is what
    lets two runners claim each part once and lets one runner's threads record parts side
    by side. moto applies an update without a lock, so concurrent writes to one item can
    lose a part (the copy then ends ``running`` instead of ``done``), and a read during a
    write can raise ``dictionary changed size during iteration``. Both failed rarely on a
    loaded CI runner. The runner writes parts from several threads in most tests here, so
    the fixture serializes every table call: tests get DynamoDB's guarantee and the
    runner's code is unchanged.
    """

    def __init__(self, table) -> None:
        self._table = table
        self._lock = threading.Lock()

    def __getattr__(self, name):
        attr = getattr(self._table, name)
        if not callable(attr):
            return attr

        def locked(*args, **kwargs):
            with self._lock:
                return attr(*args, **kwargs)

        return locked


@pytest.fixture
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="t",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield s3, _AtomicTable(table)


def _ledger(table) -> DynamoCopyLedger:
    return DynamoCopyLedger(table, "CONNECTOR#c1", "COPY#")


def _run(source, aws, **kw):
    s3, table = aws
    args = {
        "s3": s3,
        "bucket": BUCKET,
        "key": KEY,
        "ledger": _ledger(table),
        "copy_id": "f1",
        "remaining_seconds": 1800,
        "tags": {"system": "box", "file": "1"},
        "content_type": "application/x-test",
        "parallelism": 3,
        "part_size": PART,
    }
    args.update(kw)
    return copy_to_s3(source, "ref-1", **args)


def _body(s3) -> bytes:
    return s3.get_object(Bucket=BUCKET, Key=KEY)["Body"].read()


def _no_open_uploads(s3) -> bool:
    return not s3.list_multipart_uploads(Bucket=BUCKET).get("Uploads")


# ---- planner -------------------------------------------------------------------------


def test_plan_small_file_is_one_put():
    assert not plan_copy(PART - 1, PART).multipart


def test_plan_default_part_size_covers_one_tib():
    plan = plan_copy(1024**4)
    assert plan.part_size == 128 * MIB
    assert plan.part_count == 8192
    plan_tb = plan_copy(10**12)
    assert plan_tb.part_size == 128 * MIB
    assert plan_tb.part_count <= 10_000


def test_plan_raises_part_size_to_fit_limit_and_caps_at_5gib():
    plan = plan_copy(2 * 1024**4)  # 2 TiB does not fit 10,000 x 128 MiB
    assert plan.part_size > 128 * MIB
    assert plan.part_count <= 10_000
    assert plan.part_size % MIB == 0
    last_start, last_end = plan.part_range(plan.part_count)
    assert last_end == 2 * 1024**4 and last_start < last_end
    with pytest.raises(ValueError):
        plan_copy(60 * 1024**4)  # past 10,000 x 5 GiB


def test_ledger_part_record_stays_small_enough_for_10000_parts():
    packed = _pack(PartRecord(etag="d41d8cd98f00b204e9800998ecf8427e", size=128 * MIB))
    assert (len(packed.value) + len("10000") + 3) * 10_000 < 350_000


# ---- copies --------------------------------------------------------------------------


def test_small_file_single_put_sets_tags_and_type(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(MIB))
    res = _run(src, aws)
    assert res.status == "done" and res.parts_total == 0 and res.verified == "sha1"
    assert _body(s3) == src.data
    assert s3.head_object(Bucket=BUCKET, Key=KEY)["ContentType"] == "application/x-test"
    tags = {t["Key"]: t["Value"] for t in s3.get_object_tagging(Bucket=BUCKET, Key=KEY)["TagSet"]}
    assert tags == {"system": "box", "file": "1"}


def test_multipart_copy_chained_sha1(aws):
    s3, table = aws
    src = FakeSource(os.urandom(3 * PART + 123))
    res = _run(src, aws)
    assert res.status == "done" and res.parts_total == 4 and res.verified == "sha1"
    assert _body(s3) == src.data
    assert len(src.reads) == 4
    tags = {t["Key"]: t["Value"] for t in s3.get_object_tagging(Bucket=BUCKET, Key=KEY)["TagSet"]}
    assert tags["system"] == "box"
    row = table.get_item(Key={"PK": "CONNECTOR#c1", "SK": "COPY#f1"})["Item"]
    assert row["status"] == "done" and "ttl" in row
    # a repeat call after the end changes nothing
    assert _run(src, aws).status == "done" and len(src.reads) == 4


def test_no_sha1_from_source_checks_sizes_only(aws):
    src = FakeSource(os.urandom(2 * PART), sha1=False)
    res = _run(src, aws)
    assert res.status == "done" and res.verified == "size"


def test_resume_after_deadline(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(5 * PART))
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731 - each part read costs 100 s
    first = _run(src, aws, parallelism=1, remaining_seconds=250, stop_margin_seconds=0, clock=clock)
    assert first.status == "running"
    assert 0 < first.parts_done < 5
    done_first = len(src.reads)
    second = _run(src, aws, parallelism=2)
    assert second.status == "done"
    assert len(src.reads) == 5  # no part read twice
    assert done_first < 5
    assert second.verified == "sha1_reread"  # hash chain cannot span runs
    assert _body(s3) == src.data
    assert _no_open_uploads(s3)


def test_two_runners_side_by_side_copy_each_part_once(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(8 * PART + 7))
    results: list = []

    def go():
        results.append(_run(src, aws, parallelism=2))

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(src.reads) == 9
    final = _run(src, aws)
    assert final.status == "done"
    assert any(r.status == "done" for r in [*results, final])
    assert _body(s3) == src.data


def test_source_changed_midway_aborts(aws):
    s3, table = aws
    src = FakeSource(os.urandom(3 * PART))
    src.change_on_read = 2
    res = _run(src, aws, parallelism=1)
    assert res.status == "failed" and res.reason == "source_changed"
    assert _no_open_uploads(s3)
    with pytest.raises(s3.exceptions.ClientError):
        s3.head_object(Bucket=BUCKET, Key=KEY)
    row = table.get_item(Key={"PK": "CONNECTOR#c1", "SK": "COPY#f1"})["Item"]
    assert row["status"] == "failed" and "ttl" in row


def test_source_version_changed_between_runs_aborts(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(3 * PART))
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731
    assert (
        _run(
            src, aws, parallelism=1, remaining_seconds=150, stop_margin_seconds=0, clock=clock
        ).status
        == "running"
    )
    src.version = "v2"
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "source_changed"
    assert _no_open_uploads(s3)


def test_checksum_mismatch_aborts_before_complete(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(2 * PART + 1))
    src.sha1_override = "0" * 40
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert _no_open_uploads(s3)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_checksum_mismatch_found_on_reread_deletes_object(aws):
    s3, _ = aws
    src = FakeSource(os.urandom(3 * PART))
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731
    _run(src, aws, parallelism=1, remaining_seconds=150, stop_margin_seconds=0, clock=clock)
    src.sha1_override = "1" * 40
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_big_files_skip_sha1_unless_deep_verify(aws, monkeypatch):
    monkeypatch.setattr(runner_mod, "SHA1_AUTO_VERIFY_MAX_BYTES", PART)
    src = FakeSource(os.urandom(2 * PART))
    src.sha1_override = "2" * 40  # wrong on purpose
    assert _run(src, aws).status == "done"  # not checked: over the limit, no deep verify

    s3, _ = aws
    s3.delete_object(Bucket=BUCKET, Key=KEY)
    res = _run(src, aws, copy_id="f2", deep_verify=True)
    assert res.status == "failed" and res.reason == "checksum_mismatch"

    src.sha1_override = None
    ok = _run(src, aws, copy_id="f3", deep_verify=True)
    assert ok.status == "done" and ok.verified == "sha1_reread"


def test_slice_errors_retry_then_report_running(aws):
    class Flaky(FakeSource):
        def read_range(self, obj, start, end):
            raise ConnectionError("boom")

    res = _run(Flaky(os.urandom(2 * PART)), aws, parallelism=1)
    assert res.status == "running" and res.reason.startswith("slice_error")
    res = _run(Flaky(os.urandom(2 * PART)), aws, parallelism=1, max_run_errors=1)
    assert res.status == "failed"


def test_claims_are_exclusive_until_they_expire(aws):
    _, table = aws
    led = _ledger(table)
    from shared_utilities.remote_copy import CopyState

    assert led.init(CopyState("x", "u1", PART, 3 * PART, "v1"))
    assert not led.init(CopyState("x", "u2", PART, 3 * PART, "v1"))
    assert led.claim("x", 1, "a", time.time() + 100)
    assert not led.claim("x", 1, "b", time.time() + 100)
    assert led.claim("x", 1, "a", time.time() + 100)  # same owner may renew
    assert led.claim("x", 2, "b", time.time() - 1)  # already expired lease
    assert led.claim("x", 2, "a", time.time() + 100)  # expired claim can be taken over
    assert led.complete_part("x", 1, PartRecord("d41d8cd98f00b204e9800998ecf8427e", PART))
    assert not led.complete_part("x", 1, PartRecord("ffff", PART))
    assert not led.claim("x", 1, "c", time.time() + 100)  # finished
    state = led.get("x")
    assert state.parts[1].etag == "d41d8cd98f00b204e9800998ecf8427e"
    assert 1 not in state.claims


def test_finalize_uses_the_etags_s3_holds_not_the_ledgers(aws):
    """A run that overran its claim may upload a part again; S3 keeps the later ETag."""
    s3, table = aws
    src = FakeSource(os.urandom(3 * PART))
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731
    first = _run(src, aws, parallelism=1, remaining_seconds=150, stop_margin_seconds=0, clock=clock)
    assert first.status == "running"
    ledger = _ledger(table)
    state = ledger.get("f1")
    stale = next(iter(state.parts))
    # complete_part never overwrites a finished part, so write the stale ETag directly.
    table.update_item(
        Key=ledger._key("f1"),
        UpdateExpression="SET #p.#n = :v",
        ExpressionAttributeNames={"#p": "parts", "#n": str(stale)},
        ExpressionAttributeValues={
            ":v": _pack(PartRecord(etag="0" * 32, size=state.parts[stale].size))
        },
    )
    res = _run(src, aws)
    assert res.status == "done"
    assert _body(s3) == src.data


def test_a_failed_check_removes_the_bad_version_in_a_versioned_bucket(aws):
    s3, _ = aws
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    src = FakeSource(os.urandom(3 * PART))
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731
    _run(src, aws, parallelism=1, remaining_seconds=150, stop_margin_seconds=0, clock=clock)
    src.sha1_override = "1" * 40
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert not s3.list_object_versions(Bucket=BUCKET).get("Versions")
