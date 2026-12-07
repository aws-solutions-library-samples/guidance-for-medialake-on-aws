"""Unit tests for the transcribe-audio node handler (2.0.0) — the ASYNC read.

1.3.0 differs from 1.2.0 in one thing: where the transcript comes from. 1.2.0
calls a synchronous provider and waits inside the Lambda; 1.3.0 reads a job that
has already completed, because the provider's completion event is what resumed
the paused execution. Everything after that — the clamp, the payload shape, the
summary block, the total output surface — is unchanged, and the tests for those
are carried over deliberately: they are the contract that lets a pipeline swap
1.2.0 for 1.3.0 without touching its two update-asset-metadata steps.

The behaviours that matter here: the node never talks to a provider (only
``ctx.models``), it makes exactly ONE read and never polls, a failed provider job
surfaces the provider's own reason rather than an empty transcript, a job that is
somehow not yet terminal fails LOUDLY rather than writing emptiness over a real
transcript, the asset id is recovered from the job handle's metadata (the only
channel that survives the pause), the Models Service's OTIO timings survive
unchanged apart from the camelCase→snake_case rename, a cue that overshoots the
media is CLAMPED rather than left to reject the whole downstream write, and the
node is a PURE PRODUCER — it writes nothing anywhere (metadata mutations
belong to the dedicated update-*-metadata nodes, visible in the DAG), it only
emits outputs shaped for them.

The fixture payloads are the Models Service's normalized response shape plus the
``wait-for-async-job`` resume payload the router builds.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys

import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

# Load under a node-unique module name: every node ships a top-level ``handler``
# module and Python caches that name in sys.modules, so a combined test session
# would otherwise bind this suite to whichever node imported first.
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))
_MODULE_NAME = "transcribe_audio_handler_1_3_2"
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
    """What ctx.models.get_job() returns for a SUCCEEDED transcription job.

    Named for continuity with the 1.2.0 suite so the carried-over clamp and
    payload tests read the same. The shape is the generic async-job envelope,
    ``{jobId, status, result}``, because batch transcription is now an ordinary
    Models Service job: the dedicated ``/transcribe/{id}`` store is gone, and the
    transcription payload sits under ``result`` in exactly the shape the inline
    invoke path returns.
    """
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
        "jobId": JOB_ID,
        "status": "succeeded",
        "result": {
            "output": {
                "text": (
                    text
                    if text is not None
                    else " ".join(s["text"] for s in segs if isinstance(s, dict) and s.get("text"))
                ),
                "language": language,
                "segments": segs,
            },
            "usage": {"audioSeconds": 6.02},
            "diagnostics": {"segmentCount": len(segs), "audioDurationSeconds": 6.02},
        },
    }


#: A job name in the grammar the Models Service mints — tenant-carrying.
JOB_ID = "mltx.dC0x.0123456789abcdef0123456789abcdef"


def _resumed(
    *,
    job_id: str = JOB_ID,
    asset_id: str = "",
    model_id: str = "aws-transcribe/batch",
    translate: bool | None = None,
    **extra,
) -> dict:
    """The ``wait-for-async-job`` resume payload, as the completion router builds it.

    ``metadata`` is the submit node's block, persisted with the task token and
    handed back here — the only channel that survives the pause.
    """
    metadata: dict = {"model_id": model_id}
    if asset_id:
        metadata["asset_id"] = asset_id
    if translate is not None:
        metadata["translate"] = translate
    return {
        "job_handle": {
            "event_source": "aws.transcribe",
            "job_id": job_id,
            "metadata": metadata,
        },
        "terminal_status": "COMPLETE",
        "output_paths": {},
        "completed_at": "2026-08-13T00:00:00Z",
        **extra,
    }


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeModels:
    """Records get_job() calls and answers with a canned job result.

    Deliberately does NOT implement ``transcribe()``: if this version ever called
    the synchronous verb, every test would fail with an AttributeError rather
    than quietly holding a Lambda open in production.
    """

    def __init__(self, response: dict | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._response = response if response is not None else _wizper_response()
        self._error = error

    def get_job(self, job_id):
        self.calls.append({"job_id": job_id})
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
        version="2.0.0",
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
    out, models, _ = _run({"assetId": "a-1"}, _resumed())

    assert models.calls[0]["job_id"] == JOB_ID
    assert out.data["segment_count"] == 1
    assert out.data["text"].startswith("This is the MediaLake")
    assert out.data["asset_id"] == "a-1"
    # What the handler emits is exactly what the manifest declares (gate G15 reads the
    # declaration; this is what holds the two together).
    assert_output_matches_manifest(
        out.data,
        _MANIFEST,
        handle="transcript",
        # this fixture has no diarization and did not skip
        absent_ok=["segments[].payload.speaker", "skipped_reason"],
        label="completed",
    )


def test_items_carry_camel_timerange_and_schema_payload():
    """The output item is {timeRange, payload}: OTIO snake keys INSIDE the
    range, the cue text as the schema's ``label`` field — exactly what an
    update-asset-metadata grain=segments step's itemsSourcePath consumes."""
    out, _, _ = _run({"assetId": "a-1"}, _resumed())
    item = out.data["segments"][0]

    assert set(item) == {"timeRange", "payload"}
    assert item["timeRange"] == {
        "start_time": {"value": 0.7, "rate": 1.0},
        "duration": {"value": pytest.approx(5.32), "rate": 1.0},
    }
    assert item["payload"]["label"] == ("This is the MediaLake presign URL node end-to-end test.")
    assert "kind" not in item and "kind" not in item["payload"]


def test_otio_range_is_start_plus_duration_never_an_end():
    out, _, _ = _run({"assetId": "a-1"}, _resumed())
    time_range = out.data["segments"][0]["timeRange"]
    assert set(time_range) == {"start_time", "duration"}


def test_ids_are_left_to_the_server():
    """The scope owner derives content-addressed deterministic ids; a
    node-minted id would collide or drift across re-runs."""
    out, _, _ = _run({"assetId": "a-1"}, _resumed())
    assert "id" not in out.data["segments"][0]


def test_speaker_labels_land_verbatim_on_the_speaker_field():
    """The provider's tag (``speaker_1``) goes on the schema's ``speaker`` field
    AS IS — no cosmetic "Speaker X" prefix; display belongs to the UI, and the
    verbatim value is what joins against audio.speaker-turns."""
    models = _FakeModels(_wizper_response([_seg(0.0, 2.0, "Hello there.", speaker="speaker_1")]))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    payload = out.data["segments"][0]["payload"]
    assert payload["speaker"] == "speaker_1"
    assert "description" not in payload


def test_confidence_is_forwarded_when_the_provider_reports_it():
    models = _FakeModels(_wizper_response([_seg(0.0, 2.0, "Hi.", confidence=0.91)]))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert out.data["segments"][0]["payload"]["confidence"] == 0.91


def test_absent_confidence_is_omitted_not_defaulted():
    """A fabricated confidence would misrepresent a model that reports none."""
    out, _, _ = _run({"assetId": "a-1"}, _resumed())
    assert "confidence" not in out.data["segments"][0]["payload"]


def test_detected_language_is_stamped_on_every_cue():
    """The segment schema defines language per-segment; the batch detection is
    the best truth available for each cue."""
    models = _FakeModels(_wizper_response(language="fr"))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert out.data["segments"][0]["payload"]["language"] == "fr"


def test_unknown_language_is_omitted_from_the_payload():
    models = _FakeModels(_wizper_response(language=None))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert "language" not in out.data["segments"][0]["payload"]


def test_translated_is_stamped_only_when_translating():
    out, _, _ = _run({"assetId": "a-1"}, _resumed(translate=True))
    assert out.data["segments"][0]["payload"]["translated"] is True

    out2, _, _ = _run({"assetId": "a-1"}, _resumed())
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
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
        _resumed(),
        models=models,
        assets=_FakeAssets(duration=9.0),
    )
    assert assets.duration_calls == ["a-1"]


def test_no_asset_id_means_no_asset_read_and_no_clamp():
    """The subject asset is optional for a pure producer: without it there is
    no probed bound, so timings pass through and downstream targeting is the
    writer steps' concern."""
    models = _FakeModels(_wizper_response([_seg(0.7, 21.64, "Narration.")]))
    out, _, assets = _run({}, _resumed(), models=models)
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
        _resumed(),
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
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert [i["payload"]["label"] for i in out.data["segments"]] == ["Good cue."]
    assert out.data["dropped_count"] == 1


def test_all_cues_unreadable_still_returns_the_text():
    models = _FakeModels(_wizper_response([{"text": "no range"}], text="no range"))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert out.data["segments"] == []
    assert out.data["text"] == "no range"


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def test_job_id_comes_from_the_upstream_wait_node():
    """The submit → wait → read pairing: wire them and it works unconfigured."""
    _, models, _ = _run({"assetId": "a-1"}, _resumed())
    assert models.calls[0]["job_id"] == JOB_ID


def test_configured_job_id_wins_over_the_upstream():
    """Set explicitly only to re-read a specific job without re-running the model."""
    _, models, _ = _run(
        {"assetId": "a-1", "jobId": "mltx.dC0x.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        _resumed(),
    )
    assert models.calls[0]["job_id"] == "mltx.dC0x.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def test_exactly_one_read_is_made_and_nothing_polls():
    """The job is already terminal — a second read would be a poll loop."""
    _, models, _ = _run({"assetId": "a-1"}, _resumed())
    assert len(models.calls) == 1


def test_asset_id_comes_from_the_job_handle_metadata():
    """After the pause the trigger payload is out of scope, so the submit step's
    metadata is the only place the asset id still exists."""
    out, _, _ = _run({}, _resumed(asset_id="a-from-handle"))
    assert out.data["asset_id"] == "a-from-handle"


def test_asset_id_falls_back_to_upstream_then_detail():
    out, _, _ = _run({}, _resumed(asset_id="a-flat"))
    assert out.data["asset_id"] == "a-flat"

    payload = _resumed()
    payload["detail"] = {"asset_id": "a-detail"}
    out2, _, _ = _run({}, payload)
    assert out2.data["asset_id"] == "a-detail"


def test_config_asset_id_wins_over_the_handle():
    out, _, _ = _run({"assetId": "a-cfg"}, _resumed(asset_id="a-from-handle"))
    assert out.data["asset_id"] == "a-cfg"


def test_missing_job_id_raises():
    with pytest.raises(ValueError, match="no transcription job id available"):
        _run({"assetId": "a-1"}, {})


def test_unresolved_variable_in_job_id_raises():
    """A literal '{{...}}' would be read as a job name and 404 far from the cause."""
    with pytest.raises(ValueError, match="unresolved variable"):
        _run({"assetId": "a-1", "jobId": "{{nodes.wait.output.job_handle.job_id}}"}, {})


# ---------------------------------------------------------------------------
# Terminal state handling — the async-specific failure modes
# ---------------------------------------------------------------------------


def test_failed_job_surfaces_the_providers_own_reason():
    """The reason is the line an operator reads in the execution history; a
    generic message would send them to CloudWatch for something already known."""
    models = _FakeModels(
        {
            "jobId": JOB_ID,
            "status": "failed",
            # The job record's own error, which is where the reason lives now that a
            # transcription is an ordinary async job rather than a provider-held one.
            "error": {
                "code": "TRANSCRIPTION_FAILED",
                "message": "The media format is not valid.",
            },
        }
    )
    with pytest.raises(RuntimeError, match="The media format is not valid."):
        _run({"assetId": "a-1"}, _resumed(), models=models)


def test_failed_job_without_a_reason_still_fails_clearly():
    models = _FakeModels({"jobId": JOB_ID, "status": "failed"})
    with pytest.raises(RuntimeError, match="no reason reported"):
        _run({"assetId": "a-1"}, _resumed(), models=models)


@pytest.mark.parametrize("status", ["processing", "queued", "", None])
def test_a_job_that_is_not_terminal_fails_loudly(status):
    """Reaching here means the completion event resumed the execution before the
    provider finished — a correlation bug. Writing the empty result would put an
    empty transcript over a real one; failing is recoverable."""
    models = _FakeModels({"jobId": JOB_ID, "status": status})
    with pytest.raises(RuntimeError, match="not complete"):
        _run({"assetId": "a-1"}, _resumed(), models=models)


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def test_provenance_records_the_model_the_submit_step_actually_ran():
    """An alias can be re-pointed; the outputs must say which model produced
    these words. The submit step recorded it on the job handle."""
    out, _, _ = _run({}, _resumed(model_id="aws-transcribe/batch"))
    assert out.data["model_id"] == "aws-transcribe/batch"


def test_provenance_falls_back_to_config_then_the_default():
    payload = _resumed()
    payload["job_handle"]["metadata"] = {}
    out, _, _ = _run({"modelOverride": "default-transcribe-async"}, payload)
    assert out.data["model_id"] == "default-transcribe-async"

    out2, _, _ = _run({}, payload)
    assert out2.data["model_id"] == h.DEFAULT_MODEL


def test_job_id_is_reported_on_the_output():
    """The provider job is the audit trail for the transcript; without it on the
    outputs there is no way back from a written segment to the run that made it."""
    out, _, _ = _run({"assetId": "a-1"}, _resumed())
    assert out.data["job_id"] == JOB_ID


# ---------------------------------------------------------------------------
# Language / translation
# ---------------------------------------------------------------------------


def test_translated_flag_comes_from_the_job_handle():
    """The submit step knows whether a translation was requested; this node must
    not re-decide it from its own config."""
    out, _, _ = _run({"assetId": "a-1"}, _resumed(translate=True))
    assert out.data["segments"][0]["payload"]["translated"] is True


def test_detected_language_is_reported_on_the_output():
    models = _FakeModels(_wizper_response(language="fr"))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
    assert out.data["language"] == "fr"


# ---------------------------------------------------------------------------
# Empty transcript
# ---------------------------------------------------------------------------


def test_empty_transcript_skips_by_default():
    """Silence is a legitimate answer — a music bed must not break the run."""
    models = _FakeModels(_wizper_response([], text="", language=None))
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)

    assert out.status == "skipped"
    assert out.data["segments"] == []
    assert out.data["segment_count"] == 0
    assert "no speech" in out.data["skipped_reason"]
    # the empty outcome is the declared shape too (no rows, so no row paths)
    assert_output_matches_manifest(
        out.data,
        _MANIFEST,
        handle="transcript",
        absent_ok=["segments[].timeRange", "segments[].payload", "segments[].payload.speaker"],
        label="empty",
    )


def test_empty_transcript_fails_when_configured():
    models = _FakeModels(_wizper_response([], text="", language=None))
    with pytest.raises(ValueError, match="no speech"):
        _run(
            {"assetId": "a-1", "failOnEmpty": True},
            _resumed(),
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
        version="1.3.1",
        config={"assetId": "a-1"},
        models=None,
        logger=logging.getLogger("test"),
    )
    with pytest.raises(RuntimeError, match="ctx.models is not configured"):
        h.handler.__wrapped__(ctx, NodeInput(data=_resumed()))


def test_model_errors_propagate_for_the_retry_policy():
    """The Models Service maps a retryable provider failure to 503; the node must
    not swallow it into a 'skipped' success."""
    models = _FakeModels(error=RuntimeError("Models Service returned status 503"))
    with pytest.raises(RuntimeError, match="503"):
        _run({"assetId": "a-1"}, _resumed(), models=models)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def test_journal_records_the_transcription():
    log = _CapturingLogger()
    _run({"assetId": "a-1"}, _resumed(), logger=log)

    events = [e for _, e in log.records if e.get("journal_event") == h.JOURNAL_TRANSCRIBED]
    assert len(events) == 1
    assert events[0]["asset_id"] == "a-1"
    assert events[0]["cue_count"] == 1
    assert events[0]["tenant_id"] == "t-1"
    # The job id is the audit link back to the provider run.
    assert events[0]["job_id"] == JOB_ID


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


def test_handler_never_polls():
    """The whole point of this version: the provider's completion event resumed
    the execution, so there is nothing to wait for. A sleep or a retry loop here
    would put back the idle Lambda time the async path exists to remove.

    Checks the CODE, not the prose — the docstring says "never polls" in words.
    """
    import ast

    tree = ast.parse(_handler_source())
    calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for forbidden in ("time.sleep", "asyncio.sleep", "sleep"):
        assert forbidden not in calls, f"handler must not call {forbidden!r}"
    assert not any(isinstance(node, ast.While) for node in ast.walk(tree)), (
        "handler must not contain a loop that could wait on the provider"
    )


def test_handler_does_not_call_the_synchronous_transcribe_verb():
    """``ctx.models.transcribe()`` would invoke the provider inline and block."""
    assert "models.transcribe" not in _handler_source()


def test_output_keys_match_the_inline_node_apart_from_job_id():
    """The swap contract between transcribe-audio (inline) and this node (read a finished job).

    A pipeline replaces transcribe-audio with this node and keeps both of its
    update-asset-metadata steps unchanged — ``itemsSourcePath: segments`` and
    ``sourcePath: transcript_summary``. That only holds if the output surface is
    the same, so it is asserted against the 1.2.0 source rather than trusted:
    a key dropped here would resolve downstream to the literal "{{nodes...}}"
    string, not an error.
    """
    import importlib.util

    # The inline line, which 1.2.0 was, is now its own node: transcribe-audio.
    sibling = os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "transcribe-audio",
            "1.0.0",
            "src",
            "handler.py",
        )
    )
    assert os.path.isfile(sibling), f"transcribe-audio handler not found at {sibling}"
    spec = importlib.util.spec_from_file_location("transcribe_audio_handler_1_2_0", sibling)
    assert spec is not None and spec.loader is not None
    old = importlib.util.module_from_spec(spec)
    sys.modules["transcribe_audio_handler_1_2_0"] = old
    spec.loader.exec_module(old)

    class _SyncModels:
        def transcribe(self, model, audio_url, **kwargs):
            return {
                # The 1.2.0 handler reads the INLINE invoke envelope, where the
                # transcription sits at the top level rather than under `result`.
                "output": _wizper_response()["result"]["output"],
                "provider": {"id": "fal", "modelId": "fal-ai/wizper"},
            }

    old_ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="transcribe-audio",
        instance_id="n-1",
        version="1.2.0",
        node_run_id="nr-1",
        config={"assetId": "a-1"},
        models=_SyncModels(),
        assets=_FakeAssets(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    old_out = old.handler.__wrapped__(old_ctx, NodeInput(data={"url": "https://x/y.mp3"}))
    new_out, _, _ = _run({"assetId": "a-1"}, _resumed(asset_id="a-1"))

    # slice_trimmed_count reports the padded-window trim, which only this node does.
    assert set(new_out.data) - set(old_out.data) == {"job_id", "slice_trimmed_count"}
    # Inline transcription also reports whether diarization was asked for and produced; a
    # finished job read back here carries no such request, so these two are inline-only.
    assert set(old_out.data) - set(new_out.data) == {"diarization_requested", "diarized"}
    # The two blocks a downstream step reads must be identically shaped.
    assert set(new_out.data["transcript_summary"]) == set(old_out.data["transcript_summary"])
    assert set(new_out.data["segments"][0]) == set(old_out.data["segments"][0])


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
    return _run({"assetId": "a-1"}, _resumed(), models=models, **kwargs)


def test_the_empty_path_is_never_key_poorer_than_the_success_path():
    """A downstream reference to any output key must not resolve to literal
    placeholder text exactly when the transcript is empty.

    Containment, not equality: the empty path may carry EXTRA keys — it adds
    `skipped_reason`, which has nothing truthful to say on a successful run.
    """
    out_full, _, _ = _run({"assetId": "a-1"}, _resumed())
    out_empty, _, _ = _empty_run()

    missing = set(out_full.data) - set(out_empty.data)
    assert not missing, f"the empty path drops {sorted(missing)}"
    assert set(out_empty.data) - set(out_full.data) == {"skipped_reason"}


def test_success_path_reports_a_complete_summary():
    out, _, _ = _run(
        {"assetId": "a-1"},
        _resumed(),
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
        _run({"assetId": "a-1"}, _resumed()),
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
    out, _, _ = _run({"assetId": "a-1"}, _resumed(), models=models)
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
        _resumed(),
        assets=_FakeAssets(duration=None),
    )
    reported = out.data["transcript_summary"]["transcriptDurationSeconds"]
    assert isinstance(reported, float)
    assert reported > 0.0


def test_status_is_restated_in_data_because_templates_cannot_read_the_envelope():
    """`NodeOutput.status` is written to metadata.json; the resolver only ever
    reads output.json's `data`. Without the restatement there is no way for a
    downstream node to learn the outcome."""
    out_full, _, _ = _run({"assetId": "a-1"}, _resumed())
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
    assert governed >= _SUMMARY_KEYS, (
        f"node summary keys {sorted(_SUMMARY_KEYS - governed)} are not in the "
        f"governing schema's fields {sorted(governed)}"
    )
    assert governed - _SUMMARY_KEYS == {"transcriptLayer"}, (
        "the only governed field the node does not emit should be transcriptLayer "
        f"(the writer step supplies it); got {sorted(governed - _SUMMARY_KEYS)}"
    )


# ---------------------------------------------------------------------------
# 2.0.0 — a padded window keeps only the words it owns
# ---------------------------------------------------------------------------


def _timed(start: float, words: list[tuple[str, float, float]], **extra) -> dict:
    """A cue the provider timed word by word, its text exactly its words."""
    cue = _seg(start, max(w[2] for w in words), " ".join(w[0] for w in words), **extra)
    cue["words"] = [
        {"word": word, "probability": 0.9, "start": begin, "end": end} for word, begin, end in words
    ]
    return cue


# The live case: the window's audio starts 5 s before the slice on the asset
# timeline (offset 295) and the slice is [300, 360). A cue that runs over the end
# carries words the next window owns; one over the start, words the last one did.
_OFFSET = {"timeOffsetSeconds": "295", "sliceStartSeconds": "300", "sliceEndSeconds": "360"}

_OVER_THE_END = _timed(
    51.2,
    [
        ("What", 51.2, 51.5),
        ("are", 51.5, 51.7),
        ("you", 51.7, 51.9),
        ("seeing?", 51.9, 52.6),
        # 65.1 s into the audio is 360.1 s on the asset: the next window's.
        ("We've", 65.1, 65.4),
        ("seen", 65.4, 65.7),
        ("excitement.", 65.7, 66.5),
    ],
    speaker="spk_0",
)
_OVER_THE_START = _timed(
    3.0,
    [
        ("the", 3.0, 3.2),
        ("group.", 3.2, 3.9),
        ("Do", 5.4, 5.6),
        ("you", 5.6, 5.8),
        ("agree?", 5.8, 6.5),
    ],
)


def _texts(out) -> list[str]:
    return [item["payload"]["label"] for item in out.data["segments"]]


def test_a_cue_over_the_slice_end_keeps_only_the_words_starting_inside_it():
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([_OVER_THE_END])))
    [item] = out.data["segments"]
    assert item["payload"]["label"] == "What are you seeing?"
    assert item["payload"]["speaker"] == "spk_0"
    # The range is rebuilt from the words it kept, still in media time: the write
    # step moves it onto the asset with the same offset.
    assert item["timeRange"]["start_time"]["value"] == pytest.approx(51.2)
    assert item["timeRange"]["duration"]["value"] == pytest.approx(1.4)
    assert out.data["slice_trimmed_count"] == 1
    assert out.data["text"] == "What are you seeing?"


def test_a_cue_over_the_slice_start_drops_the_words_the_previous_window_owns():
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([_OVER_THE_START])))
    [item] = out.data["segments"]
    assert item["payload"]["label"] == "Do you agree?"
    assert item["timeRange"]["start_time"]["value"] == pytest.approx(5.4)


def test_neighbouring_windows_publish_each_word_once():
    """The same speech, transcribed by two windows whose padding overlaps."""
    speech = [("one", 58.0, 58.4), ("two", 59.6, 60.2), ("three", 60.5, 61.0)]
    first = [_timed(58.0, [(w, s - 0.0, e - 0.0) for w, s, e in speech])]
    # The next window's audio starts at 352 on the asset: the same words are breathing
    # 8 s earlier in its media.
    second = [_timed(50.0, [(w, s - 8.0, e - 8.0) for w, s, e in speech])]
    a, _, _ = _run(
        {"timeOffsetSeconds": "300", "sliceStartSeconds": "300", "sliceEndSeconds": "360"},
        _resumed(),
        models=_FakeModels(_wizper_response(first)),
    )
    b, _, _ = _run(
        {"timeOffsetSeconds": "308", "sliceStartSeconds": "360", "sliceEndSeconds": "420"},
        _resumed(),
        models=_FakeModels(_wizper_response(second)),
    )
    assert _texts(a) + _texts(b) == ["one two", "three"]


def test_a_cue_with_no_word_inside_the_slice_is_removed():
    outside = _timed(70.0, [("later", 70.0, 70.5), ("on.", 70.5, 71.0)])
    out, _, _ = _run(
        _OFFSET, _resumed(), models=_FakeModels(_wizper_response([_OVER_THE_START, outside]))
    )
    assert _texts(out) == ["Do you agree?"]
    assert out.data["slice_trimmed_count"] == 2


def test_a_cue_wholly_inside_the_slice_is_left_exactly_alone():
    inside = _timed(10.0, [("All", 10.0, 10.3), ("mine.", 10.3, 11.0)], confidence=0.77)
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([inside])))
    [item] = out.data["segments"]
    assert item["payload"] == {"label": "All mine.", "confidence": 0.77, "language": "en"}
    assert out.data["slice_trimmed_count"] == 0


def test_a_trimmed_cue_takes_the_mean_confidence_of_the_words_it_kept():
    cue = _OVER_THE_END
    cue = {
        **cue,
        "words": [
            {**w, "probability": p}
            for w, p in zip(cue["words"], [0.8, 0.9, 1.0, 0.7, 0.1, 0.1, 0.1], strict=True)
        ],
    }
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([cue])))
    assert out.data["segments"][0]["payload"]["confidence"] == pytest.approx(0.85)


@pytest.mark.parametrize(
    "words",
    [
        None,  # the provider times no words
        [{"word": "What", "probability": 0.9}],  # untimed words
        # timed, but not all of them: the words no longer rebuild the text
        [{"word": "What", "probability": 0.9, "start": 51.2, "end": 51.5}],
    ],
)
def test_a_cue_without_complete_word_timings_is_left_whole(words):
    cue = {**_OVER_THE_END}
    if words is None:
        cue.pop("words")
    else:
        cue["words"] = words
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([cue])))
    assert _texts(out) == [_OVER_THE_END["text"]]
    assert out.data["slice_trimmed_count"] == 0


def test_without_a_slice_every_cue_is_kept_whole():
    out, _, _ = _run({}, _resumed(), models=_FakeModels(_wizper_response([_OVER_THE_END])))
    assert _texts(out) == [_OVER_THE_END["text"]]
    assert out.data["slice_trimmed_count"] == 0


def test_a_trimmed_cue_keeps_a_non_second_timebase():
    cue = _OVER_THE_END
    cue = {
        **cue,
        "timeRange": {
            "startTime": {"value": 51.2 * 25, "rate": 25},
            "duration": {"value": 14.9 * 25, "rate": 25},
        },
    }
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([cue])))
    time_range = out.data["segments"][0]["timeRange"]
    assert time_range["start_time"] == {"value": pytest.approx(51.2 * 25), "rate": 25}
    assert time_range["duration"]["rate"] == 25


@pytest.mark.parametrize(
    "config",
    [
        {"sliceStartSeconds": "300"},
        {"sliceEndSeconds": "360"},
        {"sliceStartSeconds": "360", "sliceEndSeconds": "300"},
        {
            "sliceStartSeconds": "{{nodes.fetch.output.slice.start_seconds}}",
            "sliceEndSeconds": "360",
        },
        {"sliceStartSeconds": "soon", "sliceEndSeconds": "360"},
    ],
)
def test_a_half_or_unreadable_slice_is_refused(config):
    with pytest.raises(ValueError):
        _run(config, _resumed())


def test_a_negative_media_offset_places_the_words_before_the_asset():
    """A cut's first window: its audio starts 3.5 s before the asset does."""
    cue = _timed(2.0, [("before", 2.0, 2.6), ("the", 4.0, 4.2), ("cut.", 4.2, 4.8)])
    out, _, _ = _run(
        {"timeOffsetSeconds": "-3.5", "sliceStartSeconds": "0", "sliceEndSeconds": "60"},
        _resumed(),
        models=_FakeModels(_wizper_response([cue])),
    )
    # "before" starts at -1.5 s on the asset, outside [0, 60); the rest are inside.
    assert _texts(out) == ["the cut."]
    assert out.data["segments"][0]["timeRange"]["start_time"]["value"] == pytest.approx(4.0)
    assert out.data["slice_trimmed_count"] == 1


@pytest.mark.parametrize(
    "config",
    [
        {"sliceStartSeconds": "-1", "sliceEndSeconds": "60"},
        {"sliceStartSeconds": "0", "sliceEndSeconds": "60", "timeOffsetSeconds": "-inf"},
        {"sliceStartSeconds": "0", "sliceEndSeconds": "60", "timeOffsetSeconds": "nan"},
        {"sliceStartSeconds": "0", "sliceEndSeconds": "60", "timeOffsetSeconds": "inf"},
    ],
)
def test_a_negative_slice_or_a_non_finite_offset_is_refused(config):
    with pytest.raises(ValueError):
        _run(config, _resumed())


def test_the_trimmed_count_is_on_the_empty_outcome_too():
    out, _, _ = _run(_OFFSET, _resumed(), models=_FakeModels(_wizper_response([], text="")))
    assert out.data["status"] == "empty"
    assert out.data["slice_trimmed_count"] == 0
