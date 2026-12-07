"""Unit tests for the cluster-speakers handler (1.0.1).

The clustering algorithm itself — k enumeration, the silhouette/CH blend, outlier
trimming, cluster dissolution — is pinned in ``test_clustering.py``. What is left
here is the envelope: turning an upstream payload into ``Turn`` objects, turning
node config into a ``ClusterConfig``, and shaping a result that the next two nodes
can actually consume.

The assertions worth having are about the cases where a plausible shortcut would
lose data or invent it: a turn with no voiceprint, a turn with a *broken*
voiceprint, and config arriving as strings from a Step Functions substitution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from clustering import ClusterConfig
from handler import _config_from, handler
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    instance_id: str = "n-cluster"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _vec(seed: float, width: int = 256) -> list[float]:
    """A unit-ish vector whose direction is set by ``seed``.

    Two turns sharing a seed are the same voice; different seeds are far apart in
    cosine distance, which is what the clustering actually keys on.
    """
    return [seed if i % 2 == 0 else 1.0 - seed for i in range(width)]


def _turn(turn_id: str, start: float, seed: float | None) -> dict[str, Any]:
    row: dict[str, Any] = {"id": turn_id, "start": start, "end": start + 2.0}
    if seed is not None:
        row["embedding"] = _vec(seed)
    return row


def _two_speakers() -> list[dict[str, Any]]:
    """Six turns alternating between two clearly distinct voices."""
    return [_turn(f"t{i}", float(i * 3), 0.9 if i % 2 == 0 else 0.1) for i in range(6)]


class TestTheCostIsReported:
    """Clustering is O(n^2.85) against a fixed 300 s budget, and past the cliff the node times
    out on every retry and the asset gets no diarization at all. Nothing downstream could tell
    a 95-minute programme that succeeded slowly from a 130-minute one that produced nothing, so
    the turn count and the elapsed time are published."""

    def test_it_reports_how_long_clustering_took_and_how_many_turns_voted(self) -> None:
        ctx = FakeCtx()
        _run(ctx, NodeInput(data={"embeddings": _two_speakers()}))
        extra = ctx.logger.info.call_args.kwargs["extra"]
        assert extra["clusterable"] == 6
        assert extra["utterances"] == 6
        assert isinstance(extra["elapsed_sec"], float)

    def test_a_small_run_does_not_warn(self) -> None:
        ctx = FakeCtx()
        _run(ctx, NodeInput(data={"embeddings": _two_speakers()}))
        assert ctx.logger.warning.call_args_list == []

    def test_the_slow_threshold_is_below_the_measured_cliff(self) -> None:
        """Pins the constant against the measurement that set it: n=800 is ~31 s on a developer
        machine, roughly a tenth of the 300 s budget before the Lambda's slower vCPU share. The
        cliff is around n=1100-1400, so the warning has to fire well before that to be useful."""
        assert h._SLOW_CLUSTERING_TURNS == 800

    def test_it_warns_rather_than_refusing_above_the_threshold(self) -> None:
        """Refusing would fail an asset that might have finished inside the budget. The point is
        that the approach to the cliff becomes visible, not that large assets are rejected."""
        ctx = FakeCtx()
        monkey = h._SLOW_CLUSTERING_TURNS
        try:
            h._SLOW_CLUSTERING_TURNS = 3
            out = _run(ctx, NodeInput(data={"embeddings": _two_speakers()}))
        finally:
            h._SLOW_CLUSTERING_TURNS = monkey
        assert out.data["num_global_speakers"] == 2
        warned = ctx.logger.warning.call_args.kwargs["extra"]
        assert warned["journal_event"] == "CLUSTERING_SLOW"
        assert warned["clusterable"] == 6


class TestTheShapeItReturns:
    def test_every_input_turn_comes_back_with_its_times(self) -> None:
        """The downstream merge onto sentences is a positional join, so a turn
        must not vanish from the list just because it was labelled or not."""
        out = _run(FakeCtx(), NodeInput(data={"embeddings": _two_speakers()}))
        assert [t["id"] for t in out.data["utterances"]] == [f"t{i}" for i in range(6)]
        assert all({"start", "end", "speaker_id"} <= set(t) for t in out.data["utterances"])

    def test_it_finds_the_two_speakers(self) -> None:
        out = _run(FakeCtx(), NodeInput(data={"embeddings": _two_speakers()}))
        assert out.data["num_global_speakers"] == 2
        assert len({t["speaker_id"] for t in out.data["utterances"]}) == 2

    def test_it_reports_the_clustering_provenance(self) -> None:
        """`build-diarization-output` copies these into the transcript document,
        where they are the quickest way to tell an enumerated run from a forced-k
        one when diffing against m2cv6."""
        out = _run(FakeCtx(), NodeInput(data={"embeddings": _two_speakers()}))
        clustering = out.data["clustering"]
        assert set(clustering) == {
            "method",
            "selection_reason",
            "k_selected",
            "outliers_removed",
            "single_speaker_detected",
            "unreliable",
            "scores",
            # HOW each label was reached. Published, not just logged: a transcript with
            # no unattributed sentences is not evidence of good clustering if most were
            # placed by temporal overlap rather than by their own voiceprint.
            "assigned_by_cluster",
            "assigned_soft_by_centroid",
            "assigned_outlier_by_centroid",
            "assigned_by_overlap",
            # How many turns clustered AWAY from every speaker that survived the floor.
            # These keep no label by design, and unlike the other tiers they are not
            # filled downstream — so the count is the only way to see them at all.
            "dissolved",
        }
        assert clustering["method"]

    def test_score_keys_are_strings(self) -> None:
        """A JSON object cannot carry integer keys, and Step Functions coerces
        them inconsistently — so they are stringified here, deliberately."""
        out = _run(FakeCtx(), NodeInput(data={"embeddings": _two_speakers()}))
        assert all(isinstance(k, str) for k in out.data["clustering"]["scores"])


class TestUtterancesWithoutAVoiceprint:
    def test_an_unembeddable_utterance_is_assigned_by_overlap(self) -> None:
        """m2cv6 gives every such turn a speaker, by diarization overlap.

        Inverted from asserting `speaker_id == ""`. An unembeddable turn takes no part
        in deciding the speaker set — so it stays in `unclusterable_ids` — but it is
        placed against the labelled turns rather than published with no speaker. That
        is the difference between m2cv6's zero unattributed sentences and ours.
        """
        rows = _two_speakers() + [_turn("t-short", 30.0, None)]
        out = _run(FakeCtx(), NodeInput(data={"embeddings": rows}))

        assert len(out.data["utterances"]) == 7
        by_id = {t["id"]: t for t in out.data["utterances"]}
        assert by_id["t-short"]["speaker_id"].startswith("SPEAKER_")
        assert out.data["unclusterable_ids"] == ["t-short"]

    def test_an_empty_embedding_list_counts_as_absent(self) -> None:
        rows = _two_speakers()
        rows[0]["embedding"] = []
        out = _run(FakeCtx(), NodeInput(data={"embeddings": rows}))
        assert out.data["unclusterable_ids"] == ["t0"]

    def test_a_malformed_embedding_is_refused_not_clustered(self) -> None:
        """Coercing junk to 0.0 would place the turn at the origin, where it has
        no cosine relationship to anything — a silent mis-attribution rather than
        a visible failure."""
        rows = _two_speakers()
        rows[2]["embedding"] = ["nope"] * 256
        with pytest.raises(NodeContractError, match=r"embeddings\[2\].*non-numeric"):
            _run(FakeCtx(), NodeInput(data={"embeddings": rows}))


class TestInputsItRefuses:
    def test_no_utterances_at_all(self) -> None:
        with pytest.raises(NodeContractError, match="no utterances"):
            _run(FakeCtx(), NodeInput(data={"embeddings": []}))

    def test_a_misconfigured_path_names_itself(self) -> None:
        ctx = FakeCtx(config={"utterancesPath": "voice.nope"})
        with pytest.raises(NodeContractError, match="voice.nope"):
            _run(ctx, NodeInput(data={"embeddings": _two_speakers()}))

    def test_an_utterance_missing_times_is_named_by_index(self) -> None:
        rows = _two_speakers()
        del rows[3]["end"]
        with pytest.raises(NodeContractError, match=r"embeddings\[3\]"):
            _run(FakeCtx(), NodeInput(data={"embeddings": rows}))


class TestConfigCoercion:
    def test_an_absent_config_is_the_m2cv6_runtime_default(self) -> None:
        """These are the values a real SUCCEEDED m2cv6 execution ran with. In
        particular min_cluster_size is 2, NOT pyannote's static 15, which would
        erase every secondary speaker in an interview."""
        cfg = _config_from({})
        assert cfg == ClusterConfig()
        assert cfg.min_cluster_size == 2
        assert cfg.min_turns_per_speaker == 3
        assert (cfg.sil_weight, cfg.ch_weight) == (0.6, 0.4)
        assert cfg.outlier_global_percentile == 97.0
        assert cfg.num_speakers is None

    def test_numbers_arriving_as_strings_are_coerced(self) -> None:
        """Step Functions substitutions produce strings; a silently ignored
        override is worse than a rejected one."""
        cfg = _config_from({"max_k": "8", "sil_weight": "0.5"})
        assert cfg.max_k == 8
        assert cfg.sil_weight == 0.5

    def test_a_non_numeric_override_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="max_k must be a number"):
            _config_from({"max_k": "eight"})

    def test_nulls_fall_back_to_the_default(self) -> None:
        """An unset field in the pipeline editor arrives as null, which must mean
        'default', not 'zero'."""
        assert _config_from({"max_k": None, "min_cluster_size": None}) == ClusterConfig()

    def test_a_forced_speaker_count_is_honoured(self) -> None:
        assert _config_from({"num_speakers": "3"}).num_speakers == 3

    def test_a_forced_count_below_one_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="at least 1"):
            _config_from({"num_speakers": 0})

    def test_forcing_the_count_reaches_the_algorithm(self) -> None:
        ctx = FakeCtx(config={"num_speakers": 2, "min_turns_per_speaker": 1})
        out = _run(ctx, NodeInput(data={"embeddings": _two_speakers()}))
        assert out.data["num_global_speakers"] == 2
        # m2cv6's literal for a user override; `maxclust` IS the forced k.
        assert out.data["clustering"]["method"] == "ahc(maxclust=2,user_override)"


class TestTheUnitIsTheSentence:
    def test_it_reads_voice_embeds_output_key_by_default(self) -> None:
        """`voice-embed` emits `embeddings`; requiring config to point at it would make a
        correctly wired pipeline fail on a default."""
        out = _run(FakeCtx(), NodeInput(data={"embeddings": _two_speakers()}))
        assert out.data["num_global_speakers"] == 2

    def test_turnsPath_still_works_as_an_alias(self) -> None:
        """The node shipped with `turnsPath` before the unit was corrected to the sentence.
        Accepting it avoids breaking a pipeline authored against the old name."""
        ctx = FakeCtx(config={"turnsPath": "rows"})
        out = _run(ctx, NodeInput(data={"rows": _two_speakers()}))
        assert out.data["num_global_speakers"] == 2

    def test_times_are_required_not_defaulted(self) -> None:
        """Speaker labels are ordered by FIRST UTTERANCE so SPEAKER_00 is stable across
        runs — collect-entities keys personas on {assetId}:{speaker_id}, and a label that
        moved would mint a second persona for the same voice. Defaulting a missing time to
        0.0 would make every utterance tie for first and the order would fall back to dict
        iteration."""
        rows = _two_speakers()
        del rows[2]["start"]
        with pytest.raises(NodeContractError, match="ordered by first utterance"):
            _run(FakeCtx(), NodeInput(data={"embeddings": rows}))

    def test_labels_are_ordered_by_first_utterance(self) -> None:
        """The property the times exist for: the speaker heard first is SPEAKER_00."""
        rows = _two_speakers()
        out = _run(
            FakeCtx(config={"min_turns_per_speaker": 1}),
            NodeInput(data={"embeddings": rows}),
        )
        by_id = {u["id"]: u for u in out.data["utterances"]}
        assert by_id["t0"]["speaker_id"] == "SPEAKER_00"

    def test_it_prefers_id_over_turn_id(self) -> None:
        """`voice-embed` emits `id`. A row carrying both is an older payload, and the new
        name wins so the join onto sentences is on the sentence's own id."""
        rows = [{**row, "turn_id": f"legacy-{i}"} for i, row in enumerate(_two_speakers())]
        out = _run(FakeCtx(), NodeInput(data={"embeddings": rows}))
        assert [u["id"] for u in out.data["utterances"]] == [f"t{i}" for i in range(6)]

    def test_min_turns_per_speaker_keeps_m2cv6s_name(self) -> None:
        """It means a minimum number of SENTENCES per speaker. Renaming it would break
        parity diffing against m2cv6's recorded clu_cfg."""
        assert _config_from({"min_turns_per_speaker": 3}).min_turns_per_speaker == 3


class _ArtifactBytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class ArtifactS3Client:
    """Stores real gzipped-JSONL bytes so ``read_artifact`` verifies them for real.

    Stubbing the reader would leave the manifest's sha256 and per-part item counts
    unchecked, and those are the only things that make an artifact hand-off trustworthy.
    """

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


def _stage_voiceprints(helpers: ArtifactS3Helpers, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Write a REAL artifact into the fake S3 and return its reference payload."""
    from node_middleware.artifact_io import write_artifact

    return write_artifact(
        helpers.client,
        bucket="mlake-dev-pipeline-data",
        tenant_id="t-1",
        run_id="upstream-run",
        stage="voiceprints",
        items=rows,
        producer={"node_id": "voice-embed"},
    ).to_payload()


class TestTheVoiceprintsArriveAsAnArtifact:
    """`voice-embed` writes its voiceprints to S3 rather than into the payload.

    One 256-float vector per sentence is ~1.3 KB and the count follows the CONTENT, so
    the inline form was 1284 bytes per second of audio — measured on a 65 s clip — which
    overflows a 256 KB Step Functions payload at about 200 SECONDS. That was the
    pipeline's real ceiling on asset length, well below any model's own duration limit.
    """

    @staticmethod
    def _rows() -> list[dict[str, Any]]:
        """Six sentences alternating between two well-separated voices."""
        return [_turn(f"s{i}", float(i * 4), 0.9 if i % 2 == 0 else 0.1) for i in range(6)]

    def test_it_reads_the_artifact(self) -> None:
        helpers = ArtifactS3Helpers()
        reference = _stage_voiceprints(helpers, self._rows())
        ctx = FakeCtx(config={"utterancesArtifact": reference})
        ctx.s3 = helpers

        out = _run(ctx, NodeInput(data={}))

        assert len(out.data["utterances"]) == 6
        assert out.data["num_global_speakers"] == 2

    def test_the_artifact_wins_over_a_path(self) -> None:
        """Config is the explicit instruction; a stale inline copy must not shadow it."""
        helpers = ArtifactS3Helpers()
        reference = _stage_voiceprints(helpers, self._rows())
        ctx = FakeCtx(config={"utterancesArtifact": reference, "utterancesPath": "embeddings"})
        ctx.s3 = helpers

        out = _run(ctx, NodeInput(data={"embeddings": [_turn("stale", 0.0, 0.5)]}))

        assert {u["id"] for u in out.data["utterances"]} == {f"s{i}" for i in range(6)}

    def test_an_unresolved_reference_is_refused(self) -> None:
        """Falling back to the path would report 'no utterances' and blame the producer
        for sending nothing, which points at the wrong node entirely."""
        ctx = FakeCtx(config={"utterancesArtifact": "{{nodes.embed.output.embeddings_artifact}}"})
        ctx.s3 = ArtifactS3Helpers()

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))

    def test_the_inline_path_still_works(self) -> None:
        """Additive: a producer that still sends voiceprints inline is undisturbed."""
        ctx = FakeCtx(config={"utterancesPath": "embeddings"})

        out = _run(ctx, NodeInput(data={"embeddings": self._rows()}))

        assert len(out.data["utterances"]) == 6
