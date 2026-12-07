"""Unit tests for the structure-collect node.

What matters here:

* **Beats are referenced, never inlined.** A three-minute track is ~360 beats; a two-hour
  asset with an hour of music is tens of thousands. Step Functions state caps at 256 KB and
  the segments route at 1,000 items per call, so inlining the grid works on one clip and
  fails on the content this feature exists for. The output must carry a URI.
* **Section times are NOT rebased here.** The serving container already converted every
  section to asset time, because it is the only place that knows how each region was
  cropped. Adding the offset again would double it — and the result would still look
  plausible.
* **A failed job is loud.** Emitting empty lists would publish an empty lane over a good
  one and read downstream as "this track has no structure".
* **Unrecognised labels are kept, flagged.** Dropping them leaves gaps in a lane that read
  as "nothing happens here".

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

RESULT_URI = "s3://pipeline/audio-models/allin1-structure/async-output/results/j-1/result.json"

MANIFEST = {
    "schema": "music.structure-result.v1",
    "model": "allin1-structure",
    "sampleRate": 44100,
    "provenance": {
        "modelId": "allin1-structure",
        "modelVersion": "1.1.0",
        "ensemble": "harmonix-all",
        "stemsReused": 2,
        "regionsAnalyzed": 2,
    },
    "regions": [
        {
            "startMs": 0,
            "endMs": 30000,
            "bpm": 118,
            "sections": [
                {"startMs": 0, "endMs": 10000, "label": "intro"},
                {"startMs": 10000, "endMs": 30000, "label": "chorus"},
            ],
            "beats": [0.5, 1.0, 1.5],
            "downbeats": [0.5],
        },
        {
            "startMs": 45000,
            "endMs": 75000,
            "bpm": 120,
            # Already asset-relative: the container rebased these by the region offset.
            "sections": [{"startMs": 45000, "endMs": 75000, "label": "verse"}],
            "beats": [45.5, 46.0],
            "downbeats": [45.5],
        },
    ],
}


class _FakeModels:
    def __init__(self, job: dict) -> None:
        self.job = job
        self.calls: list[str] = []

    def get_job(self, job_id: str) -> dict:
        self.calls.append(job_id)
        return self.job


class _FakeS3:
    def __init__(self, manifest: dict) -> None:
        self.manifest = manifest
        self.reads: list[str] = []

    def get_json(self, uri: str) -> dict:
        self.reads.append(uri)
        return self.manifest


def _job(status: str = "succeeded", **overrides: Any) -> dict:
    job = {"jobId": "j-1", "status": status, "result": {"resultUri": RESULT_URI}}
    job.update(overrides)
    return job


def _ctx(config: dict, models: _FakeModels, s3: _FakeS3) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="structure-collect",
        instance_id="n_sc0001",
        version="1.0.0",
        config=config,
        models=models,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _resumed(**overrides: Any) -> dict[str, Any]:
    data = {
        "job_handle": {
            "event_source": "media-lake.models",
            "job_id": "j-1",
            "metadata": {"asset_id": "a-1", "capability": "audio-structure"},
        },
        "terminal_status": "COMPLETE",
    }
    data.update(overrides)
    return data


def _run(
    config: dict | None = None,
    *,
    job: dict | None = None,
    data: dict | None = None,
    manifest: dict | None = None,
):
    models = _FakeModels(job or _job())
    s3 = _FakeS3(manifest if manifest is not None else MANIFEST)
    ctx = _ctx(config or {}, models, s3)
    out = h.handler.__wrapped__(ctx, NodeInput(data=data if data is not None else _resumed()))
    return out, models, s3


class TestSectionItems:
    def test_one_item_per_region_and_section(self) -> None:
        out, _, _ = _run()
        assert len(out.data["section_items"]) == 3

    def test_times_are_otio_seconds_and_not_rebased_again(self) -> None:
        # The container already made these asset-relative. Re-adding the region offset
        # would put the second region's verse at 90 s instead of 45 s — and it would look
        # entirely plausible.
        out, _, _ = _run()
        verse = [i for i in out.data["section_items"] if i["payload"]["label"] == "verse"][0]
        assert verse["timeRange"]["start_time"]["value"] == 45.0
        assert verse["timeRange"]["duration"]["value"] == 30.0

    def test_the_first_sections_range_starts_at_zero(self) -> None:
        out, _, _ = _run()
        intro = out.data["section_items"][0]
        assert intro["payload"]["label"] == "intro"
        assert intro["timeRange"]["start_time"]["value"] == 0.0
        assert intro["timeRange"]["duration"]["value"] == 10.0

    def test_bpm_rides_every_section_for_faceting(self) -> None:
        out, _, _ = _run()
        labels = {i["payload"]["label"]: i["payload"].get("bpm") for i in out.data["section_items"]}
        assert labels == {"intro": 118, "chorus": 118, "verse": 120}

    def test_the_model_pin_travels_with_each_item(self) -> None:
        out, _, _ = _run()
        first = out.data["section_items"][0]["payload"]
        assert first["model"] == "allin1-structure"
        assert first["modelVersion"] == "1.1.0"

    def test_region_index_is_recorded(self) -> None:
        out, _, _ = _run()
        assert [i["payload"]["regionIndex"] for i in out.data["section_items"]] == [0, 0, 1]

    def test_an_unknown_label_is_kept_and_flagged(self) -> None:
        # Dropping it would leave a gap in the lane that reads as "nothing happens here".
        manifest = {
            "model": "allin1-structure",
            "regions": [
                {
                    "startMs": 0,
                    "endMs": 1000,
                    "bpm": 100,
                    "sections": [{"startMs": 0, "endMs": 1000, "label": "kazoo-solo"}],
                }
            ],
        }
        out, _, _ = _run(manifest=manifest)
        assert len(out.data["section_items"]) == 1
        assert out.data["section_items"][0]["payload"]["unknownLabel"] is True

    def test_a_known_label_is_not_flagged(self) -> None:
        out, _, _ = _run()
        assert all("unknownLabel" not in i["payload"] for i in out.data["section_items"])

    @pytest.mark.parametrize(
        "section",
        [
            {"startMs": 0, "label": "intro"},
            {"endMs": 100, "label": "intro"},
            {"startMs": 0, "endMs": 100},
            {"startMs": 0, "endMs": 100, "label": "   "},
            "not-a-section",
        ],
    )
    def test_a_malformed_section_is_dropped_not_fatal(self, section) -> None:
        manifest = {"model": "m", "regions": [{"startMs": 0, "endMs": 1, "sections": [section]}]}
        out, _, _ = _run(manifest=manifest)
        assert out.data["section_items"] == []

    def test_a_reversed_range_clamps_to_zero_duration(self) -> None:
        # A negative duration fails the segment schema, and one bad item rejects the whole
        # batch — losing every other section over one manifest glitch.
        manifest = {
            "model": "m",
            "regions": [
                {
                    "startMs": 0,
                    "endMs": 1,
                    "sections": [{"startMs": 500, "endMs": 100, "label": "intro"}],
                }
            ],
        }
        out, _, _ = _run(manifest=manifest)
        assert out.data["section_items"][0]["timeRange"]["duration"]["value"] == 0.0

    def test_a_manifest_with_no_regions_yields_nothing(self) -> None:
        assert h.section_items_from_manifest({}) == []
        assert h.section_items_from_manifest({"regions": "nope"}) == []


class TestBeatsAreReferencedNotInlined:
    def test_the_output_carries_a_uri_not_a_beat_list(self) -> None:
        out, _, _ = _run()
        assert out.data["beats_artifact_uri"] == RESULT_URI

    def test_no_beat_value_from_the_manifest_reaches_the_output(self) -> None:
        """The failure this guards is SIZE, and it only bites on long content.

        Asserted against the manifest's actual beat values rather than by looking for a
        key called "beats" — the point is that the numbers do not travel, however they
        might be spelled. A distinctive value is used so the check cannot pass by accident:
        45.5 appears in the manifest's beats and downbeats and nowhere else.
        """
        import json

        out, _, _ = _run()
        rendered = json.dumps(out.data)
        assert "45.5" not in rendered
        assert "beats" not in out.data
        assert all("beats" not in item["payload"] for item in out.data["section_items"])
        # The summary may COUNT them; it may not carry them.
        assert all(
            isinstance(region.get("beatCount"), int) and "beats" not in region
            for region in out.data["structure"]["regions"]
        )


class TestSummary:
    def test_the_summary_is_per_region_and_small(self) -> None:
        out, _, _ = _run()
        summary = out.data["structure"]
        assert summary["regionCount"] == 2
        assert [r["bpm"] for r in summary["regions"]] == [118, 120]
        assert [r["sectionCount"] for r in summary["regions"]] == [2, 1]

    def test_beat_counts_are_reported_without_the_beats(self) -> None:
        out, _, _ = _run()
        assert [r["beatCount"] for r in out.data["structure"]["regions"]] == [3, 2]

    def test_the_model_pin_is_recorded(self) -> None:
        out, _, _ = _run()
        summary = out.data["structure"]
        assert summary["model"] == "allin1-structure"
        assert summary["modelVersion"] == "1.1.0"
        assert summary["ensemble"] == "harmonix-all"

    def test_stem_reuse_is_surfaced_as_a_cost_fact(self) -> None:
        # Whether All-In-One reused separation's stems or paid for its own HTDemucs run is
        # a fact about this job's cost, so it reaches the asset rather than only the logs.
        out, _, _ = _run()
        assert out.data["structure"]["stemsReused"] == 2

    def test_a_manifest_without_reuse_provenance_omits_the_key(self) -> None:
        manifest = {"model": "m", "provenance": {}, "regions": []}
        out, _, _ = _run(manifest=manifest)
        assert "stemsReused" not in out.data["structure"]


class TestLifecycle:
    def test_a_skipped_upstream_yields_empty_lists(self) -> None:
        out, models, s3 = _run(data={"asset_id": "a-1", "terminal_status": "SKIPPED"})
        assert out.status == "skipped"
        assert out.data["section_items"] == []
        assert out.data["structure"] is None
        assert out.data["beats_artifact_uri"] is None
        assert models.calls == []
        assert s3.reads == []

    def test_a_failed_job_is_raised_not_emptied(self) -> None:
        # Empty lists would publish an empty lane over a good one.
        with pytest.raises(RuntimeError, match="not 'succeeded'"):
            _run(job=_job("failed", error={"message": "boom"}))

    def test_a_success_without_a_result_uri_is_raised(self) -> None:
        with pytest.raises(RuntimeError, match="without an S3 resultUri"):
            _run(job=_job("succeeded", result={}))

    def test_the_job_id_is_read_from_the_resumed_handle(self) -> None:
        _, models, _ = _run()
        assert models.calls == ["j-1"]

    def test_a_flat_job_id_is_also_accepted(self) -> None:
        _, models, _ = _run(data={"asset_id": "a-1", "job_id": "j-1"})
        assert models.calls == ["j-1"]

    def test_the_asset_id_falls_back_to_the_handle_metadata(self) -> None:
        out, _, _ = _run()
        assert out.data["asset_id"] == "a-1"

    def test_an_unresolved_asset_id_template_is_refused(self) -> None:
        with pytest.raises(ValueError, match="asset_id"):
            _run({"assetId": "{{nodes.x.output.asset_id}}"}, data={"job_id": "j-1"})
