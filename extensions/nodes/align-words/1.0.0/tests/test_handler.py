"""Tests for align-words.

Word timings are POSITIONAL — row *i* is the time of word *i* — so every failure mode
here is silent. A transcript that changed between submit and collect still produces a
clean mapping onto the new words; a row with an unusable time surfaces three steps later
inside the sentence splitter. These pin the contract at the point where the cause is
still visible.

"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import handler, normalize_words, resolve_job_id
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContractError, NodeInput
from node_middleware.artifact_io import read_artifact

_run = handler.__wrapped__  # bypass the middleware envelope

TEXT = "welcome to the three big questions"
AUDIO = "s3://derived/tenant/t/assets/a/asr-16k-mono.wav"
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _words(*tokens: str) -> list[dict[str, Any]]:
    return [
        {"word": t, "start": round(i * 0.5, 3), "end": round(i * 0.5 + 0.4, 3)}
        for i, t in enumerate(tokens)
    ]


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeS3Client:
    """Stores the real gzipped-JSONL bytes, so `read_artifact` verifies for real.

    Stubbing the reader would leave the manifest's sha256 and per-part item counts
    unchecked, which are the only things that make an artifact hand-off trustworthy.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "align-words"
    instance_id: str = "n-align"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    tenant_id: str = "t-1"
    node_run_id: str = "nr-1"
    version: str = "1.0.0"
    data_bucket: str = "mlake-dev-pipeline-data"
    s3: Any = field(default_factory=lambda: FakeS3Helpers(client=FakeS3Client()))


def _written_words(ctx: FakeCtx, out: Any) -> list[dict[str, Any]]:
    """The word rows the node wrote, read back through the real artifact reader.

    Through the real reader on purpose: it verifies the manifest's sha256 and per-part
    item counts, which are the only things that make an artifact hand-off trustworthy.
    """
    reference = out.data["words_artifact"]
    assert reference is not None, "no artifact was written"
    return list(read_artifact(ctx.s3.client, reference))


def _ctx(result: dict[str, Any], config: dict[str, Any] | None = None) -> FakeCtx:
    ctx = FakeCtx(config=config or {})
    ctx.models.get_job.return_value = {"status": "succeeded", "result": result}
    return ctx


def _payload(text: str = TEXT, **meta: Any) -> dict[str, Any]:
    return {
        "job_handle": {
            "job_id": "job-1",
            "metadata": {
                "audio_uri": AUDIO,
                "transcript_sha256": _digest(text),
                "model": "wav2vec2-align-en-onnx",
                **meta,
            },
        }
    }


class TestTheWordListItEmits:
    def test_words_are_emitted_in_the_shape_the_splitter_reads(self):
        """`{word, start, end}` is exactly what split-sentences-submit's join_words needs."""
        rows = _words("welcome", "to", "the")
        ctx = _ctx({"words": rows, "text": TEXT, "audioDurationSec": 65.0})

        out = _run(ctx, NodeInput(data=_payload()))

        assert _written_words(ctx, out) == rows
        assert out.data["output"]["word_count"] == 3
        # ONE reference, read by every consumer, so two copies can no longer disagree —
        # the words used to be carried twice, nested and flat, for two consumers that
        # read them differently.
        assert out.data["words_artifact"] == out.data["output"]["words_artifact"]
        assert_output_matches_manifest(out.data, _MANIFEST, handle="words", label="words, no ASR")

    def test_the_audio_uri_travels_with_the_words(self):
        """Carried so a reader can tell which audio these timings belong to.

        The transcript deliberately does NOT travel — see TestThereIsNoDigestGuardHere.
        """
        ctx = _ctx({"words": _words("a", "b"), "audioDurationSec": 65.0})

        out = _run(ctx, NodeInput(data=_payload()))

        assert out.data["output"]["audio_uri"] == AUDIO
        assert out.data["output"]["audio_duration_sec"] == 65.0


class TestNormalizeWords:
    def test_an_empty_token_is_dropped_not_fatal(self):
        """An empty token contributes a separator and shifts every later offset by one."""
        out = normalize_words(
            [{"word": "a", "start": 0, "end": 1}, {"word": "   ", "start": 1, "end": 2}]
        )

        assert [w["word"] for w in out] == ["a"]

    def test_a_row_with_no_usable_time_is_refused_naming_the_word(self):
        """Deferring this to join_words reports it as a word-list fault, not a model one."""
        with pytest.raises(NodeContractError, match="no usable start/end"):
            normalize_words([{"word": "hello"}])

    def test_a_non_numeric_time_is_refused(self):
        with pytest.raises(NodeContractError, match="no usable start/end"):
            normalize_words([{"word": "hello", "start": "early", "end": 1}])

    def test_times_are_coerced_to_float(self):
        out = normalize_words([{"word": "a", "start": 0, "end": 1}])

        assert isinstance(out[0]["start"], float)

    def test_a_non_list_is_refused(self):
        with pytest.raises(NodeContractError, match="not a list"):
            normalize_words({"words": []})


class TestThereIsNoDigestGuardHere:
    """The submitted digest cannot be checked on this side, and pretending otherwise is worse.

    Catching a changed transcript needs a second independent copy to compare against.
    The resume payload carries the job handle only, and the image does not echo the
    transcript back, so a guard here would compare the digest against nothing and pass
    unconditionally while reading as a safety net. The real check is one step later in
    `split-sentences`, which rebuilds the joined string from these words.
    """

    def test_a_transcript_change_is_not_detected_here_and_that_is_recorded(self):
        ctx = _ctx({"words": _words("a", "b")})

        out = _run(ctx, NodeInput(data=_payload("a completely different transcript")))

        # It passes, deliberately — and emits no `text` it cannot vouch for.
        assert out.data["output"]["word_count"] == 2
        assert "text" not in out.data["output"]


class TestRefusals:
    def test_no_job_id_is_refused_naming_the_pairing(self):
        ctx = _ctx({"words": []})

        with pytest.raises(NodeContractError, match="align-words-submit"):
            _run(ctx, NodeInput(data={"nothing": True}))

    def test_a_job_that_did_not_succeed_is_refused_with_its_status(self):
        ctx = _ctx({})
        ctx.models.get_job.return_value = {"status": "failed", "error": "boom"}

        with pytest.raises(NodeContractError, match="not 'succeeded'"):
            _run(ctx, NodeInput(data=_payload()))

    def test_a_job_with_no_words_list_is_refused(self):
        ctx = _ctx({"text": TEXT})

        with pytest.raises(NodeContractError, match="not a list"):
            _run(ctx, NodeInput(data=_payload()))

    def test_nothing_aligned_fails_by_default(self):
        """An empty list is indistinguishable from silence downstream."""
        ctx = _ctx({"words": [], "text": TEXT})

        with pytest.raises(NodeContractError, match="no aligned words"):
            _run(ctx, NodeInput(data=_payload()))

    def test_nothing_aligned_can_be_tolerated_explicitly(self):
        ctx = _ctx({"words": [], "text": TEXT}, config={"failOnEmpty": False})

        out = _run(ctx, NodeInput(data=_payload()))

        assert out.data["output"]["word_count"] == 0
        assert_output_matches_manifest(
            out.data, _MANIFEST, handle="words", label="words, empty allowed"
        )


class TestResolveJobId:
    def test_the_job_handle_is_preferred_over_a_flat_id(self):
        assert (
            resolve_job_id({"job_handle": {"job_id": "from-handle"}, "job_id": "flat"})
            == "from-handle"
        )

    def test_a_flat_id_is_accepted(self):
        assert resolve_job_id({"jobId": "flat"}) == "flat"

    def test_absent_is_none(self):
        assert resolve_job_id({}) is None


class TestWhispersConfidenceLandsOnTheAlignersTimings:
    """The parity fix: `probability` must be the MODEL's opinion, not the aligner's.

    This node published the wav2vec2 aligner's CTC posterior under `probability`, and
    `split-sentences` averaged it into each sentence's confidence. They are different
    quantities with the same field name, and the gap was not subtle — measured on IRWD_202 the
    document's median word probability was 0.2130 where the ASR reported 0.9785 and m2cv6
    reported 0.9930, with sentence confidence 0.2045 against m2cv6's 0.9450. Anything
    thresholding on either field was reading the aligner's confidence in its own trellis.

    m2cv6 publishes Whisper's `w.probability` and averages that. So does this now.
    """

    def test_the_asr_probability_replaces_the_aligners(self):
        from handler import join_asr_probabilities

        aligned = [
            {"word": "Hello", "start": 0.0, "end": 0.4, "probability": 0.21},
            {"word": "world", "start": 0.5, "end": 0.9, "probability": 0.18},
        ]
        asr = [{"word": "Hello", "probability": 0.98}, {"word": "world", "probability": 0.94}]

        joined, matched, _distant = join_asr_probabilities(aligned, asr)

        assert matched == 2
        assert [w["probability"] for w in joined] == [0.98, 0.94]
        assert [w["start"] for w in joined] == [0.0, 0.5], "timings stay the aligner's"

    def test_punctuation_and_case_do_not_break_the_join(self):
        """The two producers tokenise the same transcript differently.

        Punctuation attaches on one side and not the other and case follows the sentence, so a
        raw string comparison would miss ordinary words — and it would miss them quietly.
        """
        from handler import join_asr_probabilities

        aligned = [{"word": "well", "start": 0.0, "end": 0.3}]
        asr = [{"word": "Well,", "probability": 0.87}]

        joined, matched, _distant = join_asr_probabilities(aligned, asr)

        assert matched == 1
        assert joined[0]["probability"] == 0.87

    def test_split_token_does_not_jump_to_a_later_repeated_word(self):
        """A local U.S. tokenisation mismatch must resume at the next shared token."""
        from handler import join_asr_probabilities

        aligned = _words("in", "the", "US", "and", "the", "market", "later", "us")
        asr = [
            {"word": "in", "probability": 0.91},
            {"word": "the", "probability": 0.92},
            {"word": "U", "probability": 0.93},
            {"word": "S", "probability": 0.94},
            {"word": "and", "probability": 0.95},
            {"word": "the", "probability": 0.96},
            {"word": "market", "probability": 0.97},
            {"word": "later", "probability": 0.98},
            {"word": "us", "probability": 0.99},
        ]

        joined, measured, _distant = join_asr_probabilities(aligned, asr)

        assert measured == 7
        assert "probability" not in joined[2]
        assert joined[3]["probability"] == 0.95
        assert joined[-1]["probability"] == 0.99

    def test_a_gap_on_the_asr_side_costs_only_its_neighbours(self):
        """A segment whose `words` the model omitted must not shift every later word.

        This is why the join walks with a lookahead instead of zipping by index: a positional
        join would put plausible numbers on the wrong words from the first discrepancy onward,
        which is the failure mode that looks like success.
        """
        from handler import join_asr_probabilities

        aligned = [
            {"word": "one", "start": 0.0, "end": 0.1},
            {"word": "two", "start": 0.2, "end": 0.3},
            {"word": "three", "start": 0.4, "end": 0.5},
        ]
        asr = [{"word": "one", "probability": 0.9}, {"word": "three", "probability": 0.8}]

        joined, matched, _distant = join_asr_probabilities(aligned, asr)

        assert matched == 2
        assert joined[0]["probability"] == 0.9
        assert "probability" not in joined[1], "the unmatched word keeps NO probability"
        assert joined[2]["probability"] == 0.8, "and the word after the gap still matches"

    def test_an_unmatched_word_does_not_keep_the_aligners_number(self):
        """Mixing the two measures in one field is the thing being fixed."""
        from handler import join_asr_probabilities

        aligned = [{"word": "unmatched", "start": 0.0, "end": 0.2, "probability": 0.31}]

        joined, matched, _distant = join_asr_probabilities(
            aligned, [{"word": "other", "probability": 0.9}]
        )

        assert matched == 0
        assert "probability" not in joined[0]

    def test_no_asr_words_leaves_the_rows_untouched(self):
        """A model that reports no word confidence must not lose the aligner's timings."""
        from handler import join_asr_probabilities

        aligned = [{"word": "solo", "start": 0.0, "end": 0.2, "probability": 0.4}]

        joined, matched, _distant = join_asr_probabilities(aligned, [])

        assert matched == 0
        assert joined == aligned

    def test_a_long_unalignable_run_does_not_desync_the_rest_of_the_document(self):
        """The defect this replaced a fixed lookahead to fix.

        The aligner's words are a SUBSEQUENCE of the ASR's — `align.py` drops any word with no
        `a-z'-` character, so numerals and symbol runs exist on the ASR side only. With the old
        `lookahead = 8` the cursor advanced only on a match, so a run of more than 8 consecutive
        unalignable ASR tokens put the next aligner word out of reach; the cursor then never
        moved again and EVERY remaining word in the document silently lost its probability.

        Twelve numerals here, four more than the old window.
        """
        from handler import join_asr_probabilities

        aligned = [
            {"word": "before", "start": 0.0, "end": 0.1},
            {"word": "after", "start": 5.0, "end": 5.1},
            {"word": "later", "start": 6.0, "end": 6.1},
        ]
        asr = (
            [{"word": "before", "probability": 0.9}]
            + [{"word": str(n), "probability": 0.5} for n in range(12)]
            + [{"word": "after", "probability": 0.8}, {"word": "later", "probability": 0.7}]
        )

        joined, matched, distant = join_asr_probabilities(aligned, asr)

        assert matched == 3, "the words after a long unalignable run must still match"
        assert [w["probability"] for w in joined] == [0.9, 0.8, 0.7]
        assert distant == 1, "the jump past the numerals is reported, not hidden"

    def test_the_old_fixed_window_is_what_broke_and_the_walk_still_prefers_the_nearest(self):
        """Unbounded search must not become greedy across a repeated word: the NEAREST match
        wins, so a later duplicate cannot steal the probability of an earlier one."""
        from handler import join_asr_probabilities

        aligned = [
            {"word": "yes", "start": 0.0, "end": 0.1},
            {"word": "yes", "start": 1.0, "end": 1.1},
        ]
        asr = [{"word": "yes", "probability": 0.91}, {"word": "yes", "probability": 0.42}]

        joined, matched, distant = join_asr_probabilities(aligned, asr)

        assert matched == 2
        assert [w["probability"] for w in joined] == [0.91, 0.42]
        assert distant == 0

    def test_a_distant_match_is_counted_against_the_soft_threshold(self):
        from handler import join_asr_probabilities

        aligned = [{"word": "end", "start": 0.0, "end": 0.1}]
        asr = [{"word": str(n), "probability": 0.5} for n in range(20)] + [
            {"word": "end", "probability": 0.77}
        ]

        _joined, matched, distant = join_asr_probabilities(aligned, asr, soft_lookahead=8)

        assert matched == 1
        assert distant == 1

    def test_coverage_is_published_so_a_thin_join_is_visible(self, monkeypatch):
        """`sentence_confidence` averages only the words that carry a probability, so a thin
        join makes confidence read HIGH on the sentences where least was measured. The node has
        to say how much landed.

        Two of three words match here, so coverage is 2/3 — and because that is under
        `MIN_ASR_JOIN_COVERAGE` it is warned about as well as published.
        """
        import handler as h

        monkeypatch.setattr(
            h,
            "read_artifact",
            lambda _client, _artifact: [
                {"word": "one", "probability": 0.95},
                {"word": "three", "probability": 0.80},
            ],
        )
        ctx = _ctx(
            {
                "words": [
                    {"word": "one", "start": 0.0, "end": 0.1},
                    {"word": "two", "start": 0.2, "end": 0.3},
                    {"word": "three", "start": 0.4, "end": 0.5},
                ]
            },
            {
                "asrWordsArtifact": {"bucket": "b", "key": "k", "stage": "asr_words"},
                "failOnSparseAsrProbabilityCoverage": False,
            },
        )
        # This node journals through its MODULE logger, not `ctx.logger`. Worth noting that a
        # WARNING is the level that actually escapes: the middleware configures no logging and
        # Lambda's root level is WARNING, so the sibling `log.info` journal events do not
        # surface at all.
        logger = MagicMock()
        monkeypatch.setattr(h, "log", logger)

        out = _run(ctx, NodeInput(data=_payload()))

        assert out.data["asr_probability_matches"] == 2
        assert out.data["asr_probability_coverage"] == pytest.approx(0.6667, abs=1e-4)
        assert out.data["output"]["asr_probability_matches"] == 2
        assert out.data["output"]["asr_probability_coverage"] == pytest.approx(0.6667, abs=1e-4)
        assert logger.warning.call_args.kwargs["extra"]["journal_event"] == (
            "ASR_WORD_PROBABILITIES_SPARSE"
        )

    def test_sparse_join_is_refused_by_default(self, monkeypatch):
        import handler as h

        monkeypatch.setattr(
            h,
            "read_artifact",
            lambda _client, _artifact: [{"word": "one", "probability": 0.95}],
        )
        ctx = _ctx(
            {
                "words": [
                    {"word": "one", "start": 0.0, "end": 0.1},
                    {"word": "two", "start": 0.2, "end": 0.3},
                ]
            },
            {"asrWordsArtifact": {"bucket": "b", "key": "k", "stage": "asr_words"}},
        )

        with pytest.raises(NodeContractError, match="50.0%.*90.0%"):
            _run(ctx, NodeInput(data=_payload()))

    def test_a_full_join_reports_coverage_without_warning(self, monkeypatch):
        import handler as h

        monkeypatch.setattr(
            h, "read_artifact", lambda _c, _a: [{"word": "one", "probability": 0.95}]
        )
        logger = MagicMock()
        monkeypatch.setattr(h, "log", logger)
        ctx = _ctx(
            {"words": [{"word": "one", "start": 0.0, "end": 0.1}]},
            {"asrWordsArtifact": {"bucket": "b", "key": "k", "stage": "asr_words"}},
        )

        out = _run(ctx, NodeInput(data=_payload()))

        assert out.data["output"]["asr_probability_coverage"] == 1.0
        assert logger.warning.call_args_list == []
        assert_output_matches_manifest(
            out.data, _MANIFEST, handle="words", label="words, ASR joined"
        )

    def test_no_asr_artifact_reports_coverage_as_none_not_zero(self):
        """Absent measurement and a join that matched nothing are different facts."""
        ctx = _ctx({"words": [{"word": "one", "start": 0.0, "end": 0.1}]})

        out = _run(ctx, NodeInput(data=_payload()))

        assert out.data["output"]["asr_probability_coverage"] is None

    def test_an_unresolved_artifact_reference_is_refused(self):
        """Skipping the join silently would republish the exact defect."""
        ctx = _ctx(
            {"words": [{"word": "hi", "start": 0.0, "end": 0.2}]},
            {"asrWordsArtifact": "{{nodes.transcribe.output.asr_words_artifact}}"},
        )

        with pytest.raises(NodeContractError, match="asrWordsArtifact"):
            handler.__wrapped__(ctx, NodeInput(data=_payload()))
