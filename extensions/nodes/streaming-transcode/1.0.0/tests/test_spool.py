"""The upload spool, its loopback reader and the completion check, against an in-memory S3."""

from __future__ import annotations

import hashlib
import io
import threading
import time
import urllib.request

import pytest
import spool as sp


class _NoSuchUpload(Exception):
    pass


class FakeS3:
    """An S3 multipart upload: parts land in any order, then complete or abort."""

    class exceptions:  # noqa: N801 - mirrors the boto3 client attribute
        NoSuchUpload = _NoSuchUpload

    def __init__(self) -> None:
        self.parts: dict[int, bytes] = {}
        self.state = "open"  # open | completed | aborted
        self.completed: list[int] = []
        self.get_part_calls: list[int] = []

    # uploader side
    def upload(self, number: int, data: bytes) -> None:
        self.parts[number] = data

    def complete(self, numbers: list[int] | None = None) -> None:
        self.completed = numbers or sorted(self.parts)
        self.state = "completed"

    @staticmethod
    def etag(data: bytes) -> str:
        return hashlib.md5(data, usedforsecurity=False).hexdigest()

    @property
    def object_bytes(self) -> bytes:
        return b"".join(self.parts[n] for n in self.completed)

    # client side
    def list_parts(self, **kwargs):
        if self.state != "open":
            raise _NoSuchUpload()
        return {
            "Parts": [
                {"PartNumber": n, "Size": len(d), "ETag": f'"{self.etag(d)}"'}
                for n, d in sorted(self.parts.items())
            ],
            "IsTruncated": False,
        }

    def get_part(self, *, PartNumber, **_):  # noqa: N803
        self.get_part_calls.append(PartNumber)
        return {"Body": io.BytesIO(self.parts[PartNumber])}

    def head_object(self, *, PartNumber=None, **_):  # noqa: N803
        if self.state != "completed":
            raise RuntimeError("404")
        composite = sp.composite_etag([self.etag(self.parts[n]) for n in self.completed])
        return {
            "ContentLength": len(self.object_bytes),
            "ETag": f'"{composite}"',
            "PartsCount": len(self.completed),
        }

    def get_object(self, *, PartNumber, **_):  # noqa: N803
        return {"Body": io.BytesIO(self.parts[self.completed[PartNumber - 1]])}


def _spool(s3: FakeS3, tmp_path) -> sp.UploadSpool:
    return sp.UploadSpool(s3, "b", "k", "up-1", tmp_path, poll_seconds=0.01)


def test_prefix_grows_only_in_part_order(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"a" * 10)
    s3.upload(3, b"c" * 10)  # out of order: held aside
    spool.poll_once()
    assert spool.state.frontier == 10
    assert spool.path.read_bytes() == b"a" * 10

    s3.upload(2, b"b" * 10)
    spool.poll_once()
    assert spool.path.read_bytes() == b"a" * 10 + b"b" * 10 + b"c" * 10
    assert [p.number for p in spool.state.fed] == [1, 2, 3]
    assert [p.offset for p in spool.state.fed] == [0, 10, 20]
    assert sorted(s3.get_part_calls) == [1, 2, 3]  # each part fetched once


def test_completed_upload_verifies(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    for n in (1, 2):
        s3.upload(n, bytes([n]) * 50)
    spool.poll_once()
    s3.complete()
    assert spool.poll_once() is False
    spool._finish()
    assert spool.state.done and spool.state.total == 100
    assert spool.verify() == (True, "parts match the completed object")


def test_a_part_landing_after_the_last_poll_is_read_from_the_object(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"x" * 30)
    spool.poll_once()
    s3.upload(2, b"y" * 30)
    s3.complete()  # part 2 was never listed by the spool
    spool._finish()
    assert spool.path.read_bytes() == b"x" * 30 + b"y" * 30
    assert spool.verify()[0] is True


def test_a_reuploaded_part_fails_the_check(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"1" * 20)
    s3.upload(2, b"2" * 20)
    spool.poll_once()
    s3.upload(2, b"Z" * 20)  # same number, different bytes, after the spool read it
    s3.complete()
    spool._finish()
    ok, why = spool.verify()
    assert ok is False and "ETag" in why


def test_a_part_left_out_of_the_completion_fails_the_check(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    for n in (1, 2, 3):
        s3.upload(n, bytes([n]) * 20)
    spool.poll_once()
    s3.complete([1, 3])
    spool._finish()
    assert spool.verify()[0] is False


def test_an_aborted_upload_is_reported(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"a")
    spool.poll_once()
    s3.state = "aborted"
    assert spool.poll_once() is False
    spool._finish()
    assert spool.state.aborted and spool.state.done
    assert spool.verify() == (False, "upload aborted")


def test_object_mode_reads_the_completed_object(tmp_path):
    s3 = FakeS3()
    s3.upload(1, b"q" * 40)
    s3.upload(2, b"r" * 40)
    s3.complete()
    spool = sp.UploadSpool(s3, "b", "k", "", tmp_path)
    spool._finish()
    assert spool.path.read_bytes() == b"q" * 40 + b"r" * 40
    assert spool.verify() == (True, "read from the completed object")


def test_the_spool_limit_stops_a_too_large_source(tmp_path):
    s3 = FakeS3()
    spool = sp.UploadSpool(s3, "b", "k", "up-1", tmp_path, max_bytes=15)
    s3.upload(1, b"a" * 10)
    s3.upload(2, b"b" * 10)
    with pytest.raises(RuntimeError, match="spool limit"):
        spool.poll_once()


def test_composite_etag_matches_s3s_rule():
    a, b = b"part-one", b"part-two"
    expected = hashlib.md5(
        hashlib.md5(a).digest() + hashlib.md5(b).digest(), usedforsecurity=False
    ).hexdigest()
    etags = [hashlib.md5(a).hexdigest(), f'"{hashlib.md5(b).hexdigest()}"']
    assert sp.composite_etag(etags) == f"{expected}-2"


def test_reader_blocks_past_the_frontier_until_bytes_arrive(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"A" * 1000)
    spool.poll_once()

    def later():
        time.sleep(0.3)
        s3.upload(2, b"B" * 1000)
        spool.poll_once()
        s3.complete()
        spool._finish()

    threading.Thread(target=later, daemon=True).start()
    with sp.SpoolServer(spool) as url:
        started = time.monotonic()
        req = urllib.request.Request(url, headers={"Range": "bytes=1500-"})
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - loopback
            body = resp.read()
        assert time.monotonic() - started >= 0.25  # it waited for part 2
    assert body == b"B" * 500


def test_reader_streams_the_whole_upload_from_zero(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)

    def uploader():
        for n in (1, 2, 3):
            s3.upload(n, bytes([64 + n]) * 4096)
            spool.poll_once()
            time.sleep(0.05)
        s3.complete()
        spool._finish()

    threading.Thread(target=uploader, daemon=True).start()
    with sp.SpoolServer(spool) as url:
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310
            body = resp.read()
    assert body == b"A" * 4096 + b"B" * 4096 + b"C" * 4096


def test_reader_refuses_past_the_end_once_complete(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"z" * 10)
    spool.poll_once()
    s3.complete()
    spool._finish()
    with sp.SpoolServer(spool) as url:
        req = urllib.request.Request(url, headers={"Range": "bytes=50-"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)  # noqa: S310
    assert exc.value.code == 416


def test_read_waits_for_the_bytes_then_returns_them(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"A" * 100)
    spool.poll_once()

    def later():
        time.sleep(0.3)
        s3.upload(2, b"B" * 100)
        spool.poll_once()

    # The clock starts before the thread does. Started after it, a busy runner could hold this
    # thread long enough for the measured wait to come out shorter than the upload's delay.
    started = time.monotonic()
    threading.Thread(target=later, daemon=True).start()
    assert spool.read(90, 20) == b"A" * 10 + b"B" * 10
    assert time.monotonic() - started >= 0.25  # it waited for part 2


def test_read_returns_what_exists_once_the_upload_ends(tmp_path):
    s3 = FakeS3()
    spool = _spool(s3, tmp_path)
    s3.upload(1, b"z" * 10)
    spool.poll_once()
    s3.complete()
    spool._finish()
    assert spool.read(5, 100) == b"z" * 5
    assert spool.read(50, 10) == b""
