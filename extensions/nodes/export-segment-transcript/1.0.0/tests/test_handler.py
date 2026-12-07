"""Unit tests for the export-segment-transcript node (1.0.0).

Pins: lane rows (as the asset service projects them) become ``sentences[]`` in seconds
with ``speaker_id`` scoped per producing run; the document lands under the node's
execution prefix and its uri is the output; rows without time or text are dropped; an
empty lane finishes as skipped unless ``failOnEmpty``; and the document is read by
``load-output`` 1.0.0 with the exact mapping the VoD lower-third pipeline configures.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys

import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError

_HERE = os.path.dirname(__file__)
_MANIFEST = load_manifest(os.path.join(_HERE, "..", "node-manifest.json"))
_HANDLER_PATH = os.path.abspath(os.path.join(_HERE, "..", "src", "handler.py"))
_LOAD_OUTPUT_PATH = os.path.abspath(
    os.path.join(_HERE, "..", "..", "..", "load-output", "1.0.0", "src", "handler.py")
)


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


h = _load("export_segment_transcript_handler_1_0_0", _HANDLER_PATH)

PREFIX = "executions/t-1/p-1/e-1/"


class _FakeAssets:
    def __init__(self, rows: list[dict], *, duration: float | None = None) -> None:
        self.rows = rows
        self.duration = duration
        self.lane_calls: list[tuple[str, str, str]] = []

    def list_segments(self, asset_id, namespace, *, alias="production"):
        self.lane_calls.append((asset_id, namespace, alias))
        return list(self.rows)

    def get_duration_seconds(self, asset_id):  # noqa: ARG002
        return self.duration


class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    def put_bytes(self, uri, body, content_type):
        self.objects[uri] = (body, content_type)


def _row(start, duration, text, speaker=None, *, run="nr-a", chunk=0, rate=1, **extra):
    """A row as ``GET /assets/{id}/segments`` projects it (``_project_row``)."""
    payload = {"label": text, **extra}
    if speaker is not None:
        payload["speaker"] = speaker
    time_range = {
        "start_time": {"value": start * rate, "rate": rate},
        "duration": {"value": duration * rate, "rate": rate},
    }
    payload["timerange"] = time_range
    return {
        "id": f"seg-{start}",
        "timeRange": time_range,
        "startMs": int(start * 1000),
        "endMs": int((start + duration) * 1000),
        "payload": payload,
        "createdByRunId": run,
        "chunk": chunk,
    }


def _run(config, rows, data=None, *, duration=None):
    assets = _FakeAssets(rows, duration=duration)
    s3 = _FakeS3()
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="export-segment-transcript",
        instance_id="n_export",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        assets=assets,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix=PREFIX,
    )
    out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    # Every output shape the handler returns (completed and skipped) is held to the
    # manifest's output_schema.
    assert_output_matches_manifest(out.data, _MANIFEST)
    return out, assets, s3


def _document(s3: _FakeS3, uri: str) -> dict:
    body, content_type = s3.objects[uri]
    assert content_type == "application/json"
    return json.loads(body)


_TWO_WINDOWS = [
    # Rows deliberately out of order: the lane's paged order is not trusted.
    _row(61.5, 2.0, "Thanks for having me.", "spk_0", run="nr-w2", chunk=1, confidence=0.91),
    _row(
        1.25,
        3.5,
        "Good evening, I'm joined by the minister.",
        "spk_0",
        run="nr-w1",
        confidence=0.987,
        language="en-US",
    ),
    _row(5.0, 4.0, "Good evening.", "spk_1", run="nr-w1", confidence=0.95, language="en-US"),
]


def test_writes_rich_transcript_to_execution_prefix_and_outputs_uri():
    out, assets, s3 = _run({"assetId": "hour-1"}, _TWO_WINDOWS, duration=3600.0)

    uri = f"s3://data-bucket/{PREFIX}nodes/n_export/artifacts/transcript.json"
    assert out.status == "completed"
    assert out.data["uri"] == uri
    assert out.data["bucket"] == "data-bucket"
    assert out.data["key"] == f"{PREFIX}nodes/n_export/artifacts/transcript.json"
    assert assets.lane_calls == [("hour-1", "audio.transcript", "production")]

    doc = _document(s3, uri)
    assert doc["sentences"] == [
        {
            "id": 0,
            "text": "Good evening, I'm joined by the minister.",
            "start": 1.25,
            "end": 4.75,
            "confidence": 0.987,
            "speaker_id": "w01_spk_0",
        },
        {
            "id": 1,
            "text": "Good evening.",
            "start": 5.0,
            "end": 9.0,
            "confidence": 0.95,
            "speaker_id": "w01_spk_1",
        },
        {
            "id": 2,
            "text": "Thanks for having me.",
            "start": 61.5,
            "end": 63.5,
            "confidence": 0.91,
            "speaker_id": "w02_spk_0",
        },
    ]
    assert doc["num_sentences"] == 3
    assert doc["num_global_speakers"] == 3
    assert doc["audio_duration_sec"] == 3600.0
    assert doc["language"] == "en-US"
    assert doc["source"] == {
        "kind": "segment_lane",
        "asset_id": "hour-1",
        "namespace": "audio.transcript",
        "alias": "production",
        "speaker_scope": "window",
        "window_count": 2,
    }
    assert out.data["sentence_count"] == 3
    assert out.data["speaker_count"] == 3
    assert out.data["window_count"] == 2


def test_same_label_in_two_windows_is_two_speakers_unless_verbatim():
    _, _, s3 = _run({"assetId": "hour-1", "speakerScope": "verbatim"}, _TWO_WINDOWS)
    doc = _document(s3, next(iter(s3.objects)))
    assert [s["speaker_id"] for s in doc["sentences"]] == ["spk_0", "spk_1", "spk_0"]
    assert doc["num_global_speakers"] == 2


def test_rows_without_run_id_are_scoped_by_chunk():
    rows = [
        _row(1.0, 1.0, "a", "spk_0", run=None, chunk=0),
        _row(70.0, 1.0, "b", "spk_0", run=None, chunk=1),
    ]
    _, _, s3 = _run({"assetId": "hour-1"}, rows)
    doc = _document(s3, next(iter(s3.objects)))
    assert [s["speaker_id"] for s in doc["sentences"]] == ["w01_spk_0", "w02_spk_0"]


def test_rational_time_with_rate_and_ms_fallback():
    rated = _row(2.0, 1.5, "rated", "spk_0", rate=25)
    ms_only = _row(10.0, 2.0, "ms only", "spk_0")
    ms_only["timeRange"] = None
    _, _, s3 = _run({"assetId": "hour-1"}, [rated, ms_only])
    doc = _document(s3, next(iter(s3.objects)))
    assert [(s["start"], s["end"]) for s in doc["sentences"]] == [(2.0, 3.5), (10.0, 12.0)]


def test_unusable_rows_are_dropped_and_counted():
    no_time = _row(1.0, 1.0, "no time", "spk_0")
    no_time["timeRange"], no_time["startMs"], no_time["endMs"] = None, None, None
    rows = [
        no_time,
        _row(2.0, 0.0, "zero length", "spk_0"),
        _row(3.0, 1.0, "   ", "spk_0"),
        _row(4.0, 1.0, "kept", None),
    ]
    out, _, s3 = _run({"assetId": "hour-1"}, rows)
    doc = _document(s3, out.data["uri"])
    assert doc["sentences"] == [
        {"id": 0, "text": "kept", "start": 4.0, "end": 5.0, "confidence": None, "speaker_id": ""}
    ]
    assert out.data["dropped_count"] == 3
    assert doc["num_global_speakers"] == 0


def test_empty_speaker_field_omits_speakers():
    _, _, s3 = _run({"assetId": "hour-1", "laneSpeakerField": ""}, _TWO_WINDOWS)
    doc = _document(s3, next(iter(s3.objects)))
    assert {s["speaker_id"] for s in doc["sentences"]} == {""}


def test_asset_id_falls_back_to_upstream_detail_and_lane_settings_apply():
    out, assets, _ = _run(
        {"laneNamespace": "audio.speaker-turns", "laneAlias": "candidate"},
        _TWO_WINDOWS,
        data={"detail": {"asset_id": "hour-9"}},
    )
    assert assets.lane_calls == [("hour-9", "audio.speaker-turns", "candidate")]
    assert out.data["asset_id"] == "hour-9"


def test_empty_lane_writes_empty_document_and_skips():
    out, _, s3 = _run({"assetId": "hour-1"}, [])
    assert out.status == "skipped"
    doc = _document(s3, out.data["uri"])
    assert doc["sentences"] == []
    assert doc["num_sentences"] == 0
    assert out.data["sentence_count"] == 0


def test_empty_lane_fails_when_fail_on_empty():
    with pytest.raises(NodePermanentError, match="no usable rows"):
        _run({"assetId": "hour-1", "failOnEmpty": True}, [])


def test_missing_asset_id_and_bad_scope_are_refused():
    with pytest.raises(NodePermanentError, match="no asset id"):
        _run({}, _TWO_WINDOWS)
    with pytest.raises(NodePermanentError, match="speakerScope"):
        _run({"assetId": "hour-1", "speakerScope": "global"}, _TWO_WINDOWS)


def test_load_output_reads_the_document_with_the_vod_mapping():
    """The contract this node exists for: load-output 1.0.0 with the lower-third
    pipeline's own ``load_output`` mapping (news-interview-lower-third 2.1.2)."""
    lo = _load("load_output_handler_for_export_contract", _LOAD_OUTPUT_PATH)
    _, _, s3 = _run({"assetId": "hour-1"}, _TWO_WINDOWS)
    doc = _document(s3, next(iter(s3.objects)))
    vod_mapping = {
        "segmentsPath": "sentences",
        "startField": "start",
        "endField": "end",
        "speakerField": "speaker_id",
        "textField": "text",
        "confidenceField": "confidence",
        "confidenceScale": "unit",
        "timeUnit": "seconds",
        "timeFormat": "hms",
    }
    cues, bounds, raw = lo._build_cues(vod_mapping, doc)
    assert cues[0] == {
        "start_time": "00:00:01.250",
        "end_time": "00:00:04.750",
        "text": "Good evening, I'm joined by the minister.",
        "speaker_id": "w01_spk_0",
    }
    assert [c["speaker_id"] for c in cues] == ["w01_spk_0", "w01_spk_1", "w02_spk_0"]
    assert bounds[-1] == (61.5, 63.5)
    assert raw[0]["confidence"] == 0.987
