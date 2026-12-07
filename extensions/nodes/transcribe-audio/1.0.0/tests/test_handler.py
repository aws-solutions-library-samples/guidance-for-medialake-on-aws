"""Unit tests for the transcribe-audio node handler (1.4.1).

The behaviours that matter: the node never talks to a provider (only
``ctx.models``), the Models Service's OTIO timings survive unchanged apart from
the camelCase→snake_case rename, a cue that overshoots the media is CLAMPED
rather than left to reject the whole downstream write, and the node is a PURE
PRODUCER — it writes nothing anywhere (metadata mutations belong to the
dedicated update-*-metadata nodes, visible in the DAG), it only emits outputs
shaped for them.

The fixture payloads are the shapes captured from the live fal API (wizper's
coarse chunks, ElevenLabs' speaker-labelled phrases) after the Models Service
has normalized them.
"""

from __future__ import annotations

import importlib.util
import logging
import json
import os
import re
import sys

import pytest
from node_middleware import NodeContext, NodeInput

# Load under a node-unique module name: every node ships a top-level ``handler``
# module and Python caches that name in sys.modules, so a combined test session
# would otherwise bind this suite to whichever node imported first.
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "transcribe_audio_handler_1_4_1"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


# ---------------------------------------------------------------------------
# Fixture payloads (Models Service response shape)
# ---------------------------------------------------------------------------


def _seg(start: float, end: float, text: str, **extra) -> dict:
    """One normalized wire segment: OTIO start + DURATION, camelCase."""
    return {
        "timeRange": {
            "startTime": {"value": start, "rate": 1},
            "duration": {"value": end - start, "rate": 1},
        },
        "text": text,
        "speaker": extra.get("speaker"),
        "confidence": extra.get("confidence"),
    }


def _wizper_response(segments=None, *, text=None, language="en") -> dict:
    """What ctx.models.transcribe() returns for wizper (coarse single cue)."""
    segs = (
        segments
        if segments is not None
        else [
            _seg(
                0.7,
                6.02,
                "This is the MediaLake presign URL node end-to-end test.",
            )
        ]
    )
    return {
        "output": {
            "text": (
                text
                if text is not None
                else " ".join(s["text"] for s in segs if isinstance(s, dict) and s.get("text"))
            ),
            "language": language,
            "segments": segs,
        },
        "usage": {"inputTokens": 0, "outputTokens": 0},
        "cost": {"totalCost": 0, "currency": "USD"},
        "provider": {"id": "fal", "modelId": "fal-ai/wizper", "region": None},
        "diagnostics": {"segmentCount": len(segs), "audioDurationSeconds": 6.02},
    }


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeModels:
    """Records transcribe() calls and answers with a canned response."""

    def __init__(self, response: dict | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._response = response if response is not None else _wizper_response()
        self._error = error

    def transcribe(
        self,
        model,
        audio_url,
        *,
        audio_s3_uri=None,
        language=None,
        translate=False,
        diarize=False,
        max_speakers=None,
        metadata=None,
    ):
        self.calls.append(
            {
                "model": model,
                "audio_url": audio_url,
                "audio_s3_uri": audio_s3_uri,
                "language": language,
                "translate": translate,
                "diarize": diarize,
                "max_speakers": max_speakers,
                "metadata": metadata,
            }
        )
        if self._error is not None:
            raise self._error
        return self._response


class _FakeAssets:
    """Answers the probed-duration read, recording whether it was needed."""

    def __init__(self, duration: float | None = None) -> None:
        self.duration_calls: list[str] = []
        self._duration = duration

    def get_duration_seconds(self, asset_id):
        self.duration_calls.append(asset_id)
        return self._duration


class _CapturingLogger(logging.Logger):
    def __init__(self) -> None:
        super().__init__("capture")
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, **kwargs):  # noqa: D102
        self.records.append((str(msg), kwargs.get("extra") or {}))

    def warning(self, msg, *args, **kwargs):  # noqa: D102
        # Captured into the SAME list as info: the unprobed-duration signal is
        # asserted by message, and a test should not have to know which level
        # the handler chose to say it at.
        self.records.append((str(msg), kwargs.get("extra") or {}))


def _run(
    config: dict,
    data: dict | None = None,
    *,
    models: _FakeModels | None = None,
    assets: _FakeAssets | None = None,
    logger=None,
):
    fake_models = models if models is not None else _FakeModels()
    fake_assets = assets if assets is not None else _FakeAssets()
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="transcribe-audio",
        instance_id="n_transcribe01",
        version="1.4.1",
        node_run_id="nr-1",
        config=config,
        models=fake_models,
        assets=fake_assets,
        logger=logger or logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    return out, fake_models, fake_assets


# ---------------------------------------------------------------------------
# Happy path + the item shape the segment-writer step consumes
# ---------------------------------------------------------------------------


def test_transcribes_and_emits_write_ready_items():
    out, models, _ = _run({"assetId": "a-1"}, {"url": "https://signed.example/proxy.mp3"})

    assert models.calls[0]["audio_url"] == "https://signed.example/proxy.mp3"
    assert out.data["segment_count"] == 1
    assert out.data["text"].startswith("This is the MediaLake")
    assert out.data["asset_id"] == "a-1"


def test_items_carry_camel_timerange_and_schema_payload():
    """The output item is {timeRange, payload}: OTIO snake keys INSIDE the
    range, the cue text as the schema's ``label`` field — exactly what an
    update-asset-metadata grain=segments step's itemsSourcePath consumes."""
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    item = out.data["segments"][0]

    assert set(item) == {"timeRange", "payload"}
    assert item["timeRange"] == {
        "start_time": {"value": 0.7, "rate": 1.0},
        "duration": {"value": pytest.approx(5.32), "rate": 1.0},
    }
    assert item["payload"]["label"] == ("This is the MediaLake presign URL node end-to-end test.")
    assert "kind" not in item and "kind" not in item["payload"]


def test_otio_range_is_start_plus_duration_never_an_end():
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    time_range = out.data["segments"][0]["timeRange"]
    assert set(time_range) == {"start_time", "duration"}


def test_ids_are_left_to_the_server():
    """The scope owner derives content-addressed deterministic ids; a
    node-minted id would collide or drift across re-runs."""
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    assert "id" not in out.data["segments"][0]


def test_speaker_labels_land_verbatim_on_the_speaker_field():
    """The provider's tag (``speaker_1``) goes on the schema's ``speaker`` field
    AS IS — no cosmetic "Speaker X" prefix; display belongs to the UI, and the
    verbatim value is what joins against audio.speaker-turns."""
    models = _FakeModels(_wizper_response([_seg(0.0, 2.0, "Hello there.", speaker="speaker_1")]))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    payload = out.data["segments"][0]["payload"]
    assert payload["speaker"] == "speaker_1"
    assert "description" not in payload


def test_confidence_is_forwarded_when_the_provider_reports_it():
    models = _FakeModels(_wizper_response([_seg(0.0, 2.0, "Hi.", confidence=0.91)]))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert out.data["segments"][0]["payload"]["confidence"] == 0.91


def test_absent_confidence_is_omitted_not_defaulted():
    """A fabricated confidence would misrepresent a model that reports none."""
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    assert "confidence" not in out.data["segments"][0]["payload"]


def test_detected_language_is_stamped_on_every_cue():
    """The segment schema defines language per-segment; the batch detection is
    the best truth available for each cue."""
    models = _FakeModels(_wizper_response(language="fr"))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert out.data["segments"][0]["payload"]["language"] == "fr"


def test_unknown_language_is_omitted_from_the_payload():
    models = _FakeModels(_wizper_response(language=None))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert "language" not in out.data["segments"][0]["payload"]


def test_translated_is_stamped_only_when_translating():
    out, _, _ = _run({"assetId": "a-1", "translate": True}, {"url": "https://x/y.mp3"})
    assert out.data["segments"][0]["payload"]["translated"] is True

    out2, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    assert "translated" not in out2.data["segments"][0]["payload"]


# ---------------------------------------------------------------------------
# The end clamp — the reason a whole transcript is not lost downstream
# ---------------------------------------------------------------------------


def test_overshooting_final_cue_is_clamped_to_the_asset_duration():
    """Observed live: wizper reported a cue ending at 21.64s on 21.6s of audio.
    The segment plane validates a batch all-or-nothing, so trimming that cue is
    the difference between the downstream write keeping and discarding the
    entire transcript."""
    models = _FakeModels(_wizper_response([_seg(0.7, 21.64, "A long stretch of narration.")]))
    out, _, assets = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
    )

    time_range = out.data["segments"][0]["timeRange"]
    end = time_range["start_time"]["value"] + time_range["duration"]["value"]
    assert end == pytest.approx(21.6)
    assert out.data["clamped_count"] == 1
    assert out.data["dropped_count"] == 0
    assert assets.duration_calls == ["a-1"]


def test_cues_within_the_media_are_left_exactly_alone():
    models = _FakeModels(_wizper_response([_seg(0.5, 5.0, "Inside the media.")]))
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
    )
    time_range = out.data["segments"][0]["timeRange"]
    assert time_range["start_time"]["value"] == 0.5
    assert time_range["duration"]["value"] == pytest.approx(4.5)
    assert out.data["clamped_count"] == 0


def test_cue_starting_past_the_media_is_dropped():
    """There is no honest range to trim a cue that begins after the end."""
    models = _FakeModels(
        _wizper_response([_seg(0.0, 5.0, "Real speech."), _seg(30.0, 31.0, "Hallucinated tail.")])
    )
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
    )
    assert [i["payload"]["label"] for i in out.data["segments"]] == ["Real speech."]
    assert out.data["dropped_count"] == 1


def test_unprobed_asset_passes_timings_through_unclamped():
    """With no probed duration the segment plane also skips its upper bound, so
    clamping to a guess would be the only thing distorting the timings."""
    models = _FakeModels(_wizper_response([_seg(0.7, 21.64, "Narration.")]))
    out, _, assets = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=None),
    )
    time_range = out.data["segments"][0]["timeRange"]
    assert time_range["duration"]["value"] == pytest.approx(20.94)
    assert out.data["clamped_count"] == 0
    assert assets.duration_calls == ["a-1"]


def test_unprobed_asset_reports_the_transcript_extent_not_zero():
    """`transcriptDurationSeconds: 0` beside a completed 4-cue transcript reads as
    a broken run. Observed live on a video asset with no `technical` namespace
    while its sibling audio asset from the same ingest reported 89.025.

    The field is a number and null is not one, so "unknown" cannot be expressed
    in it. The last cue's end can: speech was observed up to it. It is a lower
    bound on the media rather than the media's duration — trailing silence is
    invisible to a transcript — and a lower bound is strictly better than 0,
    which bounds nothing.
    """
    models = _FakeModels(_wizper_response([_seg(0.7, 45.0, "First."), _seg(46.0, 91.0, "Last.")]))
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=None),
    )

    summary = out.data["transcript_summary"]
    assert summary["transcriptStatus"] == "completed"
    assert summary["transcriptCueCount"] == 2
    assert summary["transcriptDurationSeconds"] == pytest.approx(91.0)

    # The CLAMP bound is still absent — nothing was invented to clamp against,
    # so the timings pass through untouched.
    assert out.data["duration_seconds"] is None
    assert out.data["clamped_count"] == 0


def test_a_probed_duration_still_wins_over_the_transcript_extent():
    """The media's own duration is the better number whenever it exists: it
    includes the trailing silence a transcript cannot see."""
    models = _FakeModels(_wizper_response([_seg(0.0, 10.0, "Speech.")]))
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
    )
    assert out.data["transcript_summary"]["transcriptDurationSeconds"] == pytest.approx(21.6)


def test_an_unprobed_asset_logs_the_missing_bound_unconditionally():
    """This signal used to live inside `if clamped or dropped:`, so an unprobed
    asset produced NOTHING: no clamp (there was no bound), no warning, and a 0 in
    the summary. The absence of a bound is the thing worth knowing, because a cue
    that overshoots the media is written as-is on this path."""
    log = _CapturingLogger()
    models = _FakeModels(_wizper_response([_seg(0.7, 21.64, "Narration.")]))
    _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=None),
        logger=log,
    )

    unbounded = [r for r in log.records if "unbounded" in r[0]]
    assert len(unbounded) == 1, [r[0] for r in log.records]
    assert unbounded[0][1]["duration_source"] == "transcript"
    assert unbounded[0][1]["reported_duration_seconds"] == pytest.approx(21.64)


def test_a_probed_asset_does_not_log_the_missing_bound():
    log = _CapturingLogger()
    models = _FakeModels(_wizper_response([_seg(0.0, 10.0, "Speech.")]))
    _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
        logger=log,
    )
    assert [r for r in log.records if "unbounded" in r[0]] == []


def test_an_empty_transcript_of_an_unprobed_asset_still_reports_zero():
    """Nothing was observed, so there is no extent to report and 0 is the honest
    answer. The derived duration must not manufacture one."""
    models = _FakeModels(_wizper_response([], text=""))
    out, _, _ = _run(
        {"assetId": "a-1", "failOnEmpty": False},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=None),
    )
    summary = out.data["transcript_summary"]
    assert summary["transcriptStatus"] == "empty"
    assert summary["transcriptDurationSeconds"] == 0.0


def test_configured_duration_overrides_and_skips_the_asset_read():
    models = _FakeModels(_wizper_response([_seg(0.0, 10.0, "Speech.")]))
    out, _, assets = _run(
        {"assetId": "a-1", "durationSeconds": "8"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.6),
    )
    time_range = out.data["segments"][0]["timeRange"]
    assert time_range["start_time"]["value"] + time_range["duration"]["value"] == pytest.approx(8.0)
    assert assets.duration_calls == []  # never asked
    assert out.data["duration_seconds"] == 8.0


@pytest.mark.parametrize("raw", ["", "   ", None, "nonsense", "0", "-4"])
def test_unusable_duration_config_falls_back_to_the_asset(raw):
    models = _FakeModels(_wizper_response([_seg(0.0, 10.0, "Speech.")]))
    _, _, assets = _run(
        {"assetId": "a-1", "durationSeconds": raw},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=9.0),
    )
    assert assets.duration_calls == ["a-1"]


def test_no_asset_id_means_no_asset_read_and_no_clamp():
    """The subject asset is optional for a pure producer: without it there is
    no probed bound, so timings pass through and downstream targeting is the
    writer steps' concern."""
    models = _FakeModels(_wizper_response([_seg(0.7, 21.64, "Narration.")]))
    out, _, assets = _run({}, {"url": "https://x/y.mp3"}, models=models)
    assert assets.duration_calls == []
    assert out.data["asset_id"] == ""
    assert out.data["segment_count"] == 1
    assert out.data["clamped_count"] == 0


def test_a_non_second_timebase_survives_the_clamp():
    """Rates are preserved rather than normalised, so a millisecond-rate producer
    is not silently rewritten into seconds."""
    models = _FakeModels(
        _wizper_response(
            [
                {
                    "timeRange": {
                        "startTime": {"value": 700, "rate": 1000},
                        "duration": {"value": 20940, "rate": 1000},
                    },
                    "text": "Narration.",
                }
            ]
        )
    )
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        models=models,
        assets=_FakeAssets(duration=21.0),
    )
    time_range = out.data["segments"][0]["timeRange"]
    assert time_range["start_time"] == {"value": pytest.approx(700), "rate": 1000.0}
    assert time_range["duration"] == {"value": pytest.approx(20300), "rate": 1000.0}


# ---------------------------------------------------------------------------
# Malformed cues
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "segment",
    [
        {"text": "no range at all"},
        {"timeRange": {"startTime": {"value": 1, "rate": 1}}, "text": "no duration"},
        {
            "timeRange": {
                "startTime": {"value": -1, "rate": 1},
                "duration": {"value": 2, "rate": 1},
            },
            "text": "negative start",
        },
        {
            "timeRange": {
                "startTime": {"value": 0, "rate": 1},
                "duration": {"value": 0, "rate": 1},
            },
            "text": "zero duration",
        },
        {
            "timeRange": {
                "startTime": {"value": 0, "rate": 1},
                "duration": {"value": 1, "rate": 1},
            },
            "text": "   ",
        },
        "not a dict at all",
    ],
)
def test_malformed_cue_is_dropped_not_fatal(segment):
    """One unreadable cue must not cost the readable ones."""
    models = _FakeModels(_wizper_response([_seg(0.0, 2.0, "Good cue."), segment]))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert [i["payload"]["label"] for i in out.data["segments"]] == ["Good cue."]
    assert out.data["dropped_count"] == 1


def test_all_cues_unreadable_still_returns_the_text():
    models = _FakeModels(_wizper_response([{"text": "no range"}], text="no range"))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert out.data["segments"] == []
    assert out.data["text"] == "no range"


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def test_audio_url_falls_back_to_the_upstream_url():
    """The presign-url pairing: wire the two nodes and it works unconfigured."""
    _, models, _ = _run({"assetId": "a-1"}, {"url": "https://presigned.example/p.mp3"})
    assert models.calls[0]["audio_url"] == "https://presigned.example/p.mp3"


def test_configured_audio_url_wins_over_the_upstream():
    _, models, _ = _run(
        {"assetId": "a-1", "audioUrl": "https://explicit.example/a.mp3"},
        {"url": "https://upstream.example/b.mp3"},
    )
    assert models.calls[0]["audio_url"] == "https://explicit.example/a.mp3"


def test_an_s3_audio_location_is_also_passed_as_audio_s3_uri():
    """An INTERNAL transport reads the object itself and refuses a presigned URL.

    It is reached by ``audioS3Uri``, and the node cannot know which transport its
    model resolves to, so an ``s3://`` location must travel as BOTH. Omitting the
    S3 form made every in-account transcription model fail with "the internal
    transcription transport needs `audioS3Uri`" regardless of configuration —
    invisible here until the fake mirrored the real client's signature.
    """
    s3_uri = "s3://derived/tenant/t/assets/a-1/asr-16k-mono.wav"
    _, models, _ = _run({"assetId": "a-1", "audioUrl": s3_uri}, {})
    assert models.calls[0]["audio_url"] == s3_uri
    assert models.calls[0]["audio_s3_uri"] == s3_uri


def test_a_fetchable_url_is_not_passed_as_audio_s3_uri():
    """The S3 form is only meaningful for an s3:// location.

    Sending an https URL as ``audioS3Uri`` would be rejected by the client as not
    an s3:// URI, turning a working external transcription into a hard failure.
    """
    _, models, _ = _run({"assetId": "a-1", "audioUrl": "https://explicit.example/a.mp3"}, {})
    assert models.calls[0]["audio_s3_uri"] is None


def test_asset_id_falls_back_to_upstream_then_detail():
    out, _, _ = _run({}, {"url": "https://x/y.mp3", "asset_id": "a-flat"})
    assert out.data["asset_id"] == "a-flat"

    out2, _, _ = _run({}, {"url": "https://x/y.mp3", "detail": {"asset_id": "a-detail"}})
    assert out2.data["asset_id"] == "a-detail"


def test_config_asset_id_wins_over_the_payload():
    out, _, _ = _run({"assetId": "a-cfg"}, {"url": "https://x/y.mp3", "asset_id": "a-flat"})
    assert out.data["asset_id"] == "a-cfg"


def test_missing_audio_url_raises():
    with pytest.raises(ValueError, match="no audio URL available"):
        _run({"assetId": "a-1"}, {})


def test_unresolved_variable_in_audio_url_raises():
    """A literal '{{...}}' would reach the provider as a URL and come back as an
    opaque fetch error far from the real cause."""
    with pytest.raises(ValueError, match="unresolved variable"):
        _run({"assetId": "a-1", "audioUrl": "{{nodes.presign.output.url}}"}, {})


# ---------------------------------------------------------------------------
# Model selection
# ---------------------------------------------------------------------------


def test_model_override_wins_over_the_picker():
    _, models, _ = _run(
        {
            "assetId": "a-1",
            "model": "fal/fal-ai/wizper",
            "modelOverride": "default-transcribe",
        },
        {"url": "https://x/y.mp3"},
    )
    assert models.calls[0]["model"] == "default-transcribe"


def test_blank_model_falls_back_to_the_default():
    _, models, _ = _run({"assetId": "a-1", "model": ""}, {"url": "https://x/y.mp3"})
    assert models.calls[0]["model"] == h.DEFAULT_MODEL


def test_provenance_records_the_model_that_actually_ran_not_the_alias():
    """An alias can be re-pointed; the outputs must say which model produced
    these words."""
    out, _, _ = _run(
        {"assetId": "a-1", "modelOverride": "default-transcribe"},
        {"url": "https://x/y.mp3"},
    )
    assert out.data["model_id"] == "fal/fal-ai/wizper"


def test_provenance_falls_back_to_the_configured_reference():
    models = _FakeModels({**_wizper_response(), "provider": {}})
    out, _, _ = _run(
        {"assetId": "a-1", "model": "fal/fal-ai/wizper"},
        {"url": "https://x/y.mp3"},
        models=models,
    )
    assert out.data["model_id"] == "fal/fal-ai/wizper"


# ---------------------------------------------------------------------------
# Language / translation
# ---------------------------------------------------------------------------


def test_auto_detect_sends_no_language_hint():
    _, models, _ = _run({"assetId": "a-1", "language": ""}, {"url": "https://x/y.mp3"})
    assert models.calls[0]["language"] is None


def test_language_hint_is_forwarded():
    _, models, _ = _run({"assetId": "a-1", "language": "fr"}, {"url": "https://x/y.mp3"})
    assert models.calls[0]["language"] == "fr"


def test_translate_flag_is_forwarded():
    _, models, _ = _run({"assetId": "a-1", "translate": True}, {"url": "https://x/y.mp3"})
    assert models.calls[0]["translate"] is True


def test_detected_language_is_reported_on_the_output():
    models = _FakeModels(_wizper_response(language="fr"))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert out.data["language"] == "fr"


# ---------------------------------------------------------------------------
# Empty transcript
# ---------------------------------------------------------------------------


def test_empty_transcript_skips_by_default():
    """Silence is a legitimate answer — a music bed must not break the run."""
    models = _FakeModels(_wizper_response([], text="", language=None))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)

    assert out.status == "skipped"
    assert out.data["segments"] == []
    assert out.data["segment_count"] == 0
    assert "no speech" in out.data["skipped_reason"]


def test_empty_transcript_fails_when_configured():
    models = _FakeModels(_wizper_response([], text="", language=None))
    with pytest.raises(ValueError, match="no speech"):
        _run(
            {"assetId": "a-1", "failOnEmpty": True},
            {"url": "https://x/y.mp3"},
            models=models,
        )


# ---------------------------------------------------------------------------
# Wiring errors
# ---------------------------------------------------------------------------


def test_missing_models_client_raises():
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="transcribe-audio",
        instance_id="n-1",
        version="1.4.1",
        config={"assetId": "a-1"},
        models=None,
        logger=logging.getLogger("test"),
    )
    with pytest.raises(RuntimeError, match="ctx.models is not configured"):
        h.handler.__wrapped__(ctx, NodeInput(data={"url": "https://x/y.mp3"}))


def test_model_errors_propagate_for_the_retry_policy():
    """The Models Service maps a retryable provider failure to 503; the node must
    not swallow it into a 'skipped' success."""
    models = _FakeModels(error=RuntimeError("Models Service returned status 503"))
    with pytest.raises(RuntimeError, match="503"):
        _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def test_journal_records_the_transcription():
    log = _CapturingLogger()
    _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, logger=log)

    events = [e for _, e in log.records if e.get("journal_event") == h.JOURNAL_TRANSCRIBED]
    assert len(events) == 1
    assert events[0]["asset_id"] == "a-1"
    assert events[0]["cue_count"] == 1
    assert events[0]["tenant_id"] == "t-1"


def test_audio_url_is_never_logged():
    """The presigned URL is a bearer credential; the upstream node keeps it out
    of its own logs and this node must not undo that."""
    log = _CapturingLogger()
    url = "https://derived.s3.amazonaws.com/proxy.mp3?X-Amz-Signature=deadbeef"
    _run({"assetId": "a-1"}, {"url": url}, logger=log)

    for msg, extra in log.records:
        assert url not in msg
        assert "X-Amz-Signature" not in msg
        for value in extra.values():
            assert url != value
            assert "X-Amz-Signature" not in str(value)


# ---------------------------------------------------------------------------
# Packaging invariants — a pure producer writes NOTHING
# ---------------------------------------------------------------------------


def _handler_source() -> str:
    with open(_HANDLER_PATH, encoding="utf-8") as fh:
        return fh.read()


def test_handler_holds_no_provider_sdk_or_credentials():
    """Model access goes through ctx.models so the key stays in the Integration
    Service and cost stays attributable."""
    source = _handler_source()
    for forbidden in (
        "openai",
        "fal_client",
        "fal.run",
        "requests.post",
        "api_key",
        "apiKey",
    ):
        assert forbidden not in source, f"handler must not reference {forbidden!r}"


def test_handler_is_a_pure_producer():
    """Every metadata mutation is one of the two dedicated metadata
    nodes, visible in the DAG. This node must not import the metadata-write
    client, publish the deleted batch event, or hand-roll a write."""
    source = _handler_source()
    assert "MetadataWriteClient" not in source
    assert "metadata_write" not in source
    assert "SegmentBatchExtracted" not in source
    assert "ctx.events" not in source
    assert "ctx.http" not in source
    assert "/v1/assets" not in source


# ---------------------------------------------------------------------------
# The output surface is TOTAL
#
# A pipeline template that references a key absent from a node's output does not
# fail — the resolver substitutes the LITERAL "{{nodes...}}" string. Handed to a
# governed namespace, that either persists placeholder text into a string field
# or 422s the whole write. So "every key on every path" is a correctness
# property of this node, and these tests are what hold it.
# ---------------------------------------------------------------------------

_SUMMARY_KEYS = {
    "transcriptStatus",
    "transcriptLanguage",
    "transcriptModel",
    "transcriptCueCount",
    "transcriptCharacterCount",
    "transcriptDurationSeconds",
    "transcriptClampedCount",
    "transcriptDroppedCount",
}


def _empty_run(**kwargs):
    """A run the model returns no speech for — the other return path."""
    models = _FakeModels(_wizper_response([], text=""))
    return _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models, **kwargs)


def test_the_empty_path_is_never_key_poorer_than_the_success_path():
    """A downstream reference to any output key must not resolve to literal
    placeholder text exactly when the transcript is empty.

    Containment, not equality: the empty path may carry EXTRA keys — it adds
    `skipped_reason`, which has nothing truthful to say on a successful run.
    """
    out_full, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    out_empty, _, _ = _empty_run()

    missing = set(out_full.data) - set(out_empty.data)
    assert not missing, f"the empty path drops {sorted(missing)}"
    assert set(out_empty.data) - set(out_full.data) == {"skipped_reason"}


def test_success_path_reports_a_complete_summary():
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        assets=_FakeAssets(duration=21.6),
    )
    summary = out.data["transcript_summary"]

    assert set(summary) == _SUMMARY_KEYS
    assert summary["transcriptStatus"] == "completed"
    assert summary["transcriptCueCount"] == out.data["segment_count"]
    assert summary["transcriptCharacterCount"] == len(out.data["text"])
    assert summary["transcriptCharacterCount"] > 0
    assert summary["transcriptDurationSeconds"] == pytest.approx(21.6)


def test_empty_path_reports_status_empty_not_a_missing_block():
    """An empty transcript is a legitimate outcome (failOnEmpty is off by
    default), so it must still produce a well-formed summary — the namespace's
    whole purpose is to record that the run happened and found nothing."""
    out, _, _ = _empty_run()
    summary = out.data["transcript_summary"]

    assert set(summary) == _SUMMARY_KEYS
    assert summary["transcriptStatus"] == "empty"
    assert summary["transcriptCueCount"] == 0
    assert summary["transcriptCharacterCount"] == 0
    assert summary["transcriptDurationSeconds"] == 0.0


def test_every_summary_value_is_json_typed_never_none():
    """A null in a number-typed field is a 422; the governed namespace has no
    nullable fields. Checked on BOTH paths."""
    for out, _, _ in (
        _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}),
        _empty_run(),
    ):
        for key, value in out.data["transcript_summary"].items():
            assert value is not None, key
            assert isinstance(value, (str, int, float)), (key, type(value))
            assert not isinstance(value, bool), key


def test_unreported_language_degrades_to_und_not_null():
    """The field is filterable. `None` would be an unfilterable hole and would
    reach the namespace as a type violation; `und` is ISO 639-2 for
    undetermined, which is the standard way to say the model did not tell us."""
    models = _FakeModels(_wizper_response(language=None))
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"}, models=models)
    assert out.data["transcript_summary"]["transcriptLanguage"] == "und"


def test_unprobed_duration_is_never_null_because_the_field_is_a_number():
    """The field is a number on every path — null is not one, and a governed
    namespace would reject it.

    This used to assert 0 for a COMPLETED transcript, which is precisely the
    defect: 0 seconds beside a non-zero cue count reads as a failed run. The
    value is now the transcript's own extent, and 0 is reserved for "nothing was
    observed" (see the empty-transcript test above).
    """
    out, _, _ = _run(
        {"assetId": "a-1"},
        {"url": "https://x/y.mp3"},
        assets=_FakeAssets(duration=None),
    )
    reported = out.data["transcript_summary"]["transcriptDurationSeconds"]
    assert isinstance(reported, float)
    assert reported > 0.0


def test_status_is_restated_in_data_because_templates_cannot_read_the_envelope():
    """`NodeOutput.status` is written to metadata.json; the resolver only ever
    reads output.json's `data`. Without the restatement there is no way for a
    downstream node to learn the outcome."""
    out_full, _, _ = _run({"assetId": "a-1"}, {"url": "https://x/y.mp3"})
    out_empty, _, _ = _empty_run()

    assert out_full.data["status"] == "completed" and out_full.status == "completed"
    assert out_empty.data["status"] == "empty" and out_empty.status == "skipped"


def test_summary_field_names_are_a_subset_of_the_governing_schema():
    """The template hands this block over wholesale via sourcePath, so a field
    name that drifts from the schema is silently dropped by validation rather
    than caught — pin the names against the schema's own field list.

    Subset, not equality: `transcriptLayer` is in the schema but NOT emitted here
    — a pure producer cannot know which lane the pipeline's segment-writer step
    targets, so the template supplies it statically on the asset-grain write.

    Reads the TEMPLATE body, not the system-type seeder. This namespace used to be
    seeded into every environment, and this test parsed the seeder's Python source
    with a regex to find its field list. The schema was withdrawn from the system
    catalog (one producer — this node — and no consumer outside it) and now ships
    as `transcript-summary-schema`, imported through the `transcription-suite`
    package. The body is JSON, so the field set is read rather than scraped.
    """
    body_path = os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "..",
            "templates",
            "resources",
            "schemas",
            "transcript-summary-schema",
            "1.0.0",
            "body.json",
        )
    )
    with open(body_path, encoding="utf-8") as fh:
        body = json.load(fh)

    governed = {field["name"] for field in body["fields"]}
    assert governed, f"no fields in {body_path}"
    assert _SUMMARY_KEYS <= governed, (
        f"node summary keys {sorted(_SUMMARY_KEYS - governed)} are not in the "
        f"governing schema's fields {sorted(governed)}"
    )
    assert governed - _SUMMARY_KEYS == {"transcriptLayer"}, (
        "the only governed field the node does not emit should be transcriptLayer "
        f"(the writer step supplies it); got {sorted(governed - _SUMMARY_KEYS)}"
    )


# ---------------------------------------------------------------------------
# Speaker diarization
# ---------------------------------------------------------------------------
#
# Diarization is what makes voice identity binding possible at all: `speaker-identify`
# groups turns by the provider's `speaker` tag, so without labels there are no speakers
# to name. It is REQUESTABLE but NOT GUARANTEED — support is per-endpoint — and the whole
# point of these tests is that the difference is observable rather than silent.


class TestDiarizationIsRequestable:
    def test_it_is_off_unless_asked_for(self):
        """Every existing pipeline must send exactly what it sent before."""
        _out, models, _assets = _run({"model": "m", "audioUrl": "https://a/x.wav"})
        assert models.calls[0]["diarize"] is False
        assert models.calls[0]["max_speakers"] is None

    def test_asking_for_it_reaches_the_service(self):
        _out, models, _assets = _run({"model": "m", "audioUrl": "https://a/x.wav", "diarize": True})
        assert models.calls[0]["diarize"] is True

    def test_the_speaker_hint_is_passed_when_it_is_sane(self):
        _out, models, _assets = _run(
            {
                "model": "m",
                "audioUrl": "https://a/x.wav",
                "diarize": True,
                "maxSpeakers": 3,
            }
        )
        assert models.calls[0]["max_speakers"] == 3

    def test_a_nonsense_hint_is_dropped_rather_than_failing_the_transcription(self):
        """Losing a good transcript over a bad HINT is the worse trade."""
        for bad in ("abc", 0, -2, 99, ""):
            _out, models, _assets = _run(
                {
                    "model": "m",
                    "audioUrl": "https://a/x.wav",
                    "diarize": True,
                    "maxSpeakers": bad,
                }
            )
            assert models.calls[0]["max_speakers"] is None, bad
            assert models.calls[0]["diarize"] is True, bad

    def test_the_hint_is_ignored_without_diarization(self):
        """It is only meaningful alongside a request to label speakers."""
        _out, models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "maxSpeakers": 2}
        )
        assert models.calls[0]["max_speakers"] is None


class TestWhetherItActuallyHappenedIsReported:
    """`requested` and `diarized` are BOTH on the output, because the pair is the
    diagnosis. Requested-but-not-diarized means the configured endpoint cannot label
    speakers — which, read from the segments alone, looks exactly like an asset in
    which nobody spoke."""

    def _diarized_response(self):
        segs = [
            _seg(0.0, 2.0, "Hello, I am Sarah.", speaker="speaker_0"),
            _seg(2.0, 4.0, "Good to meet you.", speaker="speaker_1"),
        ]
        response = _wizper_response(segs)
        response["output"]["diarized"] = True
        response["output"]["diarizationRequested"] = True
        return response

    def test_a_diarized_result_reports_diarized_true(self):
        out, _models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "diarize": True},
            models=_FakeModels(self._diarized_response()),
        )
        assert out.data["diarization_requested"] is True
        assert out.data["diarized"] is True

    def test_the_speaker_labels_reach_the_segment_payloads(self):
        """This is the field `speaker-identify` groups by."""
        out, _models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "diarize": True},
            models=_FakeModels(self._diarized_response()),
        )
        speakers = [item["payload"].get("speaker") for item in out.data["segments"]]
        assert speakers == ["speaker_0", "speaker_1"]

    def test_requested_but_not_delivered_is_visible(self):
        """The case that would otherwise be silent.

        wizper accepts the request and returns a good transcript with no speaker on any
        cue. Without this pair, a voice pipeline finding zero speakers cannot tell that
        from silence.
        """
        out, _models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "diarize": True},
            models=_FakeModels(_wizper_response()),
        )
        assert out.data["diarization_requested"] is True
        assert out.data["diarized"] is False

    def test_labels_are_believed_even_if_the_service_omits_the_flag(self):
        """An older service build may not report `diarized`; the cues still prove it.

        Derived from the segments rather than trusted blindly, so the node is correct
        against both the current contract and the one before it.
        """
        response = _wizper_response([_seg(0.0, 2.0, "Hello.", speaker="speaker_0")])
        out, _models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "diarize": True},
            models=_FakeModels(response),
        )
        assert out.data["diarized"] is True

    def test_both_keys_are_present_on_the_empty_path_too(self):
        """The output surface is TOTAL — a branch on `diarized` must never KeyError."""
        out, _models, _assets = _run(
            {"model": "m", "audioUrl": "https://a/x.wav", "diarize": True},
            models=_FakeModels(_wizper_response([], text="")),
        )
        assert out.data["status"] == "empty"
        assert out.data["diarization_requested"] is True
        assert out.data["diarized"] is False

    def test_both_keys_are_present_when_diarization_was_never_asked_for(self):
        out, _models, _assets = _run({"model": "m", "audioUrl": "https://a/x.wav"})
        assert out.data["diarization_requested"] is False
        assert out.data["diarized"] is False


def test_presign_url_output_also_passes_its_s3_uri():
    """presign-url emits url AND uri; internal transports need the uri (found on a test deployment)."""
    s3_uri = "s3://derived/tenant/t-1/assets/a-1/representations/r-1/v1/audio.mp3"
    out, models, _ = _run(
        {"assetId": "a-1", "modelOverride": "internal/whisper-large-v3-turbo-ct2"},
        {"url": "https://signed.example/audio.mp3", "uri": s3_uri},
    )
    assert models.calls[0]["audio_url"] == "https://signed.example/audio.mp3"
    assert models.calls[0]["audio_s3_uri"] == s3_uri
    _, models2, _ = _run(
        {"assetId": "a-1"}, {"url": "https://signed.example/a.mp3", "uri": "https://not-s3"}
    )
    assert models2.calls[0]["audio_s3_uri"] is None


def test_the_transcript_output_matches_its_declared_schema():
    """The declared output_schema is held to what the handler emits (gate added on main)."""
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    out, _, _ = _run({"assetId": "a-1"}, {"url": "https://signed.example/proxy.mp3"})
    # speaker is present only when the model diarized. transcript_summary.text is
    # declared by every version since 1.2.0 but emitted by none; it stays declared
    # because a minor may not drop an output and released templates reference it.
    assert_output_matches_manifest(
        out.data,
        manifest,
        handle="transcript",
        absent_ok=("segments[].payload.speaker", "transcript_summary.text"),
    )
