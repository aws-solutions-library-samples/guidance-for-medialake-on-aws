"""Unit tests for the build-diarization-output handler (1.0.0).

The document and pointer *shapes* are pinned in ``test_transcript.py`` against the
two shipped presets on disk. What is left for the handler is everything between
the upstream payload and those two shapes:

  * coercing rows that arrive slightly differently than the dataclasses want,
  * refusing the inputs whose absence would otherwise produce a plausible-looking
    but wrong document,
  * putting three objects on S3 with the right content types, and
  * reporting the bucket/keys it actually wrote rather than a hard-coded guess.

The fake ``ctx.s3`` records calls instead of stubbing a return value, because the
interesting assertions are about *what was written where* — a handler that wrote
the VTT as ``application/json`` or reported a key it never uploaded would pass any
test that only checked the returned block.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
import transcript
from handler import handler
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope

_BUCKET = "ml2-dev-pipeline-runs"
_PREFIX = "runs/exec-1/nodes/n-build/artifacts"


class FakeS3:
    """Records writes; mirrors ``S3Helpers``' artifact-URI construction."""

    def __init__(self) -> None:
        self.json_writes: dict[str, Any] = {}
        self.byte_writes: dict[str, tuple[bytes, str]] = {}
        self.managed_copies: list[dict[str, str]] = []

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://{_BUCKET}/runs/exec-1/nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        # Round-trip so a payload that is not JSON-serialisable fails here, the
        # way it would against real S3, rather than passing on an in-memory dict.
        self.json_writes[uri] = json.loads(json.dumps(data, default=str))

    def put_bytes(self, uri: str, body: bytes, content_type: str) -> None:
        self.byte_writes[uri] = (body, content_type)

    def copy_to_managed(self, *, staged_uri: str, destination_uri: str, content_type: str) -> str:
        self.managed_copies.append(
            {
                "staged_uri": staged_uri,
                "destination_uri": destination_uri,
                "content_type": content_type,
            }
        )
        return destination_uri


class FakeTime:
    @staticmethod
    def now_utc():
        from datetime import UTC, datetime

        return datetime(2026, 10, 17, 12, 0, tzinfo=UTC)


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    instance_id: str = "n-build"
    tenant_id: str = "t-1"
    derived_bucket: str = "ml2-dev-derived"
    time: Any = field(default_factory=FakeTime)
    logger: Any = field(default_factory=MagicMock)
    s3: Any = field(default_factory=FakeS3)
    retry_attempt: int = 0


def _rows(n: int = 3, *, speaker: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "id": i,
            "text": f"Sentence {i}.",
            "start": float(i * 4),
            "end": float(i * 4 + 3),
            "confidence": 0.8,
            "speaker_id": f"SPEAKER_{i % 2:02d}" if speaker is None else speaker,
            "word_id_range": [i * 5, i * 5 + 5],
        }
        for i in range(n)
    ]


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "sentences": _rows(),
        "words": [
            {"id": i, "word": f"w{i}", "start": float(i), "end": i + 0.3, "probability": 0.5}
            for i in range(5)
        ],
        "audio_duration_sec": 42.0,
        "language": "en",
        "language_confidence": 0.91,
        "model_variant": "turbo",
        "clustering": {"method": "ahc(k_enum k=2)", "k_selected": 2, "outliers_removed": 1},
    }
    data.update(overrides)
    return data


def _out(ctx: FakeCtx | None = None, **overrides: Any):
    ctx = ctx or FakeCtx()
    return ctx, _run(ctx, NodeInput(data=_data(**overrides)))


class TestTheObjectsItWrites:
    def test_it_writes_transcript_speakers_and_vtt(self) -> None:
        ctx, _ = _out()
        assert sorted(k.rsplit("/artifacts/", 1)[1] for k in ctx.s3.json_writes) == [
            "speakers/global_speakers.json",
            "transcripts/final_transcript.json",
        ]
        assert [k.rsplit("/artifacts/", 1)[1] for k in ctx.s3.byte_writes] == [
            "transcripts/final_transcript.vtt"
        ]

    def test_the_vtt_is_served_as_text_vtt(self) -> None:
        """A player handed ``application/json`` ignores the track silently."""
        ctx, _ = _out()
        (body, content_type), *_ = ctx.s3.byte_writes.values()
        assert content_type == "text/vtt"
        assert body.decode("utf-8").startswith("WEBVTT")

    def test_the_reported_keys_are_the_keys_it_actually_wrote(self) -> None:
        """A pointer to an object that was never uploaded is a 404 three nodes
        later, where nothing can attribute it back to here."""
        ctx, out = _out()
        written = set(ctx.s3.json_writes) | set(ctx.s3.byte_writes)
        for name in ("final_transcript_key", "final_transcript_vtt"):
            assert f"s3://{out.data['output_bucket']}/{out.data[name]}" in written
        nested = out.data["global_speakers"]["global_speakers_key"]
        assert f"s3://{out.data['output_bucket']}/{nested}" in written

    def test_the_output_prefix_is_the_folder_holding_them(self) -> None:
        _, out = _out()
        assert out.data["output_prefix"] == _PREFIX
        assert out.data["final_transcript_key"].startswith(out.data["output_prefix"] + "/")


class TestInputsItRefuses:
    def test_no_sentences_is_a_contract_error(self) -> None:
        with pytest.raises(NodeContractError, match="sentence rows"):
            _run(FakeCtx(), NodeInput(data=_data(sentences=[])))

    def test_a_missing_duration_is_refused_not_guessed(self) -> None:
        """Deriving it from the last sentence end would understate it by however
        much trailing silence the asset has — and the number is then reported as
        fact in the document."""
        data = _data()
        del data["audio_duration_sec"]
        with pytest.raises(NodeContractError, match="audio_duration_sec"):
            _run(FakeCtx(), NodeInput(data=data))

    def test_a_sentence_without_times_is_named_by_index(self) -> None:
        rows = _rows()
        del rows[1]["start"]
        with pytest.raises(NodeContractError, match=r"sentences\[1\]"):
            _run(FakeCtx(), NodeInput(data=_data(sentences=rows)))


class TestWhatItToleratesInstead:
    def test_an_unlabelled_sentence_survives_rather_than_being_dropped(self) -> None:
        """A turn whose cluster was dissolved for being too small has no global
        label. Dropping the row would silently lose transcript text; the sentence
        is kept and simply does not count towards the speaker total."""
        rows = _rows(4)  # SPEAKER_00, 01, 00, 01
        rows[2]["speaker_id"] = ""  # both labels still occur elsewhere
        _, out = _out(sentences=rows)
        assert out.data["num_sentences"] == 4
        assert out.data["num_global_speakers"] == 2

    def test_words_are_optional_end_to_end(self) -> None:
        """Nothing in the pipeline body reads ``words[]``. A run with no aligner
        wired must still produce a valid document."""
        ctx, out = _out(words=[])
        doc = _transcript(ctx)
        assert out.data["num_sentences"] == 3
        assert doc.get("words") == []

    def test_one_unparseable_word_does_not_cost_the_transcript(self) -> None:
        ctx, _ = _out(
            words=[
                {"id": 0, "word": "ok", "start": 0.0, "end": 0.2, "probability": 0.9},
                {"id": 1, "word": "bad", "start": "not-a-number", "end": 0.4},
            ]
        )
        assert [w["word"] for w in _transcript(ctx)["words"]] == ["ok"]

    def test_include_words_false_omits_the_payload(self) -> None:
        ctx = FakeCtx(config={"includeWords": False})
        _run(ctx, NodeInput(data=_data()))
        assert "words" not in _transcript(ctx)


class TestConfigurablePaths:
    def test_sentences_can_live_under_another_path(self) -> None:
        ctx = FakeCtx(config={"sentencesPath": "merged.rows"})
        out = _run(
            ctx,
            NodeInput(data=_data(sentences=[], merged={"rows": _rows(2)})),
        )
        assert out.data["num_sentences"] == 2

    def test_a_misconfigured_path_names_itself(self) -> None:
        ctx = FakeCtx(config={"sentencesPath": "nope.here"})
        with pytest.raises(NodeContractError, match="nope.here"):
            _run(ctx, NodeInput(data=_data()))


class TestTheSpeakerSideCar:
    def test_speakers_are_ordered_by_first_utterance(self) -> None:
        """`collect-entities` keys personas on ``{assetId}:{speaker_id}``, so the
        label order must be reproducible across runs or the same voice mints a
        second persona."""
        rows = _rows(4)
        ids = [s["speaker_id"] for s in _speakers(_out(sentences=rows)[0])["speakers"]]
        assert ids == ["SPEAKER_00", "SPEAKER_01"]

    def test_it_accumulates_duration_and_counts(self) -> None:
        ctx, _ = _out(sentences=_rows(4))
        by_id = {s["speaker_id"]: s for s in _speakers(ctx)["speakers"]}
        assert by_id["SPEAKER_00"]["sentence_count"] == 2
        assert by_id["SPEAKER_00"]["total_speech_sec"] == pytest.approx(6.0)
        assert by_id["SPEAKER_00"]["first_seen"] == 0.0
        assert by_id["SPEAKER_00"]["last_seen"] == 11.0

    def test_it_carries_the_clustering_provenance_for_parity_diffing(self) -> None:
        ctx, _ = _out()
        doc = _speakers(ctx)
        assert doc["clustering_method"] == "ahc(k_enum k=2)"
        assert doc["k_selected"] == 2
        assert doc["n_outliers_removed"] == 1

    def test_an_unlabelled_row_is_not_a_speaker(self) -> None:
        rows = _rows(2)
        rows[1]["speaker_id"] = ""
        ctx, _ = _out(sentences=rows)
        assert _speakers(ctx)["num_global_speakers"] == 1


def _transcript(ctx: FakeCtx) -> dict[str, Any]:
    return next(v for k, v in ctx.s3.json_writes.items() if k.endswith("final_transcript.json"))


def _speakers(ctx: FakeCtx) -> dict[str, Any]:
    return next(v for k, v in ctx.s3.json_writes.items() if k.endswith("global_speakers.json"))


class TestJoiningTheSpeakerLabels:
    """The sentences and their labels come from two different upstreams.

    `split-sentences` has the text and times but no identity; `cluster-speakers` has
    identity but no text, because the text was dropped at the voiceprint step which only
    ever needed audio spans. So this node joins them — and it joins BY ID.
    """

    def test_labels_are_joined_by_id(self) -> None:
        rows = _rows(3)
        for r in rows:
            r["speaker_id"] = ""
        ctx, out = _out(
            sentences=rows,
            utterances=[
                {"id": 0, "speaker_id": "SPEAKER_01"},
                {"id": 2, "speaker_id": "SPEAKER_00"},
            ],
        )
        doc = _transcript(ctx)
        assert [s["speaker_id"] for s in doc["sentences"]] == [
            "SPEAKER_01",
            "",
            "SPEAKER_00",
        ]

    def test_it_is_not_a_positional_join(self) -> None:
        """A positional join looks right whenever nothing was skipped and mis-attributes
        every sentence after the first gap. Gaps are normal: a sentence too overlapped to
        voiceprint has no label, and clustering drops one whose cluster was dissolved."""
        rows = _rows(3)
        for r in rows:
            r["speaker_id"] = ""
        # Only the LAST sentence is labelled. Positionally this would land on the first.
        ctx, _ = _out(sentences=rows, utterances=[{"id": 2, "speaker_id": "SPEAKER_07"}])
        doc = _transcript(ctx)
        assert doc["sentences"][0]["speaker_id"] == ""
        assert doc["sentences"][2]["speaker_id"] == "SPEAKER_07"

    def test_an_unlabelled_sentence_keeps_its_words(self) -> None:
        """The correct outcome, not a hole to fill: the transcript keeps the text and simply
        does not claim who said it."""
        rows = _rows(2)
        for r in rows:
            r["speaker_id"] = ""
        ctx, out = _out(sentences=rows, utterances=[{"id": 0, "speaker_id": "SPEAKER_00"}])
        assert out.data["num_sentences"] == 2
        assert out.data["num_global_speakers"] == 1
        assert _transcript(ctx)["sentences"][1]["text"] == "Sentence 1."

    def test_absent_labels_leave_the_sentences_untouched(self) -> None:
        """So a pipeline without clustering wired still produces a valid transcript."""
        _, out = _out(sentences=_rows(2))
        assert out.data["num_global_speakers"] == 2

    def test_a_blank_label_does_not_overwrite_an_existing_one(self) -> None:
        ctx, _ = _out(sentences=_rows(1), utterances=[{"id": 0, "speaker_id": ""}])
        assert _transcript(ctx)["sentences"][0]["speaker_id"] == "SPEAKER_00"

    def test_it_accepts_the_legacy_turn_id_key(self) -> None:
        rows = _rows(1)
        rows[0]["speaker_id"] = ""
        ctx, _ = _out(sentences=rows, utterances=[{"turn_id": 0, "speaker_id": "SPEAKER_03"}])
        assert _transcript(ctx)["sentences"][0]["speaker_id"] == "SPEAKER_03"


def _interjection(sid: int, start: float, end: float, text: str = "Yeah.") -> dict[str, Any]:
    return {
        "id": sid,
        "text": text,
        "start": start,
        "end": end,
        "confidence": 0.7,
        "speaker_id": "",
        "word_id_range": [0, 1],
    }


def _turn(sid: int, start: float, end: float, speaker: str) -> dict[str, Any]:
    return {
        "id": sid,
        "text": f"A full sentence {sid}.",
        "start": start,
        "end": end,
        "confidence": 0.9,
        "speaker_id": speaker,
        "word_id_range": [0, 4],
    }


class TestShortUnlabelledSentencesTakeTheirNeighboursSpeaker:
    """A voiceprint needs audio and an interjection does not have enough of it, so
    ``voice-embed`` skips it and clustering never sees it.

    Measured on a real broadcast programme: 17 of 18 unlabelled sentences were "Yeah.",
    "Okay.", "Thank you.", "Sorry.", "And", "Chad" — 0.06 s to 0.80 s — each abutting a
    labelled sentence within 0.34 s. That left this path at a 3.5% median unattributed rate
    across 38 programmes where the reference implementation attributed 100% on every one.
    """

    def test_a_backchannel_takes_the_nearest_speaker(self) -> None:
        # The measured shape: "Yeah." at 134.36-134.48 between two labelled turns.
        ctx, out = _out(
            sentences=[
                _turn(0, 130.00, 134.02, "SPEAKER_01"),
                _interjection(1, 134.36, 134.48),
                _turn(2, 134.54, 140.00, "SPEAKER_00"),
            ]
        )
        # 0.06 s to the next beats 0.34 s to the previous.
        assert [s["speaker_id"] for s in _transcript(ctx)["sentences"]] == [
            "SPEAKER_01",
            "SPEAKER_00",
            "SPEAKER_00",
        ]
        assert out.data["speaker_labels_filled"] == 1
        assert out.data["unlabelled_sentences"] == 0

    def test_the_nearer_neighbour_wins_even_when_it_precedes(self) -> None:
        # "Thank you." at 531.40-532.20: 0.14 s after SPEAKER_04, 1.97 s before SPEAKER_00.
        ctx, _ = _out(
            sentences=[
                _turn(0, 525.00, 531.26, "SPEAKER_04"),
                _interjection(1, 531.40, 532.20, "Thank you."),
                _turn(2, 534.17, 540.00, "SPEAKER_00"),
            ]
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == "SPEAKER_04"

    def test_a_long_unlabelled_sentence_is_left_alone(self) -> None:
        """The case that must NOT be filled. On the same programme, clustering dissolved the
        opening continuity announcer — one 4.98 s line, a genuinely different person the
        reference implementation labelled as its own speaker. Filling it from the neighbour
        would attribute his voice-over to the presenter: a confident wrong answer where blank
        was merely incomplete."""
        ctx, out = _out(
            sentences=[
                _interjection(0, 6.37, 11.35, "Newsmakers and market movers, this is The Briefing."),
                _turn(1, 15.33, 20.00, "SPEAKER_00"),
            ]
        )
        assert _transcript(ctx)["sentences"][0]["speaker_id"] == ""
        assert out.data["speaker_labels_filled"] == 0
        assert out.data["unlabelled_sentences"] == 1

    def test_a_short_dissolved_turn_is_not_filled_from_its_neighbour(self) -> None:
        """The defect the duration bound could not see.

        The bound separates the two MEASURED cases by length — a 0.80 s backchannel from a
        4.98 s dissolved announcer — but length is only a proxy. A minor speaker's
        interjections are short by definition, so a dissolved turn that happens to be brief
        took the backchannel path and was handed the time-adjacent speaker's identity: the
        exact outcome the bound exists to prevent, reached by a route it cannot see.

        `cluster-speakers` now publishes `dissolved_ids`, which is the direct signal: those
        turns HAVE a voiceprint and clustered away from every surviving speaker, so time
        adjacency is the wrong evidence for them however short they are.
        """
        ctx, out = _out(
            sentences=[
                _turn(0, 130.00, 134.02, "SPEAKER_01"),
                _interjection(1, 134.36, 134.48),
                _turn(2, 134.54, 140.00, "SPEAKER_00"),
            ],
            dissolved_ids=[1],
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == ""
        assert out.data["speaker_labels_filled"] == 0
        assert out.data["unlabelled_sentences"] == 1

    def test_a_backchannel_is_still_filled_when_other_turns_were_dissolved(self) -> None:
        """The exclusion is per turn id, not a global switch — otherwise one dissolved
        cluster anywhere would disable the fill for every real backchannel in the asset."""
        ctx, out = _out(
            sentences=[
                _turn(0, 130.00, 134.02, "SPEAKER_01"),
                _interjection(1, 134.36, 134.48),
                _turn(2, 134.54, 140.00, "SPEAKER_00"),
            ],
            dissolved_ids=[99],
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == "SPEAKER_00"
        assert out.data["speaker_labels_filled"] == 1

    def test_an_absent_dissolved_list_keeps_the_previous_behaviour(self) -> None:
        """An older `cluster-speakers` payload carries no `dissolved_ids`; the node must not
        start refusing to fill because the field is missing."""
        ctx, out = _out(
            sentences=[
                _turn(0, 130.00, 134.02, "SPEAKER_01"),
                _interjection(1, 134.36, 134.48),
                _turn(2, 134.54, 140.00, "SPEAKER_00"),
            ]
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == "SPEAKER_00"
        assert out.data["speaker_labels_filled"] == 1

    def test_a_fragment_stranded_in_silence_is_left_alone(self) -> None:
        """No adjacent turn means no turn to belong to."""
        ctx, out = _out(
            sentences=[
                _turn(0, 0.0, 5.0, "SPEAKER_00"),
                _interjection(1, 400.0, 400.2),
                _turn(2, 800.0, 805.0, "SPEAKER_01"),
            ]
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == ""
        assert out.data["speaker_labels_filled"] == 0

    def test_the_fill_can_be_switched_off(self) -> None:
        ctx = FakeCtx(config={"fillShortUnlabelled": False})
        out = _run(
            ctx,
            NodeInput(
                data=_data(
                    sentences=[
                        _turn(0, 0.0, 4.0, "SPEAKER_01"),
                        _interjection(1, 4.1, 4.3),
                    ]
                )
            ),
        )
        assert _transcript(ctx)["sentences"][1]["speaker_id"] == ""
        assert out.data["speaker_labels_filled"] == 0

    def test_the_bound_is_configurable(self) -> None:
        ctx = FakeCtx(config={"fillShortUnlabelledSeconds": 6.0})
        _run(
            ctx,
            NodeInput(
                data=_data(
                    sentences=[
                        _interjection(0, 6.37, 11.35, "A five second announcer line."),
                        _turn(1, 12.0, 20.0, "SPEAKER_00"),
                    ]
                )
            ),
        )
        assert _transcript(ctx)["sentences"][0]["speaker_id"] == "SPEAKER_00"

    def test_a_filled_label_counts_towards_the_speaker_total_only_if_new(self) -> None:
        """Filling from a neighbour cannot invent a speaker — the label already exists."""
        ctx, out = _out(
            sentences=[
                _turn(0, 0.0, 4.0, "SPEAKER_01"),
                _interjection(1, 4.1, 4.3),
                _turn(2, 4.5, 9.0, "SPEAKER_01"),
            ]
        )
        assert out.data["num_global_speakers"] == 1
        assert out.data["speaker_labels_filled"] == 1

    def test_it_fills_nothing_when_no_sentence_is_labelled(self) -> None:
        rows = [_interjection(0, 0.0, 0.2), _interjection(1, 0.3, 0.5)]
        ctx, out = _out(sentences=rows)
        assert out.data["speaker_labels_filled"] == 0
        assert out.data["unlabelled_sentences"] == 2

    def test_the_reference_sentence_shape_is_unchanged_by_a_fill(self) -> None:
        """An inferred label cannot be marked on the row: the reference shape is exactly
        seven fields, so the count is reported on the node output instead."""
        ctx, _ = _out(
            sentences=[
                _turn(0, 0.0, 4.0, "SPEAKER_01"),
                _interjection(1, 4.1, 4.3),
            ]
        )
        for row in _transcript(ctx)["sentences"]:
            assert set(row) == {
                "id",
                "text",
                "start",
                "end",
                "confidence",
                "speaker_id",
                "word_id_range",
            }

    def test_malformed_label_rows_are_skipped_not_fatal(self) -> None:
        rows = _rows(1)
        rows[0]["speaker_id"] = ""
        ctx, _ = _out(
            sentences=rows,
            utterances=["nope", None, {"id": 0, "speaker_id": "SPEAKER_02"}],
        )
        assert _transcript(ctx)["sentences"][0]["speaker_id"] == "SPEAKER_02"


class TestSentencesCanArriveByReference:
    def test_a_configured_list_is_used(self) -> None:
        """`{{nodes.<split>.output.sentences}}` as a whole config value resolves to a real
        list, which is what lets this node read from a non-primary upstream."""
        ctx = FakeCtx(config={"sentencesRef": _rows(2)})
        out = _run(ctx, NodeInput(data=_data(sentences=[])))
        assert out.data["num_sentences"] == 2

    def test_it_wins_over_the_data_path(self) -> None:
        ctx = FakeCtx(config={"sentencesRef": _rows(2)})
        out = _run(ctx, NodeInput(data=_data(sentences=_rows(5))))
        assert out.data["num_sentences"] == 2

    def test_an_unresolved_reference_falls_back_to_the_path(self) -> None:
        """An unresolved template arrives as a string. Treating it as a sentence list would
        fail confusingly; falling back keeps the payload case working."""
        ctx = FakeCtx(config={"sentencesRef": "{{nodes.split.output.sentences}}"})
        out = _run(ctx, NodeInput(data=_data(sentences=_rows(3))))
        assert out.data["num_sentences"] == 3


class TestTheDurationReachesAcrossThePause:
    """`durationSeconds` as a whole-value reference is the only way to get the duration.

    The duration is a property of the AUDIO and is reported by the segmenter, several
    async waits upstream. `durationPath` resolves against this node's own payload, which
    in the diarization pipeline is the clustering step's output — labels and provenance,
    no duration. So a path structurally cannot reach it.

    Found in a live run: every node through clustering succeeded and this one failed with
    "audio_duration_sec is required" while the segmenter had reported 65.015875 nine
    steps earlier.
    """

    def test_a_resolved_reference_is_used(self) -> None:
        ctx = FakeCtx(config={"durationSeconds": 65.015875})

        data = _data()
        del data["audio_duration_sec"]

        _run(ctx, NodeInput(data=data))

        doc = next(
            body
            for key, body in ctx.s3.json_writes.items()
            if key.endswith("final_transcript.json")
        )
        # Rounded in the document, which is the document's business; what matters is
        # that the reference is what supplied it.
        assert doc["audio_duration_sec"] == pytest.approx(65.0159, abs=1e-3)

    def test_the_reference_wins_over_a_path(self) -> None:
        """The reference is the authoritative copy of a number reported as fact."""
        ctx = FakeCtx(config={"durationSeconds": 99.5})

        _run(ctx, NodeInput(data=_data(audio_duration_sec=1.0)))

        doc = next(
            body
            for key, body in ctx.s3.json_writes.items()
            if key.endswith("final_transcript.json")
        )
        assert doc["audio_duration_sec"] == pytest.approx(99.5)

    def test_an_unresolved_reference_is_refused_naming_the_reference(self) -> None:
        """Falling through to the path would blame the duration, not the wiring."""
        ctx = FakeCtx(config={"durationSeconds": "{{nodes.segment.output.audio_duration_sec}}"})

        data = _data()
        del data["audio_duration_sec"]
        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data=data))

    def test_the_refusal_names_the_config_to_set(self) -> None:
        data = _data()
        del data["audio_duration_sec"]
        with pytest.raises(NodeContractError, match="durationSeconds"):
            _run(FakeCtx(), NodeInput(data=data))


class TestTheWordsReachAcrossThePause:
    """`wordsRef` as a whole-value reference is the only way to get the words.

    Same structural problem as the duration, one step later. The aligner runs behind
    an async wait; `split-sentences` reports `word_count` but does NOT re-emit the
    `words` array, and `cluster-speakers` does not carry it either. So `wordsPath`,
    which resolves against THIS node's payload (the clustering step's output), cannot
    reach the words at all.

    Found in a live run that SUCCEEDED: `align` produced 129 words, every node was
    green, and `final_transcript.json` carried `words: []`. That is the failure mode
    that matters here — `_as_words` tolerates absent words by design, so a broken
    wiring is indistinguishable from a pipeline with no aligner, and the words[] the
    align step exists to produce were silently dropped from the parity artefact.
    """

    @staticmethod
    def _words(n: int = 3) -> list[dict[str, Any]]:
        return [
            {
                "id": i,
                "word": f"w{i}",
                "start": float(i) * 0.5,
                "end": float(i) * 0.5 + 0.4,
                "probability": 0.9,
            }
            for i in range(n)
        ]

    def test_a_resolved_reference_is_used(self) -> None:
        ctx = FakeCtx(config={"wordsRef": self._words(4)})

        # No words anywhere in the payload — exactly the live shape, where the node's
        # primary input is the clustering step's output.
        _run(ctx, NodeInput(data=_data(words=[])))

        assert [w["word"] for w in _transcript(ctx)["words"]] == ["w0", "w1", "w2", "w3"]

    def test_the_reference_wins_over_a_path(self) -> None:
        ctx = FakeCtx(config={"wordsRef": self._words(2)})

        _run(
            ctx,
            NodeInput(data=_data(words=[{"id": 9, "word": "stale", "start": 0.0, "end": 0.1}])),
        )

        assert [w["word"] for w in _transcript(ctx)["words"]] == ["w0", "w1"]

    def test_an_unresolved_reference_is_refused_naming_the_reference(self) -> None:
        """Falling back to the path would emit words: [] on a SUCCESSFUL run.

        This is the one case where silence is worse than failure: the run looks
        complete and the document looks like a legitimate no-aligner document.
        """
        ctx = FakeCtx(config={"wordsRef": "{{nodes.align.output.words}}"})

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data=_data(words=[])))

    def test_the_refusal_names_the_config_key(self) -> None:
        ctx = FakeCtx(config={"wordsRef": "{{nodes.align.output.words}}"})

        with pytest.raises(NodeContractError, match="wordsRef"):
            _run(ctx, NodeInput(data=_data(words=[])))

    def test_no_reference_at_all_still_reads_the_path(self) -> None:
        """`wordsRef` is additive: the existing payload path is untouched."""
        ctx = FakeCtx()

        _run(ctx, NodeInput(data=_data(words=self._words(2))))

        assert [w["word"] for w in _transcript(ctx)["words"]] == ["w0", "w1"]

    def test_no_reference_and_no_words_is_still_a_valid_document(self) -> None:
        """A pipeline with no aligner wired is legitimate and must not fail."""
        ctx = FakeCtx()

        out = _run(ctx, NodeInput(data=_data(words=[])))

        assert out.data["num_sentences"] == 3
        assert _transcript(ctx)["words"] == []

    def test_include_words_false_still_omits_the_payload(self) -> None:
        """The reference supplies the words; `includeWords` decides whether to emit
        them. They are independent switches."""
        ctx = FakeCtx(config={"wordsRef": self._words(3), "includeWords": False})

        _run(ctx, NodeInput(data=_data(words=[])))

        assert "words" not in _transcript(ctx)


class _ArtifactBytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class ArtifactS3Client:
    """Stores real gzipped-JSONL bytes so ``read_artifact`` verifies them for real."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _ArtifactBytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


class _S3WithArtifacts(FakeS3):
    """The node's own writer surface, plus a client the artifact reader can use."""

    def __init__(self) -> None:
        super().__init__()
        self.client = ArtifactS3Client()

    def stage_words(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        from node_middleware.artifact_io import write_artifact

        return write_artifact(
            self.client,
            bucket=_BUCKET,
            tenant_id="t-1",
            run_id="upstream-run",
            stage="words",
            items=rows,
            producer={"node_id": "align-words"},
        ).to_payload()


class TestTheWordsArriveAsAnArtifact:
    """`align-words` writes its word rows to S3 rather than carrying them twice.

    A word row is ~47 bytes and there is one per spoken word, so the size follows the
    CONTENT. The rows used to travel twice in one payload — nested and flat, for two
    consumers that read them differently — which overflowed a 256 KB Step Functions
    payload at about 13 minutes of audio. One reference replaces both copies, so the two
    can no longer disagree either.
    """

    @staticmethod
    def _rows(n: int = 4) -> list[dict[str, Any]]:
        return [
            {
                "id": i,
                "word": f"w{i}",
                "start": float(i) * 0.5,
                "end": float(i) * 0.5 + 0.4,
                "probability": 0.9,
            }
            for i in range(n)
        ]

    def test_the_words_are_read_from_the_artifact(self) -> None:
        s3 = _S3WithArtifacts()
        reference = s3.stage_words(self._rows())
        ctx = FakeCtx(config={"wordsArtifact": reference})
        ctx.s3 = s3

        # Nothing inline anywhere, which is the live shape: this node's primary input is
        # the clustering step's output and carries no words at all.
        _run(ctx, NodeInput(data=_data(words=[])))

        assert [w["word"] for w in _transcript(ctx)["words"]] == ["w0", "w1", "w2", "w3"]

    def test_the_artifact_wins_over_an_inline_reference(self) -> None:
        s3 = _S3WithArtifacts()
        reference = s3.stage_words(self._rows(2))
        ctx = FakeCtx(config={"wordsArtifact": reference, "wordsRef": self._rows(4)})
        ctx.s3 = s3

        _run(ctx, NodeInput(data=_data(words=[])))

        assert [w["word"] for w in _transcript(ctx)["words"]] == ["w0", "w1"]

    def test_an_unresolved_artifact_reference_is_refused(self) -> None:
        """The fallback emits words: [] on a SUCCESSFUL run, which is indistinguishable
        from a pipeline with no aligner wired — the exact bug this replaced."""
        s3 = _S3WithArtifacts()
        ctx = FakeCtx(config={"wordsArtifact": "{{nodes.align.output.words_artifact}}"})
        ctx.s3 = s3

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data=_data(words=[])))

    def test_the_inline_reference_still_works(self) -> None:
        """Additive: `wordsRef` is untouched."""
        ctx = FakeCtx(config={"wordsRef": self._rows(3)})

        _run(ctx, NodeInput(data=_data(words=[])))

        assert len(_transcript(ctx)["words"]) == 3


class TestLanguageConfidenceIsNotManufactured:
    """The document reported ``language_confidence: 0.0`` for the whole port.

    Not because a model disagreed about the language — because nothing filled the field in and
    ``float(... or 0.0)`` turned absence into a number. m2cv6 reports 0.9999 in the same field,
    so the two were being diffed and this side was stating, as fact, that the language was
    almost certainly wrong. Absence has to stay distinguishable from certainty-of-nothing.
    """

    def test_an_absent_confidence_is_None_not_zero(self):
        assert h._optional_confidence(None) is None
        assert h._optional_confidence("") is None

    def test_a_reported_confidence_is_kept(self):
        assert h._optional_confidence(0.9999) == pytest.approx(0.9999)

    def test_a_genuine_zero_from_the_model_survives(self):
        """`or 0.0` collapsed this case too, so a real measurement of zero was indistinguishable
        from the default that replaced it."""
        assert h._optional_confidence(0.0) == pytest.approx(0.0)

    def test_an_unreadable_value_is_None(self):
        assert h._optional_confidence("very") is None

    def test_an_out_of_range_value_is_None_rather_than_clamped(self):
        """A provider reporting 42 has said nothing about the language; clamping to 1.0 would
        manufacture certainty out of a bug."""
        assert h._optional_confidence(42.0) is None
        assert h._optional_confidence(-1.0) is None

    def test_the_document_carries_None_through(self):
        doc = transcript.build_transcript(
            [],
            [],
            transcript.TranscriptMeta(audio_duration_sec=65.016),
        )

        assert doc["language_confidence"] is None

    def test_the_document_rounds_a_real_value(self):
        doc = transcript.build_transcript(
            [],
            [],
            transcript.TranscriptMeta(audio_duration_sec=65.016, language_confidence=0.99991234),
        )

        assert doc["language_confidence"] == pytest.approx(0.9999)


class TestTheConfidenceCanArriveByConfig:
    """This node is downstream of splitting and clustering, so the TRANSCRIBE output never
    reaches its payload — the same reason `durationSeconds` has to be a template reference.

    Reading only the payload is why a correctly detected 0.9998 still published as absent on a
    live run, with the detection logged and the transcribe node reporting it.
    """

    def test_config_supplies_it_when_the_payload_cannot(self):
        assert h._first_present(None, 0.9998) == pytest.approx(0.9998)

    def test_the_payload_still_wins_when_present(self):
        assert h._first_present(0.5, 0.9998) == pytest.approx(0.5)

    def test_a_real_zero_in_the_payload_is_not_skipped(self):
        """`a or b` would fall through to the config here, which is the same class of bug as
        `or 0.0` — a measurement of zero replaced by something else."""
        assert h._first_present(0.0, 0.9998) == pytest.approx(0.0)

    def test_an_empty_string_is_treated_as_absent(self):
        """An unset template reference resolves to '', not None."""
        assert h._first_present("", 0.9998) == pytest.approx(0.9998)

    def test_neither_present_is_None(self):
        assert h._first_present(None, "") is None


# ---------------------------------------------------------------------------
# 1.1.0 — the lane, ready to write; and the emission switches
# ---------------------------------------------------------------------------


class TestSegmentsOutput:
    def test_segments_are_write_ready_otio_items(self) -> None:
        _, out = _out()
        items = out.data["segments"]
        assert out.data["segments_count"] == len(items) == 3
        first = items[0]
        assert first["timeRange"] == {
            "start_time": {"value": 0.0, "rate": 1},
            "duration": {"value": 3.0, "rate": 1},
        }
        # The lane confidence is recomputed from measured words, and every turn
        # retains the sentence ids it projected.
        assert first["payload"] == {
            "label": "Sentence 0.",
            "speaker": "SPEAKER_00",
            "confidence": 0.5,
            "source_sentence_count": 1,
            "source_sentence_ids": [0],
        }
        assert set(first) == {"timeRange", "payload"}

    def test_segments_match_what_load_output_would_project_from_the_document(self) -> None:
        """Feeding the lane from here must be byte-identical to the JSON round trip."""
        _, out = _out()
        doc_sentences = out.data["segments"]
        assert [s["payload"]["speaker"] for s in doc_sentences] == [
            "SPEAKER_00",
            "SPEAKER_01",
            "SPEAKER_00",
        ]
        assert [s["timeRange"]["start_time"]["value"] for s in doc_sentences] == [0.0, 4.0, 8.0]

    def test_a_cue_past_the_media_end_is_clamped_and_one_starting_past_it_dropped(self) -> None:
        rows = _rows(2)
        rows[1]["end"] = 99.0  # runs past the 42 s asset → clamped
        rows.append(
            {
                "id": 9,
                "text": "late",
                "start": 50.0,
                "end": 51.0,
                "confidence": 0.5,
                "speaker_id": "SPEAKER_00",
                "word_id_range": None,
            }
        )
        _, out = _out(sentences=rows)
        assert out.data["segments_count"] == 2
        assert out.data["segments_clamped"] == 1
        assert out.data["segments_dropped"] == 1
        assert out.data["segments"][1]["timeRange"]["duration"]["value"] == 42.0 - 4.0

    def test_segments_are_reported_even_when_the_document_is_also_written(self) -> None:
        ctx, out = _out()
        # The document still lands (the JSON loader path keeps working)…
        assert any(k.endswith("final_transcript.json") for k in ctx.s3.json_writes)
        # …and the lane is in the output, so nothing needs to read it back.
        assert out.data["segments"]


class TestEmissionSwitches:
    def test_defaults_are_the_1_0_0_behaviour(self) -> None:
        ctx, out = _out()
        assert any(k.endswith(".vtt") for k in ctx.s3.byte_writes)
        assert any(k.endswith("global_speakers.json") for k in ctx.s3.json_writes)
        assert out.data["final_transcript_vtt"]
        assert out.data["global_speakers"]["global_speakers_key"]

    def test_vtt_off_writes_no_vtt_and_nulls_its_pointer(self) -> None:
        ctx, out = _out(FakeCtx(config={"emitVtt": False}))
        assert ctx.s3.byte_writes == {}
        assert out.data["final_transcript_vtt"] is None
        # Everything else is untouched.
        assert out.data["final_transcript_key"].endswith("final_transcript.json")
        assert out.data["global_speakers"]["global_speakers_key"]

    def test_sidecar_off_writes_no_sidecar_and_nulls_its_pointer(self) -> None:
        ctx, out = _out(FakeCtx(config={"emitSpeakerSidecar": False}))
        assert [k.rsplit("/artifacts/", 1)[1] for k in ctx.s3.json_writes] == [
            "transcripts/final_transcript.json"
        ]
        assert out.data["global_speakers"]["global_speakers_key"] is None
        # The counts in the nested block are still reported — they are facts about
        # the run, not about the side-car file.
        assert out.data["global_speakers"]["num_global_speakers"] == 2
        assert out.data["num_global_speakers"] == 2

    def test_both_off_leaves_only_the_document_and_the_lane(self) -> None:
        ctx, out = _out(FakeCtx(config={"emitVtt": False, "emitSpeakerSidecar": False}))
        assert len(ctx.s3.json_writes) == 1 and ctx.s3.byte_writes == {}
        assert out.data["segments_count"] == 3


# ---------------------------------------------------------------------------
# Snapping turn edges to the VAD speech region
# ---------------------------------------------------------------------------
#
# The measurement that motivates this lives on `DEFAULT_SNAP_MAX_EXTEND_SECONDS`: turns are tight
# around the words the ASR emitted, Whisper omits backchannel, and the difference is charged as a
# diarization miss. These tests pin the three properties that make the transform safe rather than
# merely beneficial — it only ever widens, it never leaves a region, and it does not invent a
# speaker for audio no evidence attributes.


def _snap_sentence(ident, start, end, speaker="SPEAKER_00"):
    return transcript.Sentence(
        id=ident, text=f"s{ident}", start=start, end=end, confidence=0.9, speaker_id=speaker
    )


def test_snap_extends_the_first_and_last_turn_to_the_region_edges():
    """The only turn in a region owns the region: nothing else can claim that audio."""
    sentences = [_snap_sentence(0, 10.0, 11.0)]
    out, moved, added = h._snap_to_speech_regions(sentences, [(9.0, 12.5)], max_extend_seconds=2.0)
    assert (out[0].start, out[0].end) == (9.0, 12.5)
    assert moved == 2
    assert added == pytest.approx(2.5)


def test_snap_never_moves_an_edge_further_than_the_bound():
    """A wide region does not license an unbounded stretch — the bound is the safety argument."""
    sentences = [_snap_sentence(0, 100.0, 101.0)]
    out, _, _ = h._snap_to_speech_regions(sentences, [(0.0, 200.0)], max_extend_seconds=2.0)
    assert (out[0].start, out[0].end) == (98.0, 103.0)


def test_snap_never_leaves_the_region_even_when_the_bound_would_allow_it():
    """Speech is never placed where the segmenter found none, whatever the bound says."""
    sentences = [_snap_sentence(0, 10.0, 11.0)]
    out, _, _ = h._snap_to_speech_regions(sentences, [(9.8, 11.2)], max_extend_seconds=5.0)
    assert (out[0].start, out[0].end) == (9.8, 11.2)


def test_snap_fills_a_same_speaker_gap_because_the_pause_is_that_speakers_own():
    sentences = [_snap_sentence(0, 10.0, 11.0), _snap_sentence(1, 13.0, 14.0)]
    out, _, _ = h._snap_to_speech_regions(sentences, [(10.0, 14.0)], max_extend_seconds=2.0)
    # The 2.0s gap is split evenly, so the two turns meet in the middle.
    assert out[0].end == pytest.approx(12.0)
    assert out[1].start == pytest.approx(12.0)


def test_snap_leaves_a_foreign_gap_alone_by_default():
    """A turn transition is at an unknown instant; claiming it would be a confident guess.

    This is the same refusal `_fill_short_unlabelled` makes for a dissolved cluster. Splitting
    foreign gaps scores BETTER on DER (17.40% against 18.67%) and is still not the default,
    because the gain arrives as confusion rather than as recovered miss.
    """
    sentences = [
        _snap_sentence(0, 10.0, 11.0, "SPEAKER_00"),
        _snap_sentence(1, 13.0, 14.0, "SPEAKER_01"),
    ]
    out, _, _ = h._snap_to_speech_regions(sentences, [(10.0, 14.0)], max_extend_seconds=2.0)
    assert out[0].end == pytest.approx(11.0)
    assert out[1].start == pytest.approx(13.0)


def test_snap_splits_a_foreign_gap_when_explicitly_asked():
    sentences = [
        _snap_sentence(0, 10.0, 11.0, "SPEAKER_00"),
        _snap_sentence(1, 13.0, 14.0, "SPEAKER_01"),
    ]
    out, _, _ = h._snap_to_speech_regions(
        sentences, [(10.0, 14.0)], max_extend_seconds=2.0, claim_foreign_gaps=True
    )
    assert out[0].end == pytest.approx(12.0)
    assert out[1].start == pytest.approx(12.0)


def test_snap_attributes_a_turn_to_one_region_by_its_midpoint():
    """transcribe-window merges regions within 2.0s, so a turn can span two of them.

    Attributing by midpoint keeps it in exactly one, so it cannot be stretched twice. Note the
    trailing edge here does NOT move back to the first region's end: the turn already reaches
    10.5 where the region stops at 10.2, and the transform only ever widens. Clamping it to the
    region would delete 0.3 s of transcribed words to satisfy a VAD boundary, which is the wrong
    way round — the words are the stronger evidence that someone was speaking.
    """
    sentences = [_snap_sentence(0, 9.5, 10.5)]  # midpoint 10.0, inside the FIRST region
    out, _, _ = h._snap_to_speech_regions(
        sentences, [(8.0, 10.2), (10.4, 14.0)], max_extend_seconds=2.0
    )
    assert out[0].start == pytest.approx(8.0)
    assert out[0].end == pytest.approx(10.5)


def test_snap_is_a_no_op_without_regions_so_a_missing_upstream_cannot_break_a_run():
    sentences = [_snap_sentence(0, 10.0, 11.0)]
    out, moved, added = h._snap_to_speech_regions(sentences, [], max_extend_seconds=2.0)
    assert out == sentences
    assert (moved, added) == (0, 0.0)


def test_snap_is_a_no_op_when_disabled_by_a_zero_bound():
    sentences = [_snap_sentence(0, 10.0, 11.0)]
    out, moved, _ = h._snap_to_speech_regions(sentences, [(0.0, 100.0)], max_extend_seconds=0.0)
    assert out == sentences
    assert moved == 0


def test_snap_only_ever_widens_a_turn():
    """Property: no turn may come back shorter than it went in, for any region layout."""
    sentences = [
        _snap_sentence(0, 5.0, 9.0, "SPEAKER_00"),
        _snap_sentence(1, 9.5, 12.0, "SPEAKER_01"),
        _snap_sentence(2, 20.0, 21.0, "SPEAKER_00"),
    ]
    for regions in ([(4.0, 13.0), (19.0, 25.0)], [(0.0, 30.0)], [(8.0, 10.0)], [(21.5, 22.0)]):
        out, _, _ = h._snap_to_speech_regions(sentences, regions, max_extend_seconds=2.0)
        for before, after in zip(sentences, out, strict=True):
            assert after.end - after.start >= before.end - before.start - 1e-9
            assert after.start <= before.start + 1e-9
            assert after.end >= before.end - 1e-9


def test_speech_regions_from_tolerates_malformed_rows():
    """A bad region list disables the snap; it does not fail the run over a refinement."""
    assert h._speech_regions_from(None) == []
    assert h._speech_regions_from("nope") == []
    assert h._speech_regions_from([{"start": 1.0}, {"end": 2.0}, "x", 7]) == []
    assert h._speech_regions_from([{"start": 2.0, "end": 1.0}]) == []  # inverted
    assert h._speech_regions_from([{"start": 1.0, "end": 2.0}]) == [(1.0, 2.0)]
    assert h._speech_regions_from([{"start": "1.0", "end": "2.0"}]) == [(1.0, 2.0)]


# ---------------------------------------------------------------------------
# A sentence may not bridge silence the segmenter did not call speech
# ---------------------------------------------------------------------------
#
# Measured on AMI ES2003a with the CTranslate2 decoder: "Hardly" at 599.05 s and "what I'd
# call the best drawing in the world, but it'll do for now." at 656.83 s came back as ONE
# sentence spanning 598–659 s, because Whisper decoded the two groups of one packed batch as
# one utterance and SaT cuts sentences from text. 57 s of it was silence no speech region
# covered — false alarm, and half of that meeting's DER.


def _gap_words(*spans: tuple[float, float, str]) -> list[transcript.Word]:
    return [
        transcript.Word(id=i, word=text, start=start, end=end, probability=0.9)
        for i, (start, end, text) in enumerate(spans)
    ]


def _gap_sentence(first: int, last: int, start: float, end: float, text: str = "t"):
    return transcript.Sentence(
        id=0,
        text=text,
        start=start,
        end=end,
        confidence=0.8,
        speaker_id="SPEAKER_01",
        word_id_range=(first, last + 1),
    )


def test_a_sentence_bridging_silence_outside_every_region_is_cut():
    words = _gap_words((598.8, 599.05, "Hardly"), (656.83, 657.2, "what"), (657.3, 658.8, "now."))
    sentence = _gap_sentence(0, 2, 598.8, 658.8, "Hardly what now.")
    out, cuts = h._split_at_speech_gaps(
        [sentence], words, [(593.9, 599.1), (656.5, 674.2)], min_gap_seconds=1.0
    )
    assert cuts == 1
    assert [(s.text, s.start, s.end, s.word_id_range) for s in out] == [
        ("Hardly", 598.8, 599.05, (0, 1)),
        ("what now.", 656.83, 658.8, (1, 3)),
    ]
    # Speaker and confidence were decided for the sentence; nothing here re-measures them.
    assert {(s.speaker_id, s.confidence) for s in out} == {("SPEAKER_01", 0.8)}


def test_a_pause_inside_one_region_is_never_cut():
    """People pause mid-sentence. The segmenter saw speech on both sides and between."""
    words = _gap_words((10.0, 10.5, "Well"), (14.0, 14.5, "then."))
    out, cuts = h._split_at_speech_gaps(
        [_gap_sentence(0, 1, 10.0, 14.5)], words, [(9.0, 15.0)], min_gap_seconds=1.0
    )
    assert cuts == 0 and len(out) == 1


def test_a_short_gap_between_regions_is_not_cut():
    """Below the bound — the silence at which the segmenter itself separates groups."""
    words = _gap_words((10.0, 10.5, "Well"), (10.9, 11.5, "then."))
    out, cuts = h._split_at_speech_gaps(
        [_gap_sentence(0, 1, 10.0, 11.5)], words, [(9.0, 10.6), (10.8, 12.0)], min_gap_seconds=1.0
    )
    assert cuts == 0 and len(out) == 1


def test_without_regions_or_words_the_rule_does_nothing():
    words = _gap_words((1.0, 1.5, "a"), (60.0, 60.5, "b"))
    sentence = _gap_sentence(0, 1, 1.0, 60.5)
    assert h._split_at_speech_gaps([sentence], words, [], min_gap_seconds=1.0) == ([sentence], 0)
    assert h._split_at_speech_gaps([sentence], [], [(0.0, 2.0)], min_gap_seconds=1.0) == (
        [sentence],
        0,
    )
    assert h._split_at_speech_gaps([sentence], words, [(0.0, 2.0)], min_gap_seconds=0) == (
        [sentence],
        0,
    )


def test_a_sentence_whose_words_are_missing_is_left_alone():
    """Splitting without the words would mean guessing where the text divides."""
    words = _gap_words((1.0, 1.5, "a"))
    sentence = _gap_sentence(0, 1, 1.0, 60.5)
    assert h._split_at_speech_gaps([sentence], words, [(0.0, 2.0)], min_gap_seconds=1.0) == (
        [sentence],
        0,
    )


def test_the_handler_cuts_renumbers_and_reports():
    """End to end: the cut happens, ids stay 0..n-1, and speech_gap_cuts says so."""
    words = [
        {"id": 0, "word": "Hardly", "start": 598.8, "end": 599.05, "probability": 0.9},
        {"id": 1, "word": "what", "start": 656.83, "end": 657.2, "probability": 0.9},
        {"id": 2, "word": "now.", "start": 657.3, "end": 658.8, "probability": 0.9},
        {"id": 3, "word": "Next.", "start": 660.0, "end": 660.6, "probability": 0.9},
    ]
    rows = [
        {
            "id": 0,
            "text": "Hardly what now.",
            "start": 598.8,
            "end": 658.8,
            "confidence": 0.8,
            "word_id_range": [0, 3],
        },
        {
            "id": 1,
            "text": "Next.",
            "start": 660.0,
            "end": 660.6,
            "confidence": 0.8,
            "word_id_range": [3, 4],
        },
    ]
    ctx = FakeCtx(config={"wordsRef": words, "snapToSpeechRegions": False})
    out = _run(
        ctx,
        NodeInput(
            data=_data(
                sentences=rows,
                utterances=[
                    {"id": 0, "speaker_id": "SPEAKER_00"},
                    {"id": 1, "speaker_id": "SPEAKER_00"},
                ],
                speech_regions=[{"start": 593.9, "end": 599.1}, {"start": 656.5, "end": 674.2}],
            )
        ),
    )
    assert out.data["speech_gap_cuts"] == 1
    doc = _transcript(ctx)
    assert [s["id"] for s in doc["sentences"]] == [0, 1, 2]
    assert [s["text"] for s in doc["sentences"]] == ["Hardly", "what now.", "Next."]
    assert doc["sentences"][1]["start"] == pytest.approx(656.83)


def test_the_cut_can_be_switched_off():
    words = [
        {"id": 0, "word": "a", "start": 1.0, "end": 1.5, "probability": 0.9},
        {"id": 1, "word": "b", "start": 60.0, "end": 60.5, "probability": 0.9},
    ]
    rows = [{"id": 0, "text": "a b", "start": 1.0, "end": 60.5, "word_id_range": [0, 2]}]
    ctx = FakeCtx(config={"wordsRef": words, "splitAtSpeechGaps": False})
    out = _run(
        ctx,
        NodeInput(
            data=_data(
                sentences=rows,
                speech_regions=[{"start": 0.0, "end": 2.0}, {"start": 59.0, "end": 61.0}],
            )
        ),
    )
    assert out.data["speech_gap_cuts"] == 0
    assert len(_transcript(ctx)["sentences"]) == 1


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# `output_schema` in node-manifest.json is what gate G15 resolves every shipped
# `{{nodes.<alias>.output.<path>}}` reference against. G15 checks references against the
# declaration; nothing else checks the declaration against the handler. That gap is how a
# producer ends up declaring a path it never returns (update-asset-metadata's
# `segments_written.count`, where the handler emits `segment_count`) or returning a field it
# never declared (this node's `segments_written.version` consumer, before it was declared).
# So both directions are asserted here, against the real handler, across every switch that
# changes the shape of the output.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
_DECLARED = declared_output_paths(_MANIFEST)


_SHAPES = {
    "defaults, snap on with regions": {
        "speech_regions": [{"start": 0.0, "end": 50.0}],
    },
    "vtt and side-car switched off": {
        "speech_regions": [{"start": 0.0, "end": 50.0}],
        "_config": {"emitVtt": False, "emitSpeakerSidecar": False},
    },
    "no region list (snap self-disables)": {},
}


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_there_is_a_declaration_to_check(self) -> None:
        """An empty schema makes G15 SKIP every reference into this version — the defect
        this class exists to prevent recurring, so its absence is a failure, not a pass."""
        assert len(_DECLARED) >= 7, "output_schema lost the m2cv6 pointer fields"

    @pytest.mark.parametrize("label", sorted(_SHAPES))
    def test_the_declaration_matches_the_handler(self, label: str) -> None:
        """Both directions: every declared path is present, and every returned top-level
        key is declared (one that is not is invisible to G15 and to the canvas picker)."""
        shape = dict(_SHAPES[label])
        ctx = FakeCtx(config=shape.pop("_config", {}))
        out = _run(ctx, NodeInput(data=_data(**shape)))
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[
                "caption.representation_id",
                "caption.components",
                "caption.technical",
                "caption.size_bytes",
                "caption.embedded_metadata",
                "transcript.representation_id",
                "transcript.components",
                "transcript.technical",
                "transcript.size_bytes",
                "transcript.embedded_metadata",
            ],
            label=label,
        )

    def test_the_seven_m2cv6_pointers_keep_their_paths(self) -> None:
        """Consumers pin these by name — the legacy diarization namespace mapping and every
        news-persona body. A rename is a MAJOR, whatever else a minor may add."""
        m2cv6 = {
            "final_transcript_key",
            "final_transcript_vtt",
            "output_bucket",
            "output_prefix",
            "num_global_speakers",
            "num_sentences",
            "global_speakers.global_speakers_key",
        }
        assert m2cv6 <= set(_DECLARED)


class TestManagedTextRepresentations:
    @staticmethod
    def _ctx() -> FakeCtx:
        return FakeCtx(
            config={
                "assetId": "asset-1",
                "publishManagedOutputs": True,
                "sourceRepresentationId": "rep-source",
                "speechRepresentationId": "rep-speech",
                "producerVersion": "native-diarization-pipeline/1.7.0",
                "modelIds": {"transcription": "internal/whisper-large-v3-turbo-ct2"},
            }
        )

    def test_it_copies_json_and_vtt_to_managed_content_addressed_locations(self) -> None:
        ctx = self._ctx()
        out = _run(ctx, NodeInput(data=_data()))

        assert [copy["content_type"] for copy in ctx.s3.managed_copies] == [
            "application/json",
            "text/vtt",
        ]
        for name in ("caption", "transcript"):
            descriptor = out.data[name]
            assert descriptor["uri"].startswith("s3://ml2-dev-derived/tenant/t-1/assets/asset-1/")
            assert "/sha256-" in descriptor["uri"]
            # Registered by storage root and key (1.3.2).
            assert descriptor["components"][0]["locations"][0] == {
                "rootId": "managed:derived",
                "key": descriptor["uri"].removeprefix("s3://ml2-dev-derived/"),
            }
            assert descriptor["components"][0]["contentHash"] == descriptor["technical"]["sha256"]

    def test_representation_shapes_match_the_product_contract(self) -> None:
        _, out = _out(self._ctx())
        caption = out.data["caption"]
        transcript_output = out.data["transcript"]

        assert caption["components"][0]["kind"] == "text"
        assert caption["components"][0]["format"] == "vtt"
        assert caption["components"][0]["sizeBytes"] == caption["size_bytes"]
        for key, value in {
            "mediaType": "timed_text",
            "format": "vtt",
            "language": "en",
            "cue_count": 3,
            "duration_seconds": 42.0,
        }.items():
            assert caption["technical"][key] == value
        assert transcript_output["components"][0]["kind"] == "text"
        assert transcript_output["components"][0]["format"] == "json"
        assert transcript_output["components"][0]["sizeBytes"] == transcript_output["size_bytes"]
        assert caption["technical"]["mediaType"] == "timed_text"
        assert transcript_output["technical"]["mediaType"] == "text"
        for key, value in {
            "schema": "medialake.transcription/v1",
            "language": "en",
            "sentence_count": 3,
            "word_count": 5,
            "speaker_count": 2,
            "duration_seconds": 42.0,
        }.items():
            assert transcript_output["technical"][key] == value

    def test_embedded_summaries_are_bounded_and_cross_linked(self) -> None:
        _, out = _out(self._ctx())
        caption = out.data["caption"]
        transcript_output = out.data["transcript"]
        caption_meta = caption["embedded_metadata"]
        transcript_meta = transcript_output["embedded_metadata"]

        assert caption_meta["document_kind"] == "caption"
        assert transcript_meta["document_kind"] == "transcript"
        assert caption_meta["sibling_representation_id"] == transcript_output["representation_id"]
        assert transcript_meta["sibling_representation_id"] == caption["representation_id"]
        assert caption_meta["source_representation_id"] == "rep-source"
        assert caption_meta["speech_representation_id"] == "rep-speech"
        for volatile in ("producer_version", "model_ids", "generated_at"):
            assert volatile not in caption_meta
            assert volatile not in transcript_meta
        assert "words" not in transcript_meta and "sentences" not in transcript_meta
        assert "cues" not in caption_meta

    def test_same_content_reuses_ids_and_keys_changed_content_keeps_ids_but_changes_keys(
        self,
    ) -> None:
        first_ctx = self._ctx()
        first = _run(first_ctx, NodeInput(data=_data())).data
        same = _run(self._ctx(), NodeInput(data=_data())).data
        changed_rows = _rows()
        changed_rows[0]["text"] = "Changed sentence."
        changed = _run(self._ctx(), NodeInput(data=_data(sentences=changed_rows))).data

        for name in ("caption", "transcript"):
            assert first[name]["representation_id"] == same[name]["representation_id"]
            assert first[name]["uri"] == same[name]["uri"]
            assert first[name]["representation_id"] == changed[name]["representation_id"]
            assert first[name]["uri"] != changed[name]["uri"]

    def test_managed_publication_requires_webvtt_and_asset_identity(self) -> None:
        with pytest.raises(NodeContractError, match="emitVtt"):
            _run(
                FakeCtx(
                    config={"publishManagedOutputs": True, "assetId": "asset-1", "emitVtt": False}
                ),
                NodeInput(data=_data()),
            )
        with pytest.raises(NodeContractError, match="assetId"):
            _run(FakeCtx(config={"publishManagedOutputs": True}), NodeInput(data=_data()))


def test_identical_content_has_identical_embedded_payload_despite_run_provenance() -> None:
    """Reaffirming identical bytes must never conflict with immutable EMB content."""
    first_ctx = TestManagedTextRepresentations()._ctx()
    second_ctx = TestManagedTextRepresentations()._ctx()
    first_ctx.config["producerVersion"] = "producer/old"
    first_ctx.config["modelIds"] = {"transcription": "model-old"}
    second_ctx.config["producerVersion"] = "producer/new"
    second_ctx.config["modelIds"] = {"transcription": "model-new"}

    first = _run(first_ctx, NodeInput(data=_data())).data
    second = _run(second_ctx, NodeInput(data=_data())).data

    assert first["caption"]["embedded_metadata"] == second["caption"]["embedded_metadata"]
    assert first["transcript"]["embedded_metadata"] == second["transcript"]["embedded_metadata"]


class TestAnEmptyTranscriptWhenAllowed:
    """A producer that found no speech (MOSS on a tone) hands over an empty list."""

    def test_default_still_refuses(self) -> None:
        with pytest.raises(NodeContractError, match="sentence rows"):
            _run(FakeCtx(), NodeInput(data=_data(sentences=[], words=[])))

    def test_allow_empty_writes_a_valid_empty_transcript_and_vtt(self) -> None:
        ctx = FakeCtx(config={"allowEmpty": True, "includeWords": False})
        out = _run(ctx, NodeInput(data=_data(sentences=[], words=[])))
        doc = _transcript(ctx)
        assert doc["sentences"] == [] and doc["num_sentences"] == 0
        assert doc["num_global_speakers"] == 0
        (body, _), *_ = ctx.s3.byte_writes.values()
        assert body.decode("utf-8").startswith("WEBVTT")
        assert out.data["segments"] == []

    def test_allow_empty_still_refuses_a_missing_value(self) -> None:
        data = _data()
        del data["sentences"]
        with pytest.raises(NodeContractError, match="sentence rows"):
            _run(FakeCtx(config={"allowEmpty": True}), NodeInput(data=data))


def test_allow_empty_also_publishes_managed_outputs() -> None:
    ctx = TestManagedTextRepresentations._ctx()
    ctx.config.update({"allowEmpty": True, "includeWords": False})
    out = _run(ctx, NodeInput(data=_data(sentences=[], words=[])))
    assert [c["content_type"] for c in ctx.s3.managed_copies] == ["application/json", "text/vtt"]
    assert out.data["num_sentences"] == 0
