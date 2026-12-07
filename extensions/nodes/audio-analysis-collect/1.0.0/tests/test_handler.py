"""Unit tests for the audio-analysis-collect node.

What is load-bearing, each asserted directly:

* **An artifact is always written.** Update Asset Metadata reads the rows from
  ``items_uri``; a null one fails it with a missing-source error, while an empty artifact
  plus ``skipIfEmpty`` records "nothing found" as a no-op. Speech-only assets are exactly
  where a music check finds nothing.
* **Rows are in the shape the segment writer takes verbatim**, with the lane's field names:
  ``speaker``/``label`` for turns, ``label``/``confidence`` for music, ``title``,
  ``artist``, ``album`` for identified music, and ``label``/``language`` plus the
  ungoverned ``words`` for aligned lyric lines.
* **A lyric transcription writes no rows** — it has no timing — but still writes the
  artifact, and its text is an output.
* **Rows are clamped to what was analysed.** The segment plane refuses a row starting past
  the asset — and refuses the whole batch for it.
* **A failed job, or a result in an unknown shape, is loud.** Writing an empty lane for
  either would read as "no speakers" / "no music".
* **Music regions are the shape Separate Stems reads** (``[{startMs, endMs}]`` ints,
  merged, capped at 200).
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import handler as h
import pytest
from medialake_node_core.artifact_io import read_artifact
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

PREFIX = "s3://pipeline-data/audio-models/audioshake/async-output/results/t-1/job-1"
RESULT_URI = f"{PREFIX}/result.json"


def _document(doc_mode: str, key: str, block: dict, **overrides) -> dict:
    model = {
        "audio-diarize": "audioshake/diarization",
        "audio-detect-music": "audioshake/music_detection",
        "audio-identify-music": "audioshake/music_identification",
        "audio-transcribe": "audioshake/transcription",
        "audio-align": "audioshake/alignment",
    }[doc_mode]
    document = {
        "schemaVersion": 1,
        "producer": "audioshake",
        "model": model,
        "mode": doc_mode,
        "taskId": "task-1",
        "rawUri": f"{PREFIX}/r0/{model.split('/')[1]}.json",
        "durationSeconds": 120.0,
        key: block,
        "provenance": {
            "provider": "audioshake",
            "modelVersion": "unversioned",
            "taskIds": ["task-1"],
        },
    }
    document.update(overrides)
    return document


DIARIZATION = {
    "segments": [
        {"speaker": "SPEAKER_00", "start": 0.5, "end": 4.25},
        {"speaker": "SPEAKER_01", "start": 4.25, "end": 9.0},
        {"speaker": "SPEAKER_00", "start": 9.5, "end": 12.0},
    ],
    "numSpeakers": 2,
    "confidence": {"assignment": 0.87},
}

DETECTION = {
    "intervalSeconds": 10,
    "segments": [
        {"start": 0.0, "end": 10.0, "confidence": 0.95},
        {"start": 10.0, "end": 20.0, "confidence": 0.4},
        {"start": 60.0, "end": 70.0, "confidence": None},
    ],
    "hasMusic": True,
    "regions": [{"startMs": 0, "endMs": 20000}, {"startMs": 60000, "endMs": 70000}],
}

IDENTIFICATION = {
    "events": [
        {
            "start": 0.0,
            "end": 30.0,
            "musicDetected": True,
            "musicIdentified": True,
            "detectionConfidence": 0.99,
            "identificationConfidence": 0.91,
            "title": "Example Song",
            "artists": ["Artist One", "Artist Two"],
            "album": "Example Album",
            "label": "Example Records",
            "releaseDate": "2020-01-01",
            "isrc": "XX0000000001",
        },
        {
            "start": 30.0,
            "end": 45.0,
            "musicDetected": False,
            "musicIdentified": False,
            "detectionConfidence": 0.1,
        },
        {
            "start": 45.0,
            "end": 60.0,
            "musicDetected": True,
            "musicIdentified": False,
            "detectionConfidence": 0.8,
        },
    ]
}

#: The Models Service's normalised blocks for the two lyric modes (the shapes AudioShake's
#: models answered with live; see `audioshake-results.ts`).
TRANSCRIPTION = {"text": "First line here\nSecond line\n\nThird line", "language": "en"}

ALIGNMENT = {
    "text": "First line here\nSecond line",
    "language": "en",
    "lines": [
        {
            "start": 1.0,
            "end": 3.5,
            "text": "First line here",
            "words": [
                {"start": 1.0, "end": 1.6, "text": "First"},
                {"start": 1.7, "end": 2.4, "text": "line"},
                {"start": 2.5, "end": 3.5, "text": "here"},
            ],
        },
        {
            "start": 4.0,
            "end": 6.0,
            "text": "Second line",
            "words": [
                {"start": 4.0, "end": 4.9, "text": "Second"},
                {"start": 5.0, "end": 6.0, "text": "line"},
            ],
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


class _FakeClient:
    """In-memory S3 objects: what write_artifact puts and read_artifact gets back."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **_: object) -> dict:  # noqa: N803
        self.objects[(Bucket, Key)] = Body
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


class _FakeS3:
    def __init__(self, document: dict) -> None:
        self.document = document
        self.reads: list[str] = []
        self.client = _FakeClient()

    def get_json(self, uri: str) -> dict:
        self.reads.append(uri)
        return self.document


def _job(status: str = "succeeded", result_uri: str | None = RESULT_URI, **overrides) -> dict:
    result = {"resultUri": result_uri, "summary": {}} if result_uri else {}
    job = {"jobId": "job-1", "status": status, "result": result}
    job.update(overrides)
    return job


def _resumed(analysis: str | None = None, **overrides) -> dict:
    metadata = {"asset_id": "a-1", "model": "audioshake/x"}
    if analysis:
        metadata["analysis"] = analysis
    data = {
        "job_handle": {
            "event_source": "media-lake.models",
            "job_id": "job-1",
            "metadata": metadata,
        },
        "terminal_status": "COMPLETE",
    }
    data.update(overrides)
    return data


def _ctx(config: dict, models: _FakeModels, s3: _FakeS3) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="audio-analysis-collect",
        instance_id="n_col0001",
        version="1.2.1",
        config=config,
        models=models,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket="pipeline-data",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
        node_run_id="run-1",
    )


def _run(document: dict, config: dict | None = None, *, job: dict | None = None, data=None):
    models = _FakeModels(job or _job())
    s3 = _FakeS3(document)
    out = h.handler.__wrapped__(
        _ctx(config or {}, models, s3), NodeInput(data=_resumed() if data is None else data)
    )
    return out, s3


def _rows(out, s3: _FakeS3) -> list[dict]:
    return list(read_artifact(s3.client, out.data["items_uri"]))


def _seconds(row: dict) -> tuple[float, float]:
    start = row["timeRange"]["start_time"]["value"]
    return start, start + row["timeRange"]["duration"]["value"]


def _diarize(**overrides) -> dict:
    return _document("audio-diarize", "diarization", DIARIZATION, **overrides)


def _detect(block: dict | None = None, **overrides) -> dict:
    return _document("audio-detect-music", "musicDetection", block or DETECTION, **overrides)


def _identify(block: dict | None = None, **overrides) -> dict:
    return _document(
        "audio-identify-music", "musicIdentification", block or IDENTIFICATION, **overrides
    )


def _transcribe(block: dict | None = None, **overrides) -> dict:
    return _document(
        "audio-transcribe", "transcription", TRANSCRIPTION if block is None else block, **overrides
    )


def _align(block: dict | None = None, **overrides) -> dict:
    return _document("audio-align", "alignment", ALIGNMENT if block is None else block, **overrides)


def _resumed_lyrics(analysis: str, language: str | None) -> dict:
    data = _resumed(analysis=analysis)
    data["job_handle"]["metadata"].update({"language": language, "transcript_supplied": False})
    return data


class TestSpeakerTurns:
    def test_nonadjacent_turns_keep_the_writers_shape(self) -> None:
        out, s3 = _run(_diarize())
        rows = _rows(out, s3)
        assert len(rows) == 3
        assert rows[0] == {
            "timeRange": {
                "start_time": {"value": 0.5, "rate": 1},
                "duration": {"value": 3.75, "rate": 1},
            },
            "payload": {"label": "SPEAKER_00", "speaker": "SPEAKER_00", "confidence": 0.87},
        }
        assert out.data["item_count"] == 3
        assert out.data["analysis"] == "diarize"
        assert out.data["num_speakers"] == 2

    def test_consecutive_same_speaker_segments_form_product_turns(self) -> None:
        block = {
            "segments": [
                # Under the boundary, then EXACTLY on it: all one turn.
                {"speaker": "SPEAKER_00", "start": 0.0, "end": 1.0},
                {"speaker": "SPEAKER_00", "start": 1.2, "end": 2.0},
                {"speaker": "SPEAKER_00", "start": 3.0, "end": 4.0},
                # Just over the boundary: a new turn.
                {"speaker": "SPEAKER_00", "start": 5.01, "end": 6.0},
                # Another speaker is a hard boundary.
                {"speaker": "SPEAKER_01", "start": 6.0, "end": 7.0},
                # Touching + overlapping segments after that boundary merge.
                {"speaker": "SPEAKER_00", "start": 7.0, "end": 8.0},
                {"speaker": "SPEAKER_00", "start": 7.5, "end": 9.0},
            ],
            "numSpeakers": 2,
            "confidence": {"assignment": 0.87},
        }
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        rows = _rows(out, s3)

        assert [_seconds(row) for row in rows] == [
            (0.0, 4.0),
            (5.01, 6.0),
            (6.0, 7.0),
            (7.0, 9.0),
        ]
        assert [row["payload"]["speaker"] for row in rows] == [
            "SPEAKER_00",
            "SPEAKER_00",
            "SPEAKER_01",
            "SPEAKER_00",
        ]
        assert all(row["payload"]["confidence"] == 0.87 for row in rows)
        assert out.data["item_count"] == 4
        assert out.data["num_speakers"] == 2

    def test_invalid_or_blank_turn_is_a_boundary_not_a_bridge(self) -> None:
        block = {
            "segments": [
                {"speaker": "SPEAKER_00", "start": 0.0, "end": 1.0},
                {"speaker": "", "start": 1.0, "end": 1.2},
                {"speaker": "SPEAKER_00", "start": 1.2, "end": 2.0},
                {"speaker": "SPEAKER_00", "start": "bad", "end": 2.5},
                {"speaker": "SPEAKER_00", "start": 2.5, "end": 3.0},
            ],
            "numSpeakers": 1,
            "confidence": {"assignment": 0.9},
        }
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        assert [_seconds(row) for row in _rows(out, s3)] == [
            (0.0, 1.0),
            (1.2, 2.0),
            (2.5, 3.0),
        ]
        assert out.data["item_count"] == 3

    def test_speaker_identity_is_exact_not_display_equivalent(self) -> None:
        block = {
            "segments": [
                {"speaker": "SPEAKER_00", "start": 0.0, "end": 1.0},
                {"speaker": "speaker_00", "start": 1.0, "end": 2.0},
                {"speaker": "SPEAKER-00", "start": 2.0, "end": 3.0},
            ],
            "numSpeakers": 3,
            "confidence": {"assignment": 0.7},
        }
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        assert [row["payload"]["speaker"] for row in _rows(out, s3)] == [
            "SPEAKER_00",
            "speaker_00",
            "SPEAKER-00",
        ]

    def test_out_of_order_same_speaker_input_does_not_merge(self) -> None:
        block = {
            "segments": [
                {"speaker": "SPEAKER_00", "start": 2.0, "end": 3.0},
                {"speaker": "SPEAKER_00", "start": 1.0, "end": 2.0},
            ],
            "numSpeakers": 1,
            "confidence": {"assignment": 0.7},
        }
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        assert [_seconds(row) for row in _rows(out, s3)] == [(2.0, 3.0), (1.0, 2.0)]

    def test_no_assignment_score_means_no_confidence(self) -> None:
        block = {**DIARIZATION, "confidence": {"assignment": None}}
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        assert all("confidence" not in row["payload"] for row in _rows(out, s3))

    def test_the_speaker_count_falls_back_to_the_distinct_speakers(self) -> None:
        block = {**DIARIZATION, "numSpeakers": None}
        out, _ = _run(_document("audio-diarize", "diarization", block))
        assert out.data["num_speakers"] == 2

    def test_music_outputs_are_null_for_diarization(self) -> None:
        out, _ = _run(_diarize())
        assert out.data["has_music"] is None
        assert out.data["music_segments"] == []
        assert out.data["identified_count"] is None


class TestMusicDetection:
    def test_every_reported_window_is_a_music_row(self) -> None:
        out, s3 = _run(_detect())
        rows = _rows(out, s3)
        assert [_seconds(r) for r in rows] == [(0.0, 10.0), (10.0, 20.0), (60.0, 70.0)]
        assert {r["payload"]["label"] for r in rows} == {"Music"}
        assert rows[0]["payload"]["confidence"] == 0.95
        # No score, no invented one.
        assert "confidence" not in rows[2]["payload"]
        assert out.data["has_music"] is True

    def test_music_segments_merge_touching_windows_into_region_hints(self) -> None:
        out, _ = _run(_detect())
        assert out.data["music_segments"] == [
            {"startMs": 0, "endMs": 20000},
            {"startMs": 60000, "endMs": 70000},
        ]

    def test_min_confidence_drops_low_scored_windows_and_keeps_unscored_ones(self) -> None:
        out, s3 = _run(_detect(), {"minConfidence": 0.5})
        assert [_seconds(r) for r in _rows(out, s3)] == [(0.0, 10.0), (60.0, 70.0)]
        assert out.data["music_segments"] == [
            {"startMs": 0, "endMs": 10000},
            {"startMs": 60000, "endMs": 70000},
        ]

    def test_a_numeric_string_threshold_is_accepted(self) -> None:
        out, _ = _run(_detect(), {"minConfidence": "0.5"})
        assert out.data["item_count"] == 2

    @pytest.mark.parametrize("value", [-0.1, 1.5, "high", True, float("nan")])
    def test_a_bad_threshold_fails_before_reading_the_job(self, value) -> None:
        models = _FakeModels(_job())
        s3 = _FakeS3(_detect())
        with pytest.raises(ValueError, match="minConfidence"):
            h.handler.__wrapped__(
                _ctx({"minConfidence": value}, models, s3), NodeInput(data=_resumed())
            )
        assert models.calls == []

    def test_no_music_still_writes_an_empty_artifact(self) -> None:
        empty = {**DETECTION, "segments": [], "hasMusic": False, "regions": []}
        out, s3 = _run(_detect(empty))
        assert out.data["items_uri"].endswith("/artifacts/segments/manifest.json")
        assert _rows(out, s3) == []
        assert out.data["item_count"] == 0
        assert out.data["has_music"] is False
        assert out.data["music_segments"] == []


class TestMusicIdentification:
    def test_an_identified_event_carries_the_recording(self) -> None:
        out, s3 = _run(_identify())
        first = _rows(out, s3)[0]
        assert _seconds(first) == (0.0, 30.0)
        assert first["payload"] == {
            "label": "Example Song",
            "confidence": 0.91,
            "title": "Example Song",
            "artist": "Artist One, Artist Two",
            "album": "Example Album",
            "recordLabel": "Example Records",
            "releaseDate": "2020-01-01",
            "isrc": "XX0000000001",
            "musicIdentified": True,
            "detectionConfidence": 0.99,
            "identificationConfidence": 0.91,
        }

    def test_unidentified_music_is_written_and_silence_is_not(self) -> None:
        out, s3 = _run(_identify())
        rows = _rows(out, s3)
        assert [_seconds(r) for r in rows] == [(0.0, 30.0), (45.0, 60.0)]
        assert rows[1]["payload"] == {
            "label": "Unidentified music",
            "confidence": 0.8,
            "musicIdentified": False,
            "detectionConfidence": 0.8,
        }
        assert out.data["identified_count"] == 1
        assert out.data["has_music"] is True
        assert out.data["music_segments"] == [
            {"startMs": 0, "endMs": 30000},
            {"startMs": 45000, "endMs": 60000},
        ]

    def test_a_lone_artist_string_is_one_artist(self) -> None:
        event = {**IDENTIFICATION["events"][0], "artists": "Solo Artist"}
        out, s3 = _run(_identify({"events": [event]}))
        assert _rows(out, s3)[0]["payload"]["artist"] == "Solo Artist"

    def test_no_music_events_is_an_empty_artifact(self) -> None:
        out, s3 = _run(_identify({"events": [IDENTIFICATION["events"][1]]}))
        assert _rows(out, s3) == []
        assert out.data["has_music"] is False
        assert out.data["identified_count"] == 0


#: Three matches at the scores AudioShake gave a synthetic clip (0.34, 0.37), one strong
#: match, and one match with no identification score.
WEAK_AND_STRONG = {
    "events": [
        {
            **IDENTIFICATION["events"][0],
            "start": 0.0,
            "end": 10.0,
            "identificationConfidence": 0.34,
        },
        {
            **IDENTIFICATION["events"][0],
            "start": 10.0,
            "end": 20.0,
            "identificationConfidence": 0.91,
        },
        {
            **IDENTIFICATION["events"][0],
            "start": 20.0,
            "end": 30.0,
            "identificationConfidence": None,
        },
        IDENTIFICATION["events"][2],
    ]
}


class TestMatchThreshold:
    def test_by_default_every_match_is_kept_as_a_match(self) -> None:
        out, s3 = _run(_identify(WEAK_AND_STRONG))
        rows = _rows(out, s3)
        assert [r["payload"]["musicIdentified"] for r in rows] == [True, True, True, False]
        assert rows[0]["payload"]["title"] == "Example Song"
        assert rows[0]["payload"]["identificationConfidence"] == 0.34
        assert out.data["identified_count"] == 3
        assert out.data["dropped_match_count"] == 0

    def test_a_match_below_the_threshold_becomes_unidentified_music_with_its_scores(
        self,
    ) -> None:
        out, s3 = _run(_identify(WEAK_AND_STRONG), {"minIdentificationConfidence": 0.5})
        weak = _rows(out, s3)[0]
        # The music stays on the timeline; the match does not.
        assert _seconds(weak) == (0.0, 10.0)
        assert weak["payload"] == {
            "label": "Unidentified music",
            "confidence": 0.99,
            "musicIdentified": False,
            "detectionConfidence": 0.99,
            "identificationConfidence": 0.34,
            "matchDropped": True,
            "identificationThreshold": 0.5,
        }
        assert out.data["identified_count"] == 2
        assert out.data["dropped_match_count"] == 1

    def test_a_match_at_or_above_the_threshold_and_an_unscored_match_are_kept(self) -> None:
        out, s3 = _run(_identify(WEAK_AND_STRONG), {"minIdentificationConfidence": 0.5})
        rows = _rows(out, s3)
        assert rows[1]["payload"]["title"] == "Example Song"
        assert rows[1]["payload"]["confidence"] == 0.91
        assert "matchDropped" not in rows[1]["payload"]
        # No score to judge, so the threshold does not apply.
        assert rows[2]["payload"]["musicIdentified"] is True
        assert "identificationConfidence" not in rows[2]["payload"]

    def test_dropped_matches_still_count_as_music(self) -> None:
        out, s3 = _run(_identify(WEAK_AND_STRONG), {"minIdentificationConfidence": 1})
        assert out.data["has_music"] is True
        assert out.data["identified_count"] == 1
        assert out.data["dropped_match_count"] == 2
        assert out.data["music_segments"] == [
            {"startMs": 0, "endMs": 30000},
            {"startMs": 45000, "endMs": 60000},
        ]
        assert len(_rows(out, s3)) == 4

    def test_a_numeric_string_threshold_is_accepted(self) -> None:
        out, _ = _run(_identify(WEAK_AND_STRONG), {"minIdentificationConfidence": "0.5"})
        assert out.data["dropped_match_count"] == 1

    @pytest.mark.parametrize("value", [-0.1, 1.5, "high", True, float("nan")])
    def test_a_bad_threshold_fails_before_reading_the_job(self, value) -> None:
        models = _FakeModels(_job())
        s3 = _FakeS3(_identify())
        with pytest.raises(ValueError, match="minIdentificationConfidence"):
            h.handler.__wrapped__(
                _ctx({"minIdentificationConfidence": value}, models, s3),
                NodeInput(data=_resumed()),
            )
        assert models.calls == []

    def test_the_threshold_on_another_analysis_is_ignored_with_a_warning(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            out, _ = _run(_detect(), {"minIdentificationConfidence": 0.9})
        assert out.data["item_count"] == 3
        assert out.data["dropped_match_count"] is None
        reasons = [getattr(record, "reason", None) for record in caplog.records]
        assert "applies_to_music_identification_only" in reasons

    @pytest.mark.parametrize("document", [_diarize(), _detect(), _transcribe(), _align()])
    def test_the_count_is_null_for_the_other_analyses(self, document) -> None:
        out, _ = _run(document)
        assert out.data["dropped_match_count"] is None


class TestClamping:
    def test_rows_are_cut_to_the_analysed_duration_and_later_ones_dropped(self) -> None:
        block = {
            **DETECTION,
            "segments": [
                {"start": 110.0, "end": 120.0, "confidence": 0.9},
                {"start": 120.0, "end": 130.0, "confidence": 0.9},
            ],
        }
        out, s3 = _run(_detect(block, durationSeconds=115.5))
        assert [_seconds(r) for r in _rows(out, s3)] == [(110.0, 115.5)]
        assert out.data["duration_seconds"] == 115.5

    def test_without_a_duration_nothing_is_clamped(self) -> None:
        block = {**DETECTION, "segments": [{"start": 110.0, "end": 130.0, "confidence": 0.9}]}
        out, s3 = _run(_detect(block, durationSeconds=None))
        assert [_seconds(r) for r in _rows(out, s3)] == [(110.0, 130.0)]
        assert out.data["duration_seconds"] is None

    def test_unusable_entries_are_dropped_not_fatal(self) -> None:
        block = {
            **DIARIZATION,
            "segments": [
                {"speaker": "SPEAKER_00", "start": "x", "end": 2.0},
                {"speaker": "", "start": 1.0, "end": 2.0},
                {"speaker": "SPEAKER_00", "start": 3.0, "end": 3.0},
                {"speaker": "SPEAKER_01", "start": 4.0, "end": 5.0},
            ],
        }
        out, s3 = _run(_document("audio-diarize", "diarization", block))
        assert [r["payload"]["speaker"] for r in _rows(out, s3)] == ["SPEAKER_01"]


class TestArtifact:
    def test_the_artifact_is_run_scoped_under_the_tenant(self) -> None:
        out, _ = _run(_diarize())
        assert out.data["items_uri"] == (
            "s3://pipeline-data/tenants/t-1/runs/run-1/artifacts/segments/manifest.json"
        )

    def test_the_manifest_records_what_the_rows_are_for(self) -> None:
        out, s3 = _run(_identify())
        key = out.data["items_uri"].removeprefix("s3://pipeline-data/")
        manifest = json.loads(s3.client.objects[("pipeline-data", key)])
        assert manifest["producer"]["namespace"] == "audio.music-identification"
        assert manifest["producer"]["job_id"] == "job-1"
        assert manifest["model_versions"] == {"audioshake/music_identification": "unversioned"}


class TestFailures:
    def test_a_failed_job_is_raised_not_written_as_empty(self) -> None:
        with pytest.raises(RuntimeError, match="failed"):
            _run(_diarize(), job=_job(status="failed", error={"code": "AUDIOSHAKE_TASK_FAILED"}))

    def test_a_succeeded_job_without_a_result_uri_is_raised(self) -> None:
        with pytest.raises(RuntimeError, match="resultUri"):
            _run(_diarize(), job=_job(result_uri=None))

    def test_an_unknown_result_version_is_refused(self) -> None:
        with pytest.raises(ValueError, match="schemaVersion"):
            _run(_diarize(schemaVersion=2))

    def test_an_unknown_mode_is_refused(self) -> None:
        with pytest.raises(ValueError, match="mode"):
            _run(_diarize(mode="audio-separate"))

    def test_a_result_missing_its_block_is_refused(self) -> None:
        document = _diarize()
        del document["diarization"]
        with pytest.raises(ValueError, match="diarization"):
            _run(document)

    def test_a_block_whose_entries_are_not_a_list_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a list"):
            _run(_document("audio-diarize", "diarization", {"segments": {"a": 1}}))

    def test_a_result_of_another_analysis_is_refused(self) -> None:
        with pytest.raises(ValueError, match="wrong job"):
            _run(_detect(), data=_resumed(analysis="diarize"))

    def test_no_job_handle_is_a_wiring_error(self) -> None:
        with pytest.raises(ValueError, match="job_handle"):
            _run(_diarize(), data={"asset_id": "a-1"})


class TestAssetId:
    def test_the_job_handle_supplies_the_asset(self) -> None:
        out, _ = _run(_diarize())
        assert out.data["asset_id"] == "a-1"

    def test_a_configured_asset_wins(self) -> None:
        out, _ = _run(_diarize(), {"assetId": " a-9 "})
        assert out.data["asset_id"] == "a-9"

    def test_an_unresolved_asset_reference_is_refused(self) -> None:
        data = _resumed()
        data["job_handle"]["metadata"].pop("asset_id")
        with pytest.raises(ValueError, match="asset_id"):
            _run(_diarize(), {"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, data=data)


class TestMergeRegions:
    def test_over_the_cap_the_smallest_gaps_close_first(self) -> None:
        spans = [(0.0, 1.0), (1.5, 2.0), (10.0, 11.0), (11.1, 12.0)]
        assert h.merge_music_regions(spans, cap=2) == [
            {"startMs": 0, "endMs": 2000},
            {"startMs": 10000, "endMs": 12000},
        ]

    def test_the_default_cap_is_the_models_service_region_cap(self) -> None:
        spans = [(float(i * 20), float(i * 20 + 10)) for i in range(250)]
        regions = h.merge_music_regions(spans)
        assert len(regions) == h.MAX_MUSIC_REGIONS == 200
        assert regions[0]["startMs"] == 0
        assert regions[-1]["endMs"] == 249 * 20_000 + 10_000

    def test_milliseconds_round_half_up(self) -> None:
        assert h.merge_music_regions([(0.0005, 1.0015)]) == [{"startMs": 1, "endMs": 1002}]


class TestMinConfidenceScope:
    def test_a_threshold_on_another_analysis_is_ignored_with_a_warning(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            out, _ = _run(_diarize(), {"minConfidence": 0.9})
        assert out.data["item_count"] == 3
        assert "AUDIO_ANALYSIS_MIN_CONFIDENCE_IGNORED" in caplog.text


class TestLyricAlignment:
    def test_one_row_per_sung_line_with_its_timed_words(self) -> None:
        out, s3 = _run(_align())
        rows = _rows(out, s3)
        assert len(rows) == 2
        assert rows[0] == {
            "timeRange": {
                "start_time": {"value": 1.0, "rate": 1},
                "duration": {"value": 2.5, "rate": 1},
            },
            "payload": {
                "label": "First line here",
                "language": "en",
                "words": [
                    {"start": 1.0, "end": 1.6, "text": "First"},
                    {"start": 1.7, "end": 2.4, "text": "line"},
                    {"start": 2.5, "end": 3.5, "text": "here"},
                ],
            },
        }
        # AudioShake scores no line; none is invented.
        assert all("confidence" not in row["payload"] for row in rows)
        assert out.data["analysis"] == "align-lyrics"
        assert out.data["item_count"] == out.data["line_count"] == 2
        assert out.data["word_count"] == 5
        assert out.data["lyrics_text"] == "First line here\nSecond line"
        assert out.data["language"] == "en"

    def test_the_rows_are_shaped_for_the_lyrics_lane(self) -> None:
        out, s3 = _run(_align())
        key = out.data["items_uri"].removeprefix("s3://pipeline-data/")
        manifest = json.loads(s3.client.objects[("pipeline-data", key)])
        assert manifest["producer"]["namespace"] == "audio.lyrics"
        assert manifest["producer"]["analysis"] == "align-lyrics"

    def test_the_submitted_language_stands_in_when_none_was_reported(self) -> None:
        block = {**ALIGNMENT, "language": None}
        out, s3 = _run(_align(block), data=_resumed_lyrics("align-lyrics", "fr"))
        assert out.data["language"] == "fr"
        assert {row["payload"]["language"] for row in _rows(out, s3)} == {"fr"}

    def test_the_reported_language_wins_over_the_submitted_one(self) -> None:
        out, _ = _run(_align(), data=_resumed_lyrics("align-lyrics", "fr"))
        assert out.data["language"] == "en"

    def test_no_known_language_is_left_off_the_rows(self) -> None:
        block = {**ALIGNMENT, "language": None}
        out, s3 = _run(_align(block))
        assert out.data["language"] is None
        assert all("language" not in row["payload"] for row in _rows(out, s3))

    def test_lines_and_words_are_clamped_to_the_analysed_duration(self) -> None:
        out, s3 = _run(_align(durationSeconds=5.5))
        rows = _rows(out, s3)
        assert [_seconds(r) for r in rows] == [(1.0, 3.5), (4.0, 5.5)]
        # "line" starts at 5.0 and is cut to 5.5; nothing starts past the end here.
        assert rows[1]["payload"]["words"] == [
            {"start": 4.0, "end": 4.9, "text": "Second"},
            {"start": 5.0, "end": 5.5, "text": "line"},
        ]

    def test_a_word_starting_past_the_end_is_dropped_and_the_line_kept(self) -> None:
        out, s3 = _run(_align(durationSeconds=4.95))
        rows = _rows(out, s3)
        assert rows[1]["payload"]["words"] == [{"start": 4.0, "end": 4.9, "text": "Second"}]
        assert out.data["word_count"] == 4

    def test_unreadable_lines_and_words_are_dropped_not_fatal(self) -> None:
        block = {
            **ALIGNMENT,
            "lines": [
                {"start": "x", "end": 2.0, "text": "No time"},
                {"start": 2.0, "end": 3.0, "text": "  "},
                {
                    "start": 4.0,
                    "end": 5.0,
                    "text": "Kept",
                    "words": [{"start": 4.0, "end": 4.5, "text": "Kept"}, {"text": "untimed"}],
                },
            ],
        }
        out, s3 = _run(_align(block))
        rows = _rows(out, s3)
        assert [r["payload"]["label"] for r in rows] == ["Kept"]
        assert rows[0]["payload"]["words"] == [{"start": 4.0, "end": 4.5, "text": "Kept"}]

    def test_a_line_timed_without_words_carries_an_empty_word_list(self) -> None:
        block = {**ALIGNMENT, "lines": [{"start": 1.0, "end": 2.0, "text": "Only the line"}]}
        out, s3 = _run(_align(block))
        assert _rows(out, s3)[0]["payload"]["words"] == []
        assert out.data["word_count"] == 0

    def test_nothing_sung_is_an_empty_artifact(self) -> None:
        out, s3 = _run(_align({"text": "", "language": None, "lines": []}))
        assert _rows(out, s3) == []
        assert out.data["item_count"] == out.data["line_count"] == 0
        assert out.data["lyrics_text"] == ""

    def test_without_a_text_the_lines_are_the_lyrics(self) -> None:
        block = {key: value for key, value in ALIGNMENT.items() if key != "text"}
        out, _ = _run(_align(block))
        assert out.data["lyrics_text"] == "First line here\nSecond line"

    def test_lines_that_are_not_a_list_are_refused(self) -> None:
        with pytest.raises(ValueError, match="not a list"):
            _run(_align({"text": "x", "lines": None}))

    def test_the_other_analyses_outputs_are_null(self) -> None:
        out, _ = _run(_align())
        assert out.data["num_speakers"] is None
        assert out.data["has_music"] is None
        assert out.data["identified_count"] is None
        assert out.data["music_segments"] == []


class TestLyricTranscription:
    def test_the_text_is_the_output_and_no_row_is_written(self) -> None:
        out, s3 = _run(_transcribe())
        assert out.data["analysis"] == "transcribe-lyrics"
        assert out.data["lyrics_text"] == "First line here\nSecond line\n\nThird line"
        assert out.data["line_count"] == 3
        assert out.data["language"] == "en"
        # No timing, so nothing to place on a timeline — but the artifact is written.
        assert out.data["items_uri"].endswith("/artifacts/segments/manifest.json")
        assert _rows(out, s3) == []
        assert out.data["item_count"] == 0
        assert out.data["word_count"] is None

    def test_an_instrumental_is_empty_text_not_an_error(self) -> None:
        out, _ = _run(_transcribe({"text": "", "language": None}))
        assert out.data["lyrics_text"] == ""
        assert out.data["line_count"] == 0
        assert out.data["language"] is None

    def test_the_submitted_language_stands_in(self) -> None:
        out, _ = _run(
            _transcribe({"text": "La la", "language": None}),
            data=_resumed_lyrics("transcribe-lyrics", "es"),
        )
        assert out.data["language"] == "es"

    def test_a_text_that_is_not_a_string_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a string"):
            _run(_transcribe({"text": None, "language": "en"}))

    def test_a_transcription_answering_an_alignment_wait_is_refused(self) -> None:
        with pytest.raises(ValueError, match="wrong job"):
            _run(_transcribe(), data=_resumed(analysis="align-lyrics"))

    def test_the_music_and_speaker_outputs_are_null(self) -> None:
        out, _ = _run(_transcribe())
        assert out.data["num_speakers"] is None
        assert out.data["has_music"] is None
        assert out.data["identified_count"] is None


class TestNonLyricOutputs:
    @pytest.mark.parametrize("document", [_diarize(), _detect(), _identify()])
    def test_the_lyric_outputs_are_null(self, document) -> None:
        out, _ = _run(document)
        for key in ("lyrics_text", "language", "line_count", "word_count"):
            assert out.data[key] is None, key


class TestOutputContract:
    @pytest.mark.parametrize(
        "document", [_diarize(), _detect(), _identify(), _transcribe(), _align()]
    )
    def test_every_analysis_emits_exactly_the_declared_outputs(self, document) -> None:
        out, _ = _run(document)
        assert_output_matches_manifest(
            out.data, _MANIFEST, handle="analysis", label=document["mode"]
        )
