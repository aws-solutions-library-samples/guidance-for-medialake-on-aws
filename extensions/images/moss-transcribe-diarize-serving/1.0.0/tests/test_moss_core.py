"""Tests for moss_core — the model-free core of the MOSS serving container.

WHAT THESE EXIST TO CATCH

These are the parts of the container that are arithmetic and string handling, where a bug is
silent and only visible in a transcript nobody re-reads: a token budget that forgets the audio
tokens the context window already spends, a timestamp that never had the region offset added, an
acoustic-event marker left inside the spoken text, a document that is well-typed and still
violates the speech-transcript.v1 invariants. moss_core imports no torch, transformers or MOSS
package, so every one of these runs on CPU in CI where the 8 GB GPU image cannot.

The document invariants are checked against the SAME validator the contract ships
(``contracts/speech-transcript/validate.py``), so "valid" here means exactly what the
conformance suite means by it — not a second, looser opinion.

"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load("moss_core", _SRC / "moss_core.py")

# The contract's own semantic validator, loaded from the repo so "valid" means what the
# conformance suite means. Located relative to the repo root (five parents up from this file:
# tests/ -> 1.0.0/ -> moss…/ -> images/ -> extensions/ -> repo).
_REPO = pathlib.Path(__file__).resolve().parents[5]
_VALIDATE = _REPO / "contracts" / "speech-transcript" / "validate.py"
validate = _load("speech_transcript_validate", _VALIDATE) if _VALIDATE.is_file() else None


# --------------------------------------------------------------------------- token budget


class TestTokenBudget:
    def test_a_short_window_gets_the_floor_not_less(self) -> None:
        # 10 s: ceil(10*16)+1024 = 1184, below the 5120 floor, so the floor wins.
        assert core.token_budget(10.0) == core.DEFAULT_MAX_NEW_TOKENS

    def test_a_long_window_scales_above_the_floor(self) -> None:
        # 2000 s: ceil(2000*16)+1024 = 33024, above the floor and well under the ceiling.
        assert core.token_budget(2000.0) == 33024

    def test_the_densest_measured_meeting_fits_its_budget(self) -> None:
        # a test deployment: ES2003a-length audio (1256.3 s) generated 9.65 tok/s of
        # covered speech; the 6.0 rate exhausted at 887.5 s. The budget must cover the
        # whole asset at that density.
        assert core.token_budget(1256.35) > 9.65 * 1256.35

    def test_the_budget_never_exceeds_the_context_window_less_audio_and_prompt(self) -> None:
        seconds = 5400.0  # 90 min
        budget = core.token_budget(seconds)
        audio = int(core.AUDIO_TOKENS_PER_SECOND * seconds)  # 67500
        ceiling = core.MAX_POSITION_EMBEDDINGS - audio - 2048
        assert budget <= ceiling

    def test_an_override_is_honoured_but_still_clamped(self) -> None:
        # A caller asking for fewer than the floor is clamped UP to the floor.
        assert core.token_budget(10.0, override=100) == core.DEFAULT_MAX_NEW_TOKENS
        # A caller asking for more than the ceiling is clamped DOWN to it.
        seconds = 5400.0
        audio = int(core.AUDIO_TOKENS_PER_SECOND * seconds)
        ceiling = core.MAX_POSITION_EMBEDDINGS - audio - 2048
        assert core.token_budget(seconds, override=10_000_000) == ceiling

    def test_audio_alone_exceeding_the_window_yields_one_token(self) -> None:
        # ~3 h: audio tokens alone exceed max_position_embeddings, so nothing can generate.
        assert core.token_budget(11000.0) == 1

    def test_negative_seconds_is_rejected(self) -> None:
        with pytest.raises(core.TranscriptBuildError):
            core.token_budget(-1.0)


class TestExhaustion:
    def test_reaching_the_budget_is_exhaustion(self) -> None:
        assert core.budget_exhausted(5120, 5120, unterminated_tail=False)
        assert core.budget_exhausted(6000, 5120, unterminated_tail=False)

    def test_an_unterminated_tail_is_exhaustion_even_under_budget(self) -> None:
        assert core.budget_exhausted(100, 5120, unterminated_tail=True)

    def test_a_finished_run_under_budget_is_not_exhaustion(self) -> None:
        assert not core.budget_exhausted(100, 5120, unterminated_tail=False)

    def test_unterminated_tail_detection(self) -> None:
        # A new segment started but not closed — a cut-off generation.
        assert core.has_unterminated_tail("[0.0][S01]hello[2.0][2.1][S02]wor")
        # A clean final close is terminated.
        assert not core.has_unterminated_tail("[0.0][S01]hello[2.0]")
        # Trailing whitespace/punctuation after a close is not a tail.
        assert not core.has_unterminated_tail("[0.0][S01]hello.[2.0]  \n")
        assert not core.has_unterminated_tail("")


# --------------------------------------------------------------------------- events


class TestEventExtraction:
    def test_a_bracketed_non_speech_tag_is_lifted_out_of_text(self) -> None:
        clean, events = core.extract_events("thanks everyone (applause) and goodnight")
        assert events == ["applause"]
        assert "applause" not in clean
        assert clean == "thanks everyone and goodnight"

    def test_square_and_angle_markers_are_lifted(self) -> None:
        clean, events = core.extract_events("[music] the show begins <laughter>")
        assert events == ["music", "laughter"]
        assert clean == "the show begins"

    def test_an_event_only_span_leaves_empty_text(self) -> None:
        clean, events = core.extract_events("(applause)")
        assert clean == ""
        assert events == ["applause"]

    def test_ordinary_bracketed_prose_is_not_mistaken_for_an_event(self) -> None:
        # A multi-word spoken clause in parentheses stays in the text.
        clean, events = core.extract_events("the budget (and I mean every single dollar) is gone")
        assert events == []
        assert clean == "the budget (and I mean every single dollar) is gone"


# --------------------------------------------------------------------------- segments


def _raw(start, end, speaker, text):
    return core.RawSegment(start=start, end=end, speaker=speaker, text=text)


class TestBuildSegments:
    def test_times_are_offset_by_the_region_start(self) -> None:
        # Window-relative 0-5 s in a region starting at 120 s -> asset 120-125 s.
        built, _ = core.build_segments(
            [_raw(0.0, 5.0, "S01", "hello")], region_start=120.0, region_end=210.0
        )
        assert (built[0].start, built[0].end) == (120.0, 125.0)

    def test_times_are_clamped_into_the_region(self) -> None:
        # A segment that runs a little past the window end is clamped to end+slack.
        built, _ = core.build_segments(
            [_raw(0.0, 95.0, "S01", "x")], region_start=0.0, region_end=90.0
        )
        assert built[0].end <= 90.0 + core._DURATION_SLACK

    def test_segment_ids_are_contiguous_in_time_order(self) -> None:
        built, _ = core.build_segments(
            [
                _raw(0.0, 1.0, "S01", "a"),
                _raw(1.0, 2.0, "S02", "b"),
                _raw(2.0, 3.0, "S01", "c"),
            ],
            region_start=0.0,
            region_end=10.0,
        )
        spoken = [b for b in built if b.segment_id]
        assert [b.segment_id for b in spoken] == ["seg_00000", "seg_00001", "seg_00002"]

    def test_speakers_are_in_first_appearance_order(self) -> None:
        _, order = core.build_segments(
            [
                _raw(0.0, 1.0, "S02", "a"),
                _raw(1.0, 2.0, "S01", "b"),
                _raw(2.0, 3.0, "S02", "c"),
            ],
            region_start=0.0,
            region_end=10.0,
        )
        assert order == ["S02", "S01"]

    def test_an_event_only_span_does_not_consume_a_segment_id(self) -> None:
        built, _ = core.build_segments(
            [
                _raw(0.0, 1.0, "S01", "hello"),
                _raw(1.0, 2.0, "S01", "(applause)"),
                _raw(2.0, 3.0, "S01", "goodbye"),
            ],
            region_start=0.0,
            region_end=10.0,
        )
        spoken = [b for b in built if b.segment_id]
        assert [b.segment_id for b in spoken] == ["seg_00000", "seg_00001"]
        # The applause event survives on the textless carrier.
        assert any("applause" in b.events for b in built)

    def test_a_speaker_seen_only_on_event_spans_is_not_declared(self) -> None:
        built, order = core.build_segments(
            [_raw(0.0, 1.0, "S01", "hello"), _raw(1.0, 2.0, "S02", "[music]")],
            region_start=0.0,
            region_end=10.0,
        )
        assert order == ["S01"]
        assert any("music" in b.events for b in built)


# --------------------------------------------------------------------------- config hash


class TestConfigHash:
    def test_key_order_does_not_change_the_hash(self) -> None:
        a = core.config_hash({"a": 1, "b": 2})
        b = core.config_hash({"b": 2, "a": 1})
        assert a == b and len(a) == 64

    def test_a_value_change_changes_the_hash(self) -> None:
        assert core.config_hash({"a": 1}) != core.config_hash({"a": 2})


# --------------------------------------------------------------------------- document


def _document(**overrides):
    built, order = core.build_segments(
        overrides.pop(
            "raw",
            [
                _raw(0.5, 3.2, "S01", "good evening (music)"),
                _raw(3.4, 6.9, "S02", "thanks for having me"),
                _raw(7.1, 11.8, "S01", "let us begin"),
            ],
        ),
        region_start=overrides.pop("region_start", 0.0),
        region_end=overrides.pop("region_end", 12.0),
    )
    kwargs = {
        "built": built,
        "speaker_order": order,
        "region_start": 0.0,
        "region_end": 12.0,
        "duration_seconds": 12.0,
        "language": "en",
        "status": "complete",
        "incomplete_reason": None,
        "warnings": [],
        "metrics": {"audio_seconds": 12.0, "max_new_tokens": 5120, "generated_tokens": 120},
        "provenance": {"profile": "reference", "artifact_sha256": {}},
    }
    kwargs.update(overrides)
    return core.build_document(**kwargs)


class TestDocument:
    def test_a_built_document_satisfies_the_contract_invariants(self) -> None:
        doc = _document()
        if validate is None:
            pytest.skip("contracts/speech-transcript/validate.py not present")
        assert validate.validate_document(doc) == [], validate.validate_document(doc)

    def test_events_are_never_left_in_segment_text(self) -> None:
        doc = _document()
        assert any(e["label"] == "music" for e in doc["events"])
        assert all("(music)" not in s["text"] and "music" not in s["text"] for s in doc["segments"])

    def test_word_timestamps_false_means_every_segment_words_null(self) -> None:
        doc = _document()
        assert doc["capabilities"]["word_timestamps"] is False
        assert all(s["words"] is None for s in doc["segments"])

    def test_speaker_scope_is_window_and_link_method_null(self) -> None:
        doc = _document()
        assert doc["speaker_scope"] == "window"
        assert all(s["link_method"] is None for s in doc["speakers"])

    def test_speaker_id_equals_native_label_in_a_window_document(self) -> None:
        doc = _document()
        for seg in doc["segments"]:
            assert seg["speaker_id"] == seg["native_speaker"]

    def test_an_incomplete_document_still_holds(self) -> None:
        doc = _document(
            status="incomplete",
            incomplete_reason="token_budget_exhausted",
            warnings=[
                {"code": "token_budget_exhausted", "message": "cut off", "window_index": None}
            ],
        )
        if validate is None:
            pytest.skip("validator not present")
        assert validate.validate_document(doc) == [], validate.validate_document(doc)

    def test_no_diarization_when_there_are_no_speakers(self) -> None:
        doc = _document(raw=[])
        assert doc["capabilities"]["diarization"] is False
        assert doc["speakers"] == []
        if validate is not None:
            assert validate.validate_document(doc) == []


class TestSummary:
    def test_summary_counts_match_the_document(self) -> None:
        doc = _document()
        summary = core.summarise(doc)
        assert summary["segmentCount"] == len(doc["segments"])
        assert summary["speakerCount"] == len(doc["speakers"])
        assert summary["status"] == "complete"
        assert summary["audioSeconds"] == 12.0
        assert summary["language"] == "en"

    def test_an_incomplete_document_summarises_as_incomplete(self) -> None:
        doc = _document(status="incomplete", incomplete_reason="parse_error")
        summary = core.summarise(doc)
        assert summary["status"] == "incomplete"
        assert summary["incompleteReason"] == "parse_error"


def test_the_summary_reports_diarized_from_the_document() -> None:
    assert core.summarise(_document(raw=[]))["diarized"] is False
    assert core.summarise(_document())["diarized"] is True


def test_the_summary_reports_the_seconds_the_gpu_was_held() -> None:
    """The Models Service prices the job on it (instance $/h ÷ 3600); the queue wait
    before the GPU section is not this job's compute."""
    doc = _document()
    doc["metrics"]["inference_seconds"] = 183.4
    assert core.summarise(doc)["computeSeconds"] == 183.4
    # Not measured -> absent value, which the Models Service treats as unpriced.
    del doc["metrics"]["inference_seconds"]
    assert core.summarise(doc)["computeSeconds"] is None


class TestEarlyStop:
    """Test deployment 2026-10-22: a 46-minute episode in one pass ended 655 s early, under budget
    (16,346 of 45,053 tokens), and was mislabelled token_budget_exhausted."""

    def test_the_measured_case_is_an_early_stop(self) -> None:
        assert core.stopped_early(2096.67, 0.0, 2751.79)

    def test_normal_credits_and_music_tails_are_not(self) -> None:
        # Measured endings on 23-30 min episodes: 4-90 s with no transcript.
        assert not core.stopped_early(1422.0, 0.0, 1437.9)
        assert not core.stopped_early(1318.0, 0.0, 1406.5)

    def test_both_bounds_must_be_exceeded(self) -> None:
        # 400 s gap on a 3-hour region is under 10 %: credits, not an early stop.
        assert not core.stopped_early(10400.0, 0.0, 10800.0)
        # 25 % of a 10-minute window is only 150 s: a quiet passage, not an early stop.
        assert not core.stopped_early(450.0, 0.0, 600.0)

    def test_it_is_measured_from_the_region_start(self) -> None:
        assert core.stopped_early(1700.0, 1320.0, 2751.8)
        assert not core.stopped_early(2700.0, 1320.0, 2751.8)

    def test_no_speech_at_all_is_not_an_early_stop(self) -> None:
        assert not core.stopped_early(None, 0.0, 2751.8)
