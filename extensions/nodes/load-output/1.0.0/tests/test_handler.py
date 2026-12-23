"""Unit tests for the load-output node handler (1.3.0).

Behaviours that matter: asset_metadata mode composes the s3 URI from a metadata
namespace's bucket/key fields; s3_uri mode uses an explicit URI (and rejects an
unresolved variable); sentences map to hh:mm:ss.sss cues with speaker+text;
coverage scalars (chunk_start/end, transcript/total duration) are computed; the
transcript is emitted as a JSON STRING; empty input fails unless failOnEmpty is
off.

1.1.0 added ``output.segments`` — the write-ready batch for a grain=segments
step — so the tests below also pin: numeric OTIO times independent of
``timeFormat``, the payload field names the seeded segment schemas declare,
per-cue clamping/dropping against a KNOWN media duration only, and an empty
(but present and typed) batch on the skip path.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys

import pytest
from node_middleware import NodeContext, NodeInput

_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "load_output_handler_1_5_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


class _FakeAssets:
    def __init__(self, *, namespace: dict | None = None, duration: float | None = None) -> None:
        self._namespace = namespace or {}
        self._duration = duration
        self.get_metadata_calls: list[tuple[str, str | None]] = []
        # 1.3.0 pinned reads: version -> stored (snake_case) value.
        self.versions: dict[int, dict] = {}
        self.get_version_calls: list[tuple[str, str, int]] = []

    def get_metadata(self, asset_id, namespace=None):
        self.get_metadata_calls.append((asset_id, namespace))
        return dict(self._namespace)

    def get_metadata_version(self, asset_id, namespace, version):
        self.get_version_calls.append((asset_id, namespace, int(version)))
        value = self.versions.get(int(version))
        return None if value is None else dict(value)

    def get_duration_seconds(self, asset_id):  # noqa: ARG002
        return self._duration


def _run(config, data=None, *, assets=None):
    fake_assets = assets if assets is not None else _FakeAssets()
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="load-output",
        instance_id="n_load01",
        version="1.5.0",
        node_run_id="nr-1",
        config=config,
        models=None,
        events=None,
        assets=fake_assets,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


_SENTENCES_DOC = {
    "sentences": [
        {
            "id": 0,
            "start": 26.978,
            "end": 29.278,
            "speaker_id": "SPEAKER_00",
            "text": "So these guys just disappeared?",
            "confidence": 0.875,
        },
        {
            "id": 1,
            "start": 29.958,
            "end": 34.009,
            "speaker_id": "SPEAKER_01",
            "text": "Yeah, on that stretch.",
            "confidence": 0.933,
        },
    ]
}

_DIARIZATION_CONFIG = {
    "assetId": "a-1",
    "source": "asset_metadata",
    "metadataNamespace": "speech.diarization-output",
    "bucketField": "diarization_output_bucket",
    "keyField": "diarization_transcript_key",
    "format": "json",
    "segmentsPath": "sentences",
    "startField": "start",
    "endField": "end",
    "speakerField": "speaker_id",
    "textField": "text",
    "timeUnit": "seconds",
    "timeFormat": "hms",
}

_NAMESPACE = {
    "diarization_output_bucket": "example-diarization-output-123456789012-us-east-1",
    "diarization_transcript_key": "micro-workflow/speech-diarization/asset/transcripts/final_transcript.json",
}


def test_asset_metadata_mode_composes_uri_and_maps_cues(monkeypatch):
    captured = {}

    def _fake_load(uri):
        captured["uri"] = uri
        return _SENTENCES_DOC

    monkeypatch.setattr(h, "_load_json_s3", _fake_load)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
    out = _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)

    assert captured["uri"] == (
        "s3://example-diarization-output-123456789012-us-east-1/"
        "micro-workflow/speech-diarization/asset/transcripts/final_transcript.json"
    )
    assert assets.get_metadata_calls == [("a-1", "speech.diarization-output")]

    cues = json.loads(out.data["transcript"])
    assert len(cues) == 2
    assert cues[0] == {
        "start_time": "00:00:26.978",
        "end_time": "00:00:29.278",
        "text": "So these guys just disappeared?",
        "speaker_id": "SPEAKER_00",
    }
    assert out.data["cue_count"] == 2
    assert out.data["chunk_start_time"] == "00:00:26.978"
    assert out.data["chunk_end_time"] == "00:00:34.009"
    assert out.data["transcript_duration"] == "00:00:07.031"
    assert out.data["total_duration"] == "00:11:58.900"
    assert out.data["text"].startswith("SPEAKER_00: So these guys")


def test_s3_uri_mode_uses_explicit_uri(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    config = dict(_DIARIZATION_CONFIG, source="s3_uri", sourceUri="s3://b/k/final_transcript.json")
    out = _run(config, {})
    assert out.data["cue_count"] == 2


def test_s3_uri_unresolved_variable_raises():
    config = dict(_DIARIZATION_CONFIG, source="s3_uri", sourceUri="s3://b/{{nodes.x.output.key}}")
    with pytest.raises(ValueError, match="unresolved variable"):
        _run(config, {})


def test_missing_namespace_raises(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace={}, duration=None)
    with pytest.raises(ValueError, match="no 'speech.diarization-output' metadata namespace"):
        _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)


def test_milliseconds_unit_and_seconds_format(monkeypatch):
    doc = {"sentences": [{"start": 30030, "end": 30830, "speaker_id": "S0", "text": "hi"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    config = dict(_DIARIZATION_CONFIG, timeUnit="milliseconds", timeFormat="seconds")
    assets = _FakeAssets(namespace=_NAMESPACE, duration=100.0)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)
    cues = json.loads(out.data["transcript"])
    assert cues[0]["start_time"] == "30.030"
    assert cues[0]["end_time"] == "30.830"


def test_empty_fails_by_default(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: {"sentences": []})
    assets = _FakeAssets(namespace=_NAMESPACE)
    with pytest.raises(ValueError, match="no usable cues"):
        _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)


def test_empty_skips_when_fail_off(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: {"sentences": []})
    assets = _FakeAssets(namespace=_NAMESPACE)
    config = dict(_DIARIZATION_CONFIG, failOnEmpty=False)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)
    assert out.status == "skipped"
    assert out.data["cue_count"] == 0


# ---------------------------------------------------------------------------
# 1.1.0 — output.segments (the grain=segments batch)
# ---------------------------------------------------------------------------

#: The payload field names the seeded segment schemas declare. Pinned here so a
#: payload key that the bound schema would reject fails in unit tests rather
#: than as a 422 on a real all-or-nothing batch write. Verified against the
#: deployed ``sch-system-segment-speaker-turn``.
_DECLARED_SEGMENT_FIELDS = {"label", "notes", "confidence", "speaker", "sentiment"}

_CONF_CONFIG = dict(_DIARIZATION_CONFIG, confidenceField="confidence")


def test_segments_are_a_real_list_with_numeric_otio_times(monkeypatch):
    """timeFormat governs the PROMPT cues only. The batch must stay numeric:
    a 'hh:mm:ss' string is not a RationalTime and the write would reject it."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
    out = _run(_CONF_CONFIG, {"asset_id": "a-1"}, assets=assets)

    segments = out.data["segments"]
    assert isinstance(segments, list), "itemsSourcePath must resolve to a LIST"
    assert out.data["segment_count"] == 2

    first = segments[0]
    assert set(first) == {"timeRange", "payload"}
    tr = first["timeRange"]
    assert tr == {
        "start_time": {"value": 26.978, "rate": 1},
        "duration": {"value": pytest.approx(2.3), "rate": 1},
    }
    # numeric, not formatted — and the prompt cue for the same row IS formatted
    assert isinstance(tr["start_time"]["value"], float)
    assert json.loads(out.data["transcript"])[0]["start_time"] == "00:00:26.978"


def test_segment_payload_uses_the_declared_schema_field_names(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
    out = _run(_CONF_CONFIG, {"asset_id": "a-1"}, assets=assets)

    payload = out.data["segments"][0]["payload"]
    assert payload == {
        "label": "So these guys just disappeared?",
        "speaker": "SPEAKER_00",
        "confidence": 0.875,
    }
    for item in out.data["segments"]:
        undeclared = set(item["payload"]) - _DECLARED_SEGMENT_FIELDS
        assert not undeclared, f"payload key(s) no schema declares: {undeclared}"


def test_confidence_omitted_when_no_field_configured(monkeypatch):
    """An unconfigured confidence must be ABSENT, not defaulted: inventing a
    number would assert a certainty the producer never reported."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
    out = _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)
    for item in out.data["segments"]:
        assert "confidence" not in item["payload"]


def test_cue_overshooting_the_media_is_clamped(monkeypatch):
    doc = {"sentences": [{"start": 10.0, "end": 61.5, "speaker_id": "S0", "text": "tail"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=60.0)
    out = _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)

    assert out.data["clamped_count"] == 1
    assert out.data["dropped_count"] == 0
    tr = out.data["segments"][0]["timeRange"]
    assert tr["start_time"]["value"] == 10.0
    assert tr["duration"]["value"] == pytest.approx(50.0)  # trimmed to the media end


def test_cue_starting_past_the_media_is_dropped(monkeypatch):
    doc = {
        "sentences": [
            {"start": 5.0, "end": 6.0, "speaker_id": "S0", "text": "keep"},
            {"start": 61.0, "end": 62.0, "speaker_id": "S0", "text": "beyond"},
        ]
    }
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=60.0)
    out = _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)

    assert out.data["dropped_count"] == 1
    assert out.data["segment_count"] == 1
    assert out.data["segments"][0]["payload"]["label"] == "keep"
    # the prompt cues are NOT filtered by the media bound — only the batch is
    assert out.data["cue_count"] == 2


def test_no_clamping_when_media_duration_is_unknown(monkeypatch):
    """Clamping against a bound derived FROM the cues could never trim anything
    and would report a misleading zero, so an unknown duration clamps nothing."""
    doc = {"sentences": [{"start": 1.0, "end": 9999.0, "speaker_id": "S0", "text": "long"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    out = _run(_DIARIZATION_CONFIG, {"asset_id": "a-1"}, assets=assets)

    assert out.data["clamped_count"] == 0
    assert out.data["dropped_count"] == 0
    assert out.data["segments"][0]["timeRange"]["duration"]["value"] == pytest.approx(9998.0)


def test_explicit_duration_override_drives_the_clamp(monkeypatch):
    doc = {"sentences": [{"start": 1.0, "end": 40.0, "speaker_id": "S0", "text": "x"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    config = dict(_DIARIZATION_CONFIG, durationSeconds=30)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    assert out.data["clamped_count"] == 1
    assert out.data["segments"][0]["timeRange"]["duration"]["value"] == pytest.approx(29.0)


def test_milliseconds_unit_converts_in_the_batch_too(monkeypatch):
    doc = {"sentences": [{"start": 30030, "end": 30830, "speaker_id": "S0", "text": "hi"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    config = dict(_DIARIZATION_CONFIG, timeUnit="milliseconds")
    assets = _FakeAssets(namespace=_NAMESPACE, duration=100.0)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    tr = out.data["segments"][0]["timeRange"]
    assert tr["start_time"]["value"] == pytest.approx(30.030)
    assert tr["duration"]["value"] == pytest.approx(0.800)


def test_skip_path_still_emits_a_present_typed_empty_batch(monkeypatch):
    """A downstream itemsSourcePath must resolve. An ABSENT key is substituted as
    the literal '{{nodes...}}' string, which the write would then reject."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: {"sentences": []})
    assets = _FakeAssets(namespace=_NAMESPACE)
    config = dict(_DIARIZATION_CONFIG, failOnEmpty=False)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    assert out.status == "skipped"
    assert out.data["segments"] == []
    assert out.data["segment_count"] == 0
    assert out.data["clamped_count"] == 0
    assert out.data["dropped_count"] == 0


def test_segments_ids_are_not_set(monkeypatch):
    """The Asset Service derives content-addressed deterministic ids; supplying
    our own would fight it."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
    out = _run(_CONF_CONFIG, {"asset_id": "a-1"}, assets=assets)
    for item in out.data["segments"]:
        assert "id" not in item


def test_real_diarization_shape_maps_cleanly(monkeypatch):
    """Faithful sample of a real speech-diarization final_transcript.json
    (495 sentences, seconds, per-sentence confidence, audio_duration_sec
    2867.431). Verified live: 495/495 items, zero clamped, zero dropped."""
    doc = {
        "language": "en",
        "num_global_speakers": 13,
        "num_sentences": 3,
        "audio_duration_sec": 2867.431,
        "sentences": [
            {
                "id": 0,
                "text": "From the world of politics to the world of business, "
                "this is Balance of Power.",
                "start": 2.938,
                "end": 9.098,
                "confidence": 0.982,
                "speaker_id": "SPEAKER_07",
                "word_id_range": [0, 14],
            },
            {
                "id": 1,
                "text": "Live from Washington, D .C.",
                "start": 11.038,
                "end": 20.889,
                "confidence": 0.989,
                "speaker_id": "SPEAKER_06",
                "word_id_range": [15, 19],
            },
            {
                "id": 2,
                "text": "From Bloomberg's Washington, D .C. studios to our TV "
                "and radio audiences worldwide, welcome to Balance of Power.",
                "start": 24.228,
                "end": 29.608,
                "confidence": 0.995,
                "speaker_id": "SPEAKER_01",
                "word_id_range": [20, 37],
            },
        ],
    }
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=2867.431)
    out = _run(_CONF_CONFIG, {"asset_id": "a-1"}, assets=assets)

    assert out.data["segment_count"] == 3
    assert out.data["clamped_count"] == 0
    assert out.data["dropped_count"] == 0
    assert out.data["segments"][0] == {
        "timeRange": {
            "start_time": {"value": 2.938, "rate": 1},
            "duration": {"value": pytest.approx(6.16), "rate": 1},
        },
        "payload": {
            "label": "From the world of politics to the world of business, "
            "this is Balance of Power.",
            "speaker": "SPEAKER_07",
            "confidence": 0.982,
        },
    }
    # every payload conforms to the lane's declared contract
    for item in out.data["segments"]:
        assert not set(item["payload"]) - _DECLARED_SEGMENT_FIELDS


# ---------------------------------------------------------------------------
# Regression: durationSeconds="0" is UNSET, not a zero-length media
# ---------------------------------------------------------------------------
# Caught in production, not in review: the node's own default_values ship
# durationSeconds="0", the UI sends it verbatim, and an `is not None` check read
# that as a real media bound of zero — so every cue satisfied
# `start_s >= media_duration` and all 495 real segments were dropped while the
# step reported success (skipIfEmpty turned the empty batch into a no-op).


@pytest.mark.parametrize("zero", ["0", 0, 0.0, "", "  ", None])
def test_zero_or_blank_duration_is_treated_as_unset(monkeypatch, zero):
    """The manifest documents 0/empty as 'use the asset's probed duration'."""
    doc = {"sentences": [{"start": 2.938, "end": 9.098, "speaker_id": "S0", "text": "x"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    # no probed duration either -> nothing to clamp against, but NOTHING dropped
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    config = dict(_DIARIZATION_CONFIG, durationSeconds=zero)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    assert out.data["dropped_count"] == 0, "a zero/blank duration must not drop cues"
    assert out.data["segment_count"] == 1
    assert out.data["segments"][0]["timeRange"]["duration"]["value"] == pytest.approx(6.16)


def test_zero_duration_falls_back_to_the_probed_duration(monkeypatch):
    """0 in config must not shadow a real probe."""
    doc = {"sentences": [{"start": 10.0, "end": 61.5, "speaker_id": "S0", "text": "tail"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=60.0)
    config = dict(_DIARIZATION_CONFIG, durationSeconds="0")
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    assert out.data["clamped_count"] == 1
    assert out.data["segments"][0]["timeRange"]["duration"]["value"] == pytest.approx(50.0)


def test_zero_duration_does_not_zero_the_prompt_scalars(monkeypatch):
    """The same bug also made total_duration report 00:00:00 in 1.0.0."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    config = dict(_DIARIZATION_CONFIG, durationSeconds="0")
    out = _run(config, {"asset_id": "a-1"}, assets=assets)
    # falls back to the last cue end, not to zero
    assert out.data["total_duration"] == "00:00:34.009"


def test_negative_duration_is_also_unset(monkeypatch):
    doc = {"sentences": [{"start": 1.0, "end": 2.0, "speaker_id": "S0", "text": "x"}]}
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    config = dict(_DIARIZATION_CONFIG, durationSeconds=-5)
    out = _run(config, {"asset_id": "a-1"}, assets=assets)
    assert out.data["dropped_count"] == 0
    assert out.data["segment_count"] == 1


def test_the_real_495_cue_run_with_the_shipped_default(monkeypatch):
    """End-to-end shape of the failing production run: the preset sets no
    durationSeconds, the node default supplies '0', and the asset has no
    probed technical.general.duration_seconds (its mediainfo lives at
    representation level). Every cue must still survive."""
    doc = {
        "audio_duration_sec": 2867.431,
        "sentences": [
            {
                "id": i,
                "start": 2.938 + i * 5,
                "end": 9.098 + i * 5,
                "speaker_id": f"SPEAKER_{i:02d}",
                "text": f"line {i}",
                "confidence": 0.9,
            }
            for i in range(20)
        ],
    }
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc)
    assets = _FakeAssets(namespace=_NAMESPACE, duration=None)
    config = dict(_CONF_CONFIG, durationSeconds="0")
    out = _run(config, {"asset_id": "a-1"}, assets=assets)

    assert out.data["cue_count"] == 20
    assert out.data["segment_count"] == 20
    assert out.data["dropped_count"] == 0
    assert out.data["clamped_count"] == 0


# ---------------------------------------------------------------------------
# 1.2.0 — GROUPED mode (label on the parent, times on the children)
#
# Shapes and values below mirror a real face-recognition facemetadata.json:
# people[] each carry name / confidence (0..100, null when unnamed) plus
# appearances[] of {begin_ms, end_ms, representative_frame} sampled roughly once
# a second.
# ---------------------------------------------------------------------------

_FACE_DOC = {
    "collection_id": "col-1",
    "duration_sec": 300.0,
    "stats": {"num_people": 3, "num_tracks": 6},
    "people": [
        {
            "person_id": 0,
            "name": "Kevin Kilner",
            "named": True,
            "name_source": "celebrity",
            "confidence": 99.11110533986773,
            "appearances": [
                # three consecutive ~0.8s windows -> one span once merged
                {"begin_ms": 30030, "end_ms": 30830, "representative_frame": 900},
                {"begin_ms": 31031, "end_ms": 31831, "representative_frame": 930},
                {"begin_ms": 32031, "end_ms": 32831, "representative_frame": 960},
                # a 13s jump -> must stay a separate span
                {"begin_ms": 46046, "end_ms": 46846, "representative_frame": 1380},
            ],
        },
        {
            "person_id": 1,
            "name": "Reid Scott",
            "named": True,
            "confidence": 99.97051548957825,
            "appearances": [
                {"begin_ms": 10010, "end_ms": 10810, "representative_frame": 300},
            ],
        },
        {
            "person_id": 3,
            "name": "Person_3",
            "named": False,
            # unnamed clusters really do carry a null confidence
            "confidence": None,
            "appearances": [
                {"begin_ms": 20020, "end_ms": 20820, "representative_frame": 600},
            ],
        },
    ],
}

_FACE_CONFIG = {
    "assetId": "asset-1",
    "source": "s3_uri",
    "sourceUri": "s3://bucket/facemetadata.json",
    "format": "json",
    "groupPath": "people",
    "groupLabelField": "name",
    "groupConfidenceField": "confidence",
    "segmentsPath": "appearances",
    "startField": "begin_ms",
    "endField": "end_ms",
    "timeUnit": "milliseconds",
    "mergeGapSeconds": 2,
    "confidenceScale": "percent",
    "failOnEmpty": False,
}


def _face_data(monkeypatch, doc=None, **overrides):
    """Run the handler over a face-shaped document, returning ``NodeOutput.data``."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: doc if doc is not None else _FACE_DOC)
    return _run({**_FACE_CONFIG, **overrides}).data


def test_grouped_expands_parent_label_over_child_intervals(monkeypatch):
    """The label lives on the person; every appearance inherits it."""
    data = _face_data(monkeypatch)
    labels = [s["payload"]["label"] for s in data["segments"]]
    assert set(labels) == {"Kevin Kilner", "Reid Scott", "Person_3"}


def test_grouped_merges_fragments_within_the_gap(monkeypatch):
    """Three consecutive ~1s windows collapse; a 13s jump does not.

    Without this the producer's per-frame sampling would put hundreds of
    sub-second rows on the timeline for one continuous on-screen run.
    """
    data = _face_data(monkeypatch)
    kevin = [s for s in data["segments"] if s["payload"]["label"] == "Kevin Kilner"]
    assert len(kevin) == 2

    merged = min(kevin, key=lambda s: s["timeRange"]["start_time"]["value"])
    assert merged["timeRange"]["start_time"]["value"] == pytest.approx(30.030)
    # 30.030 -> 32.831 as one span, not three
    assert merged["timeRange"]["duration"]["value"] == pytest.approx(2.801)


def test_merge_gap_zero_keeps_every_interval(monkeypatch):
    data = _face_data(monkeypatch, mergeGapSeconds=0)
    kevin = [s for s in data["segments"] if s["payload"]["label"] == "Kevin Kilner"]
    assert len(kevin) == 4


def test_percent_confidence_is_normalized_to_unit(monkeypatch):
    """0..100 from the provider must not land next to 0..1 from diarization."""
    data = _face_data(monkeypatch)
    kevin = next(s for s in data["segments"] if s["payload"]["label"] == "Kevin Kilner")
    assert kevin["payload"]["confidence"] == pytest.approx(0.9911110533986773)


def test_unit_scale_passes_confidence_through(monkeypatch):
    data = _face_data(monkeypatch, confidenceScale="unit")
    kevin = next(s for s in data["segments"] if s["payload"]["label"] == "Kevin Kilner")
    assert kevin["payload"]["confidence"] == pytest.approx(99.11110533986773)


def test_null_confidence_is_omitted_not_invented(monkeypatch):
    """An unnamed cluster has no confidence to assert."""
    data = _face_data(monkeypatch)
    unnamed = next(s for s in data["segments"] if s["payload"]["label"] == "Person_3")
    assert "confidence" not in unnamed["payload"]


def test_grouped_batch_is_chronological_across_people(monkeypatch):
    """The segment plane is a timeline; person-by-person order would be noise."""
    data = _face_data(monkeypatch)
    starts = [s["timeRange"]["start_time"]["value"] for s in data["segments"]]
    assert starts == sorted(starts)
    # Reid (10s) precedes Person_3 (20s) precedes Kevin (30s) despite people order
    assert data["segments"][0]["payload"]["label"] == "Reid Scott"


def test_grouped_emits_milliseconds_as_seconds(monkeypatch):
    data = _face_data(monkeypatch)
    reid = next(s for s in data["segments"] if s["payload"]["label"] == "Reid Scott")
    assert reid["timeRange"]["start_time"]["value"] == pytest.approx(10.010)
    assert reid["timeRange"]["duration"]["value"] == pytest.approx(0.800)
    assert reid["timeRange"]["start_time"]["rate"] == 1


def test_grouped_payload_stays_within_the_declared_schema_fields(monkeypatch):
    data = _face_data(monkeypatch)
    for seg in data["segments"]:
        assert set(seg["payload"]) <= _DECLARED_SEGMENT_FIELDS
    # no empty 'speaker' key leaking from the flat record shape
    assert all("speaker" not in s["payload"] for s in data["segments"])


def test_grouped_still_emits_prompt_cues(monkeypatch):
    """The dual output contract holds in grouped mode too."""
    data = _face_data(monkeypatch)
    cues = json.loads(data["transcript"])
    assert len(cues) == len(data["segments"])
    assert cues[0]["speaker_id"] == "Reid Scott"
    assert data["cue_count"] == len(cues)


def test_absent_group_path_keeps_the_flat_1_1_0_behaviour(monkeypatch):
    """A 1.1.0 configuration must run unchanged on 1.2.0."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    flat = dict(
        _CONF_CONFIG,
        source="s3_uri",
        sourceUri="s3://bucket/final_transcript.json",
    )
    data = _run(flat).data
    assert data["segment_count"] == len(_SENTENCES_DOC["sentences"])
    first = data["segments"][0]["payload"]
    assert first["label"] == _SENTENCES_DOC["sentences"][0]["text"]
    assert first["speaker"] == _SENTENCES_DOC["sentences"][0]["speaker_id"]
    assert first["confidence"] == pytest.approx(_SENTENCES_DOC["sentences"][0]["confidence"])


def test_grouped_missing_group_array_is_a_clear_error(monkeypatch):
    with pytest.raises(ValueError, match="groupPath"):
        _face_data(monkeypatch, doc={"nope": []}, failOnEmpty=True)


def test_grouped_skips_groups_without_an_interval_array(monkeypatch):
    doc = {"people": [{"name": "Ghost"}, _FACE_DOC["people"][1]]}
    data = _face_data(monkeypatch, doc=doc)
    assert [s["payload"]["label"] for s in data["segments"]] == ["Reid Scott"]


# ---------------------------------------------------------------------------
# 1.3.0 — pinned metadata version
# ---------------------------------------------------------------------------

_CAMEL_CONFIG = dict(
    _DIARIZATION_CONFIG,
    bucketField="diarizationOutputBucket",
    keyField="diarizationTranscriptKey",
)


def test_meta_version_reads_the_pinned_version_not_current(monkeypatch):
    """The producer re-ran (v4 points at a new transcript) after the trigger fired on
    v3; a consumer pinned to v3 must still read v3's pointer."""
    captured = {}

    def _fake_load(uri):
        captured["uri"] = uri
        return _SENTENCES_DOC

    monkeypatch.setattr(h, "_load_json_s3", _fake_load)
    assets = _FakeAssets(
        namespace={"diarizationOutputBucket": "b", "diarizationTranscriptKey": "v4/final.json"},
        duration=100.0,
    )
    assets.versions = {
        3: {"diarization_output_bucket": "b", "diarization_transcript_key": "v3/final.json"},
        4: {"diarization_output_bucket": "b", "diarization_transcript_key": "v4/final.json"},
    }
    out = _run(dict(_CAMEL_CONFIG, metaVersion=3), {"asset_id": "a-1"}, assets=assets)

    assert captured["uri"] == "s3://b/v3/final.json"
    assert assets.get_version_calls == [("a-1", "speech.diarization-output", 3)]
    assert assets.get_metadata_calls == []  # current was never consulted
    assert out.data["cue_count"] == 2


def test_meta_version_accepts_a_numeric_string_from_a_resolved_reference(monkeypatch):
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(duration=100.0)
    assets.versions = {7: {"diarization_output_bucket": "b", "diarization_transcript_key": "k"}}
    _run(dict(_CAMEL_CONFIG, metaVersion="7"), {"asset_id": "a-1"}, assets=assets)
    assert assets.get_version_calls == [("a-1", "speech.diarization-output", 7)]


def test_unresolved_meta_version_reference_means_unpinned(monkeypatch):
    """A trigger that carried no version leaves the '{{...}}' literal: read current."""
    monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
    assets = _FakeAssets(
        namespace={"diarizationOutputBucket": "b", "diarizationTranscriptKey": "k"}, duration=100.0
    )
    _run(
        dict(_CAMEL_CONFIG, metaVersion="{{nodes.ready.output.conditions.diar.metaVersion}}"),
        {"asset_id": "a-1"},
        assets=assets,
    )
    assert assets.get_version_calls == []
    assert assets.get_metadata_calls == [("a-1", "speech.diarization-output")]


def test_pinned_version_that_does_not_exist_is_refused_not_silently_current():
    assets = _FakeAssets(
        namespace={"diarizationOutputBucket": "b", "diarizationTranscriptKey": "k"}, duration=100.0
    )
    with pytest.raises(ValueError, match="no version 9"):
        _run(dict(_CAMEL_CONFIG, metaVersion=9), {"asset_id": "a-1"}, assets=assets)
    assert assets.get_metadata_calls == []


@pytest.mark.parametrize("bad", ["abc", 0, -1, "1.5"])
def test_malformed_meta_version_is_refused(bad):
    with pytest.raises(ValueError, match="metaVersion"):
        _run(dict(_CAMEL_CONFIG, metaVersion=bad), {"asset_id": "a-1"}, assets=_FakeAssets())


def test_snake_case_config_fields_also_find_the_pinned_value(monkeypatch):
    """A pipeline written against the stored spelling keeps working when pinned:
    the pinned value is offered under both spellings."""
    captured = {}

    def _fake_load(uri):
        captured["uri"] = uri
        return _SENTENCES_DOC

    monkeypatch.setattr(h, "_load_json_s3", _fake_load)
    assets = _FakeAssets(duration=100.0)
    assets.versions = {2: dict(_NAMESPACE)}
    _run(dict(_DIARIZATION_CONFIG, metaVersion=2), {"asset_id": "a-1"}, assets=assets)
    assert captured["uri"].endswith("/transcripts/final_transcript.json")


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# 1.3.0 is the first load-output with an output_schema: before it, gate G15 skipped every
# reference into this node (66 of them, in six template versions) because there was
# nothing to check them against. The declaration is only worth something if it is what
# the handler returns, so every shape-changing switch runs the real handler here.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))

#: What a skipped (no cues, failOnEmpty off) run does not compute. Downstream reads of
#: these on a skipped run get the literal reference — the handler only guarantees the
#: segment batch and the counters, because a segment write is what cannot tolerate one.
_SKIP_ABSENT = (
    "total_duration",
    "transcript_duration",
    "chunk_start_time",
    "chunk_end_time",
    "source_uri",
    "segments[].timeRange",
    "segments[].payload",
)


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_flat_asset_metadata_read(self, monkeypatch):
        monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
        assets = _FakeAssets(namespace=_NAMESPACE, duration=718.9)
        out = _run(_CONF_CONFIG, {"asset_id": "a-1"}, assets=assets)
        assert_output_matches_manifest(out.data, _MANIFEST, label="flat")

    def test_explicit_s3_uri_with_seconds_format(self, monkeypatch):
        monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
        config = dict(
            _DIARIZATION_CONFIG, source="s3_uri", sourceUri="s3://b/k.json", timeFormat="seconds"
        )
        out = _run(config, {})
        assert_output_matches_manifest(out.data, _MANIFEST, label="s3_uri")

    def test_grouped_face_document(self, monkeypatch):
        assert_output_matches_manifest(_face_data(monkeypatch), _MANIFEST, label="grouped")

    def test_pinned_meta_version(self, monkeypatch):
        monkeypatch.setattr(h, "_load_json_s3", lambda uri: _SENTENCES_DOC)
        assets = _FakeAssets(duration=100.0)
        assets.versions = {2: dict(_NAMESPACE)}
        out = _run(dict(_DIARIZATION_CONFIG, metaVersion=2), {"asset_id": "a-1"}, assets=assets)
        assert_output_matches_manifest(out.data, _MANIFEST, label="pinned")

    def test_skipped_for_no_cues(self, monkeypatch):
        monkeypatch.setattr(h, "_load_json_s3", lambda uri: {"sentences": []})
        assets = _FakeAssets(namespace=_NAMESPACE)
        out = _run(dict(_DIARIZATION_CONFIG, failOnEmpty=False), {"asset_id": "a-1"}, assets=assets)
        assert out.status == "skipped"
        assert_output_matches_manifest(out.data, _MANIFEST, absent_ok=_SKIP_ABSENT, label="skipped")

    def test_the_prompt_scalars_the_shipped_bodies_read_are_declared(self):
        """news-interview-extraction and its siblings read exactly these five."""
        declared = {
            f["path"]
            for h_ in _MANIFEST["connections"]["outputs"]
            for f in h_.get("output_schema") or []
        }
        assert {
            "transcript",
            "total_duration",
            "transcript_duration",
            "chunk_start_time",
            "chunk_end_time",
        } <= declared


# ---------------------------------------------------------------------------
# 1.4.0 — source: segment_lane
# ---------------------------------------------------------------------------


class _LaneAssets(_FakeAssets):
    def __init__(self, rows, *, duration=None):
        super().__init__(duration=duration)
        self.rows = rows
        self.lane_calls: list[tuple[str, str, str]] = []

    def list_segments(self, asset_id, namespace, *, alias="production"):
        self.lane_calls.append((asset_id, namespace, alias))
        return list(self.rows)


def _lane_row(start, duration, text, speaker=None, rate=1):
    payload = {"label": text}
    if speaker:
        payload["speaker"] = speaker
    return {
        "timeRange": {
            "start_time": {"value": start * rate, "rate": rate},
            "duration": {"value": duration * rate, "rate": rate},
        },
        "payload": payload,
    }


def test_segment_lane_reads_the_transcript_lane_as_cues():
    # Out of order on purpose: the cues are time-ordered whatever order the pages came in.
    assets = _LaneAssets(
        [
            _lane_row(5.0, 2.5, "second", "spk_1", rate=25),
            _lane_row(1.0, 3.0, "first", "spk_0"),
        ],
        duration=60.0,
    )
    out = _run(
        # S3-mode mapping left over in the config must not leak into lane mode.
        {
            "assetId": "a-1",
            "source": "segment_lane",
            "segmentsPath": "sentences",
            "startField": "begin",
            "timeFormat": "hms",
        },
        assets=assets,
    )
    assert assets.lane_calls == [("a-1", "audio.transcript", "production")]
    cues = json.loads(out.data["transcript"])
    assert [c["text"] for c in cues] == ["first", "second"]
    assert cues[0]["speaker_id"] == "spk_0"
    assert cues[0]["start_time"] == "00:00:01.000"
    assert cues[1]["end_time"] == "00:00:07.500"
    assert out.data["source_uri"] == "lane:audio.transcript@production"
    assert out.data["segment_count"] == 2


def test_segment_lane_names_lane_alias_and_fields():
    assets = _LaneAssets(
        [
            {
                "timeRange": {
                    "start_time": {"value": 0, "rate": 1},
                    "duration": {"value": 1, "rate": 1},
                },
                "payload": {"words": {"text": "hello"}, "who": "A"},
            }
        ]
    )
    out = _run(
        {
            "assetId": "a-1",
            "source": "segment_lane",
            "laneNamespace": "audio.corrected",
            "laneAlias": "candidate",
            "laneTextField": "words.text",
            "laneSpeakerField": "who",
        },
        assets=assets,
    )
    assert assets.lane_calls == [("a-1", "audio.corrected", "candidate")]
    assert json.loads(out.data["transcript"]) == [
        {
            "start_time": "00:00:00.000",
            "end_time": "00:00:01.000",
            "text": "hello",
            "speaker_id": "A",
        }
    ]


def test_segment_lane_absent_lane_fails_when_asked():
    with pytest.raises(ValueError, match="no usable cues"):
        _run({"assetId": "a-1", "source": "segment_lane"}, assets=_LaneAssets([]))
    out = _run(
        {"assetId": "a-1", "source": "segment_lane", "failOnEmpty": False}, assets=_LaneAssets([])
    )
    assert out.status == "skipped"


# ---------------------------------------------------------------------------
# 1.5.0 — cueIds
# ---------------------------------------------------------------------------


def test_cue_ids_number_the_cues_in_the_order_sent():
    assets = _LaneAssets(
        [_lane_row(5.0, 2.5, "second", "spk_1"), _lane_row(1.0, 3.0, "first", "spk_0")]
    )
    out = _run({"assetId": "a-1", "source": "segment_lane", "cueIds": True}, assets=assets)
    cues = json.loads(out.data["transcript"])
    assert [(c["id"], c["text"]) for c in cues] == [(0, "first"), (1, "second")]


@pytest.mark.parametrize("value", [None, False, "", "false"])
def test_without_cue_ids_the_cues_are_1_4_0s(value):
    assets = _LaneAssets([_lane_row(1.0, 3.0, "first", "spk_0")])
    config = {"assetId": "a-1", "source": "segment_lane"}
    if value is not None:
        config["cueIds"] = value
    out = _run(config, assets=assets)
    assert "id" not in json.loads(out.data["transcript"])[0]


def test_cue_ids_may_arrive_as_a_substituted_string():
    assets = _LaneAssets([_lane_row(1.0, 3.0, "first", "spk_0")])
    out = _run({"assetId": "a-1", "source": "segment_lane", "cueIds": "true"}, assets=assets)
    assert json.loads(out.data["transcript"])[0]["id"] == 0
