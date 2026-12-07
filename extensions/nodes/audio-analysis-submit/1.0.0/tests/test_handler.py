"""Unit tests for the audio-analysis-submit node.

What is load-bearing, each asserted directly:

* **The mode follows the analysis.** The Models Service refuses a model reached through
  any mode but its catalog row's, so ``diarize`` must send ``audio-diarize`` and so on —
  and the default model must be the one that mode serves.
* **The audio is an S3 location.** ``input.audioUri`` is ``s3://`` and nothing else: the
  service presigns it at submit time, so a queued job never holds an expiring link. A
  Presigned URL step's ``uri`` is used, never its ``url``.
* **The handle is flat.** ``event_source``/``job_id`` at the top of ``data`` is the only
  shape ``wait-for-async-job`` reads.
* **The node never blocks.** It submits asynchronously and returns.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

S3_URI = "s3://pipeline-data/tenants/t-1/proxy/a-1/viewing.mp4"
PRESIGNED = {
    "url": "https://pipeline-data.s3.amazonaws.com/viewing.mp4?X-Amz-Signature=abc",
    "uri": S3_URI,
    "bucket": "pipeline-data",
    "key": "tenants/t-1/proxy/a-1/viewing.mp4",
    "asset_id": "a-1",
}


class _FakeModels:
    """Records ctx.models calls; returns a queued-job response."""

    def __init__(self, response: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.response = (
            response
            if response is not None
            else {"jobId": "job-1", "status": "queued", "statusUrl": "/v1/models/jobs/job-1"}
        )

    def invoke(self, model, input, *, mode="chat", async_=False, metadata=None, **kwargs):
        self.calls.append(
            {"model": model, "input": input, "mode": mode, "async_": async_, "metadata": metadata}
        )
        return self.response


def _ctx(config: dict, models: _FakeModels | None = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="audio-analysis-submit",
        instance_id="n_sub0001",
        version="1.0.0",
        config=config,
        models=models or _FakeModels(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _run(config: dict, data: dict | None = None, models: _FakeModels | None = None):
    models = models or _FakeModels()
    out = h.handler.__wrapped__(
        _ctx(config, models), NodeInput(data=dict(PRESIGNED) if data is None else data)
    )
    return out, models


class TestModeAndModel:
    @pytest.mark.parametrize(
        ("analysis", "mode", "model"),
        [
            ("diarize", "audio-diarize", "audioshake/diarization"),
            ("detect-music", "audio-detect-music", "audioshake/music_detection"),
            ("identify-music", "audio-identify-music", "audioshake/music_identification"),
            ("transcribe-lyrics", "audio-transcribe", "audioshake/transcription"),
            ("align-lyrics", "audio-align", "audioshake/alignment"),
        ],
    )
    def test_each_analysis_sends_its_mode_and_default_model(self, analysis, mode, model) -> None:
        out, models = _run({"analysis": analysis})
        (call,) = models.calls
        assert call["mode"] == mode
        assert call["model"] == model
        # Async is the whole point: a provider task over a full asset takes minutes.
        assert call["async_"] is True
        assert out.data["analysis"] == analysis
        assert out.data["metadata"]["capability"] == mode

    def test_a_configured_model_wins(self) -> None:
        out, models = _run({"analysis": "diarize", "model": "  speaker-turns-default  "})
        assert models.calls[0]["model"] == "speaker-turns-default"
        assert out.data["model"] == "speaker-turns-default"
        assert out.data["metadata"]["model"] == "speaker-turns-default"

    def test_the_analysis_is_case_insensitive(self) -> None:
        _, models = _run({"analysis": " Detect-Music "})
        assert models.calls[0]["mode"] == "audio-detect-music"

    @pytest.mark.parametrize("value", [None, "", "  ", "transcribe", "audio-diarize", 3])
    def test_an_unknown_or_missing_analysis_fails_before_submitting(self, value) -> None:
        models = _FakeModels()
        with pytest.raises(ValueError, match="analysis"):
            _run({"analysis": value}, models=models)
        assert models.calls == []

    def test_an_unresolved_model_reference_fails_before_submitting(self) -> None:
        models = _FakeModels()
        with pytest.raises(ValueError, match="model"):
            _run({"analysis": "diarize", "model": "{{nodes.x.output.model}}"}, models=models)
        assert models.calls == []


class TestAudio:
    def test_the_presigned_steps_s3_uri_is_sent_never_its_link(self) -> None:
        _, models = _run({"analysis": "detect-music"})
        assert models.calls[0]["input"] == {"audioUri": S3_URI}

    def test_only_the_audio_is_sent(self) -> None:
        """Regions and stems are separation options; the Models Service refuses either
        on an analysis job rather than ignoring it."""
        _, models = _run({"analysis": "identify-music"})
        assert set(models.calls[0]["input"]) == {"audioUri"}

    def test_an_explicit_audio_uri_wins(self) -> None:
        explicit = "s3://other/a-1/master.wav"
        _, models = _run({"analysis": "diarize", "audioUri": f" {explicit} "})
        assert models.calls[0]["input"]["audioUri"] == explicit

    def test_an_audio_normalize_master_is_found(self) -> None:
        data = {"asset_id": "a-1", "normalized": {"uri": "s3://derived/a-1/normalized.wav"}}
        _, models = _run({"analysis": "diarize"}, data=data)
        assert models.calls[0]["input"]["audioUri"] == "s3://derived/a-1/normalized.wav"

    def test_an_upstream_uri_that_is_not_s3_is_passed_over(self) -> None:
        data = {
            "asset_id": "a-1",
            "uri": "https://cdn.example.com/a-1.mp4",
            "audio_uri": "s3://derived/a-1/audio.wav",
        }
        _, models = _run({"analysis": "diarize"}, data=data)
        assert models.calls[0]["input"]["audioUri"] == "s3://derived/a-1/audio.wav"

    def test_a_configured_https_link_is_refused(self) -> None:
        with pytest.raises(ValueError, match="s3://"):
            _run({"analysis": "diarize", "audioUri": PRESIGNED["url"]})

    def test_an_unresolved_audio_reference_is_refused_by_name(self) -> None:
        with pytest.raises(ValueError, match="unresolved"):
            _run({"analysis": "diarize", "audioUri": "{{nodes.resolve_audio.output.uri}}"})

    def test_no_audio_anywhere_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="audio URI"):
            _run({"analysis": "diarize"}, data={"asset_id": "a-1"})


class TestHandle:
    def test_emits_the_flat_handle_wait_for_async_job_reads(self) -> None:
        out, _ = _run({"analysis": "diarize"})
        assert out.data["event_source"] == "media-lake.models"
        assert out.data["job_id"] == "job-1"
        assert "job_handle" not in out.data
        assert out.data["status"] == "queued"

    def test_metadata_carries_what_the_collect_step_reads(self) -> None:
        out, _ = _run({"analysis": "identify-music"})
        assert out.data["metadata"] == {
            "asset_id": "a-1",
            "analysis": "identify-music",
            "capability": "audio-identify-music",
            "model": "audioshake/music_identification",
            "language": None,
            "transcript_supplied": False,
        }

    def test_the_configured_asset_id_wins(self) -> None:
        out, _ = _run({"analysis": "diarize", "assetId": " a-9 "})
        assert out.data["asset_id"] == "a-9"
        assert out.data["metadata"]["asset_id"] == "a-9"

    @pytest.mark.parametrize("asset_id", ["", "{{nodes.manual_trigger.output.asset_id}}"])
    def test_a_missing_or_unresolved_asset_fails_before_submitting(self, asset_id) -> None:
        models = _FakeModels()
        data = {k: v for k, v in PRESIGNED.items() if k != "asset_id"}
        with pytest.raises(ValueError, match="asset_id"):
            _run({"analysis": "diarize", "assetId": asset_id}, data=data, models=models)
        assert models.calls == []

    def test_a_response_without_a_job_id_is_an_error(self) -> None:
        with pytest.raises(RuntimeError, match="jobId"):
            _run({"analysis": "diarize"}, models=_FakeModels({"status": "queued"}))

    def test_invocation_metadata_attributes_the_call(self) -> None:
        _, models = _run({"analysis": "diarize"})
        assert models.calls[0]["metadata"] == {
            "nodeId": "audio-analysis-submit",
            "instanceId": "n_sub0001",
            "pipelineId": "p-1",
            "executionId": "e-1",
        }


class TestLyrics:
    """The two lyric analyses (1.1.0): the field the audio travels in, the language, and
    the transcript an alignment places in time — each refused where it has no use."""

    def test_a_transcription_names_its_audio_as_every_queued_transcription_does(self) -> None:
        _, models = _run({"analysis": "transcribe-lyrics", "language": "en-US"})
        assert models.calls[0]["input"] == {"audioS3Uri": S3_URI, "language": "en-US"}

    def test_an_alignment_sends_the_audio_language_and_transcript(self) -> None:
        transcript = "Under neon light\nI walk the line"
        out, models = _run({"analysis": "align-lyrics", "language": "fr", "transcript": transcript})
        assert models.calls[0]["input"] == {
            "audioUri": S3_URI,
            "language": "fr",
            "transcript": transcript,
        }
        assert out.data["metadata"]["language"] == "fr"
        assert out.data["metadata"]["transcript_supplied"] is True

    @pytest.mark.parametrize("language", ["", "auto", "AUTO", "  "])
    def test_no_language_leaves_it_to_audioshake(self, language) -> None:
        out, models = _run({"analysis": "align-lyrics", "language": language})
        assert models.calls[0]["input"] == {"audioUri": S3_URI}
        assert out.data["metadata"]["language"] is None
        assert out.data["metadata"]["transcript_supplied"] is False

    @pytest.mark.parametrize(
        ("config", "message"),
        [
            ({"analysis": "diarize", "language": "en"}, "language is a lyric option"),
            (
                {"analysis": "transcribe-lyrics", "transcript": "la"},
                "transcript is an align-lyrics option",
            ),
            ({"analysis": "align-lyrics", "language": "english"}, "not an ISO 639-1 code"),
            (
                {"analysis": "align-lyrics", "transcript": "{{nodes.text.output.text}}"},
                "transcript is still an unresolved reference",
            ),
        ],
    )
    def test_a_setting_with_no_use_or_no_meaning_fails_before_submitting(
        self, config, message
    ) -> None:
        models = _FakeModels()
        with pytest.raises(ValueError, match=message):
            _run(config, models=models)
        assert models.calls == []

    def test_the_transcript_is_never_logged(self, caplog) -> None:
        with caplog.at_level(logging.INFO):
            _run({"analysis": "align-lyrics", "transcript": "SECRETLYRICLINE"})
        assert "SECRETLYRICLINE" not in caplog.text


class TestOutputContract:
    def test_the_handle_matches_the_manifest(self) -> None:
        out, _ = _run({"analysis": "detect-music"})
        assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle")

    def test_a_lyric_handle_matches_the_manifest(self) -> None:
        out, _ = _run({"analysis": "align-lyrics", "language": "en", "transcript": "la la"})
        assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle")


def test_no_provider_sdk_in_the_handler() -> None:
    """The node reaches AudioShake only through the Models Service."""
    source = (Path(h.__file__)).read_text(encoding="utf-8")
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in (
            node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")]
        )
    }
    assert not imported & {"boto3", "botocore", "requests", "httpx", "urllib3"}
