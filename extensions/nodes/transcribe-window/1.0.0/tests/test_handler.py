"""The node's contract as a Map processor: where it reads its window, and what it refuses.

``test_decode.py`` covers the arithmetic and the polling. What matters here is the wiring
that only exists inside a Map — the audio comes from CONFIG because a chunk carries none,
the windows come from the chunk's ``items``, and the job is submitted against the SAME
unchanged audio so the cues need no rebasing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__

AUDIO = "s3://bucket/derived/asset/asr.wav"


class FakeModels:
    """A Models Service that answers immediately, recording what it was asked."""

    def __init__(self, *, segments: list[dict[str, Any]] | None = None, language: str = "en"):
        self.calls: list[dict[str, Any]] = []
        self._segments = segments if segments is not None else [{"start": 1.0, "text": "hi"}]
        self._language = language

    def transcribe(self, model: str, audio_input: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"model": model, "audio_input": audio_input, **kwargs})
        return {"jobId": f"job-{len(self.calls)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        return {
            "status": "succeeded",
            "result": {
                "output": {
                    "segments": self._segments,
                    "language": self._language,
                    "languageConfidence": 0.9999,
                }
            },
        }


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "transcribe-window"
    instance_id: str = "n_window"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _window(index: int, start: float, end: float) -> dict[str, Any]:
    return {
        "index": index,
        "start": start,
        "end": end,
        "extent_sec": end - start,
        "content_sec": end - start,
        "regions": [{"start": start, "end": end}],
    }


def _chunk(*windows: dict[str, Any]) -> dict[str, Any]:
    """A map-items chunk document as the middleware hands it over."""
    return {
        "items": list(windows),
        "chunk_index": 0,
        "chunk_id": "c-0",
        "chunk_key": "chunks/0/input.json",
        "item_range": [0, len(windows)],
        "map_run_id": "mr-1",
    }


def _run_with(config: dict[str, Any], data: dict[str, Any], models: Any = None):
    return _run(
        FakeCtx(config={"audioS3Uri": AUDIO, **config}, models=models), NodeInput(data=data)
    )


class TestResolveAudio:
    def test_config_is_required_because_a_chunk_carries_no_audio(self) -> None:
        with pytest.raises(NodeContractError, match="audioS3Uri is required"):
            h.resolve_audio({})

    def test_an_unresolved_template_is_refused(self) -> None:
        """Submitting the literal would decode nothing and report success."""
        with pytest.raises(NodeContractError, match="unresolved variable"):
            h.resolve_audio({"audioS3Uri": "{{nodes.audio_normalize.output.missing}}"})

    def test_a_non_s3_uri_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be an s3:// URI"):
            h.resolve_audio({"audioS3Uri": "https://example.invalid/a.wav"})

    def test_returns_the_uri_and_any_presigned_url(self) -> None:
        assert h.resolve_audio({"audioS3Uri": AUDIO, "audioUrl": "https://x/y"}) == (
            AUDIO,
            "https://x/y",
        )


class TestResolveWindows:
    def test_reads_the_chunks_items(self) -> None:
        windows = h.resolve_windows(_chunk(_window(0, 0.0, 300.0)))
        assert len(windows) == 1 and windows[0]["index"] == 0

    def test_a_missing_items_key_names_the_wiring_mistake(self) -> None:
        """The likely cause is a node wired outside a Map, so the message says so."""
        with pytest.raises(NodeContractError, match="reads its windows from"):
            h.resolve_windows({"speech_regions": []})

    def test_an_empty_items_list_is_refused_not_treated_as_no_speech(self) -> None:
        """``prepare`` never creates an empty chunk, so this is a malformed document.

        Returning an empty transcript would be indistinguishable from a silent asset.
        """
        with pytest.raises(NodeContractError, match="refused"):
            h.resolve_windows({"items": []})


class TestOneWindow:
    def test_it_submits_the_windows_regions_against_the_configured_audio(self) -> None:
        models = FakeModels()
        out = _run_with({}, _chunk(_window(0, 10.0, 70.0)), models)

        assert len(models.calls) == 1
        call = models.calls[0]
        assert call["audio_s3_uri"] == AUDIO
        assert call["async_"] is True
        # 10.0..70.0 widened by the 0.5s pad on each side, in integer milliseconds.
        assert call["regions"] == [{"startMs": 9500, "endMs": 70500}]
        assert out.data["segment_count"] == 1
        assert out.data["window_count"] == 1
        assert out.data["windows"][0]["job_id"] == "job-1"

    def test_the_default_model_matches_the_whole_asset_path(self) -> None:
        """Both paths must resolve the same alias or a fan-out silently changes models."""
        models = FakeModels()
        _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert models.calls[0]["model"] == h.DEFAULT_MODEL == "speech-transcribe-default"

    def test_it_does_not_pass_any_offset_to_the_model(self) -> None:
        """The ASR crops per region and returns ASSET time; an offset would double-apply."""
        models = FakeModels()
        _run_with({}, _chunk(_window(3, 1080.0, 1440.0)), models)
        assert "offset" not in models.calls[0]
        assert "offset_seconds" not in models.calls[0]
        # The submitted span is absolute, not rebased to zero.
        assert models.calls[0]["regions"][0]["startMs"] == 1079500

    def test_cues_are_returned_unshifted(self) -> None:
        """A late window's cues come back absolute and are emitted as-is."""
        models = FakeModels(segments=[{"start": 1200.5, "text": "late"}])
        out = _run_with({}, _chunk(_window(3, 1080.0, 1440.0)), models)
        assert out.data["segments"] == [{"start": 1200.5, "text": "late"}]


class TestMultipleWindowsInOneChunk:
    def test_each_window_gets_its_own_job_and_the_cues_are_concatenated(self) -> None:
        """A chunk_size above 1 is handled by decoding each window, not by refusing."""
        models = FakeModels()
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 400.0, 460.0)), models)

        assert len(models.calls) == 2
        assert out.data["window_count"] == 2
        assert [w["job_id"] for w in out.data["windows"]] == ["job-1", "job-2"]
        assert out.data["segment_count"] == 2

    def test_content_seconds_is_summed_across_the_chunk(self) -> None:
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 400.0, 430.0)), FakeModels())
        assert out.data["content_seconds"] == 90.0


class TestBudgetRefusal:
    def test_a_window_past_the_ceiling_is_refused_before_submitting(self) -> None:
        """Refused with the number, rather than attempted and killed at the timeout."""
        models = FakeModels()
        with pytest.raises(NodeContractError, match="the ceiling is 700s"):
            _run_with({}, _chunk(_window(0, 0.0, 800.0)), models)
        assert models.calls == [], "must not submit a job it has already refused"

    def test_the_refusal_names_the_window_and_points_at_the_planner(self) -> None:
        with pytest.raises(NodeContractError) as caught:
            _run_with({}, _chunk(_window(7, 0.0, 800.0)), FakeModels())
        message = str(caught.value)
        assert "window 7" in message and "windowSeconds" in message

    def test_the_ceiling_is_configurable(self) -> None:
        models = FakeModels()
        out = _run_with({"maxContentSeconds": 900}, _chunk(_window(0, 0.0, 800.0)), models)
        assert out.data["window_count"] == 1

    def test_a_sparse_window_passes_on_content_even_with_a_huge_extent(self) -> None:
        """Extent 1200s, content 40s. Budgeting on extent here would refuse work the
        model would finish in well under a minute, because it never decodes the gaps."""
        sparse = {
            "index": 0,
            "start": 0.0,
            "end": 1200.0,
            "regions": [{"start": 0.0, "end": 20.0}, {"start": 1180.0, "end": 1200.0}],
        }
        out = _run_with({}, _chunk(sparse), FakeModels())
        assert out.data["content_seconds"] == 40.0


class TestBeamSize:
    def test_absent_means_the_models_own_default(self) -> None:
        models = FakeModels()
        _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert models.calls[0]["beam_size"] is None

    @pytest.mark.parametrize("beam", [0, 6, -1])
    def test_out_of_range_is_refused_with_the_reason(self, beam: int) -> None:
        with pytest.raises(NodeContractError, match="between 1 and 5"):
            _run_with({"beamSize": beam}, _chunk(_window(0, 0.0, 60.0)), FakeModels())

    def test_a_non_integer_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="beamSize must be an integer"):
            _run_with({"beamSize": "wide"}, _chunk(_window(0, 0.0, 60.0)), FakeModels())

    @pytest.mark.parametrize("beam", [1, 2, 5])
    def test_in_range_is_passed_through(self, beam: int) -> None:
        models = FakeModels()
        _run_with({"beamSize": beam}, _chunk(_window(0, 0.0, 60.0)), models)
        assert models.calls[0]["beam_size"] == beam


class TestInitialPrompt:
    def test_an_unresolved_template_would_prime_the_decoder_and_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="unresolved variable in initialPrompt"):
            _run_with(
                {"initialPrompt": "{{nodes.x.output.y}}"},
                _chunk(_window(0, 0.0, 60.0)),
                FakeModels(),
            )

    def test_it_is_passed_through(self) -> None:
        models = FakeModels()
        _run_with({"initialPrompt": "Aotearoa"}, _chunk(_window(0, 0.0, 60.0)), models)
        assert models.calls[0]["initial_prompt"] == "Aotearoa"


class TestLanguageReporting:
    def test_the_lowest_confidence_across_windows_is_reported_not_the_mean(self) -> None:
        """A mean would let one confident window mask a doubtful one."""

        class Mixed(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                confidence = 0.55 if job_id == "job-2" else 0.9999
                return {
                    "status": "succeeded",
                    "result": {
                        "output": {
                            "segments": [{"start": 1.0, "text": "x"}],
                            "language": "en",
                            "languageConfidence": confidence,
                        }
                    },
                }

        out = _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 100.0, 160.0)), Mixed())
        assert out.data["language_confidence"] == 0.55

    def test_a_disagreement_between_windows_is_published(self) -> None:
        class Mixed(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                return {
                    "status": "succeeded",
                    "result": {
                        "output": {
                            "segments": [],
                            "language": "fr" if job_id == "job-2" else "en",
                            "languageConfidence": 0.9,
                        }
                    },
                }

        out = _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 100.0, 160.0)), Mixed())
        assert out.data["languages_detected"] == ["en", "fr"]


class TestFailurePropagation:
    def test_a_failed_job_fails_the_iteration_rather_than_emitting_fewer_cues(self) -> None:
        """A silently short transcript is a hole in the middle of the asset; the Map's
        failure policy is what decides whether that is tolerable."""

        class Failing(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                return {"status": "failed", "error": "Runtime.OutOfMemory"}

        with pytest.raises(NodeContractError, match="Runtime.OutOfMemory"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), Failing())

    def test_a_missing_job_id_in_the_submit_response_is_refused(self) -> None:
        class NoJob(FakeModels):
            def transcribe(self, model: str, audio_input: str, **kwargs: Any) -> dict[str, Any]:
                return {"status": "completed", "output": {}}

        with pytest.raises(RuntimeError, match="without returning a jobId"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), NoJob())

    def test_no_models_client_is_a_clear_runtime_error(self) -> None:
        with pytest.raises(RuntimeError, match="ctx.models is not configured"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), None)


class TestEveryWindowIsQueuedBeforeAnyIsAwaited:
    """The phase order, pinned at the handler.

    ``decode.await_jobs`` makes concurrent waiting possible; this makes sure the handler
    actually uses it that way. If the handler ever goes back to submit-then-wait per window,
    the jobs stop overlapping and a four-window asset serialises into a timeout — and every
    unit test that fakes an instant job would still pass. This is the one that would not.
    """

    class Recording(FakeModels):
        def __init__(self) -> None:
            super().__init__()
            self.order: list[str] = []

        def transcribe(self, model: str, audio_input: str, **kwargs: Any) -> dict[str, Any]:
            self.order.append(f"submit:{kwargs['metadata']['windowIndex']}")
            return super().transcribe(model, audio_input, **kwargs)

        def get_job(self, job_id: str) -> dict[str, Any]:
            self.order.append(f"poll:{job_id}")
            return super().get_job(job_id)

    def test_all_submits_precede_all_polls(self) -> None:
        models = self.Recording()
        _run_with(
            {},
            _chunk(_window(0, 0.0, 300.0), _window(1, 300.0, 600.0), _window(2, 600.0, 900.0)),
            models,
        )

        submits = [i for i, event in enumerate(models.order) if event.startswith("submit:")]
        polls = [i for i, event in enumerate(models.order) if event.startswith("poll:")]
        assert len(submits) == 3 and len(polls) == 3
        assert max(submits) < min(polls), (
            f"a poll happened before the last submit: {models.order}. The windows must all "
            "be queued first or they decode one after another instead of concurrently."
        )

    def test_a_budget_refusal_on_a_later_window_prevents_no_earlier_submit(self) -> None:
        """The first pass refuses before the second, so a bad window is caught before any waiting.

        The earlier windows' jobs ARE already queued and will run to completion unused —
        which is the honest cost of validating during submission, and cheaper than waiting
        out three decodes to then discover the fourth window was inadmissible.
        """
        models = self.Recording()
        with pytest.raises(NodeContractError, match="window 1 contains"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 100.0, 900.0)), models)
        assert models.order == ["submit:0"], (
            f"the refusal must happen during submission, before any polling: {models.order}"
        )

    def test_the_reported_wait_is_the_slowest_window_not_the_sum(self) -> None:
        """Published so a regression to serial waiting is visible in the output itself."""
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 100.0, 160.0)), FakeModels())
        assert out.data["waited_seconds"] == 0.0
        assert out.data["window_count"] == 2


class TestTheBudgetDependsOnTheBeam:
    """The coupling, at the handler: the same window is fine at width 1 and refused at 2.

    m2cv6 runs `beam_size: 2`, so this is the parity configuration rather than an edge case.
    Before the ceiling scaled with the beam, a 500 s window at width 2 was accepted and then
    killed at the model's 900 s timeout — the failure the refusal exists to replace.
    """

    def _window_of(self, content: float) -> dict[str, Any]:
        return _window(0, 0.0, content)

    def test_a_window_accepted_at_width_one_is_refused_at_width_two(self) -> None:
        models = FakeModels()
        out = _run_with({"beamSize": 1}, _chunk(self._window_of(500.0)), models)
        assert out.data["window_count"] == 1, "500s of speech must pass at width 1"

        models2 = FakeModels()
        with pytest.raises(NodeContractError, match="ceiling is 350s at beam width 2"):
            _run_with({"beamSize": 2}, _chunk(self._window_of(500.0)), models2)
        assert models2.calls == [], "must refuse before submitting"

    def test_the_message_names_the_width_it_applied(self) -> None:
        with pytest.raises(NodeContractError) as caught:
            _run_with({"beamSize": 3}, _chunk(self._window_of(400.0)), FakeModels())
        assert "beam width 3" in str(caught.value)

    def test_an_explicit_ceiling_still_overrides_the_derived_one(self) -> None:
        """An operator who has measured their own model is not second-guessed."""
        out = _run_with(
            {"beamSize": 2, "maxContentSeconds": 600},
            _chunk(self._window_of(500.0)),
            FakeModels(),
        )
        assert out.data["window_count"] == 1

    def test_the_resolved_beam_is_what_is_actually_submitted(self) -> None:
        """The budget and the request must agree on the width, or the check is theatre."""
        models = FakeModels()
        _run_with({"beamSize": 2}, _chunk(self._window_of(100.0)), models)
        assert models.calls[0]["beam_size"] == 2


class TestTheModelsInputCeilingIsASecondWall:
    """Two ceilings bound different things, and for this deployment's ASR the model's is lower.

    `maxContentSeconds` bounds WALL CLOCK — how much speech one 900 s Lambda can decode, 350 s
    at beam 2. `AUDIO_MAX_INPUT_SECONDS` bounds INPUT LENGTH and is 300 s for
    whisper-large-v3-turbo-onnx. Content between the two used to pass this node's refusal and
    then be refused by `onnx-asr`, whose guard now genuinely fires — `decode.py` said it "is set
    by CDK and read nowhere, so it does not actually fire", which was true when written and is
    not any more.

    Unset, the behaviour is exactly as before: the image owns that wall. Set, the refusal moves
    here and names both. Not defaulted, because CDK owns the per-model value.
    """

    def _window_of(self, content: float) -> dict[str, Any]:
        return _window(0, 0.0, content)

    def test_unset_leaves_the_wall_clock_ceiling_alone(self) -> None:
        """320 s is over the model's 300 s and under the beam-2 wall-clock 350 s, so with the
        knob unset this node still passes it — the image refuses, as it does today."""
        out = _run_with({"beamSize": 2}, _chunk(self._window_of(320.0)), FakeModels())
        assert out.data["window_count"] == 1

    def test_set_it_and_the_same_window_is_refused_here_instead(self) -> None:
        models = FakeModels()
        with pytest.raises(NodeContractError, match="AUDIO_MAX_INPUT_SECONDS") as caught:
            _run_with(
                {"beamSize": 2, "modelMaxInputSeconds": 300},
                _chunk(self._window_of(320.0)),
                models,
            )
        assert models.calls == [], "must refuse before spending a job"
        message = str(caught.value)
        assert "the ceiling is 300s" in message
        assert "350s" in message, "the message must name the wall it did NOT use, too"

    def test_the_lower_of_the_two_binds(self) -> None:
        """A model ceiling ABOVE the wall-clock one must not raise the effective ceiling."""
        with pytest.raises(NodeContractError, match="ceiling is 350s at beam width 2"):
            _run_with(
                {"beamSize": 2, "modelMaxInputSeconds": 1200},
                _chunk(self._window_of(400.0)),
                FakeModels(),
            )

    def test_content_under_both_ceilings_passes(self) -> None:
        out = _run_with(
            {"beamSize": 2, "modelMaxInputSeconds": 300},
            _chunk(self._window_of(120.0)),
            FakeModels(),
        )
        assert out.data["window_count"] == 1



class TestATransientJobFailureIsRetried:
    """A per-container infrastructure fault must not lose a 61-minute run.

    Measured twice: this deployment intermittently signs a request several minutes in the
    future (+324 s and +5m17s on two runs) and AWS rejects it. It is per-container — 7 to 8 of
    11-13 windows succeed in the same run — so resubmitting the one failed window almost always
    lands on a healthy container.

    Resubmitted inside the SAME invocation, which is the only arrangement that works: the
    Models client's idempotency key comes from a per-invocation call index, so a second
    `transcribe()` here gets a new key and a new job. A Step Functions retry of the whole
    iteration would present the SAME key and be handed the same FAILED job back forever.
    """

    SKEW = (
        "Invoking the inference function for 'internal/whisper-large-v3-turbo-onnx' failed: "
        "Signature not yet current: 20260908T080646Z is still later than 20260908T080629Z"
    )

    class FailThenSucceed(FakeModels):
        """Fails the first job with a given reason; every later job succeeds."""

        def __init__(self, reason: str) -> None:
            super().__init__()
            self.reason = reason

        def get_job(self, job_id: str) -> dict[str, Any]:
            if job_id == "job-1":
                # The shape the Models Service really returns: result.error.message.
                return {
                    "status": "failed",
                    "result": {"error": {"code": "INTERNAL_ERROR", "message": self.reason}},
                }
            return super().get_job(job_id)

    def test_a_signature_skew_is_resubmitted_and_the_window_survives(self) -> None:
        models = self.FailThenSucceed(self.SKEW)
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)

        assert len(models.calls) == 2, "the window must be submitted again after a skew"
        assert out.data["window_count"] == 1
        assert out.data["segment_count"] == 1
        assert out.data["windows"][0]["job_id"] == "job-2", "the retry's job is the one reported"

    def test_the_resubmission_covers_the_SAME_span(self) -> None:
        """A retry that decoded a different span would silently move speech."""
        models = self.FailThenSucceed(self.SKEW)
        _run_with({}, _chunk(_window(3, 1080.0, 1140.0)), models)

        assert models.calls[0]["regions"] == models.calls[1]["regions"]
        assert models.calls[1]["metadata"]["windowIndex"] == 3

    def test_only_the_failed_window_is_resubmitted(self) -> None:
        models = self.FailThenSucceed(self.SKEW)
        _run_with({}, _chunk(_window(0, 0.0, 60.0), _window(1, 200.0, 260.0)), models)

        # Two original submits, then one resubmission — not both windows again.
        assert len(models.calls) == 3
        assert models.calls[2]["metadata"]["windowIndex"] == 0

    def test_a_real_model_failure_is_NOT_retried(self) -> None:
        """Re-running a model that cannot decode the audio turns one error into three."""
        models = self.FailThenSucceed("Runtime.OutOfMemory")
        with pytest.raises(NodeContractError, match="Runtime.OutOfMemory"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 1, "a permanent failure must not be resubmitted"

    def test_the_failure_message_comes_from_result_error_message(self) -> None:
        """Where the Models Service actually puts it. Reading only the top level reported
        'no error detail on the job record' for a failure that named its own cause."""
        models = self.FailThenSucceed("Runtime.OutOfMemory")
        with pytest.raises(NodeContractError) as caught:
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert "no error detail" not in str(caught.value)

    def test_a_persistently_transient_failure_eventually_gives_up(self) -> None:
        """Bounded, so an account-wide fault fails in minutes rather than never."""

        class AlwaysSkew(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                return {"status": "failed", "result": {"error": {"message": "Rate exceeded"}}}

        models = AlwaysSkew()
        with pytest.raises(NodeContractError, match="Rate exceeded"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        # One original + one retry at the default of 1.
        assert len(models.calls) == 2

    def test_the_retry_count_is_configurable(self) -> None:
        class AlwaysSkew(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                return {"status": "failed", "result": {"error": {"message": "throttled"}}}

        models = AlwaysSkew()
        with pytest.raises(NodeContractError):
            _run_with({"transientRetries": 3}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 4
