"""The submit node's contract: what it resolves, what it refuses, what it hands the wait."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__  # bypass the middleware envelope

ASR_URI = "s3://ml2-dev-derived/tenant/default/assets/a-1/asr-16k-mono.wav"


class FakeModels:
    def __init__(self, response: dict[str, Any] | None = None) -> None:
        self.response = response if response is not None else {"jobId": "job-1", "status": "queued"}
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, model: str, audio: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"model": model, "audio": audio, **kwargs})
        return self.response


class FakeAssets:
    def __init__(self, duration: float | None = None) -> None:
        self.duration = duration

    def get_duration_seconds(self, asset_id: str) -> float | None:
        return self.duration


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "transcribe-speech-submit"
    instance_id: str = "n_transcribe_submit"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    models: Any = None
    assets: Any = None


def _ctx(**config: Any) -> FakeCtx:
    return FakeCtx(config=config, models=FakeModels(), assets=FakeAssets())


def _regions() -> list[dict[str, float]]:
    return [{"start": 1.839375, "end": 13.9725}, {"start": 16.605, "end": 28.940625}]


class TestWhatItSubmits:
    def test_windows_are_submitted_not_raw_regions(self):
        """The point of the node. The segmenter's spans are turn boundaries; the decoder needs
        windows, and the widening happens here so the ASR receives one clear contract."""
        ctx = _ctx(audioS3Uri=ASR_URI, regions=_regions())

        out = _run(ctx, NodeInput(data={}))

        submitted = ctx.models.calls[0]["regions"]
        assert submitted == [{"startMs": 1339, "endMs": 14473}, {"startMs": 16105, "endMs": 29441}]
        assert out.data["region_count"] == 2

    def test_the_job_handle_is_flat_on_data(self):
        """Nested under a `job_handle` key it would be invisible: the middleware hands the
        upstream's whole `data` dict to the wait handler and does not project a sub-object, so
        wait-for-async-job reads None for both while this output looks correct in isolation."""
        ctx = _ctx(audioS3Uri=ASR_URI, regions=_regions())

        out = _run(ctx, NodeInput(data={}))

        assert out.data["job_id"] == "job-1"
        assert out.data["event_source"] == h.MODELS_EVENT_SOURCE

    def test_the_duration_is_resolved_here_and_carried(self):
        """Both halves must clamp against ONE number: an asset whose duration is corrected
        between submit and collect would otherwise clamp against a different value than the
        windows were chosen against."""
        ctx = FakeCtx(
            config={"audioS3Uri": ASR_URI, "regions": _regions(), "assetId": "a-1"},
            models=FakeModels(),
            assets=FakeAssets(duration=65.016),
        )

        out = _run(ctx, NodeInput(data={}))

        assert out.data["duration_seconds"] == pytest.approx(65.016)

    def test_the_s3_uri_goes_alongside_any_presigned_url(self):
        """An internal transport reads the object under its own role; an external provider
        needs the URL. This node does not decide which it got."""
        ctx = _ctx(audioS3Uri=ASR_URI, audioUrl="https://example/signed", regions=_regions())

        _run(ctx, NodeInput(data={}))

        call = ctx.models.calls[0]
        assert call["audio"] == "https://example/signed"
        assert call["audio_s3_uri"] == ASR_URI

    def test_it_is_submitted_asynchronously(self):
        ctx = _ctx(audioS3Uri=ASR_URI, regions=_regions())

        _run(ctx, NodeInput(data={}))

        assert ctx.models.calls[0]["async_"] is True


class TestWhereTheAudioComesFrom:
    def test_the_asr_derivative_is_taken_from_upstream(self):
        ctx = _ctx(regions=_regions())

        out = _run(ctx, NodeInput(data={"asr_derivative": {"uri": ASR_URI}}))

        assert out.data["audio_s3_uri"] == ASR_URI

    def test_config_wins_over_upstream(self):
        other = "s3://bucket/explicit.wav"
        ctx = _ctx(audioS3Uri=other, regions=_regions())

        out = _run(ctx, NodeInput(data={"asr_derivative": {"uri": ASR_URI}}))

        assert out.data["audio_s3_uri"] == other

    def test_no_audio_at_all_is_refused_by_name(self):
        ctx = _ctx(regions=_regions())

        with pytest.raises(NodeContractError, match="asr_derivative"):
            _run(ctx, NodeInput(data={}))

    def test_a_non_s3_uri_is_refused(self):
        ctx = _ctx(audioS3Uri="/tmp/local.wav", regions=_regions())

        with pytest.raises(NodeContractError, match="must be an s3:// URI"):
            _run(ctx, NodeInput(data={}))

    def test_an_unresolved_audio_reference_is_refused(self):
        ctx = _ctx(audioS3Uri="{{nodes.audio_normalize.output.asr_derivative.uri}}")

        with pytest.raises(NodeContractError, match="unresolved variable in audioS3Uri"):
            _run(ctx, NodeInput(data={"speech_regions": _regions()}))


class TestWhatItRefuses:
    def test_an_unresolved_regions_reference_is_refused(self):
        """The failure this replaces. Falling through to 'no regions' means the whole file to
        the invoke schema, so the asset was transcribed end to end and the node reported
        success — which is how the first parity run was spent."""
        ctx = _ctx(audioS3Uri=ASR_URI, regions="{{nodes.segment.output.speech_regions}}")

        with pytest.raises(NodeContractError, match="transcribe the entire asset"):
            _run(ctx, NodeInput(data={}))

    def test_millisecond_regions_are_refused(self):
        ctx = _ctx(audioS3Uri=ASR_URI, regions=[{"startMs": 1000, "endMs": 2000}])

        with pytest.raises(NodeContractError, match="no 'start' in seconds"):
            _run(ctx, NodeInput(data={}))

    def test_an_unresolved_asset_id_is_refused(self):
        ctx = _ctx(audioS3Uri=ASR_URI, regions=_regions(), assetId="{{nodes.trigger.output.id}}")

        with pytest.raises(NodeContractError, match="unresolved variable in assetId"):
            _run(ctx, NodeInput(data={}))

    def test_a_missing_job_id_in_the_response_is_refused(self):
        ctx = FakeCtx(
            config={"audioS3Uri": ASR_URI, "regions": _regions()},
            models=FakeModels(response={"status": "succeeded"}),
            assets=FakeAssets(),
        )

        with pytest.raises(RuntimeError, match="without returning a jobId"):
            _run(ctx, NodeInput(data={}))


class TestNoSpeechSelfSkips:
    """An asset with no speech must not become a whole-file pass.

    The invoke schema reads an empty region list as 'the whole file', so returning no windows
    and carrying on is the one outcome that silently transcribes 65 seconds of silence and
    reports success.
    """

    def test_no_regions_skips_without_submitting(self):
        ctx = _ctx(audioS3Uri=ASR_URI, regions=[])

        out = _run(ctx, NodeInput(data={}))

        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_speech_detected"
        assert ctx.models.calls == []

    def test_the_skip_output_carries_every_success_key(self):
        """A consumer reading a key that exists only on the success path would KeyError
        exclusively on the empty path, which is the hardest kind of bug to notice."""
        ctx = _ctx(audioS3Uri=ASR_URI, regions=[])
        skipped = _run(ctx, NodeInput(data={})).data

        full = _run(_ctx(audioS3Uri=ASR_URI, regions=_regions()), NodeInput(data={})).data

        assert set(skipped) == set(full)

    def test_the_skip_leaves_the_wait_nothing_to_park_on(self):
        ctx = _ctx(audioS3Uri=ASR_URI, regions=[])

        out = _run(ctx, NodeInput(data={}))

        assert out.data["job_id"] is None
        assert out.data["event_source"] is None
