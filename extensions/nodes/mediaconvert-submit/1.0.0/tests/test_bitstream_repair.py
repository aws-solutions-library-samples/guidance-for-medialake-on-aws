"""2.8.1, 2.8.2: repair the Blackmagic AVC picture parameter set MediaConvert refuses (error 1060).

The avcC below is byte-for-byte the one in ``example-set.mp4`` (Blackmagic Design AVC,
brand iso4): its PPS ``68 ee 06 60 80`` has no rbsp_stop_one_bit once
``second_chroma_qp_index_offset`` is read. The same one-byte patch on the real file
(``80`` -> ``c0``) made MediaConvert complete a job that failed before, with byte-identical
decoded frames in ffmpeg.
"""

from __future__ import annotations

import logging
import random
import struct
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from bitstream_repair import (
    COPY_PART,
    MIN_PART,
    PATCH_WINDOW,
    TRANSIENT_TAG,
    find_pps_patches,
    plan_parts,
    repair_pps,
    write_repaired_copy,
)
from moto import mock_aws
from node_middleware import NodeContext, NodeInput

BAD_PPS = bytes.fromhex("68ee066080")
SPS = bytes.fromhex("67640032ace401e0089f9701101f480007530000030040")


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _avcc(pps: bytes) -> bytes:
    body = bytes([1, 0x64, 0x00, 0x32, 0xFF, 0xE1]) + struct.pack(">H", len(SPS)) + SPS
    body += bytes([1]) + struct.pack(">H", len(pps)) + pps
    return _box(b"avcC", body)


def _mp4(pps: bytes, mdat_bytes: int = 4096, *, moov_first: bool = False) -> bytes:
    """ftyp + mdat (64-bit size, as the real file) + moov with one avc1 track."""
    avc1 = _box(b"avc1", bytes(78) + _avcc(pps))
    stsd = _box(b"stsd", bytes(4) + struct.pack(">I", 1) + avc1)
    moov = _box(
        b"moov",
        _box(b"mvhd", bytes(100))
        + _box(b"trak", _box(b"mdia", _box(b"minf", _box(b"stbl", stsd)))),
    )
    payload = random.Random(0).randbytes(mdat_bytes)
    mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + len(payload)) + payload
    ftyp = _box(b"ftyp", b"iso4" + struct.pack(">I", 1) + b"iso4avc1")
    return ftyp + (moov + mdat if moov_first else mdat + moov)


class _BytesClient:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reads: list[str] = []

    def get_object(self, Bucket: str, Key: str, Range: str) -> dict[str, Any]:  # noqa: N803
        self.reads.append(Range)
        start, end = (int(x) for x in Range.removeprefix("bytes=").split("-"))
        return {"Body": SimpleNamespace(read=lambda: self.data[start : end + 1])}


class TestRepairPps:
    def test_the_blackmagic_pps_gets_its_stop_bit(self):
        assert repair_pps(BAD_PPS) == (4, 0xC0)

    def test_a_repaired_pps_needs_nothing(self):
        assert repair_pps(bytes.fromhex("68ee0660c0")) is None

    def test_a_pps_without_the_extension_needs_nothing(self):
        # The same fields ending at redundant_pic_cnt_present_flag, stop bit right after.
        assert repair_pps(bytes.fromhex("68ee0662")) is None

    def test_a_non_zero_chroma_offset_is_left_alone(self):
        # The defect's shape, but chroma_qp_index_offset = +1 (se "010"): writing an explicit
        # second_chroma_qp_index_offset = 0 would change the decode, so it is not repaired.
        assert repair_pps(bytes.fromhex("68ee065020")) is None

    def test_not_a_pps(self):
        assert repair_pps(SPS) is None
        assert repair_pps(b"") is None


class TestFindPatches:
    def test_moov_at_the_end_is_found_and_patched(self):
        data = _mp4(BAD_PPS)
        plan = find_pps_patches(_BytesClient(data), "b", "k", len(data))
        assert len(plan.patches) == 1
        patch_ = plan.patches[0]
        assert data[patch_.offset] == 0x80 == patch_.old
        assert patch_.new == 0xC0
        assert data[patch_.offset - 4 : patch_.offset + 1] == BAD_PPS

    def test_moov_first_is_found_too(self):
        data = _mp4(BAD_PPS, moov_first=True)
        assert len(find_pps_patches(_BytesClient(data), "b", "k", len(data)).patches) == 1

    def test_a_well_formed_file_needs_nothing_and_reads_little(self):
        data = _mp4(bytes.fromhex("68ee0662"), mdat_bytes=1 << 20)
        client = _BytesClient(data)
        assert not find_pps_patches(client, "b", "k", len(data)).needed
        # Box headers and the moov only; the media data is never read.
        assert len(client.reads) == 4

    def test_not_an_mp4(self):
        data = b"\x47" * 5000  # an MPEG-TS sync byte pattern
        assert not find_pps_patches(_BytesClient(data), "b", "k", len(data)).needed


class TestPlanParts:
    @pytest.mark.parametrize("seed", range(200))
    def test_parts_tile_the_file_within_s3_limits(self, seed):
        rng = random.Random(seed)
        size = rng.choice([1, MIN_PART // 2, MIN_PART * 3, 7 * COPY_PART + 123, 25 << 30])
        offsets = [rng.randrange(size) for _ in range(rng.choice([1, 1, 2, 3]))]
        parts = plan_parts(size, offsets)
        assert parts[0][0] == 0 and parts[-1][1] == size
        assert all(a[1] == b[0] for a, b in zip(parts, parts[1:], strict=False))
        assert all(e - s >= MIN_PART for s, e, _ in parts[:-1])
        assert len(parts) <= 10_000
        for offset in offsets:
            owner = next(p for p in parts if p[0] <= offset < p[1])
            assert owner[2], "a patched byte must sit in an uploaded part"
        for start, end, patched in parts:
            limit = PATCH_WINDOW + 2 * MIN_PART if patched else COPY_PART + MIN_PART
            assert end - start <= limit


@pytest.fixture()
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        for bucket in ("source-bucket", "mlake-dev-pipeline-data"):
            client.create_bucket(Bucket=bucket)
        yield client


class TestRepairedCopy:
    def test_a_non_ascii_key_is_copied(self, s3):
        # A file whose name has a combining accent ("Cafe\u0301 Set.mp4") failed every attempt
        # with "Non ascii characters found in S3 metadata" because the source URI rode in
        # user metadata.
        data = _mp4(BAD_PPS, mdat_bytes=6 << 20)
        key = "v/Cafe\u0301 Set.mp4"
        s3.put_object(Bucket="source-bucket", Key=key, Body=data)
        etag = s3.head_object(Bucket="source-bucket", Key=key)["ETag"]
        plan = find_pps_patches(s3, "source-bucket", key, len(data))

        write_repaired_copy(
            s3,
            source_bucket="source-bucket",
            source_key=key,
            size=len(data),
            patches=plan.patches,
            dest_bucket="mlake-dev-pipeline-data",
            dest_key="w/Cafe\u0301 Set.mp4",
            source_etag=etag,
        )

        head = s3.head_object(Bucket="mlake-dev-pipeline-data", Key="w/Cafe\u0301 Set.mp4")
        assert head["Metadata"]["repaired-from"] == "s3://source-bucket/v/Cafe%CC%81%20Set.mp4"

    def test_the_copy_differs_from_the_source_by_the_patched_byte_only(self, s3):
        data = _mp4(BAD_PPS, mdat_bytes=20 << 20)
        s3.put_object(Bucket="source-bucket", Key="v/in.mp4", Body=data)
        etag = s3.head_object(Bucket="source-bucket", Key="v/in.mp4")["ETag"]
        plan = find_pps_patches(s3, "source-bucket", "v/in.mp4", len(data))

        write_repaired_copy(
            s3,
            source_bucket="source-bucket",
            source_key="v/in.mp4",
            size=len(data),
            patches=plan.patches,
            dest_bucket="mlake-dev-pipeline-data",
            dest_key="w/in.mp4",
            source_etag=etag,
        )

        copy = s3.get_object(Bucket="mlake-dev-pipeline-data", Key="w/in.mp4")["Body"].read()
        assert len(copy) == len(data)
        diff = [i for i, (a, b) in enumerate(zip(data, copy, strict=True)) if a != b]
        assert diff == [plan.patches[0].offset]
        assert not find_pps_patches(s3, "mlake-dev-pipeline-data", "w/in.mp4", len(copy)).needed
        # The original is untouched.
        assert s3.get_object(Bucket="source-bucket", Key="v/in.mp4")["Body"].read() == data


CONFIG: dict[str, Any] = {
    "input": {"source_mode": "upstream"},
    "outputs": [
        {"kind": "proxy_video", "name": "proxy", "codec": "H264", "max_height": 360},
        {"kind": "frame_sequence", "name": "frames", "format": "JPEG", "width": 320},
    ],
    "dry_run": False,
}


def _ctx(client) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="mediaconvert-submit",
        instance_id="n_submit",
        version="2.8.1",
        node_run_id="nr-1",
        config=dict(CONFIG),
        logger=logging.getLogger("test-bitstream-repair"),
        data_bucket="mlake-dev-pipeline-data",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
        s3=SimpleNamespace(client=client),
    )


class TestHandler:
    @patch("handler._create_job", return_value={"Job": {"Id": "job-1", "Arn": "arn"}})
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_a_malformed_source_is_transcoded_from_its_repaired_copy(self, _snap, create, s3):
        from handler import handler

        data = _mp4(BAD_PPS, mdat_bytes=6 << 20)
        s3.put_object(Bucket="source-bucket", Key="v/in.mp4", Body=data)
        ctx = _ctx(s3)
        source = {"s3_uri": "s3://source-bucket/v/in.mp4", "asset_id": "asset-1"}

        out = handler.__wrapped__(ctx, NodeInput(data=source))

        settings = create.call_args.args[0]
        file_input = settings["Settings"]["Inputs"][0]["FileInput"]
        repaired = out.data["metadata"]["repaired_source"]
        assert file_input == repaired["uri"]
        assert file_input.startswith(
            "s3://mlake-dev-pipeline-data/executions/t-1/pipe-1/exec-1/nodes/n_submit/repaired-source/"
        )
        assert file_input.endswith("/in.mp4")  # MediaConvert names outputs after the input
        assert out.data["metadata"]["source_uri"] == "s3://source-bucket/v/in.mp4"

        # 2.8.2: the copy is tagged for the bucket's ExpireTransientWorkingCopies rule, since a
        # node role cannot delete in that bucket. The completion leg leaves it alone.
        key = file_input.removeprefix("s3://mlake-dev-pipeline-data/")
        tags = s3.get_object_tagging(Bucket="mlake-dev-pipeline-data", Key=key)["TagSet"]
        assert {"Key": TRANSIENT_TAG[0], "Value": TRANSIENT_TAG[1]} in tags
        completion = {"terminal_status": "ERROR", "job_handle": out.data}
        with pytest.raises(Exception, match="terminated"):
            handler.__wrapped__(ctx, NodeInput(data=completion))

    @patch("handler._create_job", return_value={"Job": {"Id": "job-1", "Arn": "arn"}})
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_a_well_formed_source_is_sent_as_it_is(self, _snap, create, s3):
        from handler import handler

        data = _mp4(bytes.fromhex("68ee0662"))
        s3.put_object(Bucket="source-bucket", Key="v/ok.mp4", Body=data)

        out = handler.__wrapped__(
            _ctx(s3), NodeInput(data={"s3_uri": "s3://source-bucket/v/ok.mp4", "asset_id": "a"})
        )

        settings = create.call_args.args[0]
        assert settings["Settings"]["Inputs"][0]["FileInput"] == "s3://source-bucket/v/ok.mp4"
        assert "repaired_source" not in out.data["metadata"]

    @patch("handler._create_job", return_value={"Job": {"Id": "job-1", "Arn": "arn"}})
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_an_unreadable_source_is_still_submitted(self, _snap, create, s3):
        from handler import handler

        out = handler.__wrapped__(
            _ctx(s3),
            NodeInput(data={"s3_uri": "s3://source-bucket/v/missing.mp4", "asset_id": "a"}),
        )

        assert create.called
        assert "repaired_source" not in out.data["metadata"]
