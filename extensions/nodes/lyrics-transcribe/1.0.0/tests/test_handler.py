"""Unit tests for the lyrics-transcribe node.

WHAT THESE EXIST TO CATCH

Every failure mode on this path is silent, and most of them make the transcript merely
WORSE rather than absent — which no assertion downstream can distinguish from a hard song.

* **Accepting the analysis master.** It is 44.1 kHz stereo; the model wants 16 kHz mono.
  Nothing errors if the master is passed — something downstream resamples at a
  non-integer ratio, aliases, and the words come back slightly wrong. So the refusal is
  tested, including that the error names the fix (`emit_asr_derivative`).
* **Dropping the s3 URI.** An internal model reads the object under its own role. Falling
  back to a presigned URL works right up until a job queues past the expiry.
* **Cropping, or failing to pass regions.** Regions must reach the runner intact,
  including `endMs: 0` meaning "to the end" — the dual encoding that cost B4 a full
  HTDemucs re-run. Resolving 0 here using a duration this node happens to hold would put
  the same bound in two places.
* **The clamp.** A cue ending past the media discards the WHOLE batch at the segment
  plane, because it validates all-or-nothing. Trimming one cue is the alternative to
  losing the transcript.
* **A total output surface.** A pipeline referencing an absent key gets the literal
  `"{{nodes...}}"` string, which a governed namespace persists verbatim or 422s on.
* **Reporting a probable loop instead of acting on it.** Repeated lyrics are normal in
  music; a node that truncated them would delete what the singer sang.

NOT covered here: transcription quality. That is the WER baseline the story owes, and no
unit test substitutes for it.

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput, cues

ASR_URI = "s3://derived/tenant/default/assets/a-1/representations/rep-1/v1/asr-16k-mono.wav"
MASTER_URI = "s3://derived/tenant/default/assets/a-1/representations/rep-0/v1/normalized.wav"


class _Models:
    """Records the transcribe() call and returns a canned Models Service envelope."""

    def __init__(self, output: dict[str, Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._output = output if output is not None else _output()

    def transcribe(self, model, audio_url, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append({"model": model, "audio_url": audio_url, **kwargs})
        return {
            "output": self._output,
            "provider": {"providerId": "internal", "providerModelId": "whisper-small-onnx"},
        }


class _Assets:
    def __init__(self, duration: float | None = None) -> None:
        self._duration = duration

    def get_duration_seconds(self, _asset_id: str) -> float | None:
        return self._duration


def _output(**overrides: Any) -> dict[str, Any]:
    data = {
        "text": "hot to go",
        "language": "en",
        "durationSeconds": 120.0,
        "segments": [
            {
                "timeRange": {
                    "startTime": {"value": 1.0, "rate": 1},
                    "duration": {"value": 2.0, "rate": 1},
                },
                "text": "hot to go",
                "speaker": None,
                "confidence": 0.8,
            }
        ],
        "quality": {"score": 0.8, "compressionRatio": 1.2, "probableLoop": False},
    }
    data.update(overrides)
    return data


def _ctx(config: dict[str, Any], *, models: Any = None, assets: Any = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="lyrics-transcribe",
        instance_id="n_lt0001",
        version="1.0.0",
        config=config,
        models=models if models is not None else _Models(),
        assets=assets if assets is not None else _Assets(120.0),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _upstream(**overrides: Any) -> dict[str, Any]:
    data = {
        "asset_id": "a-1",
        "asr_derivative": {"uri": ASR_URI},
        "normalized": {"uri": MASTER_URI},
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------


class TestTheAnalysisMasterIsRefusedNotResampled:
    def test_the_asr_derivative_is_taken_from_upstream(self):
        uri, url = h.resolve_asr_audio({}, _upstream())
        assert uri == ASR_URI
        assert url is None

    def test_a_presigned_url_on_the_derivative_is_carried_alongside(self):
        uri, url = h.resolve_asr_audio(
            {}, _upstream(asr_derivative={"uri": ASR_URI, "url": "https://signed/x.wav"})
        )
        assert uri == ASR_URI
        assert url == "https://signed/x.wav"

    def test_an_echoed_flat_uri_is_accepted(self):
        uri, _ = h.resolve_asr_audio({}, {"asr_derivative_uri": ASR_URI})
        assert uri == ASR_URI

    def test_config_wins_over_upstream(self):
        uri, _ = h.resolve_asr_audio({"audioS3Uri": "s3://b/explicit.wav"}, _upstream())
        assert uri == "s3://b/explicit.wav"

    def test_no_derivative_names_emit_asr_derivative_as_the_fix(self):
        """Falling back to `normalized` would be the silent-quality-loss bug."""
        with pytest.raises(ValueError, match="emit_asr_derivative"):
            h.resolve_asr_audio({}, {"asset_id": "a-1", "normalized": {"uri": MASTER_URI}})

    def test_the_master_is_never_used_even_though_it_is_right_there(self):
        with pytest.raises(ValueError) as excinfo:
            h.resolve_asr_audio({}, {"normalized": {"uri": MASTER_URI}})
        assert MASTER_URI not in str(excinfo.value)

    def test_a_non_s3_config_uri_is_refused(self):
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_asr_audio({"audioS3Uri": "https://not-s3/x.wav"}, {})

    def test_an_unresolved_template_is_refused_not_sent(self):
        with pytest.raises(ValueError, match="unresolved variable"):
            h.resolve_asr_audio({"audioS3Uri": "{{nodes.x.output.uri}}"}, {})


class TestRegionsAreCarriedThroughNotDerived:
    def test_no_regions_upstream_is_an_empty_list_meaning_whole_file(self):
        assert h.resolve_regions({}, _upstream()) == []

    def test_regions_come_from_upstream(self):
        regions = h.resolve_regions({}, _upstream(regions=[{"startMs": 0, "endMs": 30000}]))
        assert regions == [{"startMs": 0, "endMs": 30000}]

    def test_music_segments_is_accepted_as_the_detectors_spelling(self):
        regions = h.resolve_regions({}, _upstream(music_segments=[{"startMs": 5, "endMs": 9}]))
        assert regions == [{"startMs": 5, "endMs": 9}]

    def test_config_regions_win(self):
        regions = h.resolve_regions(
            {"regions": [{"startMs": 1, "endMs": 2}]},
            _upstream(regions=[{"startMs": 90, "endMs": 99}]),
        )
        assert regions == [{"startMs": 1, "endMs": 2}]

    def test_end_ms_zero_is_PRESERVED_not_resolved_here(self):
        """0 means 'to the end of the file', and only the runner knows the length.

        Resolving it here with whatever duration this node holds would put the same
        bound in two places — the exact shape of the B4 dual-encoding bug.
        """
        assert h.resolve_regions({}, _upstream(regions=[{"startMs": 0}])) == [
            {"startMs": 0, "endMs": 0}
        ]
        assert h.resolve_regions({}, _upstream(regions=[{"startMs": 0, "endMs": 0}])) == [
            {"startMs": 0, "endMs": 0}
        ]

    def test_snake_case_region_keys_are_accepted(self):
        regions = h.resolve_regions({}, _upstream(regions=[{"start_ms": 10, "end_ms": 20}]))
        assert regions == [{"startMs": 10, "endMs": 20}]

    def test_unreadable_regions_are_dropped_not_fatal(self):
        regions = h.resolve_regions(
            {},
            _upstream(
                regions=[
                    "not a dict",
                    {"startMs": "abc"},
                    {"startMs": -5, "endMs": 10},
                    {"startMs": 10, "endMs": 20},
                ]
            ),
        )
        assert regions == [{"startMs": 10, "endMs": 20}]


class TestTheRequestReachesTheServiceIntact:
    def test_both_the_s3_uri_and_the_regions_are_sent(self):
        models = _Models()
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models),
            NodeInput(data=_upstream(regions=[{"startMs": 0, "endMs": 30000}])),
        )
        assert out.data["segment_count"] == 1
        call = models.calls[0]
        assert call["audio_s3_uri"] == ASR_URI
        assert call["regions"] == [{"startMs": 0, "endMs": 30000}]

    def test_no_regions_sends_None_rather_than_an_empty_list(self):
        """An empty list and 'the whole file' should not be two different requests."""
        models = _Models()
        h.handler.__wrapped__(_ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream()))
        assert models.calls[0]["regions"] is None

    def test_the_s3_uri_is_used_as_the_url_when_none_was_presigned(self):
        models = _Models()
        h.handler.__wrapped__(_ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream()))
        assert models.calls[0]["audio_url"] == ASR_URI

    def test_a_presigned_url_is_preferred_for_the_url_field(self):
        models = _Models()
        h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models),
            NodeInput(data=_upstream(asr_derivative={"uri": ASR_URI, "url": "https://s/x"})),
        )
        assert models.calls[0]["audio_url"] == "https://s/x"
        assert models.calls[0]["audio_s3_uri"] == ASR_URI

    def test_the_default_model_is_the_alias(self):
        models = _Models()
        h.handler.__wrapped__(_ctx({}, models=models), NodeInput(data=_upstream()))
        assert models.calls[0]["model"] == "lyrics-transcribe-default"


class TestCuesAreClampedToTheMedia:
    def test_a_cue_past_the_media_is_trimmed_and_counted(self):
        segments = [
            {
                "timeRange": {
                    "startTime": {"value": 119.0, "rate": 1},
                    "duration": {"value": 5.0, "rate": 1},
                },
                "text": "over the end",
            }
        ]
        items, clamped, dropped = cues.clamp_segments(segments, 120.0)
        assert clamped == 1
        assert dropped == 0
        end = (
            items[0]["timeRange"]["start_time"]["value"]
            + items[0]["timeRange"]["duration"]["value"]
        )
        assert end == pytest.approx(120.0)

    def test_a_cue_starting_past_the_media_is_dropped(self):
        segments = [
            {
                "timeRange": {
                    "startTime": {"value": 130.0, "rate": 1},
                    "duration": {"value": 2.0, "rate": 1},
                },
                "text": "nowhere",
            }
        ]
        items, clamped, dropped = cues.clamp_segments(segments, 120.0)
        assert items == []
        assert dropped == 1

    def test_the_rate_survives_the_clamp(self):
        """Re-expressed in the producer's timebase, not normalised to seconds."""
        segments = [
            {
                "timeRange": {
                    "startTime": {"value": 48000, "rate": 48000},
                    "duration": {"value": 480000, "rate": 48000},
                },
                "text": "long",
            }
        ]
        items, clamped, _ = cues.clamp_segments(segments, 5.0)
        assert clamped == 1
        assert items[0]["timeRange"]["start_time"]["rate"] == 48000
        assert items[0]["timeRange"]["duration"]["value"] == pytest.approx(4 * 48000)

    def test_the_lyric_line_is_the_label_and_there_is_no_text_field(self):
        items, _, _ = cues.clamp_segments(_output()["segments"], 120.0)
        assert items[0]["payload"]["label"] == "hot to go"
        assert "text" not in items[0]["payload"]

    def test_both_range_spellings_are_read(self):
        camel = {"startTime": {"value": 1, "rate": 1}, "duration": {"value": 1, "rate": 1}}
        snake = {"start_time": {"value": 1, "rate": 1}, "duration": {"value": 1, "rate": 1}}
        assert cues.range_bounds(camel) is not None
        assert cues.range_bounds(snake) is not None

    def test_an_unprobed_duration_clamps_nothing(self):
        segments = [
            {
                "timeRange": {
                    "startTime": {"value": 1.0, "rate": 1},
                    "duration": {"value": 999.0, "rate": 1},
                },
                "text": "unbounded",
            }
        ]
        items, clamped, dropped = cues.clamp_segments(segments, None)
        assert len(items) == 1
        assert (clamped, dropped) == (0, 0)


class TestTheOutputSurfaceIsTotal:
    _KEYS = (
        "text",
        "language",
        "segments",
        "segment_count",
        "character_count",
        "asset_id",
        "model_id",
        "duration_seconds",
        "region_count",
        "clamped_count",
        "dropped_count",
        "quality",
        "skipped",
        "skipped_reason",
        "status",
        "transcript_summary",
    )

    def test_the_success_path_carries_every_key(self):
        out = h.handler.__wrapped__(_ctx({"assetId": "a-1"}), NodeInput(data=_upstream()))
        for key in self._KEYS:
            assert key in out.data, key

    def test_the_empty_path_carries_every_key_too(self):
        """A template cannot reference a key that only exists on the happy path."""
        models = _Models(output=_output(segments=[], text=""))
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        for key in self._KEYS:
            assert key in out.data, key
        assert out.data["status"] == "empty"
        assert out.data["skipped"] is True
        assert out.status == "skipped"

    def test_an_instrumental_track_is_a_skip_not_a_failure(self):
        models = _Models(output=_output(segments=[], text=""))
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        assert out.data["skipped_reason"] == "no_lyrics"

    def test_fail_on_empty_turns_it_into_a_failure(self):
        models = _Models(output=_output(segments=[], text=""))
        with pytest.raises(RuntimeError, match="failOnEmpty"):
            h.handler.__wrapped__(
                _ctx({"assetId": "a-1", "failOnEmpty": True}, models=models),
                NodeInput(data=_upstream()),
            )

    def test_the_summary_language_degrades_to_und_never_None(self):
        models = _Models(output=_output(language=None))
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        assert out.data["transcript_summary"]["transcriptLanguage"] == "und"

    def test_the_summary_omits_transcriptLayer(self):
        """This node does not write the lane and must not claim to know which one."""
        out = h.handler.__wrapped__(_ctx({"assetId": "a-1"}), NodeInput(data=_upstream()))
        assert "transcriptLayer" not in out.data["transcript_summary"]

    def test_the_provenance_model_is_the_resolved_one_not_the_alias(self):
        out = h.handler.__wrapped__(_ctx({"assetId": "a-1"}), NodeInput(data=_upstream()))
        assert out.data["model_id"] == "whisper-small-onnx"


class TestQualityIsReportedNotEnforced:
    def test_the_loop_verdict_reaches_the_summary(self):
        models = _Models(
            output=_output(quality={"score": 0.4, "compressionRatio": 3.1, "probableLoop": True})
        )
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        summary = out.data["transcript_summary"]
        assert summary["transcriptProbableLoop"] is True
        assert summary["transcriptCompressionRatio"] == pytest.approx(3.1)
        assert summary["transcriptQualityScore"] == pytest.approx(0.4)

    def test_a_probable_loop_does_NOT_discard_the_transcript(self):
        """Repeated lyrics are normal in music. Truncating would delete real words."""
        models = _Models(
            output=_output(quality={"score": 0.4, "compressionRatio": 3.1, "probableLoop": True})
        )
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        assert out.data["status"] == "completed"
        assert out.data["segment_count"] == 1

    def test_probable_loop_false_is_still_written(self):
        """A filter for the loops matches nothing if the good rows omit the field."""
        out = h.handler.__wrapped__(_ctx({"assetId": "a-1"}), NodeInput(data=_upstream()))
        assert out.data["transcript_summary"]["transcriptProbableLoop"] is False

    def test_no_quality_block_leaves_the_fields_off_entirely(self):
        models = _Models(output={k: v for k, v in _output().items() if k != "quality"})
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, models=models), NodeInput(data=_upstream())
        )
        assert "transcriptQualityScore" not in out.data["transcript_summary"]
        assert out.data["quality"] is None


class TestDurationResolution:
    def test_config_beats_the_probe(self):
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1", "durationSeconds": 42.0}, assets=_Assets(120.0)),
            NodeInput(data=_upstream()),
        )
        assert out.data["duration_seconds"] == pytest.approx(42.0)

    def test_the_probe_is_used_when_config_is_blank(self):
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, assets=_Assets(120.0)), NodeInput(data=_upstream())
        )
        assert out.data["duration_seconds"] == pytest.approx(120.0)

    def test_unprobed_falls_back_to_the_transcript_extent_not_zero(self):
        """0 beside a completed status and real cues describes something impossible."""
        out = h.handler.__wrapped__(
            _ctx({"assetId": "a-1"}, assets=_Assets(None)), NodeInput(data=_upstream())
        )
        # The single fixture cue runs 1.0 -> 3.0 s.
        assert out.data["duration_seconds"] == pytest.approx(3.0)
        assert out.data["transcript_summary"]["transcriptDurationSeconds"] == pytest.approx(3.0)

    def test_the_extent_is_None_when_no_cue_has_a_range(self):
        assert cues.transcript_extent_seconds([{"timeRange": {}}]) is None
