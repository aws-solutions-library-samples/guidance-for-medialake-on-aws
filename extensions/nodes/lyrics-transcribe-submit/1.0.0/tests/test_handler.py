"""Unit tests for the lyrics-transcribe-submit node.

WHAT THESE EXIST TO CATCH

The node's whole job is to hand a correct job handle to `wait-for-async-job`, and every way
of getting that wrong is silent in isolation — the output looks reasonable and the execution
either parks forever or resumes with nothing behind it.

* **Forgetting `async_=True`.** The most consequential one, because it FAILS LATE and
  elsewhere: an inline call to a local ASR model returns no `jobId`, so this node raises,
  but only after burning the model's full decode against a 29-second API Gateway ceiling.
  Asserted directly on the recorded call.
* **Nesting `job_id` under a sub-object.** The middleware hands the upstream's whole `data`
  dict to the wait handler and does not project a sub-object, so a nested handle makes
  `wait-for-async-job` read None and fail while this output looks correct on its own. It
  cost a debugging cycle on the separation node.
* **Not carrying the clamp bound across the wait.** `duration_seconds` is resolved HERE so
  both halves clamp against one number. Re-probing in collect would let an asset whose
  record changed mid-execution clamp against a different bound than the regions were
  chosen against.
* **Accepting the analysis master.** It is 44.1 kHz stereo; the model wants 16 kHz mono.
  Nothing errors if the master is passed — something downstream resamples at a non-integer
  ratio, aliases, and the words come back slightly wrong.
* **Losing `endMs: 0`.** It means "to the end of the file" and only the runner knows the
  length. Resolving it here with a duration this node happens to hold would put the same
  bound in two places, which is the dual encoding that cost B4 a full HTDemucs re-run.
* **A partial output surface on the skip path.** `job_id: None` is what lets the wait step
  pass through instead of parking on a job nobody submitted.

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

ASR_URI = "s3://derived/tenant/default/assets/a-1/representations/rep-1/v1/asr-16k-mono.wav"
MASTER_URI = "s3://derived/tenant/default/assets/a-1/representations/rep-0/v1/normalized.wav"


class _Models:
    """Records the transcribe() call and returns a queued-job envelope."""

    def __init__(self, response: dict[str, Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response = (
            response
            if response is not None
            else {"jobId": "job-1", "status": "queued", "statusUrl": "/v1/models/jobs/job-1"}
        )

    def transcribe(self, model, audio_url, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append({"model": model, "audio_url": audio_url, **kwargs})
        return self._response


class _Assets:
    def __init__(self, duration: float | None = None) -> None:
        self._duration = duration

    def get_duration_seconds(self, _asset_id: str) -> float | None:
        return self._duration


def _ctx(config: dict[str, Any], *, models: Any = None, assets: Any = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="lyrics-transcribe-submit",
        instance_id="n_lts001",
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


def _run(config: dict[str, Any], data: dict[str, Any], **ctx_kwargs: Any):
    ctx = _ctx(config, **ctx_kwargs)
    return ctx, h.handler.__wrapped__(ctx, NodeInput(data=data))


# ── The async flag ────────────────────────────────────────────────────


class TestItActuallyQueuesTheJob:
    def test_it_asks_for_async(self):
        """THE point of this node. Without `async_=True` the Models Service runs the model
        inline against a 29-second API Gateway ceiling, and a local ASR model needs
        longer — so the failure arrives late, after the decode, as a timeout that names
        nothing about the cause."""
        models = _Models()
        _run({}, _upstream(), models=models)
        assert models.calls[0]["async_"] is True

    def test_it_refuses_an_inline_response(self):
        """An envelope with no jobId means `async_` did not reach the service. Raising here
        with that hypothesis named beats returning a handle that waits on nothing."""
        models = _Models(response={"output": {"text": "sung"}, "provider": {}})
        with pytest.raises(RuntimeError, match="without returning a jobId"):
            _run({}, _upstream(), models=models)

    def test_the_job_handle_is_flat_not_nested(self):
        """The middleware hands the wait handler the whole `data` dict and does not project
        a sub-object, so a nested handle reads None for both fields and fails while this
        output looks correct in isolation."""
        _, out = _run({}, _upstream())
        assert out.data["job_id"] == "job-1"
        assert out.data["event_source"] == h.MODELS_EVENT_SOURCE
        assert "job_handle" not in out.data


# ── What crosses the wait ─────────────────────────────────────────────


class TestItCarriesWhatCollectCannotRederive:
    def test_the_duration_is_resolved_here_and_forwarded(self):
        """One clamp bound for both halves. Re-probing in collect would let an asset whose
        record changed mid-execution clamp against a different number than the regions
        were chosen against."""
        _, out = _run({}, _upstream(), assets=_Assets(120.5))
        assert out.data["duration_seconds"] == 120.5

    def test_an_explicit_duration_beats_the_probe(self):
        _, out = _run({"durationSeconds": 90}, _upstream(), assets=_Assets(120.5))
        assert out.data["duration_seconds"] == 90.0

    def test_an_unprobeable_duration_is_none_not_zero(self):
        """A clamp against 0 would drop every cue, so "unknown" has to stay distinguishable
        from "zero length"."""
        _, out = _run({}, _upstream(), assets=_Assets(None))
        assert out.data["duration_seconds"] is None

    def test_language_and_translate_cross_the_wait(self):
        """`translate` decides a payload flag and `language` is collect's fallback when the
        model reports none; neither is recoverable from the job result alone."""
        _, out = _run({"language": "en", "translate": True}, _upstream())
        assert out.data["language"] == "en"
        assert out.data["translate"] is True


# ── The audio contract ────────────────────────────────────────────────


class TestItInsistsOnTheAsrDerivative:
    def test_it_takes_the_derivative_from_upstream(self):
        models = _Models()
        _run({}, _upstream(), models=models)
        assert models.calls[0]["audio_s3_uri"] == ASR_URI

    def test_it_refuses_when_only_the_master_is_available_and_names_the_fix(self):
        """Silent quality loss otherwise: 44100→16000 is a non-integer ratio whose aliasing
        costs word error rate with nothing in the output saying why."""
        data = {"asset_id": "a-1", "normalized": {"uri": MASTER_URI}}
        with pytest.raises(ValueError, match="emit_asr_derivative"):
            _run({}, data)

    def test_it_refuses_a_non_s3_configured_uri(self):
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            _run({"audioS3Uri": "https://example.com/a.wav"}, _upstream())

    def test_it_refuses_an_unresolved_template_variable(self):
        """A pipeline referencing an absent upstream key substitutes the literal
        `{{nodes...}}` string, which would otherwise be sent as a bucket name."""
        with pytest.raises(ValueError, match="unresolved variable"):
            _run({"audioS3Uri": "{{nodes.n_normalize.output.asr_derivative.uri}}"}, _upstream())

    def test_the_presigned_url_rides_alongside_not_instead(self):
        """The node does not know which transport its alias resolves to, so it sends both
        and lets the service pick."""
        models = _Models()
        _run(
            {"audioS3Uri": ASR_URI, "audioUrl": "https://signed/a.wav"}, _upstream(), models=models
        )
        assert models.calls[0]["audio_url"] == "https://signed/a.wav"
        assert models.calls[0]["audio_s3_uri"] == ASR_URI


# ── Regions ───────────────────────────────────────────────────────────


class TestRegionsReachTheRunnerIntact:
    def test_regions_are_passed_through(self):
        models = _Models()
        _run({}, _upstream(regions=[{"startMs": 1000, "endMs": 5000}]), models=models)
        assert models.calls[0]["regions"] == [{"startMs": 1000, "endMs": 5000}]

    def test_end_ms_zero_survives(self):
        """0 means "to the end of the file" and only the runner knows the length. Resolving
        it here would put the same bound in two places — the dual encoding that cost B4 a
        full HTDemucs re-run."""
        models = _Models()
        _run({}, _upstream(regions=[{"startMs": 2000}]), models=models)
        assert models.calls[0]["regions"] == [{"startMs": 2000, "endMs": 0}]

    def test_no_regions_means_the_whole_file(self):
        """Every asset in the pipeline today, since no music detector has shipped — so this
        is the ordinary path, not a special case."""
        models = _Models()
        _run({}, _upstream(), models=models)
        assert models.calls[0]["regions"] is None
        assert _run({}, _upstream())[1].data["region_count"] == 0


# ── The skip path ─────────────────────────────────────────────────────


class TestTheSkipPathIsTotal:
    def test_no_music_self_skips_without_calling_the_model(self):
        models = _Models()
        _, out = _run({}, _upstream(has_music=False), models=models)
        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_music_detected"
        assert models.calls == []

    def test_the_skip_leaves_no_job_for_the_wait_to_park_on(self):
        """`job_id: None` is what lets wait-for-async-job pass straight through rather than
        waiting out its deadline on a job nobody submitted."""
        _, out = _run({}, _upstream(has_music=False))
        assert out.data["job_id"] is None
        assert out.data["event_source"] is None

    def test_both_paths_carry_the_same_keys(self):
        """A pipeline referencing a key absent on one path gets the literal
        `"{{nodes...}}"` string, which a governed namespace persists verbatim or 422s on."""
        _, submitted = _run({}, _upstream())
        _, skipped = _run({}, _upstream(has_music=False))
        assert set(submitted.data) == set(skipped.data)


def test_ctx_models_none_is_reported_as_wiring():
    """A missing client is a deployment fault, not a caller error, so it says so."""
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="lyrics-transcribe-submit",
        instance_id="n_lts001",
        version="1.0.0",
        config={},
        models=None,
        assets=_Assets(120.0),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    with pytest.raises(RuntimeError, match="ctx.models is not configured"):
        h.handler.__wrapped__(ctx, NodeInput(data=_upstream()))


class TestAnUnresolvedRegionsReferenceIsRefused:
    """Kept from the speech work, because the trap is unit-agnostic.

    An empty region list means THE WHOLE FILE to the invoke schema, so falling through on an
    unresolved ``{{...}}`` reference transcribes the entire asset and reports success. That
    cost a run on the diarization path before the speech nodes were split out of this one.
    """

    def test_it_names_the_consequence(self):
        with pytest.raises(ValueError, match="transcribe the entire asset"):
            h.resolve_regions({"regions": "{{nodes.detector.output.music_regions}}"}, {})

    def test_a_resolved_list_still_works(self):
        out = h.resolve_regions({"regions": [{"startMs": 1000, "endMs": 2000}]}, {})

        assert out == [{"startMs": 1000, "endMs": 2000}]

    def test_no_regions_at_all_is_still_the_whole_file(self):
        """The ordinary path for music today: there is no detector yet."""
        assert h.resolve_regions({}, {}) == []
