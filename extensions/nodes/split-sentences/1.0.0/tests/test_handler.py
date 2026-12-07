"""Collecting the split, and the digest check that makes the offsets trustworthy.

The join and the char-to-time mapping are pinned in ``test_sentences.py``. What is left is
the boundary, and the assertion that earns this node its existence is the digest: character
offsets are meaningless without the exact string they index, and a word list that changed
between submit and collect would give every sentence a slightly wrong time with nothing
raising.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import handler, resolve_job_id
from node_middleware import NodeContractError, NodeInput
from sentences import join_words, text_digest

_run = handler.__wrapped__  # bypass the middleware envelope

_TOKENS = ("Live", "from", "Washington", "this", "is", "the", "BBC")


def _word_rows(*tokens: str) -> list[dict[str, Any]]:
    return [{"word": t, "start": float(i), "end": float(i) + 0.9} for i, t in enumerate(tokens)]


def _text(*tokens: str) -> str:
    return join_words(_word_rows(*tokens))[0]


def _job(**overrides: Any) -> dict[str, Any]:
    text = _text(*_TOKENS)
    cut = text.index("this")
    result: dict[str, Any] = {
        "task": "sentence-segmentation",
        "numSentences": 2,
        "sentences": [
            {"index": 0, "start": 0, "end": cut - 1, "text": "Live from Washington"},
            {"index": 1, "start": cut, "end": len(text), "text": "this is the BBC"},
        ],
    }
    result.update(overrides.pop("result", {}))
    job = {"status": "succeeded", "result": result}
    job.update(overrides)
    return job


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _ctx(job: dict[str, Any] | None = None, **config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.models.get_job.return_value = job if job is not None else _job()
    return ctx


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "words": _word_rows(*_TOKENS),
        "job_handle": {
            "job_id": "job-1",
            "metadata": {
                "text_sha256": text_digest(_text(*_TOKENS)),
                "words_path": "words",
                "audio_uri": "s3://b/a.wav",
            },
        },
    }
    data.update(overrides)
    return data


class TestTheDigestCheck:
    def test_a_matching_digest_proceeds(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["num_sentences"] == 2

    def test_a_changed_word_list_is_refused(self) -> None:
        """The reason this node exists. Without the check every sentence would carry a
        slightly wrong time into its voiceprint, and nothing would raise."""
        data = _data(words=_word_rows("Live", "from", "Boston", "this", "is", "the", "BBC"))
        with pytest.raises(NodeContractError, match="no longer joins to the text"):
            _run(_ctx(), NodeInput(data=data))

    def test_a_reordered_word_list_is_refused(self) -> None:
        data = _data(words=_word_rows(*reversed(_TOKENS)))
        with pytest.raises(NodeContractError, match="no longer joins"):
            _run(_ctx(), NodeInput(data=data))

    def test_an_absent_digest_does_not_block(self) -> None:
        """An older payload without the metadata still works — recorded rather than
        silently skipped, because the check needs the submit step to have written it."""
        data = _data()
        del data["job_handle"]["metadata"]["text_sha256"]
        out = _run(_ctx(), NodeInput(data=data))
        assert out.data["num_sentences"] == 2

    def test_the_check_happens_before_the_job_is_read(self) -> None:
        """Cheaper, and it means a wiring fault is reported as one rather than as a
        confusing set of misplaced sentences."""
        ctx = _ctx()
        data = _data(words=_word_rows("totally", "different"))
        with pytest.raises(NodeContractError, match="no longer joins"):
            _run(ctx, NodeInput(data=data))
        ctx.models.get_job.assert_not_called()


class TestTheSentencesItEmits:
    def test_times_come_from_the_words(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        first, second = out.data["sentences"]
        assert (first["start"], first["end"]) == (0.0, 2.9)
        assert (second["start"], second["end"]) == (3.0, 6.9)

    def test_each_sentence_carries_a_word_id_range(self) -> None:
        """The shape the m2cv6 transcript document uses."""
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["sentences"][0]["word_id_range"] == [0, 3]

    def test_a_span_no_word_anchors_is_reported_not_dropped(self) -> None:
        job = _job(result={"sentences": [{"start": 5000, "end": 5010, "text": "orphan"}]})
        out = _run(_ctx(job), NodeInput(data=_data()))
        assert out.data["num_sentences"] == 0
        assert out.data["untimed_sentences"][0]["text"] == "orphan"

    def test_it_passes_the_audio_uri_through(self) -> None:
        """So the embedding step is wired to one upstream, not two."""
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["audio_uri"] == "s3://b/a.wav"

    def test_it_reports_the_word_count(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["word_count"] == len(_TOKENS)


class TestWhatItRefuses:
    def test_no_upstream_job(self) -> None:
        with pytest.raises(NodeContractError, match="no upstream sentence-split job"):
            _run(_ctx(), NodeInput(data={"words": _word_rows(*_TOKENS)}))

    def test_no_words_to_index_the_offsets_against(self) -> None:
        with pytest.raises(NodeContractError, match="meaningless without the word list"):
            _run(_ctx(), NodeInput(data=_data(words=[])))

    def test_a_failed_job(self) -> None:
        ctx = _ctx({"status": "failed", "error": "boom"})
        with pytest.raises(NodeContractError, match="'failed', not 'succeeded'"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_result_without_sentences(self) -> None:
        ctx = _ctx({"status": "succeeded", "result": {"task": "sentence-segmentation"}})
        with pytest.raises(NodeContractError, match="without a sentences list"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_malformed_span_is_named(self) -> None:
        ctx = _ctx(_job(result={"sentences": ["nope"]}))
        with pytest.raises(NodeContractError, match=r"sentences\[0\]"):
            _run(ctx, NodeInput(data=_data()))


class TestPathResolution:
    def test_the_words_path_comes_from_the_submit_metadata_by_default(self) -> None:
        """So the two nodes cannot disagree about where the words were."""
        data = _data()
        data["asr"] = {"tokens": data.pop("words")}
        data["job_handle"]["metadata"]["words_path"] = "asr.tokens"
        out = _run(_ctx(), NodeInput(data=data))
        assert out.data["num_sentences"] == 2

    def test_config_overrides_the_metadata(self) -> None:
        data = _data()
        data["elsewhere"] = data.pop("words")
        out = _run(_ctx(wordsPath="elsewhere"), NodeInput(data=data))
        assert out.data["num_sentences"] == 2

    def test_resolve_job_id_accepts_both_shapes(self) -> None:
        assert resolve_job_id({"job_handle": {"job_id": "j"}}) == "j"
        assert resolve_job_id({"job_id": "j"}) == "j"
        assert resolve_job_id({}) is None


class TestTheWordListReachesAcrossThePause:
    """`words` as a whole-value reference is the only way this node can get the list.

    Across a Wait For Async Job step the payload is the RESUME payload: the job handle
    plus the metadata the completion router persisted, and nothing of the upstream data.
    So `wordsPath` — a path into this node's own payload — can only work when producer
    and collector sit on the same side of the pause, and in the diarization pipeline they
    do not.

    Found in a live run: the aligner was demonstrably emitting 105 words and this node
    still failed with "words resolved to no words", because it was looking in a payload
    that structurally could not contain them.
    """

    @staticmethod
    def _paused(**meta):
        """A resume payload: job handle only, no upstream data."""
        return {"job_handle": {"job_id": "job-1", "metadata": meta}}

    def test_a_resolved_reference_is_used_directly(self):
        ctx = _ctx(words=_word_rows(*_TOKENS))

        out = _run(ctx, NodeInput(data=self._paused()))

        assert out.data["num_sentences"] == 2

    def test_the_reference_wins_over_a_path_into_the_payload(self):
        """The reference is the authoritative copy; a stale path must not shadow it."""
        ctx = _ctx(words=_word_rows(*_TOKENS), wordsPath="stale")

        out = _run(
            ctx,
            NodeInput(data={**self._paused(), "stale": _word_rows("wrong")}),
        )

        assert out.data["sentences"][0]["text"].startswith(_TOKENS[0])

    def test_an_unresolved_reference_is_refused_naming_the_reference(self):
        """Falling through to the path lookup would blame the words, not the reference."""
        ctx = _ctx(words="{{nodes.align.output.words}}")

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data=self._paused()))

    def test_the_refusal_tells_the_author_which_config_to_set(self):
        ctx = _ctx()

        with pytest.raises(NodeContractError, match="resume payload carries the job"):
            _run(ctx, NodeInput(data=self._paused()))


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


class ArtifactS3Helpers:
    def __init__(self) -> None:
        self.client = ArtifactS3Client()

    def stage_words(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        from node_middleware.artifact_io import write_artifact

        return write_artifact(
            self.client,
            bucket="mlake-dev-pipeline-data",
            tenant_id="t-1",
            run_id="upstream-run",
            stage="words",
            items=rows,
            producer={"node_id": "align-words"},
        ).to_payload()


class TestTheWordsArriveAsAnArtifact:
    """Reading the SAME artifact the submit step joined is what makes the digest mean
    something.

    SaT returns CHARACTER offsets into the string that was submitted, so this node has to
    rebuild that exact string. Across the wait it cannot: the resume payload carries the
    job handle and nothing of the upstream data. An artifact reference is the one form
    that survives, and the digest check proves the bytes are the same ones.
    """

    def test_it_rebuilds_the_string_from_the_artifact(self) -> None:
        s3 = ArtifactS3Helpers()
        rows = _word_rows(*_TOKENS)
        reference = s3.stage_words(rows)
        ctx = _ctx(wordsArtifact=reference)
        ctx.s3 = s3

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["num_sentences"] >= 1
        assert out.data["word_count"] == len(rows)

    def test_a_digest_mismatch_is_still_caught_on_the_artifact_path(self) -> None:
        """The guard must not be weakened by the new transport: it is the only thing
        that catches a word list changed between submit and collect, where the offsets
        still apply cleanly and every sentence simply gets a wrong time."""
        s3 = ArtifactS3Helpers()
        reference = s3.stage_words(_word_rows("completely", "different", "words", "here"))
        ctx = _ctx(wordsArtifact=reference)
        ctx.s3 = s3

        with pytest.raises(NodeContractError, match="no longer joins to the text"):
            _run(ctx, NodeInput(data=_data()))

    def test_an_unresolved_reference_is_refused(self) -> None:
        ctx = _ctx(wordsArtifact="{{nodes.align.output.words_artifact}}")
        ctx.s3 = ArtifactS3Helpers()

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data=_data()))

    def test_the_inline_reference_still_works(self) -> None:
        """Additive: the `words` whole-value reference is untouched."""
        ctx = _ctx(words=_word_rows(*_TOKENS))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["word_count"] == len(_TOKENS)


class TestATextLosingSpanIsLoudNotQuiet:
    """`untimed_sentences` is published and NOTHING consumes it.

    The node's comment said the text was "reported rather than dropped", which is true of the
    return value and false of the outcome: `build-diarization-output` reads `sentences` only, so
    an untimed span's text never reaches `final_transcript.json`. Without a warning the only trace
    is a `num_sentences` nobody compares against.

    WARNING rather than info because the middleware configures no logging and Lambda's root level
    is WARNING — an info journal event here would not surface at all.
    """

    def _span_no_word_anchors(self) -> dict[str, Any]:
        text = _text(*_TOKENS)
        cut = text.index("this")
        return _job(
            result={
                "numSentences": 3,
                "sentences": [
                    {"index": 0, "start": 0, "end": cut - 1, "text": "Live from Washington"},
                    {"index": 1, "start": cut, "end": len(text), "text": "this is the BBC"},
                    # Past the end of every word's character span, so no word overlaps it.
                    {
                        "index": 2,
                        "start": len(text) + 10,
                        "end": len(text) + 30,
                        "text": "orphaned text",
                    },
                ],
            }
        )

    def test_an_untimed_span_warns_with_the_text_it_is_losing(self, monkeypatch) -> None:
        import handler as h

        logger = MagicMock()
        monkeypatch.setattr(h, "log", logger)
        ctx = _ctx(self._span_no_word_anchors())

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["num_untimed"] == 1
        extra = logger.warning.call_args.kwargs["extra"]
        assert extra["journal_event"] == "SENTENCES_UNTIMED_AND_UNCONSUMED"
        assert extra["untimed"] == 1
        assert extra["sample"] == ["orphaned text"], "a count alone does not say what was lost"

    def test_the_timed_sentences_are_unaffected(self) -> None:
        ctx = _ctx(self._span_no_word_anchors())

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["num_sentences"] == 2
        assert [s["text"] for s in out.data["sentences"]] == [
            "Live from Washington",
            "this is the BBC",
        ]

    def test_a_clean_run_does_not_warn(self, monkeypatch) -> None:
        import handler as h

        logger = MagicMock()
        monkeypatch.setattr(h, "log", logger)

        out = _run(_ctx(), NodeInput(data=_data()))

        assert out.data["num_untimed"] == 0
        assert logger.warning.call_args_list == []
