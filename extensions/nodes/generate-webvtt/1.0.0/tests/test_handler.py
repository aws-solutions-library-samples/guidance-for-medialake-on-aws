"""Unit tests for the generate-webvtt node handler.

The generate-webvtt node builds a WebVTT track from an interval-spaced
frame image sequence (``track_kind: thumbnails``) and writes it into the
frames prefix, so the track stays valid wherever the prefix is copied.

Covers:

- VTT timestamp formatting.
- Cue math: interval spacing, final-cue duration clamp, clamp ignored
  when it would empty the cue.
- Frame resolution from an explicit ``frames_prefix`` (paginated,
  unsorted, non-image + existing VTT filtered out).
- Frame resolution from an upstream ``frame_manifest`` (finalize shape),
  including interval fallback and the mixed-prefix guard.
- ``{{nodes.*.output.*}}`` config reference resolution.
- Relative vs absolute cue URL styles.
- The written object (key, ContentType) and the output/component shape.
- Empty frame set: raise vs ``status: skipped`` per ``fail_on_empty``.
- Unsupported ``track_kind`` rejection.
- The poster frame: ``poster_frame_seconds`` (default 3), clamped for short media,
  ``0`` for the first frame, interval-aware, tolerant of malformed config, and
  always the frame the scrub cue for that second points at.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from typing import Any

import pytest

# Load the handler under a node-unique module name: every node ships a
# top-level ``handler`` module, and Python caches that name in
# ``sys.modules`` — importing it generically would bind this suite to
# whichever node's handler a combined test session imported first.
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "generate_webvtt_handler_1_2_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
handler_module = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = handler_module
_spec.loader.exec_module(handler_module)

EmptyFrameSetError = handler_module.EmptyFrameSetError
TrackKindError = handler_module.TrackKindError
build_thumbnail_vtt = handler_module.build_thumbnail_vtt
format_vtt_timestamp = handler_module.format_vtt_timestamp

# ---------------------------------------------------------------------------
# Test fixtures / fakes
# ---------------------------------------------------------------------------


class FakeS3Client:
    """Fake boto3 S3 client recording ``put_object`` and serving listings."""

    def __init__(self, pages: list[list[str]] | None = None):
        self._pages = pages or []
        self.put_calls: list[dict[str, Any]] = []

    def get_paginator(self, operation: str):
        assert operation == "list_objects_v2"
        pages = [{"Contents": [{"Key": key} for key in page]} for page in self._pages]

        class _Paginator:
            def paginate(self, **kwargs):
                return iter(pages)

        return _Paginator()

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


@dataclass
class FakeS3Helpers:
    """Fake S3 helpers exposing the raw ``client``."""

    client: FakeS3Client = field(default_factory=FakeS3Client)


@dataclass
class FakeNodeContext:
    """Fake NodeContext for testing the generate-webvtt node."""

    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "generate-webvtt"
    instance_id: str = "n_webvtt"
    version: str = "1.2.0"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: FakeS3Helpers = field(default_factory=FakeS3Helpers)
    time: Any = None
    events: Any = None
    http: Any = None
    models: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    derived_bucket: str = "mlake-dev-derived"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    """Fake NodeInput for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_finalize"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


def _call(ctx: FakeNodeContext, inputs: FakeNodeInput):
    """Invoke the decorated handler's inner function directly."""
    return handler_module.handler.__wrapped__(ctx, inputs)


def _frames_ctx(pages: list[list[str]], config: dict | None = None) -> FakeNodeContext:
    """Context whose S3 listing returns *pages* of keys."""
    base = {"frames_prefix": "s3://work-bucket/exec/frames/"}
    base.update(config or {})
    # The frames sit in the pipeline working bucket, the managed:pipeline-data root.
    return FakeNodeContext(
        config=base,
        s3=FakeS3Helpers(client=FakeS3Client(pages=pages)),
        data_bucket="work-bucket",
    )


# ---------------------------------------------------------------------------
# Tests: timestamp formatting
# ---------------------------------------------------------------------------


class TestFormatVttTimestamp:
    def test_zero(self):
        assert format_vtt_timestamp(0) == "00:00:00.000"

    def test_sub_second_millis(self):
        assert format_vtt_timestamp(0.5) == "00:00:00.500"

    def test_hours_minutes_seconds_millis(self):
        assert format_vtt_timestamp(3661.25) == "01:01:01.250"

    def test_negative_clamps_to_zero(self):
        assert format_vtt_timestamp(-3) == "00:00:00.000"

    def test_millisecond_rounding_carries(self):
        # 1.9996s rounds to 2000ms → carries into the seconds field.
        assert format_vtt_timestamp(1.9996) == "00:00:02.000"


# ---------------------------------------------------------------------------
# Tests: cue math
# ---------------------------------------------------------------------------


class TestBuildThumbnailVtt:
    def test_interval_spacing_and_payloads(self):
        vtt = build_thumbnail_vtt(["f0.jpg", "f1.jpg", "f2.jpg"], 1.0)
        assert vtt.startswith("WEBVTT\n\n")
        assert "00:00:00.000 --> 00:00:01.000\nf0.jpg" in vtt
        assert "00:00:01.000 --> 00:00:02.000\nf1.jpg" in vtt
        assert "00:00:02.000 --> 00:00:03.000\nf2.jpg" in vtt

    def test_non_unit_interval(self):
        vtt = build_thumbnail_vtt(["a.jpg", "b.jpg"], 2.5)
        assert "00:00:00.000 --> 00:00:02.500\na.jpg" in vtt
        assert "00:00:02.500 --> 00:00:05.000\nb.jpg" in vtt

    def test_duration_clamps_final_cue(self):
        vtt = build_thumbnail_vtt(["a.jpg", "b.jpg", "c.jpg"], 1.0, duration_seconds=2.4)
        assert "00:00:02.000 --> 00:00:02.400\nc.jpg" in vtt
        # Earlier cues are untouched.
        assert "00:00:01.000 --> 00:00:02.000\nb.jpg" in vtt

    def test_duration_on_boundary_does_not_clamp(self):
        vtt = build_thumbnail_vtt(["a.jpg", "b.jpg"], 1.0, duration_seconds=2.0)
        assert "00:00:01.000 --> 00:00:02.000\nb.jpg" in vtt

    def test_bogus_short_duration_never_empties_a_cue(self):
        # duration <= cue start: the clamp is ignored, the cue keeps its span.
        vtt = build_thumbnail_vtt(["a.jpg", "b.jpg"], 1.0, duration_seconds=0.5)
        assert "00:00:00.000 --> 00:00:00.500\na.jpg" in vtt
        assert "00:00:01.000 --> 00:00:02.000\nb.jpg" in vtt

    def test_invalid_interval_raises(self):
        with pytest.raises(ValueError):
            build_thumbnail_vtt(["a.jpg"], 0)


# ---------------------------------------------------------------------------
# Tests: handler — explicit prefix source
# ---------------------------------------------------------------------------


class TestHandlerFromPrefix:
    def test_lists_sorts_filters_and_writes_vtt(self):
        # Two pages, unsorted, with a non-image and a pre-existing VTT to skip.
        ctx = _frames_ctx(
            pages=[
                ["exec/frames/f_.0000002.jpg", "exec/frames/request_snapshot.json"],
                [
                    "exec/frames/f_.0000000.jpg",
                    "exec/frames/f_.0000001.jpg",
                    "exec/frames/thumbnails.vtt",
                ],
            ]
        )
        result = _call(ctx, FakeNodeInput())

        track = result.data["track"]
        assert track["uri"] == "s3://work-bucket/exec/frames/thumbnails.vtt"
        assert track["cue_count"] == 3
        assert track["track_kind"] == "thumbnails"
        assert track["format"] == "webvtt"

        [put] = ctx.s3.client.put_calls
        assert put["Bucket"] == "work-bucket"
        assert put["Key"] == "exec/frames/thumbnails.vtt"
        assert put["ContentType"] == "text/vtt"

        body = put["Body"].decode("utf-8")
        # Sorted order, relative filenames, and no VTT/JSON contamination.
        assert body.index("f_.0000000.jpg") < body.index("f_.0000001.jpg")
        assert body.index("f_.0000001.jpg") < body.index("f_.0000002.jpg")
        assert "request_snapshot.json" not in body
        assert body.count("thumbnails.vtt") == 0

    def test_unpadded_frame_numbers_sort_numerically(self):
        # An ffmpeg-style `frame_%d.jpg` sequence is not zero-padded, so plain
        # lexicographic ordering puts frame_10 before frame_2 and every cue from
        # the tenth frame on maps to the wrong image.
        ctx = _frames_ctx(
            pages=[
                [
                    "exec/frames/frame_10.jpg",
                    "exec/frames/frame_2.jpg",
                    "exec/frames/frame_1.jpg",
                ]
            ]
        )
        _call(ctx, FakeNodeInput())
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert body.index("frame_1.jpg") < body.index("frame_2.jpg")
        assert body.index("frame_2.jpg") < body.index("frame_10.jpg")

    def test_relative_urls_are_prefix_relative(self):
        ctx = _frames_ctx(pages=[["exec/frames/f_.0000000.jpg"]])
        _call(ctx, FakeNodeInput())
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert "\nf_.0000000.jpg\n" in body
        assert "s3://" not in body

    def test_relative_urls_keep_nested_key_paths(self):
        # Keys nested below the prefix keep their sub-path so they stay
        # resolvable against the VTT's location (not flattened basenames).
        ctx = _frames_ctx(pages=[["exec/frames/f0.jpg", "exec/frames/scene1/f1.jpg"]])
        _call(ctx, FakeNodeInput())
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert "\nf0.jpg\n" in body
        assert "\nscene1/f1.jpg\n" in body

    def test_absolute_url_style(self):
        ctx = _frames_ctx(
            pages=[["exec/frames/f_.0000000.jpg"]],
            config={"url_style": "absolute"},
        )
        _call(ctx, FakeNodeInput())
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert "\ns3://work-bucket/exec/frames/f_.0000000.jpg\n" in body

    def test_prefix_without_trailing_slash_is_normalized(self):
        ctx = _frames_ctx(
            pages=[["exec/frames/f_.0000000.jpg"]],
            config={"frames_prefix": "s3://work-bucket/exec/frames"},
        )
        result = _call(ctx, FakeNodeInput())
        assert result.data["track"]["key"] == "exec/frames/thumbnails.vtt"

    def test_custom_vtt_filename_and_duration_clamp(self):
        ctx = _frames_ctx(
            pages=[["exec/frames/a.jpg", "exec/frames/b.jpg"]],
            config={"vtt_filename": "scrub.vtt", "duration_seconds": "1.5"},
        )
        result = _call(ctx, FakeNodeInput())
        assert result.data["track"]["key"] == "exec/frames/scrub.vtt"
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert "00:00:01.000 --> 00:00:01.500\nb.jpg" in body

    def test_frames_prefix_node_output_ref(self):
        ctx = _frames_ctx(
            pages=[["exec/frames/a.jpg"]],
            config={"frames_prefix": "{{nodes.proxy_finalize.output.frames.prefix}}"},
        )
        inputs = FakeNodeInput(data={"frames": {"prefix": "s3://work-bucket/exec/frames/"}})
        result = _call(ctx, inputs)
        assert result.data["frames"]["count"] == 1

    def test_unresolved_ref_raises(self):
        ctx = _frames_ctx(
            pages=[],
            config={"frames_prefix": "{{nodes.missing.output.nope}}"},
        )
        with pytest.raises(ValueError, match="No frame source"):
            _call(ctx, FakeNodeInput())

    def test_component_shape(self):
        ctx = _frames_ctx(pages=[["exec/frames/a.jpg"]])
        result = _call(ctx, FakeNodeInput())
        component = result.data["component"]
        assert component == {
            "kind": "webvtt",
            "format": "vtt",
            # ComponentSlot.INDEX, not the VTT track kind: "thumbnails" is not a slot,
            # so the Asset Service rejected every filmstrip registration with 400 while
            # the node reported success. FRAME_SEQUENCE's PRIMARY_SLOT_ORDER is (INDEX,),
            # so this is also what makes the VTT the resolver's primary component.
            "role": "index",
            # Root-addressed (1.2.1): the pipeline working bucket and the key.
            "locations": [{"rootId": "managed:pipeline-data", "key": "exec/frames/thumbnails.vtt"}],
        }

    def test_components_list_is_vtt_first(self):
        """output.components is the complete ready-to-register list for a
        representation-register derive: the VTT index FIRST (the resolver's
        primary component for a frame_sequence rep), then the frame set."""
        ctx = _frames_ctx(pages=[["exec/frames/a.jpg", "exec/frames/b.jpg"]])
        result = _call(ctx, FakeNodeInput())

        vtt_comp, frames_comp = result.data["components"]
        assert frames_comp == {
            "kind": "frame_sequence",
            "format": "jpeg",
            # ComponentSlot.FRAMES — the sequence as a descriptor. Was "media".
            "role": "frames",
            "locations": [{"rootId": "managed:pipeline-data", "key": "exec/frames/"}],
        }
        assert vtt_comp == result.data["component"]

    def test_technical_block(self):
        ctx = _frames_ctx(
            pages=[["exec/frames/a.png", "exec/frames/b.png"]],
            config={"interval_seconds": 5, "duration_seconds": "7.5"},
        )
        result = _call(ctx, FakeNodeInput())

        technical = result.data["technical"]
        assert technical == {
            "trackKind": "thumbnails",
            "intervalSeconds": 5,
            "frameCount": 2,
            "cueCount": 2,
            "frameFormat": "png",
            "durationSeconds": 7.5,
        }

    def test_forwards_source_asset_id_from_upstream(self):
        ctx = _frames_ctx(pages=[["exec/frames/a.jpg"]])
        inputs = FakeNodeInput(data={"source_asset_id": "asset-mxf-1"})
        result = _call(ctx, inputs)
        assert result.data["source_asset_id"] == "asset-mxf-1"


# ---------------------------------------------------------------------------
# Tests: handler — upstream frame_manifest source
# ---------------------------------------------------------------------------


def _manifest_input(uris: list[str], interval: float = 1) -> FakeNodeInput:
    return FakeNodeInput(
        data={
            "frame_manifest": {
                "frames": [{"index": i, "s3_uri": uri} for i, uri in enumerate(uris)],
                "interval_seconds": interval,
                "total_frames": len(uris),
            }
        }
    )


class TestHandlerFromManifest:
    def test_uses_manifest_frames_without_listing(self):
        ctx = FakeNodeContext(config={})
        inputs = _manifest_input(
            [
                "s3://work-bucket/exec/frames/f_.0000000.jpg",
                "s3://work-bucket/exec/frames/f_.0000001.jpg",
            ]
        )
        result = _call(ctx, inputs)
        assert result.data["track"]["cue_count"] == 2
        assert result.data["frames"]["prefix"] == "s3://work-bucket/exec/frames/"
        [put] = ctx.s3.client.put_calls
        assert put["Key"] == "exec/frames/thumbnails.vtt"

    def test_manifest_interval_used_when_config_absent(self):
        ctx = FakeNodeContext(config={})
        inputs = _manifest_input(["s3://b/p/f0.jpg", "s3://b/p/f1.jpg"], interval=5)
        result = _call(ctx, inputs)
        assert result.data["track"]["interval_seconds"] == 5
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert "00:00:05.000 --> 00:00:10.000\nf1.jpg" in body

    def test_config_interval_beats_manifest(self):
        ctx = FakeNodeContext(config={"interval_seconds": 2})
        inputs = _manifest_input(["s3://b/p/f0.jpg"], interval=5)
        result = _call(ctx, inputs)
        assert result.data["track"]["interval_seconds"] == 2

    def test_manifest_frames_ordered_by_index(self):
        ctx = FakeNodeContext(config={})
        inputs = FakeNodeInput(
            data={
                "frame_manifest": {
                    "frames": [
                        {"index": 1, "s3_uri": "s3://b/p/f1.jpg"},
                        {"index": 0, "s3_uri": "s3://b/p/f0.jpg"},
                    ],
                    "interval_seconds": 1,
                }
            }
        )
        _call(ctx, inputs)
        body = ctx.s3.client.put_calls[0]["Body"].decode("utf-8")
        assert body.index("f0.jpg") < body.index("f1.jpg")

    def test_mixed_prefixes_raise(self):
        ctx = FakeNodeContext(config={})
        inputs = _manifest_input(["s3://b/p/f0.jpg", "s3://other-bucket/p/f1.jpg"])
        with pytest.raises(ValueError, match="multiple prefixes"):
            _call(ctx, inputs)

    def test_explicit_prefix_beats_manifest(self):
        ctx = _frames_ctx(pages=[["exec/frames/only.jpg"]])
        inputs = _manifest_input(["s3://elsewhere/p/f0.jpg", "s3://elsewhere/p/f1.jpg"])
        result = _call(ctx, inputs)
        assert result.data["frames"]["count"] == 1
        assert result.data["frames"]["prefix"] == "s3://work-bucket/exec/frames/"


# ---------------------------------------------------------------------------
# Tests: handler — empty frame sets and validation
# ---------------------------------------------------------------------------


class TestHandlerEdges:
    def test_empty_frames_raise_by_default(self):
        ctx = _frames_ctx(pages=[])
        with pytest.raises(EmptyFrameSetError):
            _call(ctx, FakeNodeInput())

    def test_empty_frames_skip_when_configured(self):
        ctx = _frames_ctx(pages=[], config={"fail_on_empty": False})
        result = _call(ctx, FakeNodeInput())
        assert result.status == "skipped"
        assert result.data["track"] is None
        assert ctx.s3.client.put_calls == []

    def test_unsupported_track_kind_raises(self):
        ctx = _frames_ctx(pages=[], config={"track_kind": "chapters"})
        with pytest.raises(TrackKindError, match="chapters"):
            _call(ctx, FakeNodeInput())

    def test_invalid_url_style_raises(self):
        ctx = _frames_ctx(pages=[], config={"url_style": "signed"})
        with pytest.raises(ValueError, match="url_style"):
            _call(ctx, FakeNodeInput())

    def test_invalid_prefix_uri_raises(self):
        ctx = _frames_ctx(pages=[], config={"frames_prefix": "https://not-s3/x/"})
        with pytest.raises(ValueError, match="Invalid S3 prefix URI"):
            _call(ctx, FakeNodeInput())

    def test_no_frame_source_raises(self):
        ctx = FakeNodeContext(config={})
        with pytest.raises(ValueError, match="No frame source"):
            _call(ctx, FakeNodeInput())

    def test_upstream_frame_prefix_string_key(self):
        # The completion-payload style `frame_prefix` string is honored.
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=FakeS3Client(pages=[["exec/frames/a.jpg"]])),
        )
        inputs = FakeNodeInput(data={"frame_prefix": "s3://work-bucket/exec/frames/"})
        result = _call(ctx, inputs)
        assert result.data["frames"]["count"] == 1


# ---------------------------------------------------------------------------
# Tests: poster frame
# ---------------------------------------------------------------------------

poster_frame_index = handler_module.poster_frame_index
_coerce_poster_seconds = handler_module._coerce_poster_seconds


def _frame_keys(count: int) -> list[str]:
    return [f"exec/frames/f_.{i:07d}.jpg" for i in range(count)]


def _poster(ctx_config: dict | None, count: int) -> dict:
    ctx = _frames_ctx(pages=[_frame_keys(count)], config=ctx_config)
    return _call(ctx, FakeNodeInput()).data["poster"]


class TestPosterFrame:
    def test_defaults_to_the_frame_three_seconds_in(self):
        poster = _poster(None, count=10)
        assert poster["key"] == "exec/frames/f_.0000003.jpg"
        assert poster["uri"] == "s3://work-bucket/exec/frames/f_.0000003.jpg"
        assert poster["frame_index"] == 3
        assert poster["seconds"] == 3

    @pytest.mark.parametrize("seconds,expected", [(0, 0), (1, 1), (5, 5), ("7", 7), (2.9, 2)])
    def test_honours_the_configured_second(self, seconds, expected):
        poster = _poster({"poster_frame_seconds": seconds}, count=10)
        assert poster["frame_index"] == expected

    def test_a_media_shorter_than_the_second_uses_its_last_frame(self):
        poster = _poster({"poster_frame_seconds": 3}, count=2)
        assert poster["key"] == "exec/frames/f_.0000001.jpg"
        assert poster["frame_index"] == 1

    def test_a_single_frame_media_uses_that_frame(self):
        poster = _poster(None, count=1)
        assert poster["frame_index"] == 0

    def test_zero_restores_the_first_frame_poster(self):
        poster = _poster({"poster_frame_seconds": 0}, count=10)
        assert poster["key"] == "exec/frames/f_.0000000.jpg"

    def test_the_second_is_divided_by_the_frame_interval(self):
        # A frame every 2 s: second 6 is frame 3 (covering [6, 8)).
        poster = _poster({"poster_frame_seconds": 6, "interval_seconds": 2}, count=10)
        assert poster["frame_index"] == 3
        assert poster["seconds"] == 6

    @pytest.mark.parametrize(
        "bad", ["", "  ", "abc", None, -1, float("nan"), float("inf"), 99999, True]
    )
    def test_malformed_values_fall_back_to_the_default(self, bad):
        poster = _poster({"poster_frame_seconds": bad}, count=10)
        assert poster["frame_index"] == 3

    def test_an_unresolved_template_reference_falls_back_to_the_default(self):
        poster = _poster({"poster_frame_seconds": "{{variables.poster}}"}, count=10)
        assert poster["frame_index"] == 3

    def test_the_poster_is_the_frame_the_scrub_cue_names_for_that_second(self):
        # The invariant the UI relies on: looking the second up in the VTT and taking the
        # poster from this node must give the same image.
        ctx = _frames_ctx(pages=[_frame_keys(8)], config={"poster_frame_seconds": 5})
        result = _call(ctx, FakeNodeInput())
        [put] = ctx.s3.client.put_calls
        body = put["Body"].decode("utf-8")
        cue = "00:00:05.000 --> 00:00:06.000\nf_.0000005.jpg"
        assert cue in body
        assert result.data["poster"]["key"].endswith("f_.0000005.jpg")

    def test_the_poster_component_is_registerable(self):
        poster = _poster(None, count=10)
        [component] = poster["components"]
        assert component["kind"] == "image"
        assert component["role"] == "primary"
        assert component["locations"][0] == {
            "rootId": "managed:pipeline-data",
            "key": poster["key"],
        }

    def test_a_frame_source_outside_the_managed_roots_has_no_location(self):
        """Such components could never be registered; the track is still generated."""
        ctx = _frames_ctx(
            pages=[["exec/frames/a.jpg"]], config={"frames_prefix": "s3://elsewhere/exec/frames/"}
        )
        result = _call(ctx, FakeNodeInput())
        assert result.data["track"]["cue_count"] == 1
        assert result.data["component"]["locations"] == []

    def test_existing_outputs_are_unchanged(self):
        ctx = _frames_ctx(pages=[_frame_keys(10)])
        data = _call(ctx, FakeNodeInput()).data
        assert data["track"]["cue_count"] == 10
        assert data["frames"]["count"] == 10
        assert [c["kind"] for c in data["components"]] == ["webvtt", "frame_sequence"]


class TestPosterFrameIndex:
    def test_floor_of_the_second_over_the_interval(self):
        assert poster_frame_index(10, 1.0, 3.0) == 3
        assert poster_frame_index(10, 1.0, 3.9) == 3
        assert poster_frame_index(10, 2.0, 5.0) == 2

    def test_float_division_noise_does_not_land_one_frame_early(self):
        # 0.3 / 0.1 == 2.9999999999999996 in floating point; the covering frame is 3.
        assert poster_frame_index(10, 0.1, 0.3) == 3

    def test_clamps_into_the_available_frames(self):
        assert poster_frame_index(4, 1.0, 100.0) == 3
        assert poster_frame_index(4, 1.0, 0.0) == 0

    def test_rejects_an_empty_sequence(self):
        with pytest.raises(ValueError):
            poster_frame_index(0, 1.0, 3.0)


class TestCoercePosterSeconds:
    def test_accepts_zero_and_numeric_strings(self):
        assert _coerce_poster_seconds(0) == 0.0
        assert _coerce_poster_seconds("4") == 4.0
        assert _coerce_poster_seconds(3600) == 3600.0

    def test_defaults_when_unset(self):
        assert _coerce_poster_seconds(None) == 3.0


# ---------------------------------------------------------------------------
# Tests: the declared output is the emitted output
# ---------------------------------------------------------------------------

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))


# Emitted only when the media duration is configured.
_NO_DURATION = ["technical.durationSeconds"]


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_a_track_with_its_poster(self):
        ctx = _frames_ctx(pages=[_frame_keys(10)])
        data = _call(ctx, FakeNodeInput()).data
        assert_output_matches_manifest(data, _MANIFEST, absent_ok=_NO_DURATION, label="default")

    def test_a_short_media_clamped_to_its_last_frame(self):
        ctx = _frames_ctx(pages=[_frame_keys(2)])
        data = _call(ctx, FakeNodeInput()).data
        assert_output_matches_manifest(data, _MANIFEST, absent_ok=_NO_DURATION, label="short media")

    def test_with_a_duration_the_technical_block_is_still_declared(self):
        ctx = _frames_ctx(pages=[_frame_keys(10)], config={"duration_seconds": 9.5})
        data = _call(ctx, FakeNodeInput()).data
        assert_output_matches_manifest(data, _MANIFEST, label="with duration")
