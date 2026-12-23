"""Unit tests for the analyze-video node handler (1.0.0).

The failure modes worth pinning are the silent ones:

* the video must reach the Models Service as an ``s3://`` URI — Amazon Bedrock reads
  the object itself, and a URL minted here would expire in TwelveLabs' task queue and
  fail as a "broken video file";
* the asset's duration rides along as ``mediaDurationSec`` (Pegasus bills per video
  second), and failing to read it never fails the analysis;
* a collect run must never resubmit (it would loop forever, billing each time);
* a wrong event source parks the execution against a key nothing resumes;
* ``segment_items`` must be the exact OTIO shape ``update-asset-metadata`` writes,
  and must drop half-bounded segments rather than invent an end;
* the output surface is total, so a downstream ``{{…}}`` never sees a missing key.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from handler import EVENT_SOURCE, OUTPUT_KEYS, AnalyzeVideoConfigError, handler
from node_middleware import NodeContext, NodeInput

_MANIFEST = Path(__file__).resolve().parents[1] / "node-manifest.json"

_PEGASUS = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "twelvelabs.pegasus-1-5-v1:0",
}

_NEWS_MAPPING = {
    "label": "headline",
    "headline": "headline",
    "summary": "summary",
    "keywords": "keywords",
    "confidence": "confidence",
    "notes": "People: {people} | Locations: {locations} | Type: {story_type}",
}


class FakeModels:
    def __init__(self, response: dict[str, Any] | None = None, job: dict[str, Any] | None = None):
        self._response = response or {}
        self._job = job or {}
        self.invoke_calls: list[dict[str, Any]] = []
        self.get_job_calls: list[str] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invoke_calls.append(kwargs)
        return self._response

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls.append(job_id)
        return self._job


def _subject(uri: str | None = "s3://media/tenants/t-1/news/proxy.mp4") -> Any:
    from node_middleware.assets import ResolvedComponent, ResolvedSubject

    return ResolvedSubject(
        asset_id="asset-1",
        representation_id="rep-proxy",
        purpose="proxy/viewing",
        purpose_requested=["proxy/viewing"],
        structure="single_file",
        primary_component_id="comp-1",
        components=[ResolvedComponent(component_id="comp-1", role="primary", uri=uri)],
        _signed=True,
    )


class FakeAssets:
    def __init__(
        self,
        subject: Any = None,
        error: Exception | None = None,
        duration: Any = None,
        duration_error: Exception | None = None,
    ):
        self._subject = subject
        self._error = error
        self._duration = duration
        self._duration_error = duration_error
        self.calls: list[tuple[str, list[str]]] = []
        self.duration_calls: list[str] = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kwargs) -> Any:
        self.calls.append((asset_id, list(accepts)))
        if self._error:
            raise self._error
        return self._subject

    def get_duration_seconds(self, asset_id: str) -> Any:
        self.duration_calls.append(asset_id)
        if self._duration_error:
            raise self._duration_error
        return self._duration


def _ctx(models: FakeModels, assets: FakeAssets | None = None, **config: Any) -> NodeContext:
    base: dict[str, Any] = {
        "model": dict(_PEGASUS),
        "prompt": {"promptId": "news-segment-metadata", "range": "^1"},
        "payloadMapping": dict(_NEWS_MAPPING),
    }
    base.update(config)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="analyze-video",
        instance_id="inst-1",
        version="1.1.1",
        config=base,
        models=models,
        assets=assets,
        logger=logging.getLogger("test-analyze-video"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _run(ctx: NodeContext, data: dict[str, Any] | None = None):
    return handler.__wrapped__(ctx, NodeInput(data=data or {}))


def _finished_body() -> dict[str, Any]:
    return {
        "output": {
            "text": "",
            "segments": [
                {
                    "startSeconds": 0,
                    "endSeconds": 42.5,
                    "definitionName": "news_story",
                    "fields": {
                        "headline": "Markets open higher",
                        "summary": "Stocks rose at the open.",
                        "keywords": ["markets", "stocks"],
                        "people": ["Jane Doe"],
                        "locations": ["New York"],
                        "story_type": "markets",
                        "confidence": 0.9,
                    },
                },
                {
                    # Half-bounded: must not become a timeline row.
                    "startSeconds": 42.5,
                    "endSeconds": None,
                    "definitionName": "news_story",
                    "fields": {"headline": "Truncated"},
                },
            ],
        },
        "provider": {"id": "twelvelabs", "modelId": "pegasus1.5"},
        "usage": {"inputTokens": 0, "outputTokens": 300},
        "diagnostics": {
            "promptVersion": "1.0.0",
            "passCount": 1,
            "mode": "time_based_metadata",
            "providerTaskId": "task-1",
        },
    }


# ---------------------------------------------------------------------------
# Submit
# ---------------------------------------------------------------------------


class TestSubmit:
    def test_sends_the_proxy_as_an_s3_uri_in_video_analyze_mode(self):
        models = FakeModels({"jobId": "job-1", "status": "queued"})
        assets = FakeAssets(_subject())
        out = _run(
            _ctx(models, assets, analysisEndSec=600),
            {"asset_id": "asset-1"},
        )

        call = models.invoke_calls[0]
        assert call["mode"] == "video-analyze"
        assert call["async_"] is True
        assert call["input"]["videoS3Uri"] == "s3://media/tenants/t-1/news/proxy.mp4"
        # Never a URL minted here: Bedrock reads the object, TwelveLabs gets a presign
        # with a queue-surviving TTL.
        assert "videoUrl" not in call["input"]
        assert call["input"]["analysisEndSec"] == 600
        # Segment durations live on the segmentation prompt now.
        assert "minSegmentDurationSec" not in call["input"]
        assert call["prompt"]["promptRef"] == {
            "promptId": "news-segment-metadata",
            "range": "^1",
        }
        assert "slots" not in call["prompt"] and call["prompt"]["variables"] == {}
        assert assets.calls == [("asset-1", ["proxy/viewing"])]

        assert out.data["event_source"] == EVENT_SOURCE == "media-lake.models"
        assert out.data["job_id"] == "job-1"
        assert out.data["metadata"] == {
            "job_id": "job-1",
            "prompt_id": "news-segment-metadata",
            "prompt_ref": {"promptId": "news-segment-metadata", "range": "^1"},
            "binding": "^1",
            "asset_id": "asset-1",
            "representation_id": "rep-proxy",
        }

    def test_an_explicit_media_uri_bypasses_resolution(self):
        models = FakeModels({"jobId": "job-1"})
        assets = FakeAssets(_subject())
        _run(_ctx(models, assets, mediaUri="s3://news-test/clip.mp4"), {"asset_id": "asset-1"})
        assert assets.calls == []
        assert models.invoke_calls[0]["input"]["videoS3Uri"] == "s3://news-test/clip.mp4"

    def test_sends_the_assets_duration_so_the_call_can_be_priced(self):
        models = FakeModels({"jobId": "job-1"})
        assets = FakeAssets(_subject(), duration=1432.56)
        _run(_ctx(models, assets), {"asset_id": "asset-1"})
        assert models.invoke_calls[0]["input"]["mediaDurationSec"] == 1432.56
        assert assets.duration_calls == ["asset-1"]

    def test_a_failed_duration_read_is_logged_and_never_fails_the_analysis(self, caplog):
        models = FakeModels({"jobId": "job-1"})
        assets = FakeAssets(_subject(), duration_error=RuntimeError("Asset lookup failed (503)"))
        with caplog.at_level(logging.WARNING, logger="test-analyze-video"):
            out = _run(_ctx(models, assets), {"asset_id": "asset-1"})
        assert "mediaDurationSec" not in models.invoke_calls[0]["input"]
        assert out.data["job_id"] == "job-1"
        assert any("asset duration" in record.getMessage() for record in caplog.records)

    def test_an_unknown_duration_is_omitted_not_sent_as_zero(self):
        models = FakeModels({"jobId": "job-1"})
        _run(_ctx(models, FakeAssets(_subject(), duration=None)), {"asset_id": "asset-1"})
        assert "mediaDurationSec" not in models.invoke_calls[0]["input"]

    def test_an_explicit_media_uri_is_not_priced_with_the_assets_duration(self):
        models = FakeModels({"jobId": "job-1"})
        assets = FakeAssets(_subject(), duration=1432.56)
        _run(_ctx(models, assets, mediaUri="s3://news-test/clip.mp4"), {"asset_id": "asset-1"})
        assert "mediaDurationSec" not in models.invoke_calls[0]["input"]
        assert assets.duration_calls == []

    def test_defaults_the_prompt_binding_to_the_current_major(self):
        models = FakeModels({"jobId": "job-1"})
        _run(
            _ctx(models, FakeAssets(_subject()), prompt={"promptId": "news-segment-metadata"}),
            {"asset_id": "asset-1"},
        )
        assert models.invoke_calls[0]["prompt"]["promptRef"]["range"] == "^1"

    def test_refuses_a_presigned_url_as_media_uri(self):
        with pytest.raises(AnalyzeVideoConfigError, match="s3://"):
            _run(_ctx(FakeModels(), FakeAssets(), mediaUri="https://x/y.mp4"), {"asset_id": "a"})

    def test_resolves_the_asset_id_from_a_trigger_detail(self):
        models = FakeModels({"jobId": "job-1"})
        assets = FakeAssets(_subject())
        _run(_ctx(models, assets), {"detail": {"asset_id": "asset-9"}})
        assert assets.calls[0][0] == "asset-9"

    def test_skips_with_a_reason_when_asked_to(self):
        from node_middleware.assets import SubjectUnresolvedError

        assets = FakeAssets(
            error=SubjectUnresolvedError("no proxy yet", asset_id="a", accepts=["proxy/viewing"])
        )
        out = _run(_ctx(FakeModels(), assets, failOnMissing=False), {"asset_id": "a"})
        assert out.data["status"] == "skipped"
        assert "SubjectUnresolvedError" in out.data["skipped_reason"]
        assert set(OUTPUT_KEYS) <= set(out.data)

    def test_a_skip_still_keys_every_configured_definition(self):
        """A skipped run must not break the lane writers that address each definition."""
        from node_middleware.assets import SubjectUnresolvedError

        assets = FakeAssets(
            error=SubjectUnresolvedError("no proxy yet", asset_id="a", accepts=["proxy/viewing"])
        )
        out = _run(
            _ctx(
                FakeModels(),
                assets,
                failOnMissing=False,
                payloadMappingByDefinition={"news_story": {}, "interview": {}},
                labelFieldByDefinition={"speaker_turn": "speaker_name"},
            ),
            {"asset_id": "a"},
        )
        assert out.data["segment_items_by_definition"] == {
            "news_story": [],
            "interview": [],
            "speaker_turn": [],
        }

    def test_fails_by_default_when_the_video_cannot_be_resolved(self):
        from node_middleware.assets import SubjectUnresolvedError

        assets = FakeAssets(
            error=SubjectUnresolvedError("no proxy yet", asset_id="a", accepts=["proxy/viewing"])
        )
        with pytest.raises(AnalyzeVideoConfigError, match="cannot analyze"):
            _run(_ctx(FakeModels(), assets), {"asset_id": "a"})


# ---------------------------------------------------------------------------
# Collect
# ---------------------------------------------------------------------------


class TestTranscriptMethod:
    """``timeSource: transcript_cues``: same definitions, a text model, no video."""

    _TEXT_MODEL = {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "claude"}

    def test_submits_the_prompt_to_the_text_model_without_a_video(self):
        models = FakeModels({"jobId": "job-t", "status": "queued"})
        assets = FakeAssets(_subject())
        out = _run(
            _ctx(
                models,
                assets,
                model=self._TEXT_MODEL,
                timeSource="transcript_cues",
                variables={"transcript": "{{nodes.load_transcript.output.transcript}}"},
                temperature=0,
                maxTokens=64000,
            ),
            {
                "asset_id": "asset-1",
                "nodes": {"load_transcript": {"output": {"transcript": "[cues]"}}},
            },
        )
        call = models.invoke_calls[0]
        assert "mode" not in call
        assert call["input"] == {"temperature": 0, "maxTokens": 64000}
        assert call["prompt"]["variables"] == {"transcript": "[cues]"}
        assert call["model"] == self._TEXT_MODEL
        # No video is resolved or sent: the transcript is the evidence.
        assert assets.calls == []
        assert out.data["job_id"] == "job-t"
        assert out.data["metadata"]["representation_id"] is None
        assert out.data["metadata"]["asset_id"] == "asset-1"

    def test_the_collected_answer_has_the_same_shape_as_pegasus(self):
        body = {
            "output": {
                "segments": [
                    {
                        "definitionName": "news_story",
                        "startSeconds": 5.0,
                        "endSeconds": 90.5,
                        "fields": {"headline": "Floods", "summary": "s"},
                    }
                ]
            },
            "usage": {"inputTokens": 10, "outputTokens": 5},
            "provider": {"id": "bedrock", "modelId": "claude"},
            "diagnostics": {},
        }
        models = FakeModels(job={"status": "COMPLETED", "result": body})
        out = _run(
            _ctx(models, model=self._TEXT_MODEL, timeSource="transcript_cues"),
            {
                "job_handle": {
                    "event_source": EVENT_SOURCE,
                    "job_id": "job-t",
                    "metadata": {"job_id": "job-t", "prompt_id": "p", "asset_id": "asset-1"},
                }
            },
        )
        assert models.invoke_calls == []
        assert out.data["segment_count"] == 1
        assert out.data["segments"][0]["definition"] == "news_story"
        assert out.data["segments"][0]["start_ms"] == 5000
        assert out.data["segment_items"][0]["payload"]["headline"] == "Floods"

    def test_refuses_an_unknown_time_source(self):
        with pytest.raises(AnalyzeVideoConfigError, match="timeSource"):
            _run(_ctx(FakeModels(), timeSource="cues"), {"asset_id": "asset-1"})


class TestCollect:
    def _handle(self) -> dict[str, Any]:
        return {
            "job_handle": {
                "event_source": EVENT_SOURCE,
                "job_id": "job-1",
                "metadata": {
                    "job_id": "job-1",
                    "prompt_id": "news-segment-metadata",
                    "asset_id": "asset-1",
                    "representation_id": "rep-proxy",
                },
            }
        }

    def test_reads_the_job_and_never_resubmits(self):
        models = FakeModels(job={"status": "COMPLETED", "result": _finished_body()})
        out = _run(_ctx(models, FakeAssets(_subject())), self._handle())
        assert models.invoke_calls == []
        assert models.get_job_calls == ["job-1"]
        assert out.data["asset_id"] == "asset-1"
        assert out.data["segment_count"] == 2
        assert out.data["segments"][0]["start_ms"] == 0
        assert out.data["segments"][0]["end_ms"] == 42500
        assert out.data["prompt_diagnostics"]["providerTaskId"] == "task-1"
        assert set(OUTPUT_KEYS) <= set(out.data)

    def test_a_job_with_no_status_is_not_read_as_finished(self):
        """1.1.1: 1.1.0 shaped a status-less job record as a finished analysis."""
        models = FakeModels(job={"result": _finished_body()})
        with pytest.raises(RuntimeError, match="not finished"):
            _run(_ctx(models, FakeAssets(_subject())), self._handle())

    def test_a_cancelled_job_names_its_reason(self):
        models = FakeModels(
            job={"status": "cancelled", "error": {"code": "JOB_TIMEOUT", "message": "lost"}}
        )
        with pytest.raises(RuntimeError, match="finished as 'cancelled'.*JOB_TIMEOUT: lost"):
            _run(_ctx(models, FakeAssets(_subject())), self._handle())

    def test_builds_otio_lane_rows_and_drops_half_bounded_segments(self):
        models = FakeModels(job={"status": "completed", "result": _finished_body()})
        items = _run(_ctx(models), self._handle()).data["segment_items"]
        assert items == [
            {
                "timeRange": {
                    "start_time": {"value": 0.0, "rate": 1},
                    "duration": {"value": 42.5, "rate": 1},
                },
                "payload": {
                    "label": "Markets open higher",
                    "headline": "Markets open higher",
                    "summary": "Stocks rose at the open.",
                    # Raw copy keeps the list a list.
                    "keywords": ["markets", "stocks"],
                    "confidence": 0.9,
                    "notes": "People: Jane Doe | Locations: New York | Type: markets",
                },
            }
        ]

    def test_empty_mapping_copies_fields_and_derives_the_label(self):
        models = FakeModels(job={"status": "completed", "result": _finished_body()})
        items = _run(_ctx(models, payloadMapping={}), self._handle()).data["segment_items"]
        assert items[0]["payload"]["label"] == "Markets open higher"
        assert items[0]["payload"]["people"] == ["Jane Doe"]

    def test_groups_rows_per_definition_with_each_definitions_own_mapping(self):
        """A multi-definition prompt describes independent timelines; each gets its lane rows."""
        body = _finished_body()
        body["output"]["segments"].append(
            {
                "startSeconds": 10,
                "endSeconds": 20,
                "definitionName": "speaker_turn",
                "fields": {"speaker_name": "Jane Doe", "speaker_role": "anchor", "key_quote": ""},
            }
        )
        models = FakeModels(job={"status": "completed", "result": body})
        out = _run(
            _ctx(
                models,
                payloadMappingByDefinition={
                    "speaker_turn": {
                        "speaker": "speaker_name",
                        "role": "speaker_role",
                        "keyQuote": "key_quote",
                    }
                },
                labelFieldByDefinition={"speaker_turn": "speaker_name"},
            ),
            self._handle(),
        ).data
        by_def = out["segment_items_by_definition"]
        assert set(by_def) == {"news_story", "speaker_turn"}
        # A definition without its own mapping falls back to payloadMapping, and the
        # half-bounded row is still dropped.
        assert len(by_def["news_story"]) == 1
        assert by_def["news_story"][0]["payload"]["headline"] == "Markets open higher"
        # Its own mapping and label; the empty quote is dropped, not written as "".
        assert by_def["speaker_turn"][0]["payload"] == {
            "speaker": "Jane Doe",
            "role": "anchor",
            "label": "Jane Doe",
        }
        # The flat list keeps every definition's rows, unchanged.
        assert len(out["segment_items"]) == 2

    def test_a_configured_definition_with_no_segments_is_an_empty_list_not_absent(self):
        """No interviews in the programme is a legitimate result, not a broken path.

        ``update-asset-metadata`` raises on an ``itemsSourcePath`` that does not resolve
        and skips on an empty list (``skipIfEmpty``), so the key has to exist.
        """
        models = FakeModels(job={"status": "completed", "result": _finished_body()})
        out = _run(
            _ctx(
                models,
                payloadMappingByDefinition={
                    "news_story": {"headline": "headline"},
                    "interview": {"headline": "headline"},
                    "speaker_turn": {"speaker": "speaker_name"},
                },
            ),
            self._handle(),
        ).data
        by_def = out["segment_items_by_definition"]
        assert by_def["interview"] == []
        assert by_def["speaker_turn"] == []
        assert len(by_def["news_story"]) == 1

    def test_a_segment_answer_cut_off_at_max_tokens_fails_instead_of_writing_nothing(self):
        body = {
            "output": {"text": '{"news_story": [{"start_time": 0, "end_ti', "segments": []},
            "diagnostics": {"mode": "time_based_metadata", "finishReason": "length"},
        }
        models = FakeModels(job={"status": "completed", "result": body})
        with pytest.raises(RuntimeError, match="output-token limit"):
            _run(_ctx(models), self._handle())

    def test_a_truncated_general_answer_is_still_returned(self):
        """Prose cut short is still prose; only the segment list is unusable when cut."""
        body = {
            "output": {"text": "The anchor introduces", "segments": []},
            "diagnostics": {"mode": "general", "finishReason": "length"},
        }
        models = FakeModels(job={"status": "completed", "result": body})
        out = _run(_ctx(models), self._handle()).data
        assert out["text"] == "The anchor introduces"
        assert out["segment_count"] == 0

    def test_with_no_mapping_fields_copy_under_their_own_names_minus_empties(self):
        """Schema-bound prompts name their fields after the lane's, so no mapping is needed."""
        body = _finished_body()
        body["output"]["segments"] = [
            {
                "startSeconds": 0,
                "endSeconds": 5,
                "definitionName": "news_story",
                "fields": {
                    "headline": "Rates hold",
                    "storyType": "report",
                    "keyQuote": "",
                    "people": [],
                },
            }
        ]
        models = FakeModels(job={"status": "completed", "result": body})
        out = _run(
            _ctx(models, payloadMapping={}, labelFieldByDefinition={"news_story": "headline"}),
            self._handle(),
        ).data
        [row] = out["segment_items_by_definition"]["news_story"]
        assert row["payload"] == {
            "headline": "Rates hold",
            "storyType": "report",
            "label": "Rates hold",
        }

    def test_a_failed_job_fails_loudly_with_its_reason(self):
        models = FakeModels(
            job={
                "status": "FAILED",
                "error": {"code": "PEGASUS_TASK_FAILED", "message": "max_tokens"},
            }
        )
        with pytest.raises(RuntimeError, match="PEGASUS_TASK_FAILED"):
            _run(_ctx(models), self._handle())

    def test_ignores_another_producers_handle(self):
        # A MediaConvert handle reaching this node is miswiring; treating it as ours
        # would send a foreign job id to /models/jobs.
        models = FakeModels({"jobId": "job-2"})
        _run(
            _ctx(models, FakeAssets(_subject())),
            {"asset_id": "a", "job_handle": {"event_source": "aws.mediaconvert", "job_id": "mc-1"}},
        )
        assert models.get_job_calls == []
        assert len(models.invoke_calls) == 1


class TestInline:
    def test_an_inline_answer_is_shaped_like_a_collected_one(self):
        models = FakeModels(_finished_body())
        out = _run(
            _ctx(models, FakeAssets(_subject()), **{"async": False}), {"asset_id": "asset-1"}
        )
        assert models.invoke_calls[0]["async_"] is False
        assert out.data["async"] is False
        assert out.data["segment_count"] == 2


class TestContract:
    def test_manifest_declares_the_handles_the_template_wires(self):
        manifest = json.loads(_MANIFEST.read_text())
        outputs = {o["name"] for o in manifest["connections"]["outputs"]}
        assert {"analysis", "job_handle", "failure"} <= outputs
        params = {p["name"]: p for p in manifest["parameters"]}
        assert params["async"]["default"] is True
        # Pegasus 1.5 on Amazon Bedrock by default: IAM, no TwelveLabs key to onboard.
        assert params["model"]["default"] == {
            "kind": "providerModel",
            "providerId": "bedrock",
            "providerModelId": "twelvelabs.pegasus-1-5-v1:0",
        }

    def test_no_provider_sdk_in_the_handler(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
        imported = {
            (node.module or "").split(".")[0]
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ImportFrom)
        } | {
            alias.name.split(".")[0]
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        assert not imported & {"boto3", "twelvelabs", "requests", "httpx"}


class TestDeclaredOutputs:
    """Every handle that declares an output_schema is held to what the handler returns."""

    def test_the_collected_analysis_matches_its_declared_shape(self):
        from medialake_node_core.output_contract import assert_output_matches_manifest

        manifest = json.loads(_MANIFEST.read_text())
        models = FakeModels(job={"status": "COMPLETED", "result": _finished_body()})
        out = _run(_ctx(models, FakeAssets(_subject())), TestCollect._handle(None))
        assert_output_matches_manifest(
            out.data,
            manifest,
            handle="analysis",
            label="collect",
            # Diagnostics are copied only when the provider reports them
            # (_prompt_diagnostics); this fake job reports no finish reason.
            absent_ok=("prompt_diagnostics.finishReason",),
        )

    def test_the_inline_analysis_matches_its_declared_shape(self):
        from medialake_node_core.output_contract import assert_output_matches_manifest

        manifest = json.loads(_MANIFEST.read_text())
        models = FakeModels(_finished_body())
        out = _run(
            _ctx(models, FakeAssets(_subject()), **{"async": False}), {"asset_id": "asset-1"}
        )
        assert_output_matches_manifest(
            out.data,
            manifest,
            handle="analysis",
            label="inline",
            # Diagnostics are copied only when the provider reports them
            # (_prompt_diagnostics); this fake job reports no finish reason.
            absent_ok=("prompt_diagnostics.finishReason",),
        )

    def test_the_submitted_job_handle_matches_its_declared_shape(self):
        from medialake_node_core.output_contract import assert_output_matches_manifest

        manifest = json.loads(_MANIFEST.read_text())
        models = FakeModels({"jobId": "job-1", "status": "queued"})
        out = _run(_ctx(models, FakeAssets(_subject())), {"asset_id": "asset-1"})
        assert_output_matches_manifest(out.data, manifest, handle="job_handle", label="submit")


# ---------------------------------------------------------------------------
# 1.2.0: parts, windows, merging, halving
# ---------------------------------------------------------------------------

import handler as h  # noqa: E402


class MultiModels:
    """Queues a job per invoke (ids j0, j1, ...) and answers get_job from a script."""

    def __init__(self, jobs: dict[str, dict[str, Any]] | None = None):
        self.jobs = jobs or {}
        self.invoke_calls: list[dict[str, Any]] = []
        self.caller_context: dict[str, Any] = {"execution_id": "exec-1", "instance_id": "inst-1"}
        self._call_index = 0
        self.keys: list[Any] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invoke_calls.append(kwargs)
        self.keys.append((self.caller_context.get("chunk_index"), self._call_index))
        job_id = f"j{len(self.invoke_calls) - 1}"
        return {"jobId": job_id, "status": "queued", "statusUrl": f"/v1/models/jobs/{job_id}"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self.jobs.get(job_id, {"status": "processing"})


def _seg(definition: str, start: float, end: float, title: str) -> dict[str, Any]:
    return {
        "definitionName": definition,
        "startSeconds": start,
        "endSeconds": end,
        "fields": {"title": title},
    }


def _done(*segments: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "succeeded",
        "result": {
            "output": {"text": "", "segments": list(segments)},
            "usage": {"outputTokens": 10},
            "provider": {"id": "bedrock"},
        },
    }


_PARTS = [
    {
        "uri": "s3://d/p0.mp4",
        "offsetSec": 0.0,
        "durationSec": 3790.0,
        "keepFromSec": 0.0,
        "keepToSec": 3762.5,
    },
    {
        "uri": "s3://d/p1.mp4",
        "offsetSec": 3700.0,
        "durationSec": 3825.0,
        "keepFromSec": 3762.5,
        "keepToSec": 7525.0,
    },
]


class TestPlanning:
    def test_one_pass_per_part_without_a_window(self):
        passes = h.plan_passes(_PARTS, window=None, overlap=30)
        assert [(p["uri"], p["startSec"], p["endSec"]) for p in passes] == [
            ("s3://d/p0.mp4", None, None),
            ("s3://d/p1.mp4", None, None),
        ]

    def test_windows_split_a_part_and_keep_their_own_span(self):
        part = [
            {
                "uri": "s3://d/a.mp4",
                "offsetSec": 0.0,
                "durationSec": 3300.0,
                "keepFromSec": 0.0,
                "keepToSec": 3300.0,
            }
        ]
        passes = h.plan_passes(part, window=1800, overlap=30)
        assert [(p["startSec"], p["endSec"], p["keepFromSec"], p["keepToSec"]) for p in passes] == [
            (None, 1650.0, 0.0, 1650.0),
            (1620.0, None, 1650.0, 3300.0),
        ]

    def test_halving_splits_the_window_and_its_kept_span(self):
        p = h.plan_passes(_PARTS[:1], window=None, overlap=30)[0]
        first, second = h.halve_pass(p, 30)
        assert (first["startSec"], first["endSec"], first["keepToSec"]) == (None, 1895.0, 1895.0)
        assert (second["startSec"], second["endSec"], second["keepFromSec"]) == (
            1865.0,
            None,
            1895.0,
        )
        assert first["halvings"] == second["halvings"] == 1


class TestMerge:
    def test_segments_move_onto_the_source_timeline_and_overlaps_are_kept_once(self):
        p0, p1 = h.plan_passes(_PARTS, window=None, overlap=30)
        merged = h.merge_pass_results(
            [
                (
                    p0,
                    _done(
                        _seg("live_song", 3700.0, 3780.0, "A"),
                        _seg("live_song", 3740.0, 3790.0, "B"),
                    )["result"],
                ),
                # Part 1 starts at 3700 on the source: 0-80 s here is song A again (dropped),
                # 40-90 s is song B, whose start (3740) is in part 0's span (dropped too).
                (
                    p1,
                    _done(
                        _seg("live_song", 0.0, 80.0, "A"),
                        _seg("live_song", 40.0, 90.0, "B"),
                        _seg("live_song", 100.0, 300.0, "C"),
                    )["result"],
                ),
            ]
        )
        titles = [(s["fields"]["title"], s["startSeconds"]) for s in merged["output"]["segments"]]
        assert titles == [("A", 3700.0), ("B", 3740.0), ("C", 3800.0)]
        assert merged["usage"] == {"outputTokens": 20}
        assert merged["diagnostics"]["analysisPasses"] == 2


class TestPassesEndToEnd:
    def _submit(self, models, **config):
        return _run(_ctx(models, FakeAssets(), parts=_PARTS, **config))

    def test_every_part_is_submitted_at_once_and_the_wait_follows_the_longest(self):
        models = MultiModels()
        out = self._submit(models).data
        assert [c["input"]["videoS3Uri"] for c in models.invoke_calls] == [
            "s3://d/p0.mp4",
            "s3://d/p1.mp4",
        ]
        assert all(c["input"]["mediaDurationSec"] for c in models.invoke_calls)
        assert "analysisStartSec" not in models.invoke_calls[0]["input"]
        assert out["event_source"] == EVENT_SOURCE
        assert out["job_id"] == "j1"  # p1 (3825 s) is the longest pass
        assert [p["job_id"] for p in out["metadata"]["passes"]] == ["j0", "j1"]

    def test_collect_merges_every_pass(self):
        models = MultiModels()
        handle = self._submit(models).data
        models.jobs = {
            "j0": _done(_seg("live_song", 10.0, 200.0, "A")),
            "j1": _done(_seg("live_song", 100.0, 300.0, "C")),
        }
        out = _run(_ctx(models, FakeAssets(), parts=_PARTS), {"job_handle": handle}).data
        assert out["status"] == "completed"
        assert [(s["startSeconds"], s["fields"]["title"]) for s in out["segments"]] == [
            (10.0, "A"),
            (3800.0, "C"),
        ]
        assert [r["timeRange"]["start_time"]["value"] for r in out["segment_items"]] == [
            10.0,
            3800.0,
        ]

    def test_collect_hands_back_to_step_functions_while_a_pass_runs(self, monkeypatch):
        monkeypatch.setattr(h.time, "sleep", lambda s: None)
        models = MultiModels()
        handle = self._submit(models).data
        models.jobs = {"j0": _done()}
        with pytest.raises(h.NodeThrottledError, match="1 of 2 Pegasus passes still running"):
            _run(
                _ctx(models, FakeAssets(), parts=_PARTS, collectPollSeconds=1),
                {"job_handle": handle},
            )

    def test_an_unprocessable_pass_is_rerun_as_two_halves_idempotently(self, monkeypatch):
        monkeypatch.setattr(h.time, "sleep", lambda s: None)
        models = MultiModels()
        handle = self._submit(models).data
        unprocessable = {
            "status": "failed",
            "error": {
                "code": "PEGASUS_MEDIA_TOO_LONG",
                "message": "Bedrock said: Unprocessable video, please check",
            },
        }
        models.jobs = {
            "j0": unprocessable,
            "j1": _done(),
            "j2": _done(_seg("s", 5.0, 9.0, "X")),
            "j3": _done(),
        }
        out = _run(_ctx(models, FakeAssets(), parts=_PARTS), {"job_handle": handle}).data
        halves = models.invoke_calls[2:]
        assert [
            (c["input"].get("analysisStartSec"), c["input"].get("analysisEndSec")) for c in halves
        ] == [(None, 1895.0), (1865.0, None)]
        # Keyed on the half itself, so a retried collect gets the same jobs back.
        assert models.keys[2][0] == "s3://d/p0.mp4|None|1895.0" and models.keys[2][1] == 0
        assert models.caller_context.get("chunk_index") is None
        assert [s["fields"]["title"] for s in out["segments"]] == ["X"]

    def test_any_other_failure_fails_the_step(self):
        models = MultiModels()
        handle = self._submit(models).data
        models.jobs = {
            "j0": {
                "status": "failed",
                "error": {"code": "PEGASUS_ACCESS_DENIED", "message": "denied"},
            },
            "j1": _done(),
        }
        with pytest.raises(RuntimeError, match="PEGASUS_ACCESS_DENIED"):
            _run(_ctx(models, FakeAssets(), parts=_PARTS), {"job_handle": handle})

    def test_a_single_short_part_runs_as_one_ordinary_pass(self):
        models = FakeModels(
            response={"jobId": "job-1", "status": "queued", "statusUrl": "/v1/models/jobs/job-1"}
        )
        part = [{"uri": "s3://d/a.mp4", "offsetSec": 0.0, "durationSec": 600.0}]
        out = _run(_ctx(models, FakeAssets(), parts=part)).data
        assert models.invoke_calls[0]["input"]["videoS3Uri"] == "s3://d/a.mp4"
        assert "passes" not in out["metadata"]

    def test_windows_on_the_asset_proxy_use_its_recorded_duration(self):
        models = MultiModels()
        assets = FakeAssets(subject=_subject("s3://media/p.mp4"), duration=3300.0)
        out = _run(_ctx(models, assets, windowSeconds=1800, assetId="asset-1")).data
        assert [
            (c["input"].get("analysisStartSec"), c["input"].get("analysisEndSec"))
            for c in models.invoke_calls
        ] == [(None, 1650.0), (1620.0, None)]
        assert len(out["metadata"]["passes"]) == 2
