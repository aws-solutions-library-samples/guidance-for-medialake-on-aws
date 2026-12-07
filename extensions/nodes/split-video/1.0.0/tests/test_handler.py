"""Unit tests for split-video 1.0.0.

The planning and parsing are pure. The cut itself runs the real ffmpeg when one is on
PATH (a synthetic 3-minute clip, a fake S3 that serves and receives bytes), so the
offset arithmetic is checked against what a stream copy actually does: it starts on a
keyframe at or before the planned start.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
from pathlib import Path

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeContractError, NodeInput

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def test_a_video_at_the_limit_is_one_part_with_nothing_cut():
    assert h.plan_parts(7200, split_above=7200, max_part=6600, overlap=60) == [
        {"plannedStartSec": 0.0, "endSec": 7200, "keepFromSec": 0.0, "keepToSec": 7200}
    ]


def test_a_long_video_becomes_the_fewest_equal_parts():
    parts = h.plan_parts(7525, split_above=7200, max_part=6600, overlap=60)
    assert len(parts) == 2
    assert parts[0]["plannedStartSec"] == 0.0
    assert parts[0]["keepToSec"] == pytest.approx(3762.5)
    # The second part starts an overlap early but keeps only its own half.
    assert parts[1]["plannedStartSec"] == pytest.approx(3702.5)
    assert parts[1]["keepFromSec"] == pytest.approx(3762.5)
    assert parts[1]["keepToSec"] == 7525


def test_kept_spans_tile_the_source_exactly():
    parts = h.plan_parts(20000, split_above=7200, max_part=6600, overlap=60)
    assert len(parts) == 4
    assert parts[0]["keepFromSec"] == 0
    for a, b in zip(parts, parts[1:], strict=False):
        assert a["keepToSec"] == b["keepFromSec"]
    assert parts[-1]["keepToSec"] == 20000
    # Every part, overlap included, stays under the file limit.
    assert all(p["endSec"] - p["plannedStartSec"] <= 6600 + 60 for p in parts)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_duration_comes_from_the_ffmpeg_banner():
    assert h.parse_duration_seconds("  Duration: 02:05:25.00, start: 0.0") == 7525.0
    assert h.parse_duration_seconds("no banner") is None


def test_the_first_packet_time_comes_from_framemd5():
    dump = "#format: frame checksums\n#tb 0: 1/30000\n#media_type 0: video\n0, 104875771, 104877773, 1001, 23185, abc\n"
    assert h.parse_first_pts_seconds(dump) == pytest.approx(3495.926, abs=1e-3)
    assert h.parse_first_pts_seconds("#tb 0: 1/30000\n") is None


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class _FakeS3Client:
    """Serves one object from memory and records uploads."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.uploads: dict[str, int] = {}

    def head_object(self, Bucket, Key):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket, Key, Range=None):  # noqa: N803
        data = self.body
        out = {"ContentLength": len(data), "Body": io.BytesIO(data)}
        if Range:
            start_s, _, end_s = Range.replace("bytes=", "").partition("-")
            start = int(start_s)
            end = int(end_s) if end_s else len(data) - 1
            chunk = data[start : end + 1]
            out = {
                "ContentLength": len(chunk),
                "Body": io.BytesIO(chunk),
                "ContentRange": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
            }
        return out

    def upload_file(self, path, bucket, key, ExtraArgs=None):  # noqa: N803
        self.uploads[f"s3://{bucket}/{key}"] = os.path.getsize(path)


class _FakeS3Helpers:
    def __init__(self, client) -> None:
        self.client = client

    def node_artifact_uri(self, instance_id, name):
        return f"s3://data/exec/nodes/{instance_id}/artifacts/{name}"


def _ctx(config, s3):
    ctx = NodeContext(
        pipeline_id="p",
        execution_id="e",
        correlation_id="c",
        tenant_id="t",
        node_id="split-video",
        instance_id="n_split",
        version="1.0.0",
        config=config,
        logger=logging.getLogger("test-split-video"),
        data_bucket="data",
        execution_prefix="exec/",
    )
    ctx.s3 = _FakeS3Helpers(s3)
    return ctx


def test_a_short_video_passes_through_without_reading_it(monkeypatch):
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "ffmpeg-not-called")
    calls = []
    monkeypatch.setattr(h, "_run_ffmpeg", lambda args: calls.append(args))
    s3 = _FakeS3Client(b"x")
    out = h.handler.__wrapped__(
        _ctx({"sourceUri": "s3://b/k.mp4", "durationSeconds": 3300}, s3), NodeInput(data={})
    ).data
    assert out["split"] is False
    assert out["parts"] == [
        {
            "index": 0,
            "uri": "s3://b/k.mp4",
            "bucket": "b",
            "key": "k.mp4",
            "offsetSec": 0.0,
            "durationSec": 3300,
            "keepFromSec": 0.0,
            "keepToSec": 3300,
        }
    ]
    assert calls == [] and s3.uploads == {}
    assert_output_matches_manifest(
        out, _MANIFEST, handle="parts", absent_ok=["parts[].sizeBytes"], label="passed through"
    )


def test_the_source_defaults_to_the_upstream_output_location(monkeypatch):
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "ffmpeg")
    out = h.handler.__wrapped__(
        _ctx({"durationSeconds": 100}, _FakeS3Client(b"x")),
        NodeInput(data={"output_location": {"uri": "s3://b/proxy.mp4"}}),
    ).data
    assert out["parts"][0]["uri"] == "s3://b/proxy.mp4"


def test_no_source_is_a_contract_error(monkeypatch):
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "ffmpeg")
    with pytest.raises(NodeContractError, match="no video to split"):
        h.handler.__wrapped__(_ctx({}, _FakeS3Client(b"x")), NodeInput(data={}))


def test_a_part_that_could_exceed_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "ffmpeg")
    with pytest.raises(NodeContractError, match="maxPartSeconds"):
        h.handler.__wrapped__(
            _ctx({"sourceUri": "s3://b/k.mp4", "maxPartSeconds": 7180}, _FakeS3Client(b"x")),
            NodeInput(data={}),
        )


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")
def test_a_real_cut_lands_on_keyframes_and_offsets_add_up(monkeypatch, tmp_path):
    """180 s synthetic clip, keyframe every 4 s, split above 60 s into 70 s parts."""
    src = tmp_path / "src.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "180",
            "-c:v",
            "libx264",
            "-g",
            "120",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(src),
        ],
        check=True,
    )
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "ffmpeg")
    s3 = _FakeS3Client(src.read_bytes())
    out = h.handler.__wrapped__(
        _ctx(
            {
                "sourceUri": "s3://b/src.mp4",
                "splitAboveSeconds": 60,
                "maxPartSeconds": 70,
                "overlapSeconds": 10,
            },
            s3,
        ),
        NodeInput(data={}),
    ).data
    assert out["split"] is True
    parts = out["parts"]
    assert len(parts) == 3  # ceil(180 / 70)
    assert parts[0]["offsetSec"] == 0.0
    for part in parts[1:]:
        # Each part starts on a keyframe (every 4 s) at or before its planned start.
        planned = part["keepFromSec"] - 10
        assert part["offsetSec"] <= planned + 1e-3
        assert part["offsetSec"] > planned - 4.1
        assert round(part["offsetSec"] / 4, 3) == round(part["offsetSec"] / 4)
    # Each part reaches the end of the span it keeps.
    for part in parts:
        assert part["offsetSec"] + part["durationSec"] >= part["keepToSec"] - 0.5
    assert set(s3.uploads) == {p["uri"] for p in parts}
    assert_output_matches_manifest(out, _MANIFEST, handle="parts", label="split")
