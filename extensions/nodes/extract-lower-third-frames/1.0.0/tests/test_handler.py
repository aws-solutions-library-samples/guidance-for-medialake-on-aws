"""Unit tests for the extract-lower-third-frames node handler.

ffmpeg is injected via fakes (``_load_ffmpeg_exe`` / ``_run_ffmpeg`` are
monkeypatched) so the tests run without the native binary. S3 is a fake client
serving one object with Range support, so :class:`h.S3RangeProxy` is exercised
over a real loopback socket; frame publishing goes through fake
``node_artifact_uri`` / ``put_bytes``.
"""

from __future__ import annotations

import io
import json
import logging
import pathlib
import subprocess
from types import SimpleNamespace

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

_PRESIGNED = (
    "https://src.s3.us-east-1.amazonaws.com/orig.mp4"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef&X-Amz-Security-Token=tok"
)


class _FakeS3Client:
    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.body = body

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        if Range is None:
            return {"Body": io.BytesIO(self.body), "ContentLength": len(self.body)}
        spec = Range.split("=", 1)[1]
        start_s, _, end_s = spec.partition("-")
        start = int(start_s)
        end = int(end_s) if end_s else len(self.body) - 1
        end = min(end, len(self.body) - 1)
        chunk = self.body[start : end + 1]
        return {
            "Body": io.BytesIO(chunk),
            "ContentLength": len(chunk),
            "ContentRange": f"bytes {start}-{end}/{len(self.body)}",
        }


class _FakeS3:
    def __init__(self) -> None:
        self.client = _FakeS3Client()
        self.put_calls: list[dict] = []

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://data-bucket/executions/t-1/p-1/e-1/{instance_id}/{name}"

    def put_bytes(self, uri: str, body: bytes, content_type: str) -> str:
        self.put_calls.append({"uri": uri, "size": len(body), "content_type": content_type})
        return uri


#: The asset every handler-level test in this file runs on.
ASSET_ID = "a-1"


class _FakeSubject:
    """A ResolvedSubject stand-in: what the middleware hands a declaring node."""

    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="comp-1", role="primary", uri=self._uri)


class _FakeAssets:
    """Stands in for ctx.assets when a node resolves an explicit config asset_id."""

    def __init__(self, uri: str = "s3://src/resolved.mp4", reps: list | None = None) -> None:
        self._uri = uri
        self.calls: list = []
        self.reps = reps or []
        self.list_calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)

    def list_representations(self, asset_id: str):
        self.list_calls.append(asset_id)
        return list(self.reps)


def _ctx(
    config: dict, *, subject_uri: str | None = "s3://src/o.mp4", asset_id: str = ASSET_ID
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="extract-lower-third-frames",
        instance_id="n_frames01",
        version="2.1.0",
        config=config,
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    # The middleware resolves the subject from the manifest's consumes.accepts
    # BEFORE the handler runs, so a handler-level test starts from a resolved
    # subject rather than from a location on some upstream payload.
    # The subject is the asset the test is ABOUT. Default it from config.asset_id so a
    # test that names an asset there automatically gets a matching subject — otherwise
    # the handler sees subject.asset_id != asset_id and falls through to the
    # explicit-asset_id resolve path, reading different bytes than the test set up.
    _subject_asset = config.get("asset_id") or asset_id
    ctx.subject = _FakeSubject(_subject_asset, subject_uri) if subject_uri else None
    ctx.assets = _FakeAssets()
    return ctx


@pytest.fixture(autouse=True)
def _fake_ffmpeg(monkeypatch):
    """Fake ffmpeg: writes a JPEG to the output path (last arg) and succeeds."""
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
    calls: list[list[str]] = []

    def _fake_run(args: list[str]) -> subprocess.CompletedProcess:
        calls.append(args)
        with open(args[-1], "wb") as f:
            f.write(b"\xff\xd8\xff\xe0JPEGBYTES")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
    return calls


# ---------------------------------------------------------------------------
# select_frame_targets — the core selection logic (pure)
# ---------------------------------------------------------------------------


def _seg(start, speaker):
    return {"start": start, "speaker_id": speaker}


class TestSelectFrameTargets:
    def _run(self, segs, **kw):
        params = {
            "start_field": "start",
            "speaker_field": "speaker_id",
            "offsets_seconds": [3.0],
            "max_frames": 40,
        }
        params.update(kw)
        return h.select_frame_targets(segs, **params)

    def test_one_offset_per_turn_bounded_by_next_speaker(self):
        # Turns: A[0,20), B[20,40), A[40,inf). Single offset 3 -> one per turn.
        segs = [_seg(0, "A"), _seg(10, "A"), _seg(20, "B"), _seg(40, "A")]
        out = self._run(segs)
        assert [t["time"] for t in out] == [3.0, 23.0, 43.0]
        assert [t["speaker_id"] for t in out] == ["A", "B", "A"]

    def test_multi_offset_within_a_long_turn(self):
        # One long turn A[0,100): every offset that fits before the (absent) end.
        out = self._run([_seg(0, "A")], offsets_seconds=[3, 7, 12, 20])
        assert [t["time"] for t in out] == [3.0, 7.0, 12.0, 20.0]
        assert {t["speaker_id"] for t in out} == {"A"}

    def test_offsets_that_spill_into_next_turn_are_dropped(self):
        # Corey-shaped: turn [866.7, 904.5). offsets 3/7/12 fit (869.7/873.7/878.7);
        # a 40s offset would land at 906.7 >= 904.5 and is dropped.
        segs = [_seg(866.7, "S1"), _seg(904.5, "S5")]
        out = self._run(segs, offsets_seconds=[3, 7, 12, 40])
        s1 = [t["time"] for t in out if t["speaker_id"] == "S1"]
        assert s1 == [869.7, 873.7, 878.7]  # the card at ~873 is now sampled

    def test_short_turn_still_gets_one_midpoint_frame(self):
        # Turn A[0,2) is shorter than the first offset (3) -> one mid-turn look.
        segs = [_seg(0, "A"), _seg(2, "B")]
        out = self._run(segs, offsets_seconds=[3, 7])
        a = [t["time"] for t in out if t["speaker_id"] == "A"]
        assert a == [1.0]  # start + span/2

    def test_max_frames_cap(self):
        segs = [_seg(i * 30, chr(65 + i)) for i in range(10)]
        out = self._run(segs, offsets_seconds=[3, 7, 12], max_frames=5)
        assert len(out) == 5

    def test_missing_start_skipped(self):
        segs = [{"speaker_id": "A"}, _seg(20, "B")]
        out = self._run(segs)
        assert [t["time"] for t in out] == [23.0]

    def test_empty(self):
        assert self._run([]) == []

    def test_nested_otio_fields_via_dot_path(self):
        # load-output's normalized segments are OTIO-shaped, not flat: the start
        # is at timeRange.start_time.value and the speaker at payload.speaker.
        # Dot-path field access must resolve them (a plain get would skip all).
        def _otio(start, speaker):
            return {
                "timeRange": {"start_time": {"value": start}, "duration": {"value": 2.0}},
                "payload": {"speaker": speaker, "label": "x"},
            }

        segs = [_otio(5.399, "SPEAKER_02"), _otio(15.229, "SPEAKER_07")]
        out = self._run(
            segs,
            start_field="timeRange.start_time.value",
            speaker_field="payload.speaker",
        )
        assert [round(t["time"], 3) for t in out] == [8.399, 18.229]
        assert [t["speaker_id"] for t in out] == ["SPEAKER_02", "SPEAKER_07"]


# ---------------------------------------------------------------------------
# _crop_scale_filter (pure)
# ---------------------------------------------------------------------------


class TestCropScaleFilter:
    def test_bottom_crop_and_scale(self):
        vf = h._crop_scale_filter(0.33, 960)
        assert vf == "crop=iw:ih*0.3300:0:ih-ih*0.3300,scale=960:-2"

    def test_no_crop_when_zero(self):
        vf = h._crop_scale_filter(0.0, 960)
        assert vf == "scale=960:-2"

    def test_no_scale_when_zero_width(self):
        vf = h._crop_scale_filter(0.5, 0)
        assert vf == "crop=iw:ih*0.5000:0:ih-ih*0.5000"

    def test_full_frame_no_filter(self):
        assert h._crop_scale_filter(0.0, 0) is None


# ---------------------------------------------------------------------------
# resolve_source_uri (pure)
# ---------------------------------------------------------------------------


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        """An explicit source_uri outranks even a resolved subject.

        It is the author pointing at specific bytes — typically an
        execution-scoped intermediate an upstream node just wrote.
        """
        ctx = _ctx({})
        assert (
            h.resolve_source_uri(
                {"source_uri": "s3://b/explicit.mp4"}, {}, ASSET_ID, "t-1", ctx=ctx
            )
            == "s3://b/explicit.mp4"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_source_uri(
                {"source_uri": "https://example.com/x"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.mp4")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.mp4"
        assert ctx.assets.calls == [], "already resolved; do not resolve a second time"

    # --- 1.3.0: pinned representation -------------------------------------

    @staticmethod
    def _proxy_rep(rep_id="rep-proxy", version_id="ver-2", uri="s3://derived/a/proxy-v2.mp4"):
        return {
            "representationId": rep_id,
            "purposes": ["proxy/viewing"],
            "currentVersionId": version_id,
            "components": [{"componentId": "c1", "locations": [{"provider": "s3", "uri": uri}]}],
        }

    def test_a_pinned_representation_outranks_the_resolved_subject(self):
        """The subject is 'current best'; the pin is 'the one the trigger saw'."""
        ctx = _ctx({}, subject_uri="s3://b/subject.mp4")
        ctx.assets = _FakeAssets(reps=[self._proxy_rep()])
        uri = h.resolve_source_uri(
            {"sourceRepresentationId": "rep-proxy"}, {}, ASSET_ID, "t-1", ctx=ctx
        )
        assert uri == "s3://derived/a/proxy-v2.mp4"
        assert ctx.assets.list_calls == [ASSET_ID]
        assert ctx.assets.calls == []

    def test_a_matching_pinned_version_is_read(self):
        ctx = _ctx({})
        ctx.assets = _FakeAssets(reps=[self._proxy_rep(version_id="ver-2")])
        assert (
            h.resolve_source_uri(
                {"sourceRepresentationId": "rep-proxy", "sourceVersionId": "ver-2"},
                {},
                ASSET_ID,
                "t-1",
                ctx=ctx,
            )
            == "s3://derived/a/proxy-v2.mp4"
        )

    def test_a_superseded_pinned_version_is_refused_not_substituted(self):
        """The trigger fired on v2; the proxy is now v3. A new generation is coming
        for v3, so this run must stop rather than read bytes it was not triggered on."""
        ctx = _ctx({})
        ctx.assets = _FakeAssets(
            reps=[self._proxy_rep(version_id="ver-3", uri="s3://derived/a/v3.mp4")]
        )
        with pytest.raises(
            h.MissingSourceError, match="observed at version ver-2 but is now version ver-3"
        ):
            h.resolve_source_uri(
                {"sourceRepresentationId": "rep-proxy", "sourceVersionId": "ver-2"},
                {},
                ASSET_ID,
                "t-1",
                ctx=ctx,
            )

    def test_a_pinned_id_not_on_the_asset_is_refused(self):
        ctx = _ctx({})
        ctx.assets = _FakeAssets(reps=[self._proxy_rep()])
        with pytest.raises(h.MissingSourceError, match="is not on asset"):
            h.resolve_source_uri(
                {"sourceRepresentationId": "rep-gone"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_an_unresolved_pin_reference_falls_back_to_preference(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.mp4")
        uri = h.resolve_source_uri(
            {"sourceRepresentationId": "{{nodes.ready.output.conditions.proxy.representationId}}"},
            {},
            ASSET_ID,
            "t-1",
            ctx=ctx,
        )
        assert uri == "s3://b/subject.mp4"

    def test_explicit_source_uri_still_beats_the_pin(self):
        ctx = _ctx({})
        ctx.assets = _FakeAssets(reps=[self._proxy_rep()])
        uri = h.resolve_source_uri(
            {"source_uri": "s3://b/explicit.mp4", "sourceRepresentationId": "rep-proxy"},
            {},
            ASSET_ID,
            "t-1",
            ctx=ctx,
        )
        assert uri == "s3://b/explicit.mp4"
        assert ctx.assets.list_calls == []

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.mp4")
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.mp4"
        assert ctx.assets.calls == [("a-other", list(h.SOURCE_ACCEPTS))]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback chain.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.mp4")
        payload = {
            "detail": {
                "uri": "s3://stale/from-detail.mp4",
                "location": {"uri": "s3://stale/from-location.mp4"},
                "storage_location": {"uri": "s3://stale/from-storage.mp4"},
            },
            "s3_uri": "s3://stale/from-data.mp4",
            "bucket": "stale",
            "key": "nope.mp4",
        }
        assert h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.mp4"

    def test_an_asset_id_is_never_turned_into_a_guessed_path(self, monkeypatch):
        """The canonical-bucket fabrication is deleted, not fixed.

        It was only ever right for bytes that happen to live in the canonical
        bucket. For a connector-registered asset it produced a plausible key that
        did not exist, and the failure surfaced as NoSuchKey deep inside the work
        rather than as a contract violation at the boundary — which is how one
        pipeline appeared to work and its sibling did not.
        """
        monkeypatch.setenv("CONTENT_BUCKET", "content-bkt")
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError):
            h.resolve_source_uri({}, {}, "a-9", "t-9", ctx=ctx)

    def test_the_refusal_names_the_asset_and_what_was_wanted(self):
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError) as exc:
            h.resolve_source_uri({}, {"detail": {"uri": "s3://stale/x.mp4"}}, "a-9", "t-9", ctx=ctx)
        message = str(exc.value)
        assert "a-9" in message
        assert "t-9" in message
        assert "does NOT read a location off the" in message


# ---------------------------------------------------------------------------
# redact_signed_urls
# ---------------------------------------------------------------------------


class TestRedact:
    def test_strips_query(self):
        out = h.redact_signed_urls(f"boom {_PRESIGNED}")
        assert "X-Amz-Signature" not in out
        assert "orig.mp4?<redacted>" in out


# ---------------------------------------------------------------------------
# Handler integration (fake ffmpeg + loopback proxy + fake publish)
# ---------------------------------------------------------------------------


class TestHandler:
    def _transcript(self):
        return {
            "detail": {"asset_id": "a-vid", "uri": "s3://src/orig.mp4"},
            "segments": [
                {"start": 0.0, "speaker_id": "SPEAKER_00"},
                {"start": 12.0, "speaker_id": "SPEAKER_01"},
                {"start": 30.0, "speaker_id": "SPEAKER_00"},
            ],
        }

    def test_grabs_one_frame_per_turn_with_single_offset(self, _fake_ffmpeg):
        # A single offset yields exactly one frame per turn (legacy behavior).
        ctx = _ctx({"segmentsPath": "segments", "offsetsSeconds": [3]})
        out = h.handler.__wrapped__(ctx, NodeInput(data=self._transcript()))
        frames = out.data["frames"]
        assert out.data["frame_count"] == 3
        assert [f["speaker_id"] for f in frames] == [
            "SPEAKER_00",
            "SPEAKER_01",
            "SPEAKER_00",
        ]
        # Each frame staged via put_bytes and exposed as an s3:// frameUri.
        assert len(ctx.s3.put_calls) == 3
        assert all(f["frameUri"].startswith("s3://") for f in frames)

    def test_multi_offset_default_grabs_several_per_turn(self, _fake_ffmpeg):
        # The multi-offset default samples each turn more than once.
        ctx = _ctx({"segmentsPath": "segments"})  # no offset config -> default
        out = h.handler.__wrapped__(ctx, NodeInput(data=self._transcript()))
        assert out.data["frame_count"] > 3  # denser than one-per-turn
        assert all(f["frameUri"].startswith("s3://") for f in out.data["frames"])

    def test_ffmpeg_reads_loopback_not_presigned(self, _fake_ffmpeg):
        ctx = _ctx({"segmentsPath": "segments"})
        h.handler.__wrapped__(ctx, NodeInput(data=self._transcript()))
        # Every ffmpeg call points at the numeric loopback host (no DNS), never
        # at a presigned S3 URL.
        for args in _fake_ffmpeg:
            src = args[args.index("-i") + 1]
            assert src.startswith("http://127.0.0.1:")

    def test_crop_filter_applied_by_default(self, _fake_ffmpeg):
        ctx = _ctx({"segmentsPath": "segments"})
        h.handler.__wrapped__(ctx, NodeInput(data=self._transcript()))
        args = _fake_ffmpeg[0]
        vf = args[args.index("-vf") + 1]
        assert vf.startswith("crop=iw:ih*0.3300")

    def test_missing_asset_id_raises(self):
        """No asset id from config, the payload, OR the run's subject.

        The subject is now a legitimate source of the id — that is what makes the
        declared ``consumes.subject`` contract usable past the first hop — so this
        must clear it to exercise the genuine "no asset anywhere" refusal.
        """
        ctx = _ctx({"segmentsPath": "segments"}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(
                ctx, NodeInput(data={"segments": [{"start": 0, "speaker_id": "A"}]})
            )

    def test_empty_segments_returns_no_frames(self, _fake_ffmpeg):
        ctx = _ctx({"segmentsPath": "segments"})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a", "uri": "s3://s/o.mp4"}, "segments": []}),
        )
        assert out.data["frame_count"] == 0
        assert ctx.s3.put_calls == []

    def test_fail_on_empty(self, _fake_ffmpeg):
        ctx = _ctx({"segmentsPath": "segments", "failOnEmpty": True})
        with pytest.raises(ValueError, match="no segments"):
            h.handler.__wrapped__(
                ctx,
                NodeInput(
                    data={"detail": {"asset_id": "a", "uri": "s3://s/o.mp4"}, "segments": []}
                ),
            )


# ---------------------------------------------------------------------------
# concurrency (1.1.0) — what keeps a multi-hour source inside the Lambda ceiling
# ---------------------------------------------------------------------------


class TestResolveConcurrency:
    """Pure: the lever itself, independent of ffmpeg or S3."""

    def test_defaults_to_eight(self):
        assert h._resolve_concurrency({}, 100) == 8

    def test_explicit_value_is_honoured(self):
        assert h._resolve_concurrency({"concurrency": 4}, 100) == 4

    def test_clamped_to_the_upper_bound(self):
        assert h._resolve_concurrency({"concurrency": 999}, 100) == h._MAX_CONCURRENCY

    def test_never_below_one(self):
        assert h._resolve_concurrency({"concurrency": 0}, 100) == 1
        assert h._resolve_concurrency({"concurrency": -5}, 100) == 1

    def test_never_more_workers_than_frames(self):
        """A three-frame asset must not spin up eight threads."""
        assert h._resolve_concurrency({}, 3) == 3

    def test_no_targets_still_resolves_to_one(self):
        assert h._resolve_concurrency({}, 0) == 1

    def test_a_string_from_a_template_variable_is_accepted(self):
        assert h._resolve_concurrency({"concurrency": "6"}, 100) == 6

    def test_unparseable_falls_back_to_the_default(self):
        assert h._resolve_concurrency({"concurrency": "lots"}, 100) == 8
        assert h._resolve_concurrency({"concurrency": None}, 100) == 8
        assert h._resolve_concurrency({"concurrency": ""}, 100) == 8


def _many_turns(count: int) -> list[dict]:
    """Turns spaced far enough apart that every offset fits inside each."""
    return [{"start": float(i * 60), "speaker_id": f"SPEAKER_{i:02d}"} for i in range(count)]


class TestConcurrentGrabs:
    def test_every_frame_is_grabbed_and_order_is_preserved(self, _fake_ffmpeg):
        """Concurrency must not reorder frames, or drop any."""
        segments = _many_turns(10)
        out = h.handler.__wrapped__(
            _ctx({"asset_id": ASSET_ID, "offsetsSeconds": [3], "concurrency": 8}),
            NodeInput(data={"segments": segments}),
        )
        frames = out.data["frames"]
        assert len(frames) == 10
        times = [f["time"] for f in frames]
        assert times == sorted(times), "frames came back out of timeline order"
        assert [f["speaker_id"] for f in frames] == [s["speaker_id"] for s in segments]

    def test_serial_and_concurrent_produce_the_same_frames(self, _fake_ffmpeg):
        """The lever is performance only: identical output either way."""
        segments = _many_turns(6)
        data = {"segments": segments}
        serial = h.handler.__wrapped__(
            _ctx({"asset_id": ASSET_ID, "offsetsSeconds": [3, 7], "concurrency": 1}),
            NodeInput(data=dict(data)),
        )
        parallel = h.handler.__wrapped__(
            _ctx({"asset_id": ASSET_ID, "offsetsSeconds": [3, 7], "concurrency": 8}),
            NodeInput(data=dict(data)),
        )
        assert serial.data["frames"] == parallel.data["frames"]
        assert serial.data["frame_count"] == parallel.data["frame_count"] == 12

    def test_a_single_frame_failure_still_only_loses_that_frame(self, monkeypatch):
        """Same degradation as the serial path, but from a worker thread."""
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

        def _flaky(args: list[str]) -> subprocess.CompletedProcess:
            # Fail the third grab; write a real JPEG for the others.
            if "frame_002.jpg" in args[-1]:
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr="boom"
                )
            with open(args[-1], "wb") as f:
                f.write(b"\xff\xd8\xff\xe0JPEGBYTES")
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(h, "_run_ffmpeg", _flaky)

        out = h.handler.__wrapped__(
            _ctx({"asset_id": ASSET_ID, "offsetsSeconds": [3], "concurrency": 4}),
            NodeInput(data={"segments": _many_turns(5)}),
        )
        assert out.data["frame_count"] == 4
        # The surviving frames keep their speaker join.
        assert all(f.get("speaker_id") for f in out.data["frames"])

    def test_frame_uris_are_distinct_per_frame(self, _fake_ffmpeg):
        """Concurrent workers must not collide on one staged key."""
        out = h.handler.__wrapped__(
            _ctx({"asset_id": ASSET_ID, "offsetsSeconds": [3, 7, 12], "concurrency": 8}),
            NodeInput(data={"segments": _many_turns(6)}),
        )
        uris = [f["frameUri"] for f in out.data["frames"]]
        assert len(uris) == len(set(uris)) == 18


class TestManifestDeclaresTheCeilingLever:
    def test_version_timeout_and_concurrency_field(self):
        import json
        from pathlib import Path

        manifest = json.loads(
            (Path(h.__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["version"] == "1.0.0"
        # 900 is Lambda's maximum, and it is the ceiling this node lives under.
        assert manifest["compute"]["timeout_seconds"] == 900
        # `concurrency` is already at its own maximum here, so it is NOT the lever
        # for a high-bitrate master: it changes how many frames are in flight,
        # never what one frame costs. Measured, 16 workers on a
        # 50 Mbps MXF still exceeded 900 s at 270 frames. Kept asserted so a future
        # version cannot quietly present it as the remaining headroom.
        assert "concurrency" in [p["name"] for p in manifest["parameters"]]
        params = {p["name"]: p for p in manifest["parameters"]}
        assert params["concurrency"]["default"] == 8
        # `max`/`min` are the parameters-model spellings; generate_config_schema derives
        # `maximum`/`minimum` from them.
        assert params["concurrency"]["max"] == 16
        # 1.2.0's lever: which bytes get read at all.
        assert params["sourceAccepts"]["default"] == [
            "proxy/viewing",
            "source/original",
        ]


# ---------------------------------------------------------------------------
# Source preference (1.2.0)
# ---------------------------------------------------------------------------


class TestSourcePreference:
    """Which representation this node reads, and why the default changed.

    1.1.0 took ``source/original`` only, because this pipeline triggered on
    connector ingest in parallel with the default video pipeline and the proxy
    might not exist yet. That was a race, not a preference. Per-frame cost tracks
    the source BITRATE — each grab reads a GOP — so the master is what makes a
    45-minute 50 Mbps MXF exceed the 900 s guard at 270 frames while a 95-minute
    1.28 Mbps deliverable finishes 588 in 274 s.
    """

    def test_the_default_prefers_the_proxy_then_falls_back_to_the_original(self):
        assert h.DEFAULT_SOURCE_ACCEPTS == ("proxy/viewing", "source/original")

    def test_the_order_is_load_bearing_not_incidental(self):
        """The resolver takes the FIRST eligible entry, so order IS the preference.

        Reversed, this node would read the master wherever one exists — which is
        every asset — and the change would be inert.
        """
        assert h.DEFAULT_SOURCE_ACCEPTS[0] == "proxy/viewing"

    def test_the_module_constant_and_the_manifest_agree(self):
        """Two paths to one decision; a disagreement would depend on how the run started.

        ``consumes.accepts`` drives the middleware's pre-resolved subject and this
        constant drives the explicit resolve. If they diverged, the bytes read would
        depend on whether the asset happened to be the run's subject.
        """
        manifest = json.loads(
            (pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert tuple(manifest["consumes"]["accepts"]) == h.DEFAULT_SOURCE_ACCEPTS

    def test_resolution_passes_the_ordered_preference_through(self):
        ctx = _ctx({}, subject_uri=None)
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.mp4"
        assert ctx.assets.calls == [("a-other", ["proxy/viewing", "source/original"])]

    def test_an_explicit_override_is_honoured(self):
        """The escape hatch: graphics that do not survive the proxy encode."""
        ctx = _ctx({}, subject_uri=None)
        config = {"sourceAccepts": ["source/original"]}
        h.resolve_source_uri(config, {}, "a-other", "t-1", ctx=ctx)
        assert ctx.assets.calls == [("a-other", ["source/original"])]

    def test_an_override_is_not_silently_beaten_by_the_pre_resolved_subject(self):
        """The subtle half of the override, and the reason it is not one line.

        The middleware resolved ``ctx.subject`` against the MANIFEST's accepts —
        the proxy. Honouring that subject while this instance asked for the master
        would ignore the override completely, and the override exists precisely for
        the author who must NOT get the proxy.
        """
        ctx = _ctx({}, subject_uri="s3://b/proxy-subject.mp4")
        config = {"sourceAccepts": ["source/original"]}
        assert h.resolve_source_uri(config, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://src/resolved.mp4"
        assert ctx.assets.calls == [(ASSET_ID, ["source/original"])]

    def test_the_default_still_uses_the_pre_resolved_subject(self):
        """No override means no extra round trip: the subject already is the answer."""
        ctx = _ctx({}, subject_uri="s3://b/proxy-subject.mp4")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/proxy-subject.mp4"
        assert ctx.assets.calls == []

    def test_an_explicit_source_uri_outranks_the_preference_entirely(self):
        ctx = _ctx({}, subject_uri="s3://b/proxy-subject.mp4")
        config = {"source_uri": "s3://b/explicit.mp4", "sourceAccepts": ["source/original"]}
        assert h.resolve_source_uri(config, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/explicit.mp4"
        assert ctx.assets.calls == []

    @pytest.mark.parametrize("bad", [[], "proxy/viewing", None, ["", "  "], 7])
    def test_a_malformed_override_falls_back_to_the_default(self, bad):
        """A misconfigured field must not become "accept nothing".

        Resolving against an empty list raises at the Asset Service, so honouring
        it literally would turn a typo into a failed lane rather than a default.
        """
        assert h.resolve_source_accepts({"sourceAccepts": bad}) == h.DEFAULT_SOURCE_ACCEPTS

    def test_entries_are_stripped(self):
        assert h.resolve_source_accepts({"sourceAccepts": [" source/original "]}) == (
            "source/original",
        )

    def test_the_refusal_names_the_effective_preference(self):
        """The message has to say what was actually asked for, not the default."""
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError) as exc:
            h.resolve_source_uri({"sourceAccepts": ["source/original"]}, {}, "a-9", "t-9", ctx=ctx)
        assert "source/original" in str(exc.value)
        assert "proxy/viewing" not in str(exc.value)


# ---------------------------------------------------------------------------
# Image build integrity
# ---------------------------------------------------------------------------


class TestTheImageShipsThisVersionsSource:
    """A container node's Dockerfile must copy ITS OWN src, and nothing else's.

    This is not hypothetical. A version's Dockerfile once copied an older version's
    ``src/``, so the image under the new version tag carried the old handler. The
    build context (repo root) and the Dockerfile were identical, so Docker produced
    ONE image and ECR put every version tag on the same digest, and nothing
    downstream could tell the versions apart. The new version existed to add
    ``concurrency``, which the old handler never read, so pipelines that set
    ``concurrency: 16`` extracted frames SERIALLY while the platform, the pipeline
    body and the state machine all reported the new version. It was caught only by
    comparing the line numbers in Powertools' ``location`` field against both sources.

    A unit test cannot see inside a built image, but it can assert the one line
    that decides what goes in.
    """

    def _dockerfile(self) -> str:
        return (pathlib.Path(__file__).resolve().parents[1] / "Dockerfile").read_text()

    def test_the_handler_source_copied_is_this_versions(self):
        version = json.loads(
            (pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )["version"]
        node_id = "extract-lower-third-frames"
        expected = f"COPY extensions/nodes/{node_id}/{version}/src/ ${{LAMBDA_TASK_ROOT}}/"
        assert expected in self._dockerfile(), (
            f"the Dockerfile must copy {version}/src, or the image ships another "
            "version's handler under this version's tag"
        )

    def test_no_other_version_of_this_node_is_referenced(self):
        """Any sibling-version path is the bug, wherever it appears.

        Checked over every COPY, not just the handler one: a requirements.txt taken
        from another version is how a version could ship its own code against
        another's pinned dependencies.
        """
        version = json.loads(
            (pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )["version"]
        node_dir = pathlib.Path(__file__).resolve().parents[2]
        siblings = sorted(p.name for p in node_dir.iterdir() if p.is_dir() and p.name != version)
        body = self._dockerfile()
        for other in siblings:
            assert f"extract-lower-third-frames/{other}/" not in body, (
                f"the Dockerfile references version {other}; a version's image must be "
                "built from its own sources only"
            )
