"""Tests for align-words-submit.

The failures worth catching here are the ones that do not raise on their own. Aligning a
transcript against the wrong audio returns a full set of plausible, uniformly wrong
timings; submitting without recording the transcript's digest makes it impossible for the
collect step to notice the text changed underneath it. So these pin the request that goes
out and the metadata that survives the pause, not merely that the node returns.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import (
    ALIGN_MODE,
    ALIGN_MODEL_ID,
    MAX_SINGLE_PASS_SECONDS,
    MAX_TRANSCRIPT_CHARS,
    MIN_SPAN_SECONDS,
    MODELS_EVENT_SOURCE,
    audio_seconds_to_encode,
    handler,
    plan_transcript_spans,
    split_oversized_spans,
    transcript_digest,
)
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope

AUDIO = "s3://derived/tenant/t/assets/a/asr-16k-mono.wav"
TEXT = "welcome to the three big questions"


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "align-words-submit"
    instance_id: str = "n-align-submit"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _ctx(config: dict[str, Any] | None = None, job_id: str = "job-1") -> FakeCtx:
    ctx = FakeCtx(config=config or {})
    ctx.models.invoke.return_value = {"jobId": job_id}
    return ctx


def _out(ctx: FakeCtx, data: dict[str, Any]):
    return _run(ctx, NodeInput(data=data))


class TestTheRequestThatGoesOut:
    def test_audio_and_transcript_travel_together_on_the_align_mode(self):
        ctx = _ctx({"audioUri": AUDIO})

        _out(ctx, {"text": TEXT})

        model, payload = ctx.models.invoke.call_args.args
        kwargs = ctx.models.invoke.call_args.kwargs
        assert model == {"providerId": "internal", "providerModelId": ALIGN_MODEL_ID}
        assert payload == {"audioUri": AUDIO, "transcript": TEXT}
        assert kwargs["mode"] == ALIGN_MODE
        # Async is not optional: a cold start plus a 355 MB model download does not fit
        # API Gateway's 29-second ceiling.
        assert kwargs["async_"] is True

    def test_the_job_handle_is_flat_for_wait_for_async_job(self):
        ctx = _ctx({"audioUri": AUDIO}, job_id="job-42")

        out = _out(ctx, {"text": TEXT})

        assert out.data["event_source"] == MODELS_EVENT_SOURCE
        assert out.data["job_id"] == "job-42"

    def test_the_metadata_carries_the_digest_not_the_transcript(self):
        """Metadata is the only channel that survives the pause, and it is bounded.

        A digest is 64 characters where a transcript is tens of kilobytes — and the
        digest is what lets the collect step prove the text did not change.
        """
        ctx = _ctx({"audioUri": AUDIO})

        meta = _out(ctx, {"text": TEXT}).data["metadata"]

        assert meta["transcript_sha256"] == transcript_digest(TEXT)
        assert meta["transcript_chars"] == len(TEXT)
        assert meta["audio_uri"] == AUDIO
        assert meta["capability"] == ALIGN_MODE
        assert "transcript" not in meta


class TestResolution:
    def test_config_audio_wins_over_the_upstream(self):
        """The upstream here is a TRANSCRIPT step, whose payload is about text.

        The pipeline author is the one who knows which derivative is 16 kHz mono.
        """
        ctx = _ctx({"audioUri": AUDIO})

        _out(ctx, {"text": TEXT, "audio_uri": "s3://other/wrong.wav"})

        assert ctx.models.invoke.call_args.args[1]["audioUri"] == AUDIO

    def test_the_upstream_audio_uri_is_used_when_config_is_blank(self):
        ctx = _ctx({})

        _out(ctx, {"text": TEXT, "audio_uri": AUDIO})

        assert ctx.models.invoke.call_args.args[1]["audioUri"] == AUDIO

    def test_the_transcript_path_is_configurable(self):
        ctx = _ctx({"audioUri": AUDIO, "transcriptPath": "output.text"})

        _out(ctx, {"output": {"text": TEXT}})

        assert ctx.models.invoke.call_args.args[1]["transcript"] == TEXT


class TestRefusals:
    def test_a_non_s3_audio_uri_is_refused_naming_the_derivative(self):
        ctx = _ctx({"audioUri": "https://example.com/a.wav"})

        with pytest.raises(NodeContractError, match="asr_derivative"):
            _out(ctx, {"text": TEXT})

    def test_an_unresolved_placeholder_is_refused_rather_than_sent(self):
        # An unresolved reference is substituted as literal text, which would be sent to
        # the model as an s3 URI that cannot exist.
        ctx = _ctx({"audioUri": "{{nodes.audio_normalize.output.asr_derivative.uri}}"})

        with pytest.raises(NodeContractError, match="no s3:// audio URI"):
            _out(ctx, {"text": TEXT})

    def test_a_missing_transcript_is_refused_as_a_decode_request(self):
        ctx = _ctx({"audioUri": AUDIO})

        with pytest.raises(NodeContractError, match="does not decode"):
            _out(ctx, {"text": "   "})

    def test_an_oversized_transcript_is_refused_with_the_cap(self):
        ctx = _ctx({"audioUri": AUDIO})

        with pytest.raises(NodeContractError, match="align per chunk"):
            _out(ctx, {"text": "a" * (MAX_TRANSCRIPT_CHARS + 1)})

    def test_a_response_without_a_job_id_is_refused(self):
        ctx = _ctx({"audioUri": AUDIO})
        ctx.models.invoke.return_value = {"status": "queued"}

        with pytest.raises(NodeContractError, match="Nothing can wait on it"):
            _out(ctx, {"text": TEXT})


def _cue(start: float, end: float, text: str) -> dict[str, Any]:
    """One segment-plane row in the shape `transcribe-speech` emits."""
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": end - start, "rate": 1.0},
        },
        "payload": {"label": text},
    }


def _cues_every(seconds: float, count: int, *, word: str = "word") -> list[dict[str, Any]]:
    """`count` one-second cues starting every `seconds`."""
    return [_cue(i * seconds, i * seconds + 1.0, f"{word}{i}") for i in range(count)]


class TestPlanningSpans:
    """Grouping cues into spans the aligner can actually encode."""

    def test_cuts_only_at_cue_boundaries(self):
        """A cut inside a cue would crop mid-word and misplace the surviving half."""
        cue_rows = _cues_every(10.0, 12)  # 0-1, 10-11, ... 110-111

        spans = plan_transcript_spans(cue_rows, span_seconds=60.0)

        starts = {row["timeRange"]["start_time"]["value"] for row in cue_rows}
        ends = {
            row["timeRange"]["start_time"]["value"] + row["timeRange"]["duration"]["value"]
            for row in cue_rows
        }
        for span in spans:
            assert span["start"] in starts
            assert span["end"] in ends

    def test_respects_the_budget_on_extent_not_on_summed_cue_duration(self):
        """The encoder pays for the CROP, so the pauses between cues count."""
        # 12 one-second cues spread over 111 s: 12 s of speech, 111 s of audio.
        spans = plan_transcript_spans(_cues_every(10.0, 12), span_seconds=60.0)

        assert len(spans) > 1, "12 s of speech over 111 s of audio still needs splitting"
        for span in spans:
            assert span["end"] - span["start"] <= 60.0

    def test_the_concatenated_span_text_equals_the_whole_transcript(self):
        """What keeps the submitted digest meaningful — both are ' '.join(cue labels)."""
        cue_rows = _cues_every(10.0, 12)
        whole = " ".join(row["payload"]["label"] for row in cue_rows)

        spans = plan_transcript_spans(cue_rows, span_seconds=60.0)

        assert " ".join(s["transcript"] for s in spans) == whole

    def test_covers_every_cue_exactly_once(self):
        cue_rows = _cues_every(7.0, 40)

        spans = plan_transcript_spans(cue_rows, span_seconds=60.0)

        emitted = " ".join(s["transcript"] for s in spans).split()
        assert emitted == [row["payload"]["label"] for row in cue_rows]

    def test_a_single_oversized_cue_becomes_its_own_span_rather_than_being_split(self):
        """There is no boundary inside one cue; truncating its text would be worse."""
        spans = plan_transcript_spans(
            [_cue(0.0, 200.0, "one very long cue"), _cue(201.0, 202.0, "next")],
            span_seconds=60.0,
        )

        assert spans[0] == {"start": 0.0, "end": 200.0, "transcript": "one very long cue"}
        assert spans[1]["transcript"] == "next"

    def test_ignores_rows_with_no_text_or_no_time(self):
        spans = plan_transcript_spans(
            [
                _cue(0.0, 1.0, "kept"),
                {"timeRange": {}, "payload": {"label": "no time"}},
                _cue(2.0, 3.0, ""),
                "not a dict",
            ],
            span_seconds=60.0,
        )

        assert [s["transcript"] for s in spans] == ["kept"]

    def test_no_usable_cues_plans_nothing(self):
        assert plan_transcript_spans([], span_seconds=60.0) == []
        assert plan_transcript_spans(None, span_seconds=60.0) == []


class TestWhenSpansAreSent:
    """Only when a single pass cannot work — see the handler comment for why."""

    def test_a_short_asset_sends_no_spans_at_all(self):
        """Keeps every asset that fits one pass on the previously measured path."""
        ctx = _ctx({"audioUri": AUDIO})

        _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 6)})  # 51 s extent

        _, payload = ctx.models.invoke.call_args.args
        assert "transcriptSpans" not in payload
        assert payload == {"audioUri": AUDIO, "transcript": TEXT}

    def test_a_long_asset_sends_spans_alongside_the_whole_transcript(self):
        ctx = _ctx({"audioUri": AUDIO})
        cue_rows = _cues_every(10.0, 40)  # 391 s extent
        whole = " ".join(row["payload"]["label"] for row in cue_rows)

        _out(ctx, {"text": whole, "segments": cue_rows})

        _, payload = ctx.models.invoke.call_args.args
        assert payload["transcript"] == whole, "the digest still covers the whole text"
        spans = payload["transcriptSpans"]
        assert len(spans) > 1
        assert " ".join(s["transcript"] for s in spans) == whole

    def test_the_span_budget_is_configurable(self):
        """The budget is a TARGET, not a hard bound, and two documented cases exceed it.

        This used to assert `<= spanSeconds` absolutely. It cannot: a span is only ever cut at
        a cue boundary, so a single oversized cue is its own oversized span (already
        documented), and a sub-minimum remainder is coalesced into its predecessor rather than
        emitted for the image to refuse on its derived stride. Both push a span past the
        budget by a bounded amount. What must hold is that the budget is HONOURED — spans are
        near it rather than ignoring it — and that nothing exceeds what one encoder pass can
        take.
        """
        ctx = _ctx({"audioUri": AUDIO, "spanSeconds": 30.0})

        _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 40)})

        _, payload = ctx.models.invoke.call_args.args
        spans = payload["transcriptSpans"]
        for span in spans:
            length = span["end"] - span["start"]
            assert length <= 30.0 + MIN_SPAN_SECONDS, (
                f"span of {length}s exceeds the 30s budget by more than one coalesced "
                "remainder can account for"
            )
            assert length <= MAX_SINGLE_PASS_SECONDS
        # The budget is still doing its job: most spans land at or under it.
        within = sum(1 for s in spans if (s["end"] - s["start"]) <= 30.0)
        assert within >= len(spans) - 1, (
            f"only {within} of {len(spans)} spans are within the budget; it is being ignored "
            "rather than approximated"
        )

    def test_the_span_count_is_reported_so_a_run_says_which_path_it_took(self):
        ctx = _ctx({"audioUri": AUDIO})

        short = _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 6)})
        assert short.data["metadata"]["span_count"] == 0

        ctx = _ctx({"audioUri": AUDIO})
        long_out = _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 40)})
        assert long_out.data["metadata"]["span_count"] > 1

    def test_a_long_asset_with_unreadable_cues_refuses_instead_of_being_killed(self):
        """Submitting would buy an OOM kill the middleware then retries as transient."""
        ctx = _ctx({"audioUri": AUDIO})
        # An extent over the ceiling, but the rows carry no readable label.
        unreadable = [
            {
                "timeRange": {
                    "start_time": {"value": 0.0, "rate": 1.0},
                    "duration": {"value": 300.0, "rate": 1.0},
                },
                "payload": {"label": ""},
            }
        ]

        with pytest.raises(NodeContractError, match="could not be read to split it"):
            _out(ctx, {"text": TEXT, "segments": unreadable})

        ctx.models.invoke.assert_not_called()


class TestWhichDurationDecides:
    """The AUDIO duration, not the transcript extent. This distinction cost a deploy cycle.

    With no spans the image encodes the whole buffer it loaded, silence included. A 206 s
    asset whose speech stops at 105 s has a 105 s transcript and still costs 206 s of
    self-attention, so gating on the extent sent it to the image to be refused.
    """

    def test_prefers_the_reported_audio_duration_over_the_transcript_extent(self):
        seconds, source = audio_seconds_to_encode(
            {"duration_seconds": 206.05, "segments": _cues_every(10.0, 6)}
        )

        assert seconds == 206.05
        assert source == "duration_seconds"

    def test_falls_back_to_the_extent_only_when_no_duration_was_probed(self):
        """A lower bound is the honest answer when nothing measured the media."""
        seconds, source = audio_seconds_to_encode({"segments": _cues_every(10.0, 6)})

        assert seconds == 51.0
        assert source == "transcript_extent"

    def test_reports_unknown_rather_than_zero_when_there_is_nothing_to_go_on(self):
        seconds, source = audio_seconds_to_encode({})

        assert seconds is None
        assert source == "unknown"

    def test_a_long_asset_whose_speech_stops_early_still_gets_spans(self):
        """The regression this class exists for — the Chris & Alex case, exactly.

        206 s of audio, digitally silent after ~110 s, so 17 cues ending at 105 s. Gating on
        the extent left it on the single-pass path and the image refused it at 206.1 s.
        """
        ctx = _ctx({"audioUri": AUDIO})
        cue_rows = _cues_every(7.0, 15)  # 99 s extent, well under the ceiling
        whole = " ".join(row["payload"]["label"] for row in cue_rows)

        _out(ctx, {"text": whole, "segments": cue_rows, "duration_seconds": 206.05})

        _, payload = ctx.models.invoke.call_args.args
        assert "transcriptSpans" in payload, (
            "the aligner encodes the whole 206 s buffer without spans, whatever the "
            "transcript covers"
        )
        # And the spans cover only the speech, so the silent tail is never encoded at all.
        assert max(s["end"] for s in payload["transcriptSpans"]) <= 99.0

    def test_a_short_asset_with_a_probed_duration_still_sends_no_spans(self):
        """The other direction: the fix must not start splitting things that were fine."""
        ctx = _ctx({"audioUri": AUDIO})

        _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 6), "duration_seconds": 65.016})

        _, payload = ctx.models.invoke.call_args.args
        assert "transcriptSpans" not in payload


class TestAnUnalignableSpanNeverReachesTheModel:
    """The image refuses the WHOLE JOB for one span it cannot score.

    Measured on a 51-minute drama: the run died at `wait_align` with "the transcript contains
    no characters this alphabet can align (a-z, apostrophe, hyphen)" AFTER transcription had
    succeeded. It never came up on the podcast corpus because every cue there had words in it;
    on theatrical content the ASR legitimately returns cues that are all music notation or
    punctuation over a scored passage, and a span built only from those is unalignable while
    being a correct transcript of that audio.
    """

    @staticmethod
    def _segments(*cues: tuple[float, float, str]) -> list[dict[str, Any]]:
        """Reuses the module's own `_cue` so the row shape cannot drift from the real one."""
        return [_cue(start, end, text) for start, end, text in cues]

    def test_a_music_only_span_next_to_dialogue_is_merged(self) -> None:
        """Where the combined crop fits, the neighbour simply grows to cover it."""
        spans = plan_transcript_spans(
            self._segments(
                (0.0, 30.0, "We should talk about this later."),
                (40.0, 70.0, "\u266a \u266a \u266a"),
            ),
            span_seconds=35.0,
        )

        assert len(spans) == 1, spans
        assert "talk about this later" in spans[0]["transcript"]
        assert spans[0]["end"] == 70.0

    def test_a_music_only_span_with_no_reachable_neighbour_is_dropped(self) -> None:
        """The case that actually fails in production, and the one a merge cannot fix.

        A scored passage sits minutes from the nearest dialogue, so merging would push the
        neighbour past MAX_SINGLE_PASS_SECONDS and be refused — leaving the unalignable span
        to reach the model and kill the whole job. Dropping is safe precisely because the span
        holds no alignable words to lose.
        """
        spans = plan_transcript_spans(
            self._segments(
                (0.0, 30.0, "We should talk about this later."),
                (200.0, 260.0, "\u266a \u266a \u266a"),
            ),
            span_seconds=100.0,
        )

        assert len(spans) == 1, spans
        assert "talk about this later" in spans[0]["transcript"]
        assert spans[0]["end"] == 30.0, "the surviving span keeps its own crop"

    def test_a_leading_unalignable_span_merges_forward(self) -> None:
        spans = plan_transcript_spans(
            self._segments(
                (0.0, 20.0, "\u266a \u266a"),
                (25.0, 60.0, "Where have you been?"),
            ),
            span_seconds=100.0,
        )

        assert len(spans) == 1, spans
        assert spans[0]["start"] == 0.0
        assert "Where have you been" in spans[0]["transcript"]

    def test_every_span_reaching_the_model_has_something_to_align(self) -> None:
        import re

        spans = plan_transcript_spans(
            self._segments(
                (0.0, 40.0, "Right."),
                (60.0, 100.0, "..."),
                (150.0, 190.0, "\u266a \u266a \u266a"),
                (200.0, 240.0, "42"),
                (260.0, 300.0, "And then he left."),
            ),
            span_seconds=45.0,
        )

        alignable = re.compile(r"[A-Za-z'\-]")
        assert spans
        for span in spans:
            assert alignable.search(span["transcript"]), span

    def test_an_asset_with_no_alignable_text_at_all_is_left_to_the_image(self) -> None:
        """Nothing to merge into, and the image's refusal is then the correct answer.

        Working around it here would submit a job that cannot succeed and report a span plan
        that looks healthy.
        """
        spans = plan_transcript_spans(
            self._segments((0.0, 30.0, "\u266a \u266a"), (40.0, 70.0, "...")),
            span_seconds=100.0,
        )

        assert spans, "the plan is still produced; it is the image that refuses it"

    def test_a_merge_preserves_the_text_it_absorbs(self) -> None:
        """When a span IS merged rather than dropped, nothing is lost from the transcript."""
        cues = self._segments(
            (0.0, 30.0, "First thing."),
            (35.0, 60.0, "\u266a \u266a"),
        )
        spans = plan_transcript_spans(cues, span_seconds=32.0)

        joined = " ".join(x["transcript"] for x in spans)
        assert "First thing." in joined
        assert "\u266a" in joined


class TestACueLongerThanOnePass:
    """Test deployment: one 122.1 s cue in a 22-minute interview made the image refuse the WHOLE job."""

    def test_it_is_left_out_and_every_other_span_is_aligned(self):
        ctx = _ctx({"audioUri": AUDIO})
        segments = [*_cues_every(10.0, 12), _cue(130.0, 252.1, "a very long monologue")]
        segments += [_cue(253.0 + i * 10.0, 262.0 + i * 10.0, "after") for i in range(6)]
        whole = " ".join(s["payload"]["label"] for s in segments)

        out = _out(ctx, {"text": whole, "segments": segments})

        _, payload = ctx.models.invoke.call_args.args
        spans = payload["transcriptSpans"]
        assert all(s["end"] - s["start"] <= MAX_SINGLE_PASS_SECONDS for s in spans)
        assert "a very long monologue" not in " ".join(s["transcript"] for s in spans)
        assert "after" in " ".join(s["transcript"] for s in spans)
        assert out.data["metadata"]["oversized_cues_skipped"] == 1

    def test_an_asset_whose_cues_all_fit_reports_none_skipped(self):
        ctx = _ctx({"audioUri": AUDIO})
        out = _out(ctx, {"text": TEXT, "segments": _cues_every(10.0, 40)})
        assert out.data["metadata"]["oversized_cues_skipped"] == 0

    def test_if_every_span_is_oversized_the_image_still_gets_to_refuse(self):
        """An empty submission would hide the cause; the image's refusal names it."""
        fits, oversized = split_oversized_spans([{"start": 0.0, "end": 130.0, "transcript": "x"}])
        assert fits == [{"start": 0.0, "end": 130.0, "transcript": "x"}]
        assert oversized == []
