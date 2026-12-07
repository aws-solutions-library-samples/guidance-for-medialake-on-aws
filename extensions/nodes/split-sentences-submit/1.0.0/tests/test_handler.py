"""Submitting the joined transcript for splitting.

The join itself is pinned in ``test_sentences.py`` (a copy of the same module). What matters
here is that this sends text built from the WORD LIST — not Whisper's own transcript — and
records the digest of exactly what it sent, because those two facts are what make the
collect step's character offsets mean anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import MAX_TEXT_CHARS, MODELS_EVENT_SOURCE, SPLIT_MODE, handler
from node_middleware import NodeContractError, NodeInput
from sentences import text_digest

_run = handler.__wrapped__  # bypass the middleware envelope

_TOKENS = ("Live", "from", "Washington", "this", "is", "the", "BBC")


def _word_rows(*tokens: str) -> list[dict[str, Any]]:
    return [{"word": t, "start": float(i), "end": float(i) + 0.9} for i, t in enumerate(tokens)]


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "split-sentences-submit"
    instance_id: str = "n-split"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _ctx(**config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.models.invoke.return_value = {"jobId": "job-1", "status": "queued"}
    return ctx


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"words": _word_rows(*_TOKENS)}
    data.update(overrides)
    return data


class TestTheTextItSends:
    def test_it_is_built_from_the_word_list(self) -> None:
        """Not Whisper's own transcript: its punctuation, casing and spacing differ, so its
        offsets would refer to a string the collect step cannot reconstruct from words."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data(transcript="SOMETHING ENTIRELY ELSE.")))
        _model, model_input = ctx.models.invoke.call_args[0]
        assert model_input["text"] == "Live from Washington this is the BBC"

    def test_whisper_style_leading_spaces_are_stripped(self) -> None:
        ctx = _ctx()
        rows = [
            {"word": " Live", "start": 0.0, "end": 1.0},
            {"word": " from", "start": 1.0, "end": 2.0},
        ]
        _run(ctx, NodeInput(data={"words": rows}))
        assert ctx.models.invoke.call_args[0][1]["text"] == "Live from"

    def test_it_submits_async_in_the_split_mode(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        _, kwargs = ctx.models.invoke.call_args
        assert kwargs["mode"] == SPLIT_MODE == "text-segment"
        assert kwargs["async_"] is True

    def test_it_references_sat_by_provider_pair(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        model, _ = ctx.models.invoke.call_args[0]
        assert model == {"providerId": "internal", "providerModelId": "sat-3l-sm-onnx"}

    def test_an_absent_threshold_is_omitted(self) -> None:
        """A null would override the image's wtpsplit default with nothing."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        assert "threshold" not in ctx.models.invoke.call_args[0][1]

    def test_a_configured_threshold_is_forwarded(self) -> None:
        ctx = _ctx(threshold=0.1)
        _run(ctx, NodeInput(data=_data()))
        assert ctx.models.invoke.call_args[0][1]["threshold"] == 0.1

    def test_a_non_numeric_threshold_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="threshold must be a number"):
            _run(_ctx(threshold="soon"), NodeInput(data=_data()))


class TestTheHandleItEmits:
    def test_event_source_and_job_id_are_flat(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["event_source"] == MODELS_EVENT_SOURCE
        assert out.data["job_id"] == "job-1"
        assert "job_handle" not in out.data

    def test_it_records_the_digest_of_exactly_what_it_sent(self) -> None:
        """A digest, not the text: a transcript is tens of kilobytes against a 256 KiB
        payload shared with the whole execution, and this answers the only question — did
        both sides build the same string?"""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        sent = ctx.models.invoke.call_args[0][1]["text"]
        assert out.data["metadata"]["text_sha256"] == text_digest(sent)

    def test_it_records_where_the_words_were(self) -> None:
        """So the collect step cannot disagree about which list to rebuild from."""
        out = _run(
            _ctx(wordsPath="asr.tokens"), NodeInput(data={"asr": {"tokens": _word_rows("a")}})
        )
        assert out.data["metadata"]["words_path"] == "asr.tokens"

    def test_it_reports_the_counts(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["metadata"]["word_count"] == len(_TOKENS)
        assert out.data["metadata"]["text_chars"] == len("Live from Washington this is the BBC")

    def test_a_response_without_a_job_id_is_refused(self) -> None:
        ctx = _ctx()
        ctx.models.invoke.return_value = {"status": "queued"}
        with pytest.raises(NodeContractError, match="Nothing can wait on it"):
            _run(ctx, NodeInput(data=_data()))


class TestWhatItRefuses:
    def test_no_words(self) -> None:
        with pytest.raises(NodeContractError, match="resolved to no words"):
            _run(_ctx(), NodeInput(data={"words": []}))

    def test_a_misconfigured_path_names_itself(self) -> None:
        with pytest.raises(NodeContractError, match="nope.here"):
            _run(_ctx(wordsPath="nope.here"), NodeInput(data=_data()))

    def test_words_that_are_all_empty_tokens(self) -> None:
        rows = [{"word": "  ", "start": 0.0, "end": 1.0}]
        with pytest.raises(NodeContractError, match="every token was empty"):
            _run(_ctx(), NodeInput(data={"words": rows}))

    def test_a_word_without_times_is_refused(self) -> None:
        """Defaulting it to zero would drag a sentence's start to the top of the asset."""
        with pytest.raises(NodeContractError, match=r"words\[0\] needs numeric"):
            _run(_ctx(), NodeInput(data={"words": [{"word": "a"}]}))

    def test_text_over_the_cap(self) -> None:
        rows = [{"word": "x" * 1000, "start": 0.0, "end": 1.0} for _ in range(1100)]
        with pytest.raises(NodeContractError, match="over the"):
            _run(_ctx(), NodeInput(data={"words": rows}))

    def test_the_cap_matches_the_serving_image(self) -> None:
        assert MAX_TEXT_CHARS == 1_000_000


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
    """`align-words` writes its word rows to S3; this node joins them and submits.

    The rows used to travel twice in one payload — nested and flat — which overflowed a
    256 KB Step Functions payload at about 13 minutes of audio. This node reads the flat
    copy by default, so it is one of the two consumers the duplication existed for.
    """

    @staticmethod
    def _rows() -> list[dict[str, Any]]:
        return [
            {"word": "welcome", "start": 0.0, "end": 0.4},
            {"word": "to", "start": 0.5, "end": 0.6},
            {"word": "the", "start": 0.7, "end": 0.8},
        ]

    def test_it_joins_the_words_from_the_artifact(self) -> None:
        s3 = ArtifactS3Helpers()
        reference = s3.stage_words(self._rows())
        ctx = _ctx(wordsArtifact=reference)
        ctx.s3 = s3

        out = _run(ctx, NodeInput(data={}))

        # The digest is over the joined string, which is what `split-sentences` rebuilds
        # from the SAME artifact and compares — the check that proves the bytes match.
        assert out.data["metadata"]["text_sha256"]
        assert out.data["metadata"]["word_count"] == 3
        # Recorded so the collect step reads the SAME artifact rather than a path that
        # cannot reach across the wait.
        assert out.data["metadata"]["words_path"] == "config.wordsArtifact"

    def test_an_unresolved_reference_is_refused(self) -> None:
        """SaT's offsets index the submitted word list, so continuing with a different
        list would time every sentence wrongly."""
        ctx = _ctx(wordsArtifact="{{nodes.align.output.words_artifact}}")
        ctx.s3 = ArtifactS3Helpers()

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))

    def test_the_inline_path_still_works(self) -> None:
        """Additive: a producer that still sends words inline is undisturbed."""
        ctx = _ctx()

        out = _run(ctx, NodeInput(data={"words": self._rows()}))

        assert out.data["metadata"]["word_count"] == 3
        assert out.data["metadata"]["words_path"] == "words"
