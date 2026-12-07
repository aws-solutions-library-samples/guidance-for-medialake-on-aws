"""Shaping voiceprints for the voice index.

The assertions that carry weight are the ones about what becomes DURABLE, because this is
the last point before the vectors are written and every mistake here is undetectable
afterwards:

* the tenant, because vec-s3-0010 has no alias concept and an untenanted vector is one no
  filtered query can ever exclude — with no backfill that fixes it;
* the ``speaker`` family tag, because a voiceprint routed into the audio CONTENT space
  matches on what was said rather than who said it, and returns confident nonsense;
* the 256 width, because the index is sized for it;
* the join being by id, because a positional one mis-attributes every vector after the
  first gap and gaps are normal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import (
    EMBEDDING_OPTION,
    EMBEDDING_SCOPE,
    EXPECTED_DIMENSION,
    build_vectors,
    handler,
)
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
    tenant_id: str = "t-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    node_id: str = "voice-index-write"
    node_run_id: str = "nr-1"
    version: str = "1.0.0"
    data_bucket: str = "mlake-dev-pipeline-data"
    s3: Any = field(default_factory=lambda: FakeS3Helpers(client=FakeS3Client()))


def _vectors(ctx: Any, out: Any) -> list[dict[str, Any]]:
    """The shaped vectors the node wrote, read back through the real reader."""
    reference = out.data["vectors_artifact"]
    assert reference is not None, "no artifact was written"
    return list(read_artifact(ctx.s3.client, reference))


def _embeddings(n: int = 3) -> list[dict[str, Any]]:
    return [
        {
            "id": f"s{i}",
            "embedding": _vec(0.1 * i),
            "start": float(i * 5),
            "end": float(i * 5 + 4),
            "retained_sec": 4.0,
        }
        for i in range(n)
    ]


def _labels(*ids: str) -> list[dict[str, Any]]:
    return [{"id": i, "speaker_id": f"SPEAKER_0{n}"} for n, i in enumerate(ids)]


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "asset_id": "a-1",
        "embeddings": _embeddings(),
        "utterances": _labels("s0", "s1", "s2"),
    }
    data.update(overrides)
    return data


class TestTheTenantIsMandatory:
    def test_a_missing_tenant_is_fatal(self) -> None:
        """No default and no fallback. vec-s3-0010 is an S3 Vectors target with no alias
        concept, so per-tenant reads are a query-side metadata filter — an untenanted
        vector is permanently unfilterable and no backfill fixes it."""
        with pytest.raises(NodeContractError, match="no backfill"):
            build_vectors(_embeddings(1), _labels("s0"), tenant_id="", asset_id="a-1")

    def test_it_comes_from_the_context_not_config(self) -> None:
        """A tenant supplied as a pipeline value could be edited to write into another
        tenant's vectors."""
        ctx = FakeCtx(tenant_id="t-real", config={"tenant_id": "t-attacker"})
        out = _run(ctx, NodeInput(data=_data()))
        assert {v["metadata"]["tenant_id"] for v in _vectors(ctx, out)} == {"t-real"}

    def test_every_vector_carries_it(self) -> None:
        vectors, _ = build_vectors(
            _embeddings(3), _labels("s0", "s1", "s2"), tenant_id="t-9", asset_id="a-1"
        )
        assert all(v["metadata"]["tenant_id"] == "t-9" for v in vectors)


class TestTheRoutingTag:
    def test_it_is_speaker_not_audio(self) -> None:
        """`audio` is the CONTENT space. A voiceprint there matches on what was said
        rather than who said it, and returns confident nonsense rather than a poor
        result."""
        assert EMBEDDING_OPTION == "speaker"
        vectors, _ = build_vectors(_embeddings(1), _labels("s0"), tenant_id="t-1", asset_id="a-1")
        assert vectors[0]["metadata"]["embeddingOption"] == "speaker"

    def test_the_scope_is_a_clip(self) -> None:
        """One vector per sentence, so nothing here is a whole-asset embedding."""
        assert EMBEDDING_SCOPE == "clip"
        vectors, _ = build_vectors(_embeddings(1), _labels("s0"), tenant_id="t-1", asset_id="a-1")
        assert vectors[0]["metadata"]["scope"] == "clip"

    def test_the_family_is_declared_on_the_output(self) -> None:
        """`store-embeddings` treats an untagged vector as a collision only when more than
        one family was requested, so naming the single family keeps its refusals quiet."""
        out = _run(FakeCtx(), NodeInput(data=_data()))
        assert out.data["embedding_options"] == ["speaker"]
        assert out.data["embedding_scopes"] == ["clip"]


class TestTheWidthIsChecked:
    def test_it_is_wespeakers(self) -> None:
        assert EXPECTED_DIMENSION == 256

    def test_a_wrong_width_is_refused(self) -> None:
        """Last point before the vectors become durable; the index is sized for 256."""
        rows = _embeddings(1)
        rows[0]["embedding"] = [0.1, 0.2]
        with pytest.raises(NodeContractError, match="expected 256"):
            build_vectors(rows, _labels("s0"), tenant_id="t-1", asset_id="a-1")


class TestTheLabelJoin:
    def test_labels_are_joined_by_id(self) -> None:
        vectors, _ = build_vectors(
            _embeddings(3),
            [{"id": "s2", "speaker_id": "SPEAKER_07"}],
            tenant_id="t-1",
            asset_id="a-1",
            require_label=False,
        )
        by_sentence = {v["metadata"]["sentence_id"]: v["metadata"]["speaker_id"] for v in vectors}
        assert by_sentence == {"s0": "", "s1": "", "s2": "SPEAKER_07"}

    def test_it_is_not_positional(self) -> None:
        """A positional join looks right whenever nothing was skipped and mis-attributes
        every vector after the first gap. Gaps are normal here."""
        vectors, _ = build_vectors(
            _embeddings(3),
            [{"id": "s2", "speaker_id": "SPEAKER_07"}],
            tenant_id="t-1",
            asset_id="a-1",
            require_label=False,
        )
        assert vectors[0]["metadata"]["speaker_id"] == ""

    def test_it_accepts_the_legacy_turn_id_key(self) -> None:
        vectors, _ = build_vectors(
            _embeddings(1),
            [{"turn_id": "s0", "speaker_id": "SPEAKER_00"}],
            tenant_id="t-1",
            asset_id="a-1",
        )
        assert vectors[0]["metadata"]["speaker_id"] == "SPEAKER_00"

    def test_malformed_label_rows_are_skipped_not_fatal(self) -> None:
        vectors, _ = build_vectors(
            _embeddings(1),
            ["nope", None, {"id": "s0", "speaker_id": "SPEAKER_00"}],
            tenant_id="t-1",
            asset_id="a-1",
        )
        assert vectors[0]["metadata"]["speaker_id"] == "SPEAKER_00"


class TestWhatItSkips:
    def test_an_unlabelled_voiceprint_is_skipped_and_reported(self) -> None:
        """Not wrong, unattributable. Writing it would put a row in the index that no
        speaker_id query can find and no later run can distinguish from a labelled one it
        failed to match."""
        vectors, skipped = build_vectors(
            _embeddings(2), _labels("s0"), tenant_id="t-1", asset_id="a-1"
        )
        assert [v["metadata"]["sentence_id"] for v in vectors] == ["s0"]
        assert skipped[0]["id"] == "s1"
        assert "unattributable" in skipped[0]["reason"]

    def test_the_requirement_can_be_relaxed_deliberately(self) -> None:
        vectors, skipped = build_vectors(
            _embeddings(2),
            _labels("s0"),
            tenant_id="t-1",
            asset_id="a-1",
            require_label=False,
        )
        assert len(vectors) == 2
        assert skipped == []

    def test_a_row_without_a_voiceprint_is_skipped(self) -> None:
        """voice-embed reports these in `unembeddable`; a caller passing the whole list
        rather than the embedded subset should not be punished for it."""
        rows = _embeddings(2)
        rows[1]["embedding"] = None
        vectors, skipped = build_vectors(rows, _labels("s0", "s1"), tenant_id="t-1", asset_id="a-1")
        assert len(vectors) == 1
        assert skipped[0]["reason"] == "no voiceprint"

    def test_no_voiceprints_at_all_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no voiceprints"):
            build_vectors([], [], tenant_id="t-1", asset_id="a-1")


class TestPersonIdIsNotInvented:
    def test_no_person_id_is_written(self) -> None:
        """Binding a voice to an identity is the entities domain's decision. A provisional
        link written here would be indistinguishable from a confirmed one."""
        vectors, _ = build_vectors(_embeddings(1), _labels("s0"), tenant_id="t-1", asset_id="a-1")
        assert "person_id" not in vectors[0]["metadata"]

    def test_what_a_later_match_needs_is_present(self) -> None:
        vectors, _ = build_vectors(_embeddings(1), _labels("s0"), tenant_id="t-1", asset_id="a-1")
        md = vectors[0]["metadata"]
        assert md["speaker_id"] and md["asset_id"] and md["tenant_id"]


class TestTheEnvelope:
    def test_times_are_milliseconds(self) -> None:
        """store-embeddings builds the vector key's `#seg:` axis from these, so one
        sentence occupies one stable row."""
        vectors, _ = build_vectors(_embeddings(1), _labels("s0"), tenant_id="t-1", asset_id="a-1")
        assert (vectors[0]["metadata"]["startMs"], vectors[0]["metadata"]["endMs"]) == (0, 4000)

    def test_it_names_the_model_that_produced_them(self) -> None:
        out = _run(FakeCtx(), NodeInput(data=_data()))
        assert out.data["model"]["modelId"] == "wespeaker-voxceleb-resnet34-lm-onnx"

    def test_the_modality_is_audio(self) -> None:
        """The index is `vidx-AUDIO-speaker-segment`: audio modality, speaker
        representation. Those are different axes."""
        out = _run(FakeCtx(), NodeInput(data=_data()))
        assert out.data["modality"] == "audio"

    def test_a_missing_asset_id_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no assetId"):
            _run(FakeCtx(), NodeInput(data=_data(asset_id="")))

    def test_inputs_can_arrive_by_reference(self) -> None:
        """The vectors and the labels come from two different upstreams, so at least one
        arrives as a whole-value reference."""
        ctx = FakeCtx(
            config={
                "assetId": "a-2",
                "embeddingsRef": _embeddings(2),
                "labelsRef": _labels("s0", "s1"),
            }
        )
        out = _run(ctx, NodeInput(data={}))
        assert out.data["num_vectors"] == 2
        assert out.data["asset_id"] == "a-2"


class TestBothEndsTravelAsArtifacts:
    """Neither the voiceprints in nor the vectors out can ride a Step Functions payload.

    Measured on the 65 s two-speaker validation clip: this node's inline output was 85 KB
    for 15 vectors — 1322 bytes per second of audio, which overflows a 256 KB payload at
    about 194 SECONDS. `voice-embed`'s input side is the same order. That, not any model's
    duration limit, was the ceiling on how long an asset the pipeline could process.
    """

    @staticmethod
    def _written_artifact(ctx: Any, rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Put a real artifact in the fake S3 for the node to read back."""
        from node_middleware.artifact_io import write_artifact

        return write_artifact(
            ctx.s3.client,
            bucket=ctx.data_bucket,
            tenant_id=ctx.tenant_id,
            run_id="upstream-run",
            stage="voiceprints",
            items=rows,
            producer={"node_id": "voice-embed"},
        ).to_payload()

    def test_the_vectors_are_not_inline(self) -> None:
        ctx = FakeCtx()
        out = _run(ctx, NodeInput(data=_data()))

        assert "vectors" not in out.data, (
            "the vectors must not ride the payload: at 1322 bytes per second of audio "
            "this output overflows a Step Functions payload at ~194 s"
        )

    def test_the_reference_is_what_store_embeddings_already_reads(self) -> None:
        """`vectors_artifact` is `store-embeddings`' canonical spelling — its
        `_artifact_reference` looked for exactly this key before this node existed."""
        ctx = FakeCtx()
        out = _run(ctx, NodeInput(data=_data()))

        rows = _vectors(ctx, out)
        assert len(rows) == 3
        assert all("vector" in r and "metadata" in r for r in rows)
        assert all("key" not in r for r in rows), (
            "still keyless: store-embeddings owns key construction, and a copy of "
            "vector_key here would be the third"
        )

    def test_the_voiceprints_can_arrive_as_an_artifact(self) -> None:
        ctx = FakeCtx()
        reference = self._written_artifact(ctx, _embeddings(3))
        ctx.config = {
            "assetId": "a-1",
            "embeddingsArtifact": reference,
            "labelsRef": _labels("s0", "s1", "s2"),
        }

        out = _run(ctx, NodeInput(data={}))

        assert out.data["num_vectors"] == 3
        # `_labels` numbers one speaker per id, so three ids means three speakers.
        assert {v["metadata"]["speaker_id"] for v in _vectors(ctx, out)} == {
            "SPEAKER_00",
            "SPEAKER_01",
            "SPEAKER_02",
        }

    def test_an_unresolved_voiceprint_reference_is_refused(self) -> None:
        """Falling back would report 'no voiceprints' and blame voice-embed for sending
        nothing, which points at the wrong node entirely."""
        ctx = FakeCtx(
            config={
                "assetId": "a-1",
                "embeddingsArtifact": "{{nodes.embed.output.embeddings_artifact}}",
            }
        )

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))

    def test_no_vectors_writes_an_empty_artifact(self) -> None:
        """1.0.1: ``None`` here failed every consumer before it ran (an unresolved reference).

        An empty artifact is distinguishable from a truncated one: its manifest declares
        ``total_items: 0`` and the reader checks the total.
        """
        ctx = FakeCtx(config={"assetId": "a-1", "requireSpeakerLabel": True})
        # Every voiceprint unlabelled, so all are skipped as unattributable.
        out = _run(
            ctx,
            NodeInput(data={"embeddings": _embeddings(2), "utterances": [], "asset_id": "a-1"}),
        )

        assert out.data["num_vectors"] == 0
        assert out.data["num_skipped"] == 2
        assert out.data["vectors_artifact"]["artifact"]["total_items"] == 0
        assert _vectors(ctx, out) == []
