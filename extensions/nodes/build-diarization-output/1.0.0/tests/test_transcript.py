"""Tests for the m2cv6-compatible diarization output.

These assert against the CONTRACT observed on a real external execution, because
that contract is the only reason the native subgraph can replace the external state
machine without touching a single downstream node. A test that merely agreed with
this module's implementation would prove nothing about compatibility.

Reference facts used below, all captured from one SUCCEEDED m2cv6 execution and its
artefact:
  - data.* carries final_transcript_key, final_transcript_vtt, output_bucket,
    num_global_speakers, num_sentences, global_speakers.global_speakers_key
  - the document has keys audio_duration_sec, language, language_confidence,
    model_variant, num_global_speakers, num_sentences, sentences, words
  - every one of its 263 sentence rows carried id, text, start, end, confidence,
    speaker_id, word_id_range
  - a word row looks like {"id":0,"word":"Live","start":15.064,"end":15.344,
    "probability":0.473}
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest
from transcript import (
    Sentence,
    TranscriptMeta,
    Word,
    build_pointers,
    build_transcript,
    to_speaker_turn_items,
    to_webvtt,
    with_measured_sentence_confidence,
)

#: The exact key set `load-output`'s preset maps, per the shipped pipeline body.
REQUIRED_SENTENCE_FIELDS = {"start", "end", "text", "speaker_id", "confidence"}

#: The seven fields every row of the reference artefact carried.
REFERENCE_SENTENCE_FIELDS = REQUIRED_SENTENCE_FIELDS | {"id", "word_id_range"}


def _sentences(n: int = 3) -> list[Sentence]:
    return [
        Sentence(
            id=i,
            text=f"Sentence {i}.",
            start=float(i * 4),
            end=float(i * 4 + 3),
            confidence=0.8 + i * 0.01,
            speaker_id=f"SPEAKER_{i % 2:02d}",
            word_id_range=(i * 5, i * 5 + 5),
        )
        for i in range(n)
    ]


def _words(n: int = 5) -> list[Word]:
    return [
        Word(id=i, word=f"w{i}", start=float(i), end=float(i) + 0.3, probability=0.5)
        for i in range(n)
    ]


class TestTheDocumentMatchesTheReferenceShape:
    def test_it_has_the_reference_top_level_keys(self) -> None:
        doc = build_transcript(_sentences(), _words(), TranscriptMeta(audio_duration_sec=100.0))
        assert set(doc) == {
            "audio_duration_sec",
            "language",
            "language_confidence",
            "model_variant",
            "num_global_speakers",
            "num_sentences",
            "sentences",
            "words",
        }

    def test_every_sentence_row_carries_the_reference_fields(self) -> None:
        """All seven, on every row. The reference had them on 263/263, so treating
        any as optional would be inventing latitude the consumer does not have."""
        doc = build_transcript(_sentences(4), _words(), TranscriptMeta(audio_duration_sec=50.0))
        for row in doc["sentences"]:  # type: ignore[index]
            assert set(row) == REFERENCE_SENTENCE_FIELDS

    def test_the_fields_load_output_maps_are_all_present(self) -> None:
        """The narrower, harder requirement: these five are what the shipped
        `diarization-json` preset actually reads. Missing one breaks the pipeline
        even if the document is otherwise well-formed."""
        doc = build_transcript(_sentences(), _words(), TranscriptMeta(audio_duration_sec=9.0))
        for row in doc["sentences"]:  # type: ignore[index]
            assert set(row) >= REQUIRED_SENTENCE_FIELDS

    def test_a_word_row_matches_the_reference(self) -> None:
        doc = build_transcript(_sentences(1), _words(2), TranscriptMeta(audio_duration_sec=5.0))
        assert set(doc["words"][0]) == {"id", "word", "start", "end", "probability"}  # type: ignore[index]

    def test_times_are_seconds_and_confidence_is_unit_scale(self) -> None:
        """`load-output`'s preset declares timeUnit: seconds and confidenceScale:
        unit. Emitting milliseconds or 0-100 would parse silently and put every cue
        in the wrong place."""
        doc = build_transcript(
            [Sentence(0, "hi", 15.064, 18.524, 0.834, "SPEAKER_01")],
            [],
            TranscriptMeta(audio_duration_sec=20.0),
        )
        row = doc["sentences"][0]  # type: ignore[index]
        assert row["start"] == pytest.approx(15.064)
        assert row["end"] == pytest.approx(18.524)
        assert 0.0 <= row["confidence"] <= 1.0


class TestDerivedCountsCannotDisagreeWithTheBody:
    def test_num_sentences_is_derived(self) -> None:
        doc = build_transcript(_sentences(7), _words(), TranscriptMeta(audio_duration_sec=99.0))
        assert doc["num_sentences"] == 7

    def test_num_global_speakers_counts_distinct_labels_present(self) -> None:
        """Derived, not passed through. A header disagreeing with its own body shows
        up much later as a wrong participant count, and a speaker whose only turns
        were trimmed as outliers must not still be counted."""
        sentences = [
            Sentence(0, "a", 0, 1, 0.9, "SPEAKER_00"),
            Sentence(1, "b", 1, 2, 0.9, "SPEAKER_01"),
            Sentence(2, "c", 2, 3, 0.9, "SPEAKER_00"),
        ]
        doc = build_transcript(
            sentences, [], TranscriptMeta(audio_duration_sec=3.0, num_global_speakers=99)
        )
        assert doc["num_global_speakers"] == 2

    def test_an_unlabelled_sentence_is_not_a_speaker(self) -> None:
        """A turn that lost its label (dissolved cluster) still has words and still
        belongs in the transcript — but it is not a speaker."""
        sentences = [
            Sentence(0, "a", 0, 1, 0.9, "SPEAKER_00"),
            Sentence(1, "orphan", 1, 2, 0.9, ""),
        ]
        doc = build_transcript(sentences, [], TranscriptMeta(audio_duration_sec=2.0))
        assert doc["num_global_speakers"] == 1
        assert doc["num_sentences"] == 2


class TestTheWordsPayloadIsOptional:
    def test_words_can_be_omitted_entirely(self) -> None:
        """Verified against the shipped pipeline body: NOTHING reads `words` today
        (zero references). The switch exists so dropping alignment after parity
        testing is a config change, not a code change."""
        doc = build_transcript(
            _sentences(), _words(), TranscriptMeta(audio_duration_sec=10.0), include_words=False
        )
        assert "words" not in doc
        # The half the pipeline DOES read is untouched.
        assert doc["num_sentences"] == 3
        for row in doc["sentences"]:  # type: ignore[index]
            assert set(row) >= REQUIRED_SENTENCE_FIELDS

    def test_a_sentence_without_a_word_range_omits_the_key(self) -> None:
        doc = build_transcript(
            [Sentence(0, "hi", 0, 1, 0.9, "SPEAKER_00")],
            [],
            TranscriptMeta(audio_duration_sec=1.0),
        )
        assert "word_id_range" not in doc["sentences"][0]  # type: ignore[index]


class TestThePointerBlock:
    def test_it_carries_exactly_the_names_the_pipeline_reads(self) -> None:
        """These names are not ours to choose. `update-asset-metadata` maps
        external_result.data.final_transcript_key and friends; renaming any of them
        means the existing pipeline stops finding the transcript."""
        p = build_pointers(
            output_bucket="b",
            output_prefix="pfx",
            transcript_key="pfx/transcripts/final_transcript.json",
            vtt_key="pfx/transcripts/final_transcript.vtt",
            speakers_key="pfx/embeddings/global_speakers.json",
            num_global_speakers=6,
            num_sentences=263,
            clustering_method="ahc(k_enum  k=6)",
            outliers_removed=7,
        )
        assert {
            "final_transcript_key",
            "final_transcript_vtt",
            "output_bucket",
            "num_global_speakers",
            "num_sentences",
            "global_speakers",
        } <= set(p)

    def test_global_speakers_is_a_nested_object_with_its_key(self) -> None:
        """The reference nests it, and the pipeline reads
        `global_speakers.global_speakers_key`. A flat key would not resolve."""
        p = build_pointers(
            output_bucket="b",
            output_prefix="pfx",
            transcript_key="t.json",
            vtt_key="t.vtt",
            speakers_key="pfx/embeddings/global_speakers.json",
            num_global_speakers=6,
            num_sentences=263,
        )
        gs = p["global_speakers"]
        assert isinstance(gs, dict)
        assert gs["global_speakers_key"] == "pfx/embeddings/global_speakers.json"

    def test_clustering_provenance_rides_along_for_parity_diffing(self) -> None:
        p = build_pointers(
            output_bucket="b",
            output_prefix="pfx",
            transcript_key="t.json",
            vtt_key="t.vtt",
            speakers_key="s.json",
            num_global_speakers=6,
            num_sentences=263,
            clustering_method="ahc(k_enum  k=6)",
            outliers_removed=7,
        )
        gs = p["global_speakers"]
        assert gs["clustering_method"] == "ahc(k_enum  k=6)"  # type: ignore[index]
        assert gs["n_outliers_removed"] == 7  # type: ignore[index]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"output_bucket": ""},
            {"transcript_key": ""},
        ],
    )
    def test_a_missing_essential_pointer_is_refused(self, kwargs: dict) -> None:
        """Refused here rather than written: a document with no resolvable location
        is a pipeline that fails at `load-output` with a 404 instead of at the step
        that had the information."""
        base = {
            "output_bucket": "b",
            "output_prefix": "pfx",
            "transcript_key": "t.json",
            "vtt_key": "t.vtt",
            "speakers_key": "s.json",
            "num_global_speakers": 1,
            "num_sentences": 1,
        }
        with pytest.raises(ValueError):
            build_pointers(**{**base, **kwargs})


def _repo_root() -> pathlib.Path:
    """Walk up to the checkout root rather than counting `..` hops.

    A hard-coded ``parents[n]`` silently breaks if this node's directory depth ever
    changes, and it breaks as a *false pass* if the glob simply finds nothing.
    """
    here = pathlib.Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "extensions" / "nodes").is_dir():
            return candidate
    raise AssertionError(f"no checkout root above {here}")


def _newest_preset(node_id: str, preset_id: str) -> dict:
    """The shipped preset a newly created pipeline would bind, parsed from disk."""
    node_dir = _repo_root() / "extensions" / "nodes" / node_id
    candidates = sorted(node_dir.glob(f"*/presets/{preset_id}.json"))
    assert candidates, f"{node_id} should ship a {preset_id} preset (looked in {node_dir})"
    raw = json.loads(candidates[-1].read_text())
    return raw.get("configuration", raw)


class TestCompatibilityIsEnforcedAgainstTheShippedPresets:
    """The rows that would actually catch a regression.

    Everything else in this file encodes the contract from memory. These read the real
    thing off disk — the two shipped presets that sit on either side of this node:

      * `update-asset-metadata`'s ``diarization-to-metadata`` names the
        ``external_result.data.*`` pointers it copies onto the asset. That is the
        authority on what :func:`build_pointers` must emit.
      * `load-output`'s ``diarization-json`` names the fields it reads out of the
        transcript document. That is the authority on the document's shape.

    Rename a field in either direction and this fails, where the hand-written
    expectations above would all still pass.
    """

    # ---- the document, versus what load-output will parse ----------------------

    @staticmethod
    def _load_output_cfg() -> dict:
        return _newest_preset("load-output", "diarization-json")

    def test_the_document_satisfies_the_shipped_presets_field_mapping(self) -> None:
        cfg = self._load_output_cfg()
        doc = build_transcript(_sentences(3), _words(), TranscriptMeta(audio_duration_sec=42.0))

        # The preset addresses the list by a path, not a fixed key.
        segments_path = cfg.get("segmentsPath", "sentences")
        assert segments_path in doc, f"preset reads {segments_path!r}, document has {sorted(doc)}"
        rows = doc[segments_path]
        assert rows, "the document must carry rows for the preset to parse"

        # Every field the preset names must exist on every row.
        named = [
            cfg[key]
            for key in (
                "startField",
                "endField",
                "textField",
                "speakerField",
                "confidenceField",
            )
            if cfg.get(key)
        ]
        assert named, "the preset named no fields at all — it cannot have been parsed"
        for field_name in named:
            for row in rows:  # type: ignore[union-attr]
                assert field_name in row, (
                    f"preset field {field_name!r} is absent from a sentence row: {sorted(row)}"
                )

    def test_the_preset_still_expects_seconds(self) -> None:
        """If the preset's unit ever changes, this document's numbers become wrong
        without any error — cues would land in the wrong place silently."""
        assert self._load_output_cfg().get("timeUnit") == "seconds"

    # ---- the pointers, versus what update-asset-metadata will copy -------------

    @staticmethod
    def _pointer_paths() -> set[str]:
        """The ``data.*`` paths the metadata preset interpolates, e.g. ``num_sentences``
        and the nested ``global_speakers.global_speakers_key``."""
        cfg = _newest_preset("update-asset-metadata", "diarization-to-metadata")
        metadata = cfg.get("metadata")
        assert isinstance(metadata, dict) and metadata, "preset carries no metadata map"
        pattern = re.compile(
            r"\{\{\s*nodes\.[A-Za-z0-9_]+\.output\.external_result\.data\.([A-Za-z0-9_.]+)\s*\}\}"
        )
        paths = {
            m.group(1)
            for value in metadata.values()
            if isinstance(value, str)
            for m in [pattern.search(value)]
            if m
        }
        assert paths, f"no data.* pointers found in {metadata!r}"
        return paths

    def test_every_pointer_the_metadata_preset_copies_is_emitted(self) -> None:
        """The preset is a template of dotted paths; each one must resolve against the
        block this node returns, nested lookups included."""
        block = build_pointers(
            output_bucket="ml2-dev-diarization",
            output_prefix="diarization/asset-123",
            transcript_key="diarization/asset-123/transcripts/final_transcript.json",
            vtt_key="diarization/asset-123/transcripts/final_transcript.vtt",
            speakers_key="diarization/asset-123/speakers/global_speakers.json",
            num_global_speakers=6,
            num_sentences=263,
        )

        for path in sorted(self._pointer_paths()):
            cursor: object = block
            walked: list[str] = []
            for part in path.split("."):
                walked.append(part)
                assert isinstance(cursor, dict) and part in cursor, (
                    f"the metadata preset copies data.{path}, but "
                    f"{'.'.join(walked)} does not resolve in the pointer block: "
                    f"{sorted(block)}"
                )
                cursor = cursor[part]
            assert cursor not in (None, ""), f"data.{path} resolved but is empty"


class TestTheWebVttRendering:
    def test_it_is_well_formed_and_speaker_tagged(self) -> None:
        vtt = to_webvtt(
            [
                Sentence(0, "First line.", 15.064, 18.524, 0.83, "SPEAKER_01"),
                Sentence(1, "Second line.", 18.6, 20.0, 0.9, "SPEAKER_00"),
            ]
        )
        lines = vtt.split("\n")
        assert lines[0] == "WEBVTT"
        assert "00:00:15.064 --> 00:00:18.524" in vtt
        # <v> voice spans, not "SPEAKER_01:" baked into the caption text where a
        # player would render it as part of the dialogue.
        assert "<v SPEAKER_01>First line.</v>" in vtt
        assert "SPEAKER_01:" not in vtt

    def test_timestamps_use_one_shape_always(self) -> None:
        """HH:MM:SS.mmm even under an hour. The spec permits MM:SS.mmm, but one
        shape means a downstream parser never has to branch."""
        vtt = to_webvtt([Sentence(0, "x", 3661.5, 3662.0, 0.9, "SPEAKER_00")])
        assert "01:01:01.500 --> 01:01:02.000" in vtt

    def test_an_unlabelled_cue_still_renders(self) -> None:
        vtt = to_webvtt([Sentence(0, "orphan", 0.0, 1.0, 0.5, "")])
        assert "orphan" in vtt
        assert "<v " not in vtt

    def test_no_sentences_is_still_valid_vtt(self) -> None:
        assert to_webvtt([]).startswith("WEBVTT")

    def test_negative_time_is_clamped_not_rendered_negative(self) -> None:
        """A negative timestamp is not representable in VTT and would make the whole
        file unparseable, taking the valid cues with it."""
        vtt = to_webvtt([Sentence(0, "x", -1.0, 1.0, 0.9, "SPEAKER_00")])
        assert "00:00:00.000" in vtt
        assert "-" not in vtt.split("-->")[0].split("\n")[-1]


class TestSpeakerTurnProjection:
    def test_consecutive_same_speaker_sentences_merge_without_changing_sentence_truth(self):
        sentences = [
            Sentence(0, "First sentence.", 0.0, 1.0, 0.8, "SPEAKER_00", (0, 2)),
            Sentence(1, "Second sentence.", 1.2, 2.0, 0.9, "SPEAKER_00", (2, 4)),
            Sentence(2, "After silence.", 3.5, 4.0, 0.7, "SPEAKER_00", (4, 5)),
            Sentence(3, "Other speaker.", 4.1, 5.0, 0.95, "SPEAKER_01", (5, 6)),
        ]
        words = [
            Word(0, "First", 0.0, 0.4, 0.8),
            Word(1, "sentence", 0.5, 0.9, 0.9),
            Word(2, "Second", 1.2, 1.5, 0.7),
            Word(3, "sentence", 1.6, 1.9, 1.0),
            Word(4, "After", 3.5, 3.9, 0.7),
            Word(5, "Other", 4.1, 4.9, 0.95),
        ]

        items, clamped, dropped = to_speaker_turn_items(
            sentences, words, media_duration_s=6.0, max_gap_seconds=1.0
        )

        assert len(items) == 3
        assert clamped == dropped == 0
        assert items[0]["payload"] == {
            "label": "First sentence. Second sentence.",
            "speaker": "SPEAKER_00",
            "confidence": 0.85,
            "source_sentence_count": 2,
            "source_sentence_ids": [0, 1],
        }
        assert items[0]["timeRange"] == {
            "start_time": {"value": 0.0, "rate": 1},
            "duration": {"value": 2.0, "rate": 1},
        }
        assert [sentence.text for sentence in sentences] == [
            "First sentence.",
            "Second sentence.",
            "After silence.",
            "Other speaker.",
        ]

    def test_unlabelled_sentences_never_merge_and_unmeasured_confidence_is_omitted(self):
        sentences = [
            Sentence(0, "One.", 0.0, 0.5, 0.0, "", (0, 1)),
            Sentence(1, "Two.", 0.6, 1.0, 0.0, "", (1, 2)),
        ]
        words = [
            Word(0, "One", 0.0, 0.4, None),
            Word(1, "Two", 0.6, 0.9, None),
        ]
        measured = with_measured_sentence_confidence(sentences, words)

        assert [sentence.confidence for sentence in measured] == [None, None]
        items, _clamped, _dropped = to_speaker_turn_items(measured, words, media_duration_s=2.0)
        assert len(items) == 2
        assert all("confidence" not in item["payload"] for item in items)

    def test_nullable_measurements_remain_explicit_in_the_rich_document(self):
        document = build_transcript(
            [Sentence(0, "Unmeasured.", 0.0, 1.0, None, "")],
            [Word(0, "Unmeasured", 0.0, 1.0, None)],
            TranscriptMeta(audio_duration_sec=1.0),
        )

        assert document["sentences"][0]["confidence"] is None
        assert document["words"][0]["probability"] is None

    def test_zero_duration_turn_is_dropped_without_misaligning_source_metadata(self):
        sentences = [
            Sentence(0, "Zero.", 0.0, 0.0, None, "SPEAKER_00", (0, 1)),
            Sentence(1, "Valid.", 2.0, 3.0, 0.9, "SPEAKER_01", (1, 2)),
        ]
        words = [
            Word(0, "Zero", 0.0, 0.0, None),
            Word(1, "Valid", 2.0, 3.0, 0.9),
        ]

        items, clamped, dropped = to_speaker_turn_items(sentences, words, media_duration_s=4.0)

        assert clamped == 0
        assert dropped == 1
        assert len(items) == 1
        assert items[0]["payload"]["source_sentence_ids"] == [1]
