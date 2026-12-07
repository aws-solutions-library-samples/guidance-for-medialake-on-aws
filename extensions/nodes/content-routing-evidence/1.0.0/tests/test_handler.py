"""Unit tests for content-routing-evidence: filmstrip resolution, selection, outputs."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import handler as h
import numpy as np
import pytest
from node_middleware import NodeContext, NodeInput
from PIL import Image

BUCKET = "derived"
PREFIX = "tenant/t-1/assets/a1/representations/rep-f/v1/"


def _jpeg(seed: int, black: bool = False) -> bytes:
    a = (
        np.zeros((180, 320), np.uint8)
        if black
        else np.random.default_rng(seed).integers(0, 255, (180, 320), dtype=np.uint8)
    )
    buf = io.BytesIO()
    Image.fromarray(a).convert("RGB").save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class FakeS3Client:
    def __init__(self, n: int, black_every: int = 0) -> None:
        self.objects = {
            f"{PREFIX}showframe_.{i:07d}.jpg": _jpeg(
                i, black=bool(black_every) and i % black_every == 0
            )
            for i in range(n)
        }

    def list_objects_v2(
        self, Bucket: str, Prefix: str, MaxKeys: int = 1000, ContinuationToken: str | None = None
    ) -> dict[str, Any]:
        keys = sorted(k for k in self.objects if k.startswith(Prefix))[:MaxKeys]
        return {"Contents": [{"Key": k} for k in keys]}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        return {"Body": io.BytesIO(self.objects[Key])}


class FakeAssets:
    def __init__(self, reps: list[dict[str, Any]]) -> None:
        self.reps = reps

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        return self.reps


def _reps(n: int, audio: bool = True) -> list[dict[str, Any]]:
    reps = [
        {
            "representationId": "rep-f",
            "currentVersionId": "ver-1",
            "purposes": ["still/filmstrip"],
            "technical": {
                "intervalSeconds": "1"
            },  # frameCount/duration derived from the sequence (1.2.0)
            "components": [
                {"kind": "frame_sequence", "locations": [{"uri": f"s3://{BUCKET}/{PREFIX}"}]}
            ],
        },
        {
            "representationId": "rep-s",
            "purposes": ["source/original"],
            "technical": {
                "general": {"durationSeconds": str(n), "textTrackCount": "0"},
                "video": [{"width": "1920", "height": "1080", "frameRate": "25"}],
                "audio": [{"channels": "2"}] if audio else [],
            },
        },
    ]
    if audio:
        reps.append({"representationId": "rep-a", "purposes": ["stem/audio"], "components": []})
    return reps


def _ctx(s3: FakeS3Client, reps: list[dict[str, Any]], **cfg: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p",
        execution_id="e",
        correlation_id="c",
        tenant_id="t-1",
        node_id="content-routing-evidence",
        instance_id="n_evidence",
        version="1.3.1",
        config={"assetId": "a1", **cfg},
        logger=logging.getLogger("t"),
        data_bucket="pipe",
        execution_prefix="executions/t-1/p/e/",
    )
    ctx.s3 = type("S3", (), {"client": s3})()
    ctx.assets = FakeAssets(reps)
    saved: dict[str, bytes] = {}
    ctx.save_artifact = lambda name, data, ct="": (
        saved.setdefault(name, data) and f"s3://pipe/executions/{name}"
    )
    ctx._saved = saved
    return ctx


def test_selects_sixteen_frames_with_facts_and_audio_regions() -> None:
    ctx = _ctx(FakeS3Client(600), _reps(600))
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    d = out.data
    assert d["asset_id"] == "a1" and len(d["frames"]) == 16
    assert all(f["uri"].startswith(f"s3://{BUCKET}/{PREFIX}showframe_.") for f in d["frames"])
    assert [f["batch"] for f in d["frames"]][:4] == ["A"] * 4
    assert "1920x1080" in d["technical_facts"] and "25 fps" in d["technical_facts"]
    assert d["has_audio"] is True and len(d["audio_regions"]) == 3
    assert d["audio_regions"][1] == {"start": 285.0, "end": 315.0}
    assert d["filmstrip"]["digits"] == 7 and d["filmstrip"]["frameCount"] == 600
    manifest = json.loads(ctx._saved["evidence.json"])
    assert (
        manifest["samplingPolicyVersion"] == d["sampling_policy"] and len(manifest["frames"]) == 16
    )
    # The second tier's set: 32 frames in time order, recorded in the manifest too.
    assert len(d["sheet_frames"]) == 32 and len(manifest["sheetFrames"]) == 32
    secs = [f["timestampSeconds"] for f in d["sheet_frames"]]
    assert secs == sorted(secs) and secs[0] <= 14 and secs[-1] >= 585


def test_rejects_black_frames_and_records_reasons() -> None:
    ctx = _ctx(FakeS3Client(600, black_every=2), _reps(600))
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert all(int(f["uri"][-11:-4]) % 2 == 1 for f in out.data["frames"])
    manifest = json.loads(ctx._saved["evidence.json"])
    assert any(r["reason"] == "black" for f in manifest["frames"] for r in f["rejected"])


def test_asset_id_from_upstream_and_no_audio() -> None:
    ctx = _ctx(FakeS3Client(100), _reps(100, audio=False), assetId="")
    out = h.handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a1"}))
    assert out.data["has_audio"] is False and out.data["audio_regions"] == []


@pytest.mark.parametrize("purpose", ["proxy/audio", "stem/audio"])
def test_an_audio_representation_alone_proves_audio(purpose: str) -> None:
    # The default video pipeline registers its full-mix MP3 as proxy/audio from 2.0.0;
    # assets ingested before it carry the same file as stem/audio. Either one proves the
    # essence has sound when the source's technical block lists no audio track.
    reps = _reps(600, audio=False) + [
        {"representationId": "rep-a", "purposes": [purpose], "components": []}
    ]
    out = h.handler.__wrapped__(_ctx(FakeS3Client(600), reps), NodeInput(data={}))
    assert out.data["has_audio"] is True and len(out.data["audio_regions"]) == 3


def test_fails_without_a_usable_filmstrip() -> None:
    with pytest.raises(h.EvidenceError):
        h.handler.__wrapped__(
            _ctx(
                FakeS3Client(100), [r for r in _reps(100) if "still/filmstrip" not in r["purposes"]]
            ),
            NodeInput(data={}),
        )


class StaticS3Client(FakeS3Client):
    """A static video: every frame is the same picture (a slate, a held graphic)."""

    def __init__(self, n: int) -> None:
        frame = _jpeg(7)
        self.objects = {f"{PREFIX}showframe_.{i:07d}.jpg": frame for i in range(n)}


class UnreadableS3Client(FakeS3Client):
    """The frames list, but no frame can be read (throttled or denied GETs)."""

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        raise ConnectionError("read timed out")


def test_a_static_video_is_routed_on_the_frames_that_differ() -> None:
    # 1.2.1 failed this run: the duplicate gate keeps one frame of each look, so a static
    # picture left one frame and "only 1 usable frames" refused it.
    ctx = _ctx(StaticS3Client(600), _reps(600))
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert len(out.data["frames"]) == 1
    assert len(out.data["sheet_frames"]) == 1
    manifest = json.loads(ctx._saved["evidence.json"])
    reasons = {r["reason"] for f in manifest["frames"] for r in f["rejected"]}
    assert reasons == {"duplicate"}
    assert manifest["batches"]["A"] == {"usableFrames": 1, "complete": False}


def test_no_usable_frame_fails_permanently() -> None:
    from medialake_node_core.errors import NodePermanentError, classify_error

    ctx = _ctx(FakeS3Client(600, black_every=1), _reps(600))
    with pytest.raises(h.EvidenceError, match="no frame passes the quality gates") as raised:
        h.handler.__wrapped__(ctx, NodeInput(data={}))
    # Every retry would read the same black frames: Step Functions must not retry it.
    assert classify_error(raised.value) == (NodePermanentError, True)
    # The manifest is still written, so the refusal can be audited to the pixels.
    assert "evidence.json" in ctx._saved


def test_unreadable_frames_stay_retryable() -> None:
    from medialake_node_core.errors import NodeTransientError, classify_error

    with pytest.raises(h.FramesUnreadableError) as raised:
        h.handler.__wrapped__(_ctx(UnreadableS3Client(600), _reps(600)), NodeInput(data={}))
    assert classify_error(raised.value) == (NodeTransientError, True)


def test_a_missing_filmstrip_is_permanent_too() -> None:
    from medialake_node_core.errors import NodePermanentError, classify_error

    with pytest.raises(h.EvidenceError) as raised:
        h.handler.__wrapped__(_ctx(FakeS3Client(0), _reps(10)), NodeInput(data={}))
    assert classify_error(raised.value) == (NodePermanentError, True)


@pytest.mark.parametrize("n", [1, 5, 10, 15])
def test_a_short_video_is_routed_on_the_frames_it_has(n: int) -> None:
    # A filmstrip under 16 frames used to be refused, so every video shorter than ~16 s failed.
    # The 16 windows overlap on a short filmstrip; the duplicate gate keeps each frame once.
    ctx = _ctx(FakeS3Client(n), _reps(n))
    d = h.handler.__wrapped__(ctx, NodeInput(data={})).data
    uris = [f["uri"] for f in d["frames"]]
    assert 1 <= len(uris) <= n and len(set(uris)) == len(uris)
    sheet = [f["uri"] for f in d["sheet_frames"]]
    assert 1 <= len(sheet) <= n and len(set(sheet)) == len(sheet)
    assert d["filmstrip"]["frameCount"] == n
    manifest = json.loads(ctx._saved["evidence.json"])
    assert len(manifest["frames"]) == 16


def test_audio_windows_and_technical_facts() -> None:
    assert h.audio_windows(600.0) == [
        {"start": 75.0, "end": 105.0},
        {"start": 285.0, "end": 315.0},
        {"start": 495.0, "end": 525.0},
    ]
    assert h.audio_windows(20.0)[0] == {"start": 0.0, "end": 20.0}
    facts = h.technical_facts(
        {
            "general": {"durationSeconds": "2685.4"},
            "video": [{"width": "1920", "height": "1080", "frameRate": "29.97"}],
            "audio": [{"channels": "2"}],
        }
    )
    assert facts.startswith("duration 44m45s; 1920x1080; 29.97 fps; 1 audio track(s), 2 channel(s)")


def test_selection_gates_and_positions() -> None:
    import selection as ev

    assert len(ev.FRAME_POSITIONS) == 16 and len(ev.SHEET_POSITIONS) == 32
    assert ev.candidate_indices(0.5, 101, 1.0, 3.0) == [50, 49, 51, 48, 52, 47, 53]
    black = ev.analyze_frame(_jpeg(0, black=True))
    assert black.reject_reason() == "black"
    assert ev.analyze_frame(_jpeg(1)).reject_reason() is None


def test_uses_the_middleware_resolved_subject() -> None:
    from types import SimpleNamespace

    reps = _reps(600)
    reps.insert(0, dict(reps[0], representationId="rep-old"))  # an older copy listed first
    ctx = _ctx(FakeS3Client(600), reps, assetId="")
    ctx.subject = SimpleNamespace(asset_id="a1", representation_id="rep-f")
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["asset_id"] == "a1" and out.data["filmstrip"]["representationId"] == "rep-f"
    assert out.data["filmstrip"]["version_id"] == "ver-1"
    assert "version" not in out.data["filmstrip"]


def test_output_matches_the_declared_schema() -> None:
    """Every declared output path is emitted and nothing undeclared is (gate G15's source)."""
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    out = h.handler.__wrapped__(_ctx(FakeS3Client(600), _reps(600)), NodeInput(data={}))
    assert_output_matches_manifest(out.data, manifest)
