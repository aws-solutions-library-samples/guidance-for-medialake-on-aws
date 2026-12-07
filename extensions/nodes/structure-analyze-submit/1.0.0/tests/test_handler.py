"""Unit tests for the structure-analyze-submit node.

What matters here:

* **The stems manifest reaches the request.** Without it All-In-One runs HTDemucs itself,
  roughly doubling the job's GPU cost — and still returning a correct-looking answer. The
  absence is therefore both forwarded-when-present and LOGGED-when-absent, because a silent
  omission is indistinguishable from working.
* **Regions come from upstream, not from invention.** The serving container pairs the
  request's regions with the manifest's by index and refuses to reuse a span that does not
  match, so a region list derived independently degrades to a full re-separation.
* **The handle is FLAT.** `wait-for-async-job` reads `event_source` / `job_id` at the top of
  `data`; nesting them under `job_handle` makes it read None for both and fail while this
  output looks correct in isolation. That cost a debugging cycle on the separation node.
* **Self-skip on no music** is the cost gate for speech-only content, and it emits the same
  keys as the success path so a downstream reader sees one shape.

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

AUDIO = "s3://derived/tenant/default/assets/a-1/representations/rep-1/v1/normalized.wav"
STEMS = "s3://pipeline/audio-models/demucs-htdemucs/async-output/results/job-1/result.json"


class _FakeModels:
    def __init__(self, response: dict | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response = (
            response if response is not None else {"jobId": "job-2", "status": "queued"}
        )

    def invoke(self, model: str, model_input: dict, **kwargs: Any) -> dict:
        self.calls.append({"model": model, "input": model_input, **kwargs})
        return self._response


def _ctx(config: dict | None = None, models: _FakeModels | None = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="structure-analyze-submit",
        instance_id="n_struct0001",
        version="1.0.0",
        config=config or {},
        models=models or _FakeModels(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _collect_output(**overrides: Any) -> dict[str, Any]:
    """What separation-collect emits, which is this node's normal input."""
    data = {
        "asset_id": "a-1",
        "audio_uri": AUDIO,
        "stems_manifest_uri": STEMS,
        "regions": [{"startMs": 0, "endMs": 30000}, {"startMs": 45000, "endMs": 75000}],
    }
    data.update(overrides)
    return data


def _run(config: dict | None = None, data: dict | None = None, models: _FakeModels | None = None):
    models = models or _FakeModels()
    ctx = _ctx(config, models)
    out = h.handler.__wrapped__(
        ctx, NodeInput(data=data if data is not None else _collect_output())
    )
    return out, models


class TestStemReuse:
    def test_the_manifest_uri_is_forwarded_to_the_model(self) -> None:
        _, models = _run()
        assert models.calls[0]["input"]["stemsManifestUri"] == STEMS

    def test_the_mode_is_audio_structure_and_the_call_is_async(self) -> None:
        _, models = _run()
        assert models.calls[0]["mode"] == "audio-structure"
        assert models.calls[0]["async_"] is True

    def test_an_explicit_config_uri_wins_over_the_upstream_one(self) -> None:
        other = "s3://pipeline/other/result.json"
        _, models = _run({"stemsManifestUri": other})
        assert models.calls[0]["input"]["stemsManifestUri"] == other

    def test_an_unresolved_template_is_treated_as_absent(self) -> None:
        # Forwarding the literal would have the serving container GetObject a key named
        # "{{nodes...}}", failing as an S3 error rather than as the config mistake it is.
        _, models = _run(
            {"stemsManifestUri": "{{nodes.separation_collect.output.stems_manifest_uri}}"},
            data=_collect_output(stems_manifest_uri=None),
        )
        assert "stemsManifestUri" not in models.calls[0]["input"]

    def test_a_non_s3_config_uri_is_refused(self) -> None:
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            _run({"stemsManifestUri": "/local/path.json"})

    def test_no_manifest_still_submits_but_says_so(self, caplog) -> None:
        # Absent is legal — structure works by separating for itself — but it is the
        # expensive path, so it must not pass in silence.
        with caplog.at_level(logging.WARNING):
            out, models = _run(data=_collect_output(stems_manifest_uri=None))
        assert "stemsManifestUri" not in models.calls[0]["input"]
        assert out.data["job_id"] == "job-2"
        assert any("STRUCTURE_WITHOUT_STEM_REUSE" in r.getMessage() for r in caplog.records)

    def test_reuse_is_recorded_on_the_output(self) -> None:
        out, _ = _run()
        assert out.data["metadata"]["reusesStems"] is True
        assert out.data["stems_manifest_uri"] == STEMS


class TestRegions:
    def test_regions_are_carried_through_from_upstream(self) -> None:
        _, models = _run()
        assert models.calls[0]["input"]["regions"] == [
            {"startMs": 0, "endMs": 30000},
            {"startMs": 45000, "endMs": 75000},
        ]

    def test_the_separations_regions_win_over_the_detectors(self) -> None:
        # The container refuses to reuse stems for a span that does not match the
        # manifest's, so regions that agree with the separation are worth more than
        # regions freshly derived from the detector.
        data = _collect_output(music_segments=[{"startMs": 1, "endMs": 2}])
        _, models = _run(data=data)
        assert models.calls[0]["input"]["regions"][0] == {"startMs": 0, "endMs": 30000}

    def test_the_detectors_segments_are_used_when_no_regions_were_echoed(self) -> None:
        data = _collect_output(regions=None, music_segments=[{"startMs": 10, "endMs": 20}])
        _, models = _run(data=data)
        assert models.calls[0]["input"]["regions"] == [{"startMs": 10, "endMs": 20}]

    def test_no_regions_means_the_whole_file_and_the_key_is_omitted(self) -> None:
        # Omitted rather than an empty list: the container treats absent regions as one
        # whole-file region, and an explicit [] would be an odd way to say the same thing.
        _, models = _run(data=_collect_output(regions=[]))
        assert "regions" not in models.calls[0]["input"]

    @pytest.mark.parametrize(
        "bad",
        [
            [{"startMs": 0}],
            [{"endMs": 100}],
            [{"startMs": 100, "endMs": 100}],
            [{"startMs": 100, "endMs": 50}],
            [{"startMs": -1, "endMs": 50}],
            ["not-a-region"],
        ],
    )
    def test_malformed_regions_are_dropped_rather_than_failing_the_job(self, bad) -> None:
        # A region list is a cost hint. Refusing the whole analysis over one bad span
        # trades a cheap job for no job.
        _, models = _run(data=_collect_output(regions=bad, music_segments=None))
        assert "regions" not in models.calls[0]["input"]


class TestHandleShape:
    def test_event_source_and_job_id_are_flat_on_data(self) -> None:
        # wait-for-async-job reads these at the TOP of data. Nesting them under a
        # job_handle key makes it read None for both and fail.
        out, _ = _run()
        assert out.data["event_source"] == h.MODELS_EVENT_SOURCE
        assert out.data["job_id"] == "job-2"
        assert "job_handle" not in out.data

    def test_a_response_without_a_job_id_is_a_hard_error(self) -> None:
        # Nothing can wait on it, so failing here beats a pipeline that hangs.
        models = _FakeModels({"status": "queued"})
        with pytest.raises(RuntimeError, match="without returning a"):
            _run(models=models)


class TestSelfSkip:
    def test_no_music_skips_without_submitting(self) -> None:
        out, models = _run(data=_collect_output(has_music=False))
        assert out.status == "skipped"
        assert models.calls == []

    def test_the_skip_emits_the_same_keys_as_the_success_path(self) -> None:
        # A downstream reader should see one shape either way, null rather than absent.
        out, _ = _run(data=_collect_output(has_music=False))
        assert out.data["event_source"] is None
        assert out.data["job_id"] is None
        assert out.data["regions"] == []
        assert out.data["skipped"]["reason"] == "no_music_detected"

    def test_require_music_false_submits_anyway(self) -> None:
        # There is no music detector yet (B1), so every asset reports has_music absent or
        # false; the pipeline runs with requireMusic disabled until it exists.
        out, models = _run({"requireMusic": False}, data=_collect_output(has_music=False))
        assert out.data["job_id"] == "job-2"
        assert len(models.calls) == 1

    def test_music_present_submits(self) -> None:
        out, _ = _run(data=_collect_output(has_music=True))
        assert out.data["job_id"] == "job-2"


class TestResolution:
    def test_the_alias_is_the_default_not_a_provider_model_id(self) -> None:
        # An alias so re-pinning the model is a catalog change, not a pipeline edit.
        _, models = _run()
        assert models.calls[0]["model"] == "audio-structure-default"

    def test_a_configured_model_overrides_the_default(self) -> None:
        _, models = _run({"model": "audio-structure-experimental"})
        assert models.calls[0]["model"] == "audio-structure-experimental"

    def test_the_audio_uri_prefers_the_one_separation_used(self) -> None:
        # Structure must analyse the SAME master separation separated, or the reused stems
        # belong to different audio.
        data = _collect_output(normalized={"uri": "s3://derived/other.wav"})
        _, models = _run(data=data)
        assert models.calls[0]["input"]["audioUri"] == AUDIO

    def test_it_falls_back_to_the_normalized_component(self) -> None:
        data = _collect_output(audio_uri=None, normalized={"uri": "s3://derived/norm.wav"})
        _, models = _run(data=data)
        assert models.calls[0]["input"]["audioUri"] == "s3://derived/norm.wav"

    def test_an_unresolvable_audio_uri_is_refused(self) -> None:
        with pytest.raises(ValueError, match="Could not resolve the audio URI"):
            _run(data={"asset_id": "a-1"})

    def test_a_non_s3_configured_audio_uri_is_refused(self) -> None:
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            _run({"audioUri": "/local/file.wav"})

    def test_a_missing_asset_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="asset_id"):
            _run(data={"audio_uri": AUDIO})

    def test_an_unresolved_asset_id_template_is_refused(self) -> None:
        # Submitting with a literal "{{nodes...}}" asset id would attach results to nothing.
        with pytest.raises(ValueError, match="asset_id"):
            _run({"assetId": "{{nodes.x.output.asset_id}}"}, data={"audio_uri": AUDIO})
