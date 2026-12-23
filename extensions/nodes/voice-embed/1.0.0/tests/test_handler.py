"""Collecting voiceprints, and accounting for every utterance.

The two assertions that carry weight:

* **Nothing goes missing.** An utterance without a vector — whether the submit step
  excluded it or the model declined it — is reported, because the transcript downstream
  keeps an unlabelled sentence's words and can only do that if it knows the sentence
  existed. Returning only vectors would make "too overlapped to identify" and "never
  submitted" indistinguishable, and the second is a bug.
* **Misalignment is fatal.** A returned id that was never submitted, or a vector of the
  wrong width, means the vectors and the utterances do not line up. The symptom is a
  confident wrong speaker label, which nothing downstream can detect.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import EXPECTED_DIMENSION, handler, merge_results, resolve_job_id
from node_middleware import NodeContractError, NodeInput
from node_middleware.artifact_io import read_artifact

_run = handler.__wrapped__  # bypass the middleware envelope


def _vec(seed: float = 0.5) -> list[float]:
    return [seed] * EXPECTED_DIMENSION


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
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    tenant_id: str = "t-1"
    node_id: str = "voice-embed"
    node_run_id: str = "nr-1"
    version: str = "1.0.0"
    data_bucket: str = "mlake-dev-pipeline-data"
    s3: Any = field(default_factory=lambda: FakeS3Helpers(client=FakeS3Client()))


def _voiceprints(ctx: FakeCtx, out: Any) -> list[dict[str, Any]]:
    """The voiceprints the node wrote, read back through the real artifact reader."""
    reference = out.data["embeddings_artifact"]
    assert reference is not None, "no artifact was written"
    return list(read_artifact(ctx.s3.client, reference))


def _ctx(job: dict[str, Any] | None = None) -> FakeCtx:
    ctx = FakeCtx()
    ctx.models.get_job.return_value = (
        job
        if job is not None
        else {
            "status": "succeeded",
            "result": {
                "task": "embedding",
                "items": [
                    {"id": "s0", "embedding": _vec(0.1), "retainedSec": 4.0},
                    {"id": "s2", "embedding": _vec(0.9), "retainedSec": 3.5},
                ],
            },
        }
    )
    return ctx


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "job_handle": {
            "job_id": "job-1",
            "metadata": {
                "audio_uri": "s3://b/a.wav",
                "embeddable_ids": ["s0", "s2"],
                "utterance_times": {"s0": [0.0, 4.0], "s2": [10.0, 14.0]},
            },
        },
        "skipped": [{"id": "s1", "reason": "fully overlapped by another speaker"}],
    }
    data.update(overrides)
    return data


class TestTheWidthIsChecked:
    def test_it_is_wespeakers(self) -> None:
        """From the pinned graph's signature and m2cv6's embedding_dim: 256."""
        assert EXPECTED_DIMENSION == 256

    def test_a_wrong_width_is_refused(self) -> None:
        """The voice index is sized for 256; another width corrupts it in a way no later
        read detects."""
        with pytest.raises(NodeContractError, match="expected 256"):
            merge_results([{"id": "s0", "embedding": [0.1, 0.2]}], [])

    def test_a_non_list_embedding_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="expected 256"):
            merge_results([{"id": "s0", "embedding": "nope"}], [])


class TestNothingGoesMissing:
    def test_skips_and_vectors_both_come_back(self) -> None:
        embedded, unembeddable = merge_results(
            [{"id": "s0", "embedding": _vec()}],
            [{"id": "s1", "reason": "fully overlapped by another speaker"}],
        )
        assert [e["id"] for e in embedded] == ["s0"]
        assert [u["id"] for u in unembeddable] == ["s1"]

    def test_an_item_the_model_declined_joins_the_unembeddable_list(self) -> None:
        """So the two ways an utterance ends up without a vector are reported the same."""
        embedded, unembeddable = merge_results(
            [
                {"id": "s0", "embedding": _vec()},
                {"id": "s1", "embedding": None, "reason": "retains 0.400s"},
            ],
            [],
        )
        assert [e["id"] for e in embedded] == ["s0"]
        assert unembeddable[0]["id"] == "s1"
        assert "0.400s" in unembeddable[0]["reason"]

    def test_a_declined_item_without_a_reason_still_gets_one(self) -> None:
        _, unembeddable = merge_results([{"id": "s0", "embedding": None}], [])
        assert unembeddable[0]["reason"]

    def test_the_full_input_is_accounted_for(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["num_embedded"] == 2
        assert out.data["num_unembeddable"] == 1
        ids = {e["id"] for e in _voiceprints(ctx, out)} | {
            u["id"] for u in out.data["unembeddable"]
        }
        assert ids == {"s0", "s1", "s2"}


class TestMisalignmentIsFatal:
    def test_an_unsubmitted_id_is_refused(self) -> None:
        """A misaligned voiceprint is attributed to the wrong person, which reads as a
        plausible speaker label."""
        with pytest.raises(NodeContractError, match="never .*submitted"):
            merge_results([{"id": "ghost", "embedding": _vec()}], [], submitted_ids=["s0", "s2"])

    def test_without_a_submitted_list_it_cannot_check(self) -> None:
        """Recorded rather than silently skipped: the check needs the submit step's
        metadata, and an older payload without it still works."""
        embedded, _ = merge_results([{"id": "ghost", "embedding": _vec()}], [])
        assert embedded[0]["id"] == "ghost"

    def test_a_malformed_item_is_named_by_index(self) -> None:
        with pytest.raises(NodeContractError, match=r"items\[1\]"):
            merge_results([{"id": "s0", "embedding": _vec()}, "nope"], [])


class TestTheNullHandlePath:
    def test_no_job_passes_the_skips_through(self) -> None:
        """The submit step embedded nothing because every utterance was overlapped. Not a
        failure — the audio simply had no clean single-speaker stretches."""
        data = {"skipped": [{"id": "s0", "reason": "fully overlapped"}], "job_id": None}
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=data))
        # No voiceprints means no artifact, not an empty one: an artifact whose
        # manifest declares zero items is a file nothing needs and a read nobody can
        # distinguish from a truncated one.
        assert out.data["embeddings_artifact"] is None
        assert out.data["num_unembeddable"] == 1
        ctx.models.get_job.assert_not_called()

    def test_resolve_job_id_accepts_both_shapes(self) -> None:
        assert resolve_job_id({"job_handle": {"job_id": "j"}}) == "j"
        assert resolve_job_id({"job_id": "j"}) == "j"
        assert resolve_job_id({"job_handle": {"jobId": "j"}}) == "j"
        assert resolve_job_id({}) is None


class TestWhatItRefuses:
    def test_a_failed_job(self) -> None:
        ctx = _ctx({"status": "failed", "error": "boom"})
        with pytest.raises(NodeContractError, match="'failed', not 'succeeded'"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_result_without_items(self) -> None:
        ctx = _ctx({"status": "succeeded", "result": {"task": "embedding"}})
        with pytest.raises(NodeContractError, match="without an items list"):
            _run(ctx, NodeInput(data=_data()))


class TestTheOutput:
    def test_it_reports_the_dimension_and_the_audio_uri(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["dimension"] == EXPECTED_DIMENSION
        assert out.data["audio_uri"] == "s3://b/a.wav"

    def test_vectors_are_floats(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        assert all(isinstance(x, float) for x in _voiceprints(ctx, out)[0]["embedding"])

    def test_retained_seconds_ride_along(self) -> None:
        """Useful when diffing a native run against m2cv6: it says how much of each
        sentence actually contributed to its voiceprint."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        assert _voiceprints(ctx, out)[0]["retained_sec"] == 4.0


class TestTimesReachTheClustering:
    def test_each_vector_carries_its_utterance_times(self) -> None:
        """`cluster-speakers` orders speaker labels by first utterance, and a voiceprint
        carries no time of its own."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        by_id = {e["id"]: e for e in _voiceprints(ctx, out)}
        assert (by_id["s0"]["start"], by_id["s0"]["end"]) == (0.0, 4.0)
        assert (by_id["s2"]["start"], by_id["s2"]["end"]) == (10.0, 14.0)

    def test_an_absent_time_is_omitted_not_defaulted_to_zero(self) -> None:
        """A defaulted 0.0 would make every utterance tie for 'first', and the label order
        would then depend on dict iteration — which is exactly the instability the ordering
        exists to prevent."""
        embedded, _ = merge_results([{"id": "s0", "embedding": _vec()}], [], times={})
        assert "start" not in embedded[0]

    def test_a_malformed_time_pair_is_ignored(self) -> None:
        embedded, _ = merge_results([{"id": "s0", "embedding": _vec()}], [], times={"s0": [1.0]})
        assert "start" not in embedded[0]


class TestTheVoiceprintsTravelAsAnArtifact:
    """The transport, not just the content.

    A 256-float vector serializes to ~1.3 KB and there is one per SENTENCE, so the size
    of this output is a property of the content and not of any configuration. Measured on
    the 65 s two-speaker validation clip the inline form was 83 KB — 1284 bytes per second
    of audio, which overflows a 256 KB Step Functions payload at about 200 SECONDS. That
    was the pipeline's real ceiling, well below any model's own duration limit.
    """

    def test_the_vectors_are_not_inline(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))

        assert "embeddings" not in out.data, (
            "the vectors must not ride the payload: at 1284 bytes per second of audio "
            "this output overflows a Step Functions payload at ~200 s"
        )

    def test_the_reference_is_a_real_readable_artifact(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))

        # Read through the real reader, which verifies the manifest's sha256 and the
        # per-part item counts — the only things that make the hand-off trustworthy.
        rows = list(read_artifact(ctx.s3.client, out.data["embeddings_artifact"]))
        assert [r["id"] for r in rows] == ["s0", "s2"]
        assert all(len(r["embedding"]) == EXPECTED_DIMENSION for r in rows)

    def test_the_counts_stay_inline_because_templates_read_them(self) -> None:
        """`num_embedded` and the unembeddable list are bounded and are read by
        templates and by the transcript step, so they are not worth a second S3 read."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["num_embedded"] == 2
        assert out.data["num_unembeddable"] == 1
        assert out.data["dimension"] == EXPECTED_DIMENSION
        assert out.data["audio_uri"] == "s3://b/a.wav"

    def test_the_output_surface_is_total_on_the_empty_path(self) -> None:
        """A consumer reading a key that exists on the success path and not here would
        get a KeyError only when there was nothing to embed — the hardest shape of bug
        to notice."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data(job_handle={}, skipped=[])))

        assert set(out.data) == {
            "embeddings_artifact",
            "unembeddable",
            "num_embedded",
            "num_unembeddable",
            "dimension",
            "audio_uri",
            "no_speech",
            "note",
        }
        assert out.data["embeddings_artifact"] is None


class TestNoVoiceToCluster:
    """Nothing could be embedded: there is no voice to cluster. Normal input, so the output
    says so and the pipeline ends the run empty instead of failing at the clustering."""

    def test_no_job_is_no_voice(self) -> None:
        out = _run(_ctx(), NodeInput(data={"skipped": [{"id": "s0", "reason": "short"}]}))
        assert out.data["no_speech"] is True
        assert "no voice to cluster" in out.data["note"]

    def test_a_job_that_embedded_nothing_is_no_voice(self) -> None:
        ctx = _ctx(
            {
                "status": "succeeded",
                "result": {
                    "task": "embedding",
                    "items": [
                        {"id": "s0", "embedding": None, "reason": "too short"},
                        {"id": "s2", "embedding": None, "reason": "too short"},
                    ],
                },
            }
        )
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["embeddings_artifact"] is None
        assert out.data["no_speech"] is True and out.data["note"]

    def test_voiceprints_are_not_no_voice(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["no_speech"] is False and out.data["note"] is None

    def test_a_failed_job_still_fails(self) -> None:
        with pytest.raises(NodeContractError, match="not 'succeeded'"):
            _run(_ctx({"status": "failed", "error": "model error"}), NodeInput(data=_data()))
