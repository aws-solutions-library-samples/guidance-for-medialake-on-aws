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
from shared_utilities.checksum import digest_of
from shared_utilities.remote_copy import (
    Checksum,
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
    def __init__(
        self,
        data: bytes,
        *,
        version: str = "v1",
        with_checksum: bool = True,
        algorithm: str = "sha1",
    ) -> None:
        self.data = data
        self.version = version
        self.with_checksum = with_checksum
        self.algorithm = algorithm
        self.override: str | None = None  # a wrong checksum value to report
        self.reads: list[tuple[int, int]] = []
        self.change_on_read: int | None = None  # raise SourceChanged on the Nth read
        self._lock = threading.Lock()

    def describe(self, ref: str) -> SourceObject:
        value = self.override or digest_of(self.algorithm, self.data)
        return SourceObject(
            ref=ref,
            version_id=self.version,
            size=len(self.data),
            name="data.bin",
            checksum=Checksum(self.algorithm, value) if self.with_checksum else None,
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
    plan = plan_copy(2 * 1024**4)  # 2 TiB does not fit 8,192 x 128 MiB
    assert plan.part_size > 128 * MIB
    assert plan.part_count <= 8_192
    assert plan.part_size % MIB == 0
    last_start, last_end = plan.part_range(plan.part_count)
    assert last_end == 2 * 1024**4 and last_start < last_end
    with pytest.raises(ValueError):
        plan_copy(60 * 1024**4)  # past 8,192 x 5 GiB


def test_plan_never_uses_more_parts_than_the_ledger_row_can_hold():
    # The ledger keeps one packed record per part in one DynamoDB row (400 KB cap). 8,192
    # parts with a CRC each measure under the cap; S3's own limit of 10,000 would not.
    for size in (1024**4 + 1, 10**12 + 10**11, 5 * 1024**4, 39 * 1024**4):
        plan = plan_copy(size)
        assert plan.part_count <= 8_192, size
        assert plan.part_size <= 5 * 1024**3
        assert plan.part_size * plan.part_count >= size
    just_over = plan_copy(1024**4 + 1)  # one byte past 8,192 x 128 MiB
    assert just_over.part_size == 129 * MIB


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
    src = FakeSource(os.urandom(2 * PART), with_checksum=False)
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
    src.override = "0" * 40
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
    src.override = "1" * 40
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_big_files_skip_sha1_unless_deep_verify(aws, monkeypatch):
    monkeypatch.setattr(runner_mod, "SHA1_AUTO_VERIFY_MAX_BYTES", PART)
    src = FakeSource(os.urandom(2 * PART))
    src.override = "2" * 40  # wrong on purpose
    assert _run(src, aws).status == "done"  # not checked: over the limit, no deep verify

    s3, _ = aws
    s3.delete_object(Bucket=BUCKET, Key=KEY)
    res = _run(src, aws, copy_id="f2", deep_verify=True)
    assert res.status == "failed" and res.reason == "checksum_mismatch"

    src.override = None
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
    src.override = "1" * 40
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert not s3.list_object_versions(Bucket=BUCKET).get("Versions")


# ----------------------------------------------------------------------- crc32c and md5

WRONG = {"sha1": "0" * 40, "md5": "0" * 32, "crc32c": "0" * 8}
OTHER_WRONG = {"sha1": "1" * 40, "md5": "1" * 32, "crc32c": "1" * 8}


def _interrupted_first_run(src, aws):
    base = time.time()
    clock = lambda: base + len(src.reads) * 100  # noqa: E731 - each part read costs 100 s
    return _run(src, aws, parallelism=1, remaining_seconds=150, stop_margin_seconds=0, clock=clock)


@pytest.mark.parametrize("algorithm", ["md5", "crc32c"])
def test_single_put_matches_by_algorithm(aws, algorithm):
    s3, _ = aws
    src = FakeSource(os.urandom(MIB), algorithm=algorithm)
    res = _run(src, aws)
    assert res.status == "done" and res.parts_total == 0 and res.verified == algorithm
    assert _body(s3) == src.data


@pytest.mark.parametrize("algorithm", ["md5", "crc32c"])
def test_single_put_mismatch_writes_nothing(aws, algorithm):
    s3, _ = aws
    src = FakeSource(os.urandom(MIB), algorithm=algorithm)
    src.override = WRONG[algorithm]
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


@pytest.mark.parametrize("algorithm", ["md5", "crc32c"])
def test_multipart_copy_chained_by_algorithm(aws, algorithm):
    s3, _ = aws
    src = FakeSource(os.urandom(3 * PART + 123), algorithm=algorithm)
    res = _run(src, aws)
    assert res.status == "done" and res.parts_total == 4 and res.verified == algorithm
    assert _body(s3) == src.data
    assert len(src.reads) == 4


@pytest.mark.parametrize("algorithm", ["md5", "crc32c"])
def test_multipart_mismatch_aborts_before_complete(aws, algorithm):
    s3, _ = aws
    src = FakeSource(os.urandom(2 * PART + 1), algorithm=algorithm)
    src.override = WRONG[algorithm]
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert _no_open_uploads(s3)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


@pytest.mark.parametrize(("algorithm", "verified"), [("md5", "md5_reread"), ("crc32c", "crc32c")])
def test_resume_across_runs_is_verified_by_reread(aws, algorithm, verified):
    s3, _ = aws
    src = FakeSource(os.urandom(5 * PART), algorithm=algorithm)
    first = _interrupted_first_run(src, aws)
    assert first.status == "running" and 0 < first.parts_done < 5
    second = _run(src, aws, parallelism=2)
    assert second.status == "done" and second.verified == verified
    assert len(src.reads) == 5  # no part read twice
    assert _body(s3) == src.data
    assert _no_open_uploads(s3)


@pytest.mark.parametrize("algorithm", ["md5", "crc32c"])
def test_mismatch_found_on_reread_deletes_object(aws, algorithm):
    s3, _ = aws
    src = FakeSource(os.urandom(3 * PART), algorithm=algorithm)
    _interrupted_first_run(src, aws)
    src.override = OTHER_WRONG[algorithm]
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_crc32c_is_checked_above_the_sha1_size_limit_without_deep_verify(aws, monkeypatch):
    monkeypatch.setattr(runner_mod, "SHA1_AUTO_VERIFY_MAX_BYTES", PART)  # "large" is 5 MiB
    s3, _ = aws
    src = FakeSource(os.urandom(2 * PART), algorithm="crc32c")
    ok = _run(src, aws)
    assert ok.status == "done" and ok.verified == "crc32c"  # chained, no re-read

    s3.delete_object(Bucket=BUCKET, Key=KEY)
    bad = FakeSource(os.urandom(2 * PART), algorithm="crc32c")
    bad.override = WRONG["crc32c"]
    res = _run(bad, aws, copy_id="f2")
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_crc32c_large_object_resumed_is_still_checked(aws, monkeypatch):
    monkeypatch.setattr(runner_mod, "SHA1_AUTO_VERIFY_MAX_BYTES", PART)
    s3, _ = aws
    src = FakeSource(os.urandom(3 * PART), algorithm="crc32c")
    _interrupted_first_run(src, aws)
    src.override = OTHER_WRONG["crc32c"]
    res = _run(src, aws)  # no deep_verify: crc32c has no size cap
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_md5_large_object_is_unchecked_without_deep_verify(aws, monkeypatch):
    monkeypatch.setattr(runner_mod, "SHA1_AUTO_VERIFY_MAX_BYTES", PART)
    src = FakeSource(os.urandom(2 * PART), algorithm="md5")
    src.override = WRONG["md5"]
    assert _run(src, aws).status == "done"  # same rule as sha1
    s3, _ = aws
    s3.delete_object(Bucket=BUCKET, Key=KEY)
    res = _run(src, aws, copy_id="f2", deep_verify=True)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    src.override = None
    ok = _run(src, aws, copy_id="f3", deep_verify=True)
    assert ok.status == "done" and ok.verified == "md5_reread"


def test_hash_chain_matches_independent_digests():
    data = os.urandom(3 * MIB + 7)
    assert digest_of("sha1", data) == hashlib.sha1(data).hexdigest()
    assert digest_of("md5", data) == hashlib.md5(data).hexdigest()
    assert digest_of("crc32c", b"123456789") == "e3069283"  # the CRC-32C check value


# ------------------------------------------------- crc32c: per-part CRCs, combined at finalize


class _SpyS3:
    """Wraps the S3 client and records every call by name."""

    def __init__(self, s3) -> None:
        self._s3 = s3
        self.calls: list[str] = []

    def __getattr__(self, name):
        attr = getattr(self._s3, name)
        if not callable(attr):
            return attr

        def spy(*args, **kwargs):
            self.calls.append(name)
            return attr(*args, **kwargs)

        return spy


def _spied(aws):
    s3, table = aws
    spy = _SpyS3(s3)
    return spy, (spy, table)


def _crc_source(size: int, **kw) -> FakeSource:
    return FakeSource(os.urandom(size), algorithm="crc32c", **kw)


def _start_copy(src, aws, copy_id="f1"):
    """Open the upload and the ledger row by hand, so a test can hold claims first."""
    s3, table = aws
    obj = src.describe("ref-1")
    upload = s3.create_multipart_upload(Bucket=BUCKET, Key=KEY)
    state = runner_mod.CopyState(
        copy_id=copy_id,
        upload_id=upload["UploadId"],
        part_size=PART,
        size=obj.size,
        version_id=obj.version_id,
    )
    assert _ledger(table).init(state)


def _run_only_parts(src, aws, parts, parts_total, copy_id="f1"):
    """One run that may copy only ``parts``: every other open part is claimed by someone else."""
    ledger = _ledger(aws[1])
    state = ledger.get(copy_id)
    held = [n for n in range(1, parts_total + 1) if n not in parts and n not in state.parts]
    for n in held:
        assert ledger.claim(copy_id, n, "other", 1e12)
    try:
        return _run(src, aws, copy_id=copy_id, parallelism=1)
    finally:
        for n in held:
            ledger.release(copy_id, n, "other")


@pytest.mark.parametrize(("order", "total"), [([2, 1], 2), ([4, 2, 5, 1, 3], 5)])
def test_crc32c_copy_split_across_runs_out_of_order(aws, order, total):
    s3, _ = aws
    src = _crc_source((total - 1) * PART + 1000)
    spy, spied = _spied(aws)
    _start_copy(src, spied)
    results = [_run_only_parts(src, spied, [n], total) for n in order]
    assert [r.status for r in results[:-1]] == ["running"] * (len(order) - 1)
    last = results[-1]
    assert last.status == "done" and last.verified == "crc32c" and last.parts_total == total
    assert _body(s3) == src.data
    assert len(src.reads) == total  # each part read once
    assert "get_object" not in spy.calls
    assert _no_open_uploads(s3)


def test_crc32c_parts_run_side_by_side_without_waiting_for_order(aws):
    spy, spied = _spied(aws)
    src = _crc_source(3 * PART + 5)
    real = src.read_range

    def slow_first(obj, start, end):
        if start == 0:
            time.sleep(0.5)  # part 1 ends last: an ordered hash would hold the others
        yield from real(obj, start, end)

    src.read_range = slow_first
    res = _run(src, spied, parallelism=4)
    assert res.status == "done" and res.verified == "crc32c"
    assert _body(aws[0]) == src.data
    assert "get_object" not in spy.calls


def test_crc32c_wrong_source_value_aborts_and_leaves_no_object(aws):
    s3, _ = aws
    spy, spied = _spied(aws)
    src = _crc_source(2 * PART + 1)
    src.override = WRONG["crc32c"]
    res = _run(src, spied)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "complete_multipart_upload" not in spy.calls
    assert "abort_multipart_upload" in spy.calls
    assert "get_object" not in spy.calls
    assert _no_open_uploads(s3)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_crc32c_wrong_source_value_across_runs_aborts_before_complete(aws):
    s3, _ = aws
    spy, spied = _spied(aws)
    src = _crc_source(3 * PART)
    src.override = OTHER_WRONG["crc32c"]
    _start_copy(src, spied)
    _run_only_parts(src, spied, [1], 3)
    _run_only_parts(src, spied, [3], 3)
    res = _run_only_parts(src, spied, [2], 3)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "complete_multipart_upload" not in spy.calls
    assert "get_object" not in spy.calls
    assert _no_open_uploads(s3)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_crc32c_corrupted_part_is_detected(aws):
    s3, _ = aws
    spy, spied = _spied(aws)
    src = _crc_source(3 * PART)
    real = src.read_range

    def corrupt_second(obj, start, end):
        for chunk in real(obj, start, end):
            if start == PART:  # the source's checksum is of the true bytes
                chunk = bytes([chunk[0] ^ 1]) + chunk[1:]
            yield chunk

    src.read_range = corrupt_second
    res = _run(src, spied)
    assert res.status == "failed" and res.reason == "checksum_mismatch"
    assert "complete_multipart_upload" not in spy.calls
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)
    assert _no_open_uploads(s3)


def test_crc32c_single_run_copy_has_no_reread(aws):
    spy, spied = _spied(aws)
    src = _crc_source(2 * PART + 77)
    res = _run(src, spied)
    assert res.status == "done" and res.verified == "crc32c" and res.parts_total == 3
    assert _body(aws[0]) == src.data
    assert "get_object" not in spy.calls


def test_crc32c_below_part_size_is_one_put_without_get(aws):
    spy, spied = _spied(aws)
    src = _crc_source(MIB)
    res = _run(src, spied)
    assert res.status == "done" and res.parts_total == 0 and res.verified == "crc32c"
    assert spy.calls.count("put_object") == 1
    assert "create_multipart_upload" not in spy.calls
    assert "get_object" not in spy.calls


def test_crc32c_resume_after_a_failed_part(aws):
    s3, _ = aws
    spy, spied = _spied(aws)
    src = _crc_source(3 * PART + 9)
    real = src.read_range
    state = {"fail": True}

    def flaky(obj, start, end):
        if start == 2 * PART and state["fail"]:
            raise RuntimeError("transient")
        yield from real(obj, start, end)

    src.read_range = flaky
    first = _run(src, spied)
    assert first.status == "running" and first.reason.startswith("slice_error")
    state["fail"] = False
    second = _run(src, spied)
    assert second.status == "done" and second.verified == "crc32c"
    assert _body(s3) == src.data
    assert "get_object" not in spy.calls


def test_crc32c_ledger_keeps_each_parts_crc(aws):
    from shared_utilities.checksum import crc32c_update

    src = _crc_source(2 * PART + 3)
    table = aws[1]
    _start_copy(src, aws)
    _run_only_parts(src, aws, [2], 3)
    got = _ledger(table).get("f1").parts
    assert got[2].crc == crc32c_update(src.data[PART : 2 * PART])


def test_sha1_and_md5_parts_store_no_crc_and_still_reread(aws):
    for algorithm, verified in [("sha1", "sha1_reread"), ("md5", "md5_reread")]:
        src = FakeSource(os.urandom(3 * PART), algorithm=algorithm)
        _start_copy(src, aws, copy_id=algorithm)
        _run_only_parts(src, aws, [1], 3, copy_id=algorithm)
        assert _ledger(aws[1]).get(algorithm).parts[1].crc is None
        _run_only_parts(src, aws, [2], 3, copy_id=algorithm)
        res = _run_only_parts(src, aws, [3], 3, copy_id=algorithm)
        assert res.status == "done" and res.verified == verified
        aws[0].delete_object(Bucket=BUCKET, Key=KEY)


def test_crc32c_part_without_a_stored_crc_fails_the_copy(aws):
    s3, _ = aws
    src = _crc_source(2 * PART)
    _start_copy(src, aws)
    ledger = _ledger(aws[1])
    ledger.complete_part("f1", 1, PartRecord(etag="a" * 32, size=PART))  # an older record
    res = _run(src, aws)
    assert res.status == "failed" and res.reason == "part_crc_missing:1"
    assert _no_open_uploads(s3)


# ---- ledger layout


@pytest.mark.parametrize("etag", ["d41d8cd98f00b204e9800998ecf8427e", "abc-2", '"quoted"'])
@pytest.mark.parametrize("crc", [None, 0, 0xE3069283, 0xFFFFFFFF])
def test_ledger_part_record_round_trip(etag, crc):
    from shared_utilities.remote_copy.ledger import _unpack

    rec = PartRecord(etag=etag, size=128 * MIB, crc=crc)
    assert _unpack(_pack(rec)) == rec


def test_ledger_layout_without_a_crc_is_unchanged():
    import struct

    from shared_utilities.remote_copy.ledger import _unpack

    md5 = "d41d8cd98f00b204e9800998ecf8427e"
    assert _pack(PartRecord(etag=md5, size=7)).value == struct.pack(">QB", 7, 1) + bytes.fromhex(
        md5
    )
    assert _pack(PartRecord(etag="x-3", size=7)).value == struct.pack(">QB", 7, 0) + b"x-3"
    assert _unpack(struct.pack(">QB", 7, 1) + bytes.fromhex(md5)) == PartRecord(md5, 7)
    assert _unpack(struct.pack(">QB", 7, 0) + b"x-3") == PartRecord("x-3", 7)


def test_ledger_part_record_with_crc_stays_under_the_row_limit_for_8192_parts():
    packed = _pack(PartRecord(etag="d41d8cd98f00b204e9800998ecf8427e", size=128 * MIB, crc=1))
    assert (len(packed.value) + len("10000") + 3) * 8_192 < 400_000
