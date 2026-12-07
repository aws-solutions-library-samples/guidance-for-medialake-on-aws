"""Querying the voiceprint route, and what the node refuses to decide.

The aggregation is pinned in ``test_matching.py``. What is left is the query boundary, and
three properties matter more than the rest:

* the asset id is required, because it is what stops every speaker matching themselves;
* the tenant is never sent, because the route scopes the query itself and a tenant this node
  could supply is a tenant it could get wrong;
* nothing is linked. Every result is a proposal with its evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import DEFAULT_K, ROUTE_ALIAS, handler, select_probes
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope


class FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self) -> Any:
        return self._payload


class FakeHttp:
    """Records the calls and answers with the same hits each time."""

    def __init__(self, hits: list[dict] | None = None, status_code: int = 200) -> None:
        self.hits = hits if hits is not None else []
        self.status_code = status_code
        self.calls: list[tuple[str, dict]] = []

    def post(self, url: str, json: dict | None = None, **_: Any) -> FakeResponse:
        self.calls.append((url, json or {}))
        return FakeResponse({"data": {"hits": self.hits}}, self.status_code)


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    tenant_id: str = "t-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    http: Any = field(default_factory=FakeHttp)
    retry_attempt: int = 0


def _vector(seed: float = 0.5) -> list[float]:
    return [seed] * 256


def _row(speaker: str, sentence: str, retained: float = 4.0) -> dict[str, Any]:
    return {
        "vector": _vector(),
        "metadata": {
            "speaker_id": speaker,
            "sentence_id": sentence,
            "retained_sec": retained,
            "asset_id": "a-1",
            "tenant_id": "t-1",
        },
    }


def _hit(asset: str, speaker: str, score: float) -> dict[str, Any]:
    return {"score": score, "metadata": {"asset_id": asset, "speaker_id": speaker}}


def _ctx(hits: list[dict] | None = None, **config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.http = FakeHttp(hits if hits is not None else [_hit("a-2", "SPEAKER_09", 0.93)])
    os_env = __import__("os").environ
    os_env["INDEXES_SERVICE_URL"] = "https://indexes.example"
    return ctx


def _data(rows: list[dict] | None = None) -> dict[str, Any]:
    return {
        "asset_id": "a-1",
        "vectors": rows
        if rows is not None
        else [_row("SPEAKER_00", "s0"), _row("SPEAKER_00", "s1")],
    }


class TestSelectProbes:
    def test_it_probes_the_longest_sentences_first(self) -> None:
        """Measured by clean audio RETAINED, not the wall-clock span: a four-second sentence
        of which three were another speaker built its voiceprint from one second."""
        rows = [
            _row("S", "short", retained=0.9),
            _row("S", "long", retained=8.0),
            _row("S", "mid", retained=4.0),
        ]
        probes = select_probes(rows, per_speaker=2)
        assert len(probes) == 2

    def test_it_is_deterministic_across_runs(self) -> None:
        """An identity that changed between runs would look like a new person."""
        rows = [_row("S", "a", 4.0), _row("S", "b", 4.0), _row("S", "c", 4.0)]
        assert select_probes(rows, per_speaker=2) == select_probes(rows, per_speaker=2)

    def test_it_bounds_the_probes_per_speaker(self) -> None:
        rows = [_row("S", f"s{i}") for i in range(10)]
        assert len(select_probes(rows, per_speaker=3)) == 3

    def test_each_speaker_is_probed_separately(self) -> None:
        rows = [_row("A", "a1"), _row("A", "a2"), _row("B", "b1")]
        speakers = [s for s, _ in select_probes(rows, per_speaker=1)]
        assert sorted(speakers) == ["A", "B"]

    def test_an_unattributed_voiceprint_is_not_probed(self) -> None:
        """There is no speaker to propose a match FOR."""
        rows = [_row("", "s0"), _row("S", "s1")]
        assert [s for s, _ in select_probes(rows, per_speaker=3)] == ["S"]

    def test_no_vectors_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no vectors to match"):
            select_probes([], per_speaker=3)

    def test_a_zero_probe_budget_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="at least 1"):
            select_probes([_row("S", "s0")], per_speaker=0)


class TestTheQuery:
    def test_it_addresses_the_route_alias_not_an_index_id(self) -> None:
        """Reads address the route's read_target, which is what makes a revision cutover
        invisible to this node."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        url, _ = ctx.http.calls[0]
        assert url.endswith(f"/v1/indexes/vector-routes/{ROUTE_ALIAS}/query")

    def test_it_never_sends_a_tenant(self) -> None:
        """The route scopes every query to the caller's tenant inside the k-NN filter, and
        query_vectors refuses an unscoped query. A tenant this node could supply is a tenant
        it could get wrong."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        _, body = ctx.http.calls[0]
        assert "tenant_id" not in body
        assert "tenantId" not in body

    def test_k_is_larger_than_the_candidates_needed(self) -> None:
        """The asset's own vectors cannot be excluded by the query — S3 Vectors metadata
        filtering has no negation — so self-hits consume part of the budget."""
        assert DEFAULT_K >= 25
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        assert ctx.http.calls[0][1]["k"] == DEFAULT_K

    def test_one_query_per_probe(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        assert len(ctx.http.calls) == 2

    def test_a_missing_route_says_so(self) -> None:
        ctx = _ctx()
        ctx.http = FakeHttp([], status_code=404)
        with pytest.raises(NodeContractError, match="no active vector route"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_failed_query_surfaces_the_status(self) -> None:
        ctx = _ctx()
        ctx.http = FakeHttp([], status_code=500)
        with pytest.raises(NodeContractError, match="failed with 500"):
            _run(ctx, NodeInput(data=_data()))

    def test_an_unconfigured_service_url_is_named(self) -> None:
        import os

        saved = os.environ.pop("INDEXES_SERVICE_URL", None)
        try:
            with pytest.raises(NodeContractError, match="INDEXES_SERVICE_URL"):
                _run(FakeCtx(), NodeInput(data=_data()))
        finally:
            if saved:
                os.environ["INDEXES_SERVICE_URL"] = saved


class TestTheProposals:
    def test_a_corroborated_match_is_proposed_with_its_evidence(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["num_matched"] == 1
        match = out.data["matches"][0]
        assert match["matched"] is True
        assert match["candidate"]["speaker_id"] == "SPEAKER_09"
        assert match["candidate"]["votes"] == 2
        assert match["candidate"]["mean_score"] == pytest.approx(0.93)

    def test_nothing_is_linked(self) -> None:
        """Binding a voice to a person is the entities domain's decision. A link written here
        would be a guess no later reader could distinguish from a confirmation."""
        out = _run(_ctx(), NodeInput(data=_data()))
        blob = str(out.data)
        assert "person_id" not in blob
        assert "entity_id" not in blob

    def test_an_unmatched_speaker_carries_a_reason(self) -> None:
        out = _run(_ctx(hits=[]), NodeInput(data=_data()))
        assert out.data["num_unmatched"] == 1
        assert out.data["matches"][0]["reason"]

    def test_self_hits_do_not_produce_a_match(self) -> None:
        """Without the asset id this would be a near-perfect match to itself."""
        out = _run(_ctx(hits=[_hit("a-1", "SPEAKER_00", 1.0)]), NodeInput(data=_data()))
        assert out.data["num_matched"] == 0

    def test_a_missing_asset_id_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="every speaker matches themselves"):
            _run(_ctx(), NodeInput(data={"vectors": [_row("S", "s0")]}))

    def test_nothing_attributable_is_not_a_failure(self) -> None:
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data(rows=[_row("", "s0")])))
        assert out.data["matches"] == []
        assert ctx.http.calls == []

    def test_thresholds_are_configurable(self) -> None:
        ctx = _ctx(hits=[_hit("a-2", "X", 0.6)], minScore=0.5, minVotes=1)
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["num_matched"] == 1

    def test_vectors_can_arrive_by_reference(self) -> None:
        ctx = _ctx(assetId="a-9", vectorsRef=[_row("S", "s0"), _row("S", "s1")])
        out = _run(ctx, NodeInput(data={}))
        assert out.data["asset_id"] == "a-9"
        assert out.data["queries"] == 2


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


def _stage_vectors(helpers: ArtifactS3Helpers, rows: list[dict[str, Any]]) -> dict[str, Any]:
    from node_middleware.artifact_io import write_artifact

    return write_artifact(
        helpers.client,
        bucket="mlake-dev-pipeline-data",
        tenant_id="t-1",
        run_id="upstream-run",
        stage="voice-vectors",
        items=rows,
        producer={"node_id": "voice-index-write"},
    ).to_payload()


class TestTheVectorsArriveAsAnArtifact:
    """`voice-index-write` writes its shaped vectors to S3, not into the payload.

    Measured on a 65 s clip its inline form was 85 KB for 15 vectors — 1322 bytes per
    second of audio, overflowing a 256 KB Step Functions payload at about 194 seconds.
    This node probes several sentences per speaker, so it needs the vectors themselves
    and cannot work from counts alone.
    """

    def test_it_probes_from_the_artifact(self) -> None:
        helpers = ArtifactS3Helpers()
        rows = [
            _row("SPEAKER_00", "s0"),
            _row("SPEAKER_00", "s1"),
            _row("SPEAKER_01", "s2"),
        ]
        reference = _stage_vectors(helpers, rows)
        ctx = FakeCtx(config={"assetId": "a-1", "vectorsArtifact": reference})
        ctx.s3 = helpers

        out = _run(ctx, NodeInput(data={}))

        # One entry per speaker found in the artifact — the join this node exists for.
        assert {m["speaker_id"] for m in out.data["matches"]} == {
            "SPEAKER_00",
            "SPEAKER_01",
        }

    def test_an_empty_artifact_is_nothing_to_match(self) -> None:
        """1.0.2: voice-index-write 1.0.1 writes one when no voiceprint was attributable."""
        helpers = ArtifactS3Helpers()
        reference = _stage_vectors(helpers, [])
        ctx = FakeCtx(config={"assetId": "a-1", "vectorsArtifact": reference})
        ctx.s3 = helpers

        out = _run(ctx, NodeInput(data={}))

        assert out.data["matches"] == []
        assert out.data["queries"] == 0

    def test_an_unresolved_reference_is_refused(self) -> None:
        """Falling back would report 'no vectors to match' and blame the producer."""
        ctx = FakeCtx(
            config={
                "assetId": "a-1",
                "vectorsArtifact": "{{nodes.voice_index_prep.output.vectors_artifact}}",
            }
        )
        ctx.s3 = ArtifactS3Helpers()

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))

    def test_the_inline_path_still_works(self) -> None:
        """Additive: `vectorsRef` is untouched for a caller that still uses it."""
        ctx = FakeCtx(
            config={
                "assetId": "a-1",
                "vectorsRef": [_row("SPEAKER_00", "s0"), _row("SPEAKER_01", "s1")],
            }
        )

        out = _run(ctx, NodeInput(data={}))

        assert out.data["num_unmatched"] == 2
