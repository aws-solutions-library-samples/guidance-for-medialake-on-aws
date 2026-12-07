"""Unit tests for the separation-collect node.

What matters here:

* **Region offsets survive.** A cropped stem's own timeline starts at zero while
  the music it came from starts elsewhere in the asset. Lose the offset and every
  lyric cue and structure boundary in a multi-song asset lands in the wrong place.
* **The node copies nothing and registers nothing.** It emits instructions for the
  Map Items → S3 Copy → Representation Register chain, keeping byte movement and
  metadata writes visible in the DAG.
* **A failed job is loud.** Emitting empty lists for a failure would read
  downstream as "this asset has no music".
* **(1.1.0) Identity inputs ride every item.** ``producer``, ``jobId`` and
  ``runScoped`` are what Register Stem 1.1.0 builds a stem's role from; a Demucs
  manifest (no producer) must produce exactly 1.0.0's items apart from those keys,
  or existing representation ids move.
* **(1.1.0) Partial results are visible.** A provider job succeeds with at least one
  target; the failed ones surface as ``missing_stems`` instead of as silence.
"""

from __future__ import annotations

import logging
from pathlib import Path

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

RESULT_URI = "s3://pipeline/audio-models/demucs/async-output/results/job-1/result.json"
AS_PREFIX = "s3://b/audio-models/audioshake/async-output/results/t/job-1"
AS_RESULT_URI = f"{AS_PREFIX}/manifest.json"

_MANIFEST_FILE = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

MANIFEST = {
    "schema": "audio.separation-result.v1",
    "model": "htdemucs",
    "sampleRate": 44100,
    "provenance": {"modelId": "demucs-htdemucs", "modelVersion": "1.0.0"},
    "regions": [
        {
            "startMs": 0,
            "endMs": 30000,
            "stems": {
                "vocals": {"uri": "s3://p/r0/vocals.flac", "sha256": "a" * 64, "sizeBytes": 11},
                "drums": {"uri": "s3://p/r0/drums.flac"},
                "bass": {"uri": "s3://p/r0/bass.flac"},
                "other": {"uri": "s3://p/r0/other.flac"},
            },
        },
        {
            "startMs": 45000,
            "endMs": 75000,
            "stems": {
                "vocals": {"uri": "s3://p/r1/vocals.flac"},
                "drums": {"uri": "s3://p/r1/drums.flac"},
                "bass": {"uri": "s3://p/r1/bass.flac"},
                "other": {"uri": "s3://p/r1/other.flac"},
            },
        },
    ],
}

DIARIZATION = {
    "segments": [{"speaker": "SPEAKER_01", "start": 0.33, "end": 4.63}],
    "numSpeakers": 2,
    "confidence": {"assignment": 0.887, "separation": 0.786},
    "resultsUri": f"{AS_PREFIX}/r0/results.json",
}

DRUMS_ERROR = {"code": 4001, "message": "Target failed"}

#: The superset manifest the Models Service writes for an AudioShake job.
AUDIOSHAKE_MANIFEST = {
    "schemaVersion": 1,
    "model": "audioshake/vocals",
    "producer": "audioshake",
    "sampleRate": 44100,
    "regions": [
        {
            "index": 0,
            "startMs": 0,
            "endMs": 183000,
            "taskId": "cmn5h1wv6",
            "stems": {
                "vocals": {
                    "uri": f"{AS_PREFIX}/r0/vocals.wav",
                    "sizeBytes": 123,
                    "sha256": "ab" * 32,
                    "format": "wav",
                    "target": "vocals",
                },
                "speaker_01": {
                    "uri": f"{AS_PREFIX}/r0/speaker_01.wav",
                    "sizeBytes": 9,
                    "sha256": "cd" * 32,
                    "format": "wav",
                    "target": "multi_voice",
                    "speaker": "SPEAKER_01",
                },
            },
            "diarization": DIARIZATION,
        }
    ],
    "targets": [
        {
            "model": "vocals",
            "regionIndex": 0,
            "status": "completed",
            "credits": 3,
            "durationSeconds": 183.0,
        },
        {
            "model": "multi_voice",
            "regionIndex": 0,
            "status": "completed",
            "credits": 3,
            "durationSeconds": 183.0,
        },
        {"model": "drums", "regionIndex": 0, "status": "error", "error": DRUMS_ERROR},
    ],
    "provenance": {
        "provider": "audioshake",
        "modelVersion": "unversioned",
        "requestedStems": ["vocals", "multi_voice", "drums"],
        "taskIds": ["cmn5h1wv6"],
    },
}


class _FakeModels:
    def __init__(self, job: dict) -> None:
        self.job = job
        self.calls: list[str] = []

    def get_job(self, job_id: str) -> dict:
        self.calls.append(job_id)
        return self.job


class _FakeS3:
    """Exposes only get_json — a copy attempt would AttributeError, which is the
    point: this node must not move bytes."""

    def __init__(self, manifest: dict) -> None:
        self.manifest = manifest
        self.reads: list[str] = []

    def get_json(self, uri: str) -> dict:
        self.reads.append(uri)
        return self.manifest


def _job(status: str = "succeeded", result_uri: str = RESULT_URI, **overrides) -> dict:
    job = {"jobId": "job-1", "status": status, "result": {"resultUri": result_uri}}
    job.update(overrides)
    return job


def _ctx(config: dict, models: _FakeModels, s3: _FakeS3) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="separation-collect",
        instance_id="n_col0001",
        version="1.1.0",
        config=config,
        models=models,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _resumed(**overrides) -> dict:
    data = {
        "job_handle": {
            "event_source": "media-lake.models",
            "job_id": "job-1",
            "metadata": {"asset_id": "a-1", "capability": "audio-separate"},
        },
        "terminal_status": "COMPLETE",
    }
    data.update(overrides)
    return data


_SKIPPED = {"job_handle": None, "asset_id": "a-1"}


def _run(
    config: dict | None = None,
    *,
    job: dict | None = None,
    data: dict | None = None,
    manifest: dict | None = None,
):
    models = _FakeModels(job or _job())
    s3 = _FakeS3(MANIFEST if manifest is None else manifest)
    ctx = _ctx(config or {}, models, s3)
    out = h.handler.__wrapped__(ctx, NodeInput(data=data if data is not None else _resumed()))
    return out, models, s3


def _run_audioshake(manifest: dict | None = None, **kwargs):
    return _run(
        job=_job(result_uri=AS_RESULT_URI),
        manifest=AUDIOSHAKE_MANIFEST if manifest is None else manifest,
        **kwargs,
    )


def _item(out, stem: str, region: int = 0) -> dict:
    return next(
        i for i in out.data["stem_items"] if i["stem"] == stem and i["regionIndex"] == region
    )


class TestCollection:
    def test_emits_one_item_per_region_and_stem(self) -> None:
        out, _, _ = _run()
        items = out.data["stem_items"]
        assert len(items) == 8  # 2 regions × 4 stems
        assert {i["stem"] for i in items} == {"vocals", "drums", "bass", "other"}

    def test_every_item_carries_its_region_offset(self) -> None:
        """The load-bearing detail: without it, a second song's cues land at the
        first song's timestamps."""
        out, _, _ = _run()
        for item in out.data["stem_items"]:
            assert item["region_start_ms"] in (0, 45000)
            assert item["technical"]["region_start_ms"] == item["region_start_ms"]
            assert item["technical"]["regionIndex"] == item["regionIndex"]

    def test_items_are_shaped_for_s3_copy_plus_register(self) -> None:
        out, _, _ = _run()
        item = out.data["stem_items"][0]
        # s3-copy reads assetId/sourceUri/destinationPlane; register reads purpose
        # and technical.
        assert item["assetId"] == "a-1"
        assert item["sourceUri"].startswith("s3://")
        assert item["destinationPlane"] == "managed"
        assert item["purpose"] == "stem/audio"
        assert item["technical"]["mediaType"] == "audio"

    def test_every_stem_carries_the_one_registered_stem_purpose(self) -> None:
        # The purpose registry is closed and declares a single stem subtype, so the
        # purpose cannot distinguish vocals from drums — `stem` does, and the
        # registering node turns it into the role the identity is derived from.
        out, _, _ = _run()
        by_stem = {i["stem"]: i["purpose"] for i in out.data["stem_items"]}
        assert by_stem == {
            "vocals": "stem/audio",
            "drums": "stem/audio",
            "bass": "stem/audio",
            "other": "stem/audio",
        }
        assert sorted(by_stem) == ["bass", "drums", "other", "vocals"]

    def test_provenance_and_checksums_ride_the_technical_block(self) -> None:
        out, _, _ = _run()
        vocals = _item(out, "vocals", 0)
        assert vocals["technical"]["sha256"] == "a" * 64
        assert vocals["technical"]["size_bytes"] == 11
        assert vocals["technical"]["sample_rate"] == 44100
        assert vocals["technical"]["separation_model"] == "htdemucs"
        assert vocals["technical"]["separation_model_version"] == "1.0.0"

    def test_vocal_stems_are_listed_for_the_lyrics_path(self) -> None:
        out, _, _ = _run()
        vocals = out.data["vocal_stems"]
        assert len(vocals) == 2
        assert [v["region_start_ms"] for v in vocals] == [0, 45000]

    def test_the_first_vocal_stem_is_also_exposed_as_a_SCALAR(self) -> None:
        # A pipeline template cannot index a list — the `{{nodes.x.output.path}}`
        # resolver walks dicts only and its pattern forbids `[0]` — so without a
        # scalar, `vocal_stems` is unreferenceable from a template and the lyrics
        # step has to be pointed at some other audio. It was: the full mix.
        out, _, _ = _run()
        assert out.data["primary_vocal_uri"] == out.data["vocal_stems"][0]["uri"]
        # The offset travels with the URI. A stem's timeline starts at zero while the
        # music it came from starts elsewhere in the asset, so a transcriber that does
        # not rebase by this puts every cue in the wrong place.
        assert out.data["primary_vocal_region_start_ms"] == 0
        assert out.data["vocal_stem_count"] == 2

    def test_the_manifest_uri_is_forwarded_for_stem_reuse(self) -> None:
        """Structure analysis reuses these stems instead of demixing again —
        Demucs is the dominant cost in the pipeline."""
        out, _, _ = _run()
        assert out.data["stems_manifest_uri"] == RESULT_URI

    def test_it_reads_the_result_and_moves_no_bytes(self) -> None:
        out, models, s3 = _run()
        assert models.calls == ["job-1"]
        assert s3.reads == [RESULT_URI]
        # The fake exposes no copy/publish API at all; using one would AttributeError.
        assert not hasattr(s3, "copy_to_managed")
        assert not hasattr(s3, "publish_managed_file")


class TestSkipAndFailure:
    def test_a_skipped_upstream_yields_empty_lists(self) -> None:
        out, models, _ = _run(data=dict(_SKIPPED))
        assert out.status == "skipped"
        assert out.data["stem_items"] == []
        assert out.data["vocal_stems"] == []
        assert out.data["stems_manifest_uri"] is None
        assert models.calls == []

    def test_the_skip_path_still_carries_every_key_the_success_path_emits(self) -> None:
        # A missing key does not resolve to None downstream — it resolves to the
        # LITERAL "{{nodes.separation_collect.output.primary_vocal_uri}}", which the
        # next node then treats as a URI.
        out, _, _ = _run(data=dict(_SKIPPED))
        assert out.data["primary_vocal_uri"] is None
        assert out.data["primary_vocal_region_start_ms"] is None
        assert out.data["vocal_stem_count"] == 0

    def test_a_failed_job_raises_rather_than_reporting_no_music(self) -> None:
        with pytest.raises(RuntimeError, match="not 'succeeded'"):
            _run(job=_job("failed", error={"code": "AUDIO_ANALYSIS_FAILED"}))

    def test_a_success_without_a_result_uri_raises(self) -> None:
        with pytest.raises(RuntimeError, match="resultUri"):
            _run(job={"jobId": "job-1", "status": "succeeded", "result": {}})

    def test_missing_asset_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="asset_id"):
            _run(data={"job_handle": {"event_source": "media-lake.models", "job_id": "job-1"}})


class TestManifestFlattening:
    def test_unknown_stems_are_kept_and_identified_by_name(self) -> None:
        """A six-source variant adds guitar and piano; those must surface rather
        than be silently dropped.

        They no longer get a purpose of their own — the registry has one stem subtype —
        so what proves they survived is that both stem NAMES come through, which is
        what the registering node turns into distinct representation identities.
        """
        manifest = {
            "regions": [
                {
                    "startMs": 0,
                    "endMs": 1000,
                    "stems": {
                        "guitar": {"uri": "s3://p/g.flac"},
                        "kazoo": {"uri": "s3://p/k.flac"},
                    },
                }
            ]
        }
        items = h.stem_items_from_manifest(manifest, asset_id="a-1")
        assert {i["stem"] for i in items} == {"guitar", "kazoo"}
        assert {i["purpose"] for i in items} == {"stem/audio"}

    def test_a_stem_without_a_usable_uri_is_dropped_not_fatal(self) -> None:
        """One bad entry must not discard the other eleven stems."""
        manifest = {
            "regions": [
                {
                    "startMs": 0,
                    "endMs": 1000,
                    "stems": {
                        "vocals": {"uri": "s3://p/v.flac"},
                        "drums": {},
                        "bass": {"uri": "not-s3"},
                    },
                }
            ]
        }
        items = h.stem_items_from_manifest(manifest, asset_id="a-1")
        assert [i["stem"] for i in items] == ["vocals"]

    def test_a_manifest_with_no_regions_yields_nothing(self) -> None:
        assert h.stem_items_from_manifest({}, asset_id="a-1") == []
        assert h.stem_items_from_manifest({"regions": "nope"}, asset_id="a-1") == []


class TestLineageStamping:
    """The analysis master's representation id has to travel IN the item.

    The node that registers each stem runs as a ``map-items`` processor, and inside a Map
    the compiler's ``ItemSelector`` exposes only ``{chunk_index, context, map}`` — so
    ``$.nodes`` is out of scope and that node cannot resolve a ``{{nodes.*}}`` reference
    from its own configuration no matter how it is written. This node can, so the parent
    id is resolved here and carried along. Without it every stem registers unparented and
    the catalog cannot say what the stems were separated from.
    """

    def test_the_configured_parent_is_stamped_on_every_item(self) -> None:
        out, _, _ = _run({"derivedFromRepresentationId": "rep-master1"})
        items = out.data["stem_items"]
        assert len(items) == 8
        assert all(i["derivedFrom"] == {"representationId": "rep-master1"} for i in items)

    def test_no_parent_configured_omits_the_key_entirely(self) -> None:
        # Omitted rather than null: the registering node treats a falsy value as "no
        # lineage" and warns, while a present-but-null key reads as a deliberate empty
        # parent — a different claim.
        out, _, _ = _run()
        assert all("derivedFrom" not in i for i in out.data["stem_items"])

    @pytest.mark.parametrize(
        "configured",
        [
            "{{nodes.register_master.output.representation_id}}",
            "  ",
            "",
            None,
            12345,
        ],
    )
    def test_an_unresolved_or_unusable_reference_is_treated_as_absent(self, configured) -> None:
        # An unsubstituted template must NOT become the recorded parent. This is the
        # failure that would be invisible: the stems register, the pipeline goes green,
        # and the catalog claims every stem descends from a representation literally named
        # "{{nodes.register_master.output.representation_id}}".
        out, _, _ = _run({"derivedFromRepresentationId": configured})
        assert all("derivedFrom" not in i for i in out.data["stem_items"])

    def test_lineage_does_not_disturb_the_rest_of_the_item(self) -> None:
        out, _, _ = _run({"derivedFromRepresentationId": "rep-master1"})
        first = out.data["stem_items"][0]
        assert first["assetId"] == "a-1"
        assert first["purpose"] == "stem/audio"
        assert first["destinationPlane"] == "managed"
        assert first["region_start_ms"] == 0
        assert first["technical"]["separation_model"] == "htdemucs"


# ---------------------------------------------------------------------------
# 1.1.0 — producer-aware items
# ---------------------------------------------------------------------------


class TestADemucsManifestIsCollectedAsBefore:
    """A manifest without the new fields must yield 1.0.0's items, plus three keys.

    Register Stem keeps the 1.0.0 role for an item with no producer, so this is the
    property that keeps every existing Demucs representation id where it is.
    """

    def test_the_item_is_1_0_0s_plus_the_identity_inputs(self) -> None:
        out, _, _ = _run()
        assert _item(out, "vocals", 0) == {
            # Exactly what 1.0.0 emitted for this stem …
            "assetId": "a-1",
            "sourceUri": "s3://p/r0/vocals.flac",
            "destinationPlane": "managed",
            "purpose": "stem/audio",
            "stem": "vocals",
            "regionIndex": 0,
            "region_start_ms": 0,
            "region_end_ms": 30000,
            "technical": {
                "mediaType": "audio",
                "stem": "vocals",
                "regionIndex": 0,
                "sample_rate": 44100,
                "size_bytes": 11,
                "sha256": "a" * 64,
                "region_start_ms": 0,
                "region_end_ms": 30000,
                "separation_model": "htdemucs",
                "separation_model_version": "1.0.0",
            },
            # … plus the identity inputs, which say "no producer".
            "producer": None,
            "jobId": "job-1",
            "runScoped": False,
        }

    def test_no_item_gains_a_producer_or_a_new_technical_key(self) -> None:
        out, _, _ = _run()
        for item in out.data["stem_items"]:
            assert item["producer"] is None
            assert item["runScoped"] is False
            assert item["jobId"] == "job-1"
            assert not {"separation_producer", "separation_target", "speaker_label"} & set(
                item["technical"]
            )

    def test_regions_without_a_declared_index_are_numbered_by_position(self) -> None:
        out, _, _ = _run()
        assert sorted({i["regionIndex"] for i in out.data["stem_items"]}) == [0, 1]

    def test_no_targets_means_no_missing_stems_and_no_diarization(self) -> None:
        out, _, _ = _run()
        assert out.data["missing_stems"] == []
        assert out.data["diarization"] is None

    @pytest.mark.parametrize("producer", [None, "", "   "])
    def test_a_null_or_blank_producer_is_no_producer(self, producer) -> None:
        out, _, _ = _run(manifest={**MANIFEST, "producer": producer})
        assert {i["producer"] for i in out.data["stem_items"]} == {None}
        assert all("separation_producer" not in i["technical"] for i in out.data["stem_items"])


class TestAnAudioShakeManifest:
    def test_every_item_carries_the_producer_and_the_job(self) -> None:
        out, _, s3 = _run_audioshake()
        assert s3.reads == [AS_RESULT_URI]
        items = out.data["stem_items"]
        assert [i["stem"] for i in items] == ["speaker_01", "vocals"]
        assert {i["producer"] for i in items} == {"audioshake"}
        assert {i["jobId"] for i in items} == {"job-1"}

    def test_only_speaker_tracks_are_run_scoped(self) -> None:
        # AudioShake numbers speakers per task, so speaker_01 of one run need not be
        # speaker_01 of the next; vocals are the same essence across runs.
        out, _, _ = _run_audioshake()
        assert _item(out, "speaker_01")["runScoped"] is True
        assert _item(out, "vocals")["runScoped"] is False

    def test_the_technical_block_names_producer_target_and_speaker(self) -> None:
        out, _, _ = _run_audioshake()
        speaker = _item(out, "speaker_01")["technical"]
        assert speaker["separation_producer"] == "audioshake"
        assert speaker["separation_target"] == "multi_voice"
        assert speaker["speaker_label"] == "SPEAKER_01"
        assert speaker["separation_model"] == "audioshake/vocals"
        assert speaker["separation_model_version"] == "unversioned"
        assert speaker["sha256"] == "cd" * 32
        assert speaker["size_bytes"] == 9

        vocals = _item(out, "vocals")["technical"]
        assert vocals["separation_producer"] == "audioshake"
        assert vocals["separation_target"] == "vocals"
        # Only a speaker track has a speaker.
        assert "speaker_label" not in vocals

    def test_the_vocal_outputs_are_unchanged(self) -> None:
        out, _, _ = _run_audioshake()
        assert out.data["vocal_stems"] == [
            {
                "uri": f"{AS_PREFIX}/r0/vocals.wav",
                "regionIndex": 0,
                "region_start_ms": 0,
                "region_end_ms": 183000,
            }
        ]
        assert out.data["primary_vocal_uri"] == f"{AS_PREFIX}/r0/vocals.wav"
        assert out.data["primary_vocal_region_start_ms"] == 0
        assert out.data["vocal_stem_count"] == 1
        assert out.data["stems_manifest_uri"] == AS_RESULT_URI
        assert out.data["separation"] == {
            "resultUri": AS_RESULT_URI,
            "model": "audioshake/vocals",
            "modelVersion": "unversioned",
            "regionCount": 1,
        }

    def test_the_producer_is_case_folded(self) -> None:
        out, _, _ = _run_audioshake({**AUDIOSHAKE_MANIFEST, "producer": " AudioShake "})
        assert {i["producer"] for i in out.data["stem_items"]} == {"audioshake"}

    @pytest.mark.parametrize("producer", [7, ["audioshake"], "audio shake", "audioshake.ai", "a:b"])
    def test_an_unusable_producer_fails_the_step(self, producer) -> None:
        # Treating it as absent would register AudioShake's stems under the
        # unqualified roles Demucs owns — versioning over Demucs' stems, silently.
        with pytest.raises(ValueError, match="producer"):
            _run_audioshake({**AUDIOSHAKE_MANIFEST, "producer": producer})

    def test_lineage_is_stamped_as_before(self) -> None:
        out, _, _ = _run_audioshake(config={"derivedFromRepresentationId": "rep-master1"})
        assert all(
            i["derivedFrom"] == {"representationId": "rep-master1"} for i in out.data["stem_items"]
        )


class TestRegionNumbering:
    def _two_regions(self, first_index, second_index) -> dict:
        def region(index, start):
            entry = {
                "startMs": start,
                "endMs": start + 1000,
                "stems": {"vocals": {"uri": f"s3://p/{start}/vocals.wav"}},
            }
            if index is not None:
                entry["index"] = index
            return entry

        return {
            "producer": "audioshake",
            "regions": [region(first_index, 5000), region(second_index, 0)],
        }

    def test_a_declared_index_is_the_region_identity(self) -> None:
        # Listed out of order: identity follows the declared index (what the task was
        # keyed by and what targets[].regionIndex names), not the list position.
        items = h.stem_items_from_manifest(self._two_regions(1, 0), asset_id="a-1")
        assert [(i["regionIndex"], i["region_start_ms"]) for i in items] == [(1, 5000), (0, 0)]
        assert [i["technical"]["regionIndex"] for i in items] == [1, 0]

    @pytest.mark.parametrize(
        ("first", "second"),
        [(1, None), (0, 0), (-1, 0), (True, 0), ("0", 1)],
        ids=["partial", "duplicate", "negative", "boolean", "string"],
    )
    def test_an_untrustworthy_numbering_falls_back_to_position(self, first, second) -> None:
        items = h.stem_items_from_manifest(self._two_regions(first, second), asset_id="a-1")
        assert [i["regionIndex"] for i in items] == [0, 1]


class TestMissingStems:
    def test_failed_targets_are_listed(self) -> None:
        out, _, _ = _run_audioshake()
        assert out.data["missing_stems"] == [
            {"model": "drums", "regionIndex": 0, "error": DRUMS_ERROR}
        ]

    def test_failed_targets_are_journalled_as_a_warning(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="test"):
            _run_audioshake()
        (record,) = [r for r in caplog.records if r.getMessage() == "SEPARATION_TARGETS_FAILED"]
        assert record.levelno == logging.WARNING
        assert record.journal_event == "SEPARATION_TARGETS_FAILED"
        assert record.missing_stems == [{"model": "drums", "regionIndex": 0, "error": DRUMS_ERROR}]
        assert record.failed_target_count == 1
        assert record.producer == "audioshake"
        assert record.job_id == "job-1"

    def test_all_targets_completed_means_none_missing_and_no_warning(self, caplog) -> None:
        completed = [t for t in AUDIOSHAKE_MANIFEST["targets"] if t["status"] == "completed"]
        with caplog.at_level(logging.WARNING, logger="test"):
            out, _, _ = _run_audioshake({**AUDIOSHAKE_MANIFEST, "targets": completed})
        assert out.data["missing_stems"] == []
        assert not [r for r in caplog.records if r.getMessage() == "SEPARATION_TARGETS_FAILED"]

    def test_no_targets_means_none_missing_and_no_warning(self, caplog) -> None:
        manifest = {k: v for k, v in AUDIOSHAKE_MANIFEST.items() if k != "targets"}
        with caplog.at_level(logging.WARNING, logger="test"):
            out, _, _ = _run_audioshake(manifest)
        assert out.data["missing_stems"] == []
        assert not [r for r in caplog.records if r.getMessage() == "SEPARATION_TARGETS_FAILED"]

    def test_only_error_status_counts_and_malformed_entries_are_skipped(self) -> None:
        manifest = {
            "targets": [
                "not-a-target",
                None,
                {"model": "vocals", "status": "completed"},
                {"model": "bass", "status": "processing"},
                {"model": "piano", "status": "ERROR"},
                {"model": "guitar", "status": "error"},
            ]
        }
        # Fields the target omits are null rather than absent, so every row has one shape.
        assert h.missing_stems_from_manifest(manifest) == [
            {"model": "guitar", "regionIndex": None, "error": None}
        ]

    def test_a_non_list_targets_is_none_missing(self) -> None:
        assert h.missing_stems_from_manifest({"targets": {"model": "drums"}}) == []
        assert h.missing_stems_from_manifest({}) == []


class TestDiarization:
    def test_the_first_regions_block_is_emitted_with_its_region(self) -> None:
        out, _, _ = _run_audioshake()
        # Segment times are region-relative, so the block travels with its offsets.
        assert out.data["diarization"] == {
            **DIARIZATION,
            "regionIndex": 0,
            "region_start_ms": 0,
            "region_end_ms": 183000,
        }

    def test_the_manifests_block_is_not_mutated(self) -> None:
        _run_audioshake()
        assert "regionIndex" not in AUDIOSHAKE_MANIFEST["regions"][0]["diarization"]

    def test_only_the_first_region_is_read(self) -> None:
        second = {
            "index": 1,
            "startMs": 200000,
            "endMs": 260000,
            "stems": {},
            "diarization": {"segments": [], "numSpeakers": 1},
        }
        first = {k: v for k, v in AUDIOSHAKE_MANIFEST["regions"][0].items() if k != "diarization"}
        manifest = {**AUDIOSHAKE_MANIFEST, "regions": [first, second]}
        assert h.diarization_from_manifest(manifest) is None

    @pytest.mark.parametrize("block", [None, "segments", ["segments"]])
    def test_a_missing_or_malformed_block_is_null(self, block) -> None:
        region = {**AUDIOSHAKE_MANIFEST["regions"][0], "diarization": block}
        assert h.diarization_from_manifest({"regions": [region]}) is None

    def test_no_regions_is_null(self) -> None:
        assert h.diarization_from_manifest({}) is None
        assert h.diarization_from_manifest({"regions": []}) is None


class TestSkipPathParity:
    """Every key the success path emits also exists on the skip path, null or empty.

    A missing key does not resolve to null downstream: a ``{{nodes...}}`` reference to it
    resolves to the literal placeholder, which the consumer then treats as a value.
    """

    @pytest.mark.parametrize("runner", [_run, _run_audioshake], ids=["demucs", "audioshake"])
    def test_the_skip_path_has_every_success_key(self, runner) -> None:
        success, _, _ = runner()
        skipped, _, _ = _run(data=dict(_SKIPPED))
        assert skipped.status == "skipped"
        missing = set(success.data) - set(skipped.data)
        assert not missing, f"keys emitted on success but absent when skipped: {missing}"

    def test_the_new_keys_are_empty_or_null_when_skipped(self) -> None:
        skipped, _, _ = _run(data=dict(_SKIPPED))
        assert skipped.data["missing_stems"] == []
        assert skipped.data["diarization"] is None
        # 1.0.0 omitted it here; parity says it must exist.
        assert skipped.data["separation"] is None


class TestTheDeclaredOutputIsTheEmittedOutput:
    """``output_schema`` is held to what the handler returns, on every path.

    Gate G15 resolves shipped references against the declaration; nothing else checks
    the declaration against the handler.
    """

    def test_a_demucs_collection(self) -> None:
        out, _, _ = _run()
        assert_output_matches_manifest(
            out.data, _MANIFEST_FILE, absent_ok=["skipped"], label="demucs"
        )

    def test_an_audioshake_collection(self) -> None:
        out, _, _ = _run_audioshake()
        assert_output_matches_manifest(
            out.data, _MANIFEST_FILE, absent_ok=["skipped"], label="audioshake"
        )

    def test_a_skipped_collection(self) -> None:
        out, _, _ = _run(data=dict(_SKIPPED))
        assert_output_matches_manifest(out.data, _MANIFEST_FILE, label="skipped")
