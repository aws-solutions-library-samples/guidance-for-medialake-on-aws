"""contact-sheet: grid composition, labels, spill onto multiple sheets, frame sourcing."""

from __future__ import annotations

import io
import logging
from typing import Any

import pytest
from node_middleware import NodeContext, NodeInput
from PIL import Image

import handler as h

BUCKET = "derived"


def _jpeg(seed: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (640, 360), (seed % 255, 90, 160)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeS3Client:
    def __init__(self) -> None:
        self.reads: list[str] = []

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.reads.append(Key)
        return {"Body": io.BytesIO(_jpeg(len(Key)))}


def _ctx(**cfg: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p",
        execution_id="e",
        correlation_id="c",
        tenant_id="t-1",
        node_id="contact-sheet",
        instance_id="n_cs",
        version="1.0.0",
        config=cfg,
        logger=logging.getLogger("t"),
        data_bucket="pipe",
        execution_prefix="executions/t-1/p/e/",
    )
    ctx.s3 = type("S3", (), {"client": FakeS3Client()})()
    saved: dict[str, bytes] = {}
    ctx.save_artifact = lambda name, data, ct="": (
        saved.__setitem__(name, data),
        f"s3://pipe/executions/{name}",
    )[1]
    ctx._saved = saved
    return ctx


def _frames(n: int) -> list[dict[str, Any]]:
    return [{"uri": f"s3://{BUCKET}/f{i:03d}.jpg", "timestampSeconds": i * 60} for i in range(n)]


def test_one_sheet_default_grid() -> None:
    ctx = _ctx(frames=_frames(16))
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["sheet_count"] == 1 and out.data["frames_used"] == 16
    assert out.data["sheet_uris"] == ["s3://pipe/executions/contact-sheet-1.jpg"]
    assert out.data["grid"] == {"rows": 4, "cols": 4, "perSheet": 16}
    img = Image.open(io.BytesIO(ctx._saved["contact-sheet-1.jpg"]))
    assert img.size == (1280, 720)  # 4*320 x 4*180


def test_spills_onto_multiple_sheets() -> None:
    ctx = _ctx(frames=_frames(32))
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["sheet_count"] == 2 and len(ctx._saved) == 2


def test_partial_last_sheet_shrinks_height() -> None:
    ctx = _ctx(frames=_frames(18))  # 16 + 2 -> second sheet is one row
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["sheet_count"] == 2
    second = Image.open(io.BytesIO(ctx._saved["contact-sheet-2.jpg"]))
    assert second.size == (1280, 180)


def test_custom_grid_and_tile() -> None:
    ctx = _ctx(frames=_frames(6), rows=2, cols=3, tileWidth=160, tileHeight=90)
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["sheet_count"] == 1
    assert Image.open(io.BytesIO(ctx._saved["contact-sheet-1.jpg"])).size == (480, 180)


def test_reads_frames_from_upstream_path() -> None:
    ctx = _ctx(framesPath="evidence.sheet_frames")
    out = h.handler.__wrapped__(ctx, NodeInput(data={"evidence": {"sheet_frames": _frames(4)}}))
    assert out.data["frames_used"] == 4


def test_frames_without_uri_are_dropped_and_empty_is_an_error() -> None:
    ctx = _ctx(frames=[{"uri": f"s3://{BUCKET}/a.jpg"}, {"caption": "no uri"}])
    assert h.handler.__wrapped__(ctx, NodeInput(data={})).data["frames_used"] == 1
    with pytest.raises(h.ContactSheetError):
        h.handler.__wrapped__(_ctx(frames=[{"caption": "x"}]), NodeInput(data={}))
    with pytest.raises(h.ContactSheetError):
        h.handler.__wrapped__(_ctx(), NodeInput(data={}))


def test_caption_precedence() -> None:
    assert h._caption({"caption": "Scene 1"}, 3) == "Scene 1"
    assert h._caption({"timestampSeconds": 125}, 3) == "3: 2:05"
    assert h._caption({}, 7) == "7"


def test_output_matches_the_declared_schema() -> None:
    """Every declared output path is emitted and nothing undeclared is (gate G15's source)."""
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    out = h.handler.__wrapped__(_ctx(frames=_frames(16)), NodeInput(data={}))
    assert_output_matches_manifest(out.data, manifest)


class ListingS3Client(FakeS3Client):
    """Holds frame keys under a prefix, served in pages of 50 like S3."""

    def __init__(self, keys: list[str]) -> None:
        super().__init__()
        self.keys = keys

    def list_objects_v2(
        self, Bucket: str, Prefix: str, ContinuationToken: str | None = None
    ) -> dict[str, Any]:
        start = int(ContinuationToken or 0)
        page = [k for k in self.keys if k.startswith(Prefix)][start : start + 50]
        more = start + 50 < len([k for k in self.keys if k.startswith(Prefix)])
        out: dict[str, Any] = {"Contents": [{"Key": k} for k in page], "IsTruncated": more}
        if more:
            out["NextContinuationToken"] = str(start + 50)
        return out


def _extract_frames_output(n: int) -> dict[str, Any]:
    return {
        "frames_prefix": f"s3://{BUCKET}/frames/a-1/",
        "extracted_fps": 0.1,
        "start_seconds": 0.0,
        "frame_count": n,
    }


def _prefix_ctx(n: int, **cfg: Any) -> NodeContext:
    ctx = _ctx(**cfg)
    keys = [f"frames/a-1/frame_{i:04d}.jpg" for i in range(1, n + 1)] + ["frames/a-1/manifest.json"]
    ctx.s3 = type("S3", (), {"client": ListingS3Client(keys)})()
    return ctx


def test_reads_the_frames_prefix_extract_frames_emits() -> None:
    # Found on a test deployment: Extract Frames -> Contact Sheet failed "no frames" on every run.
    ctx = _prefix_ctx(116)
    out = h.handler.__wrapped__(ctx, NodeInput(data=_extract_frames_output(116)))
    assert out.data["sheet_count"] == 1 and out.data["frames_used"] == 16
    reads = ctx.s3.client.reads
    assert reads[0] == "frames/a-1/frame_0001.jpg" and reads[-1] == "frames/a-1/frame_0116.jpg"
    assert len(set(reads)) == 16


def test_prefix_frames_keep_their_timestamps_and_honour_max_frames() -> None:
    ctx = _prefix_ctx(10, maxFrames=4)
    frames = h._frames(ctx, _extract_frames_output(10))
    assert [f["timestampSeconds"] for f in frames] == [0.0, 30.0, 60.0, 90.0]
    assert frames[-1]["uri"] == f"s3://{BUCKET}/frames/a-1/frame_0010.jpg"


def test_an_explicit_prefix_setting_and_a_list_both_win_over_the_upstream_prefix() -> None:
    ctx = _prefix_ctx(3, framesPrefix=f"s3://{BUCKET}/frames/a-1/")
    assert len(h._frames(ctx, {})) == 3
    listed = _ctx(frames=_frames(2))
    assert len(h._frames(listed, _extract_frames_output(5))) == 2


def test_an_empty_prefix_is_still_an_error() -> None:
    ctx = _prefix_ctx(0)
    with pytest.raises(h.ContactSheetError, match="frames_prefix"):
        h._frames(ctx, _extract_frames_output(0))
