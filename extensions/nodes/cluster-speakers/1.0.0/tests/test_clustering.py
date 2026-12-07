"""Tests for global speaker clustering.

Written against the BEHAVIOUR m2cv6's runtime config specifies, not against the
implementation: each row names the decision it pins and what breaking it would do to
a transcript. Synthetic embeddings are used deliberately — the point is to control
the geometry exactly, which real voiceprints cannot.
"""

from __future__ import annotations

import math
import re

import pytest
from clustering import (
    QUALITY_HIGH,
    QUALITY_LOW,
    ClusterConfig,
    Turn,
    cluster_speakers,
)


def _vec(*components: float, width: int = 8) -> list[float]:
    """A unit-ish vector padded to a fixed width."""
    v = list(components) + [0.0] * (width - len(components))
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def _turns(spec: list[tuple[str, float, list[float] | None]]) -> list[Turn]:
    return [
        Turn(turn_id=tid, start=start, end=start + 2.0, embedding=emb) for tid, start, emb in spec
    ]


# Three well-separated directions = three unmistakable speakers.
A, B, C = _vec(1, 0, 0), _vec(0, 1, 0), _vec(0, 0, 1)


def _near(v: list[float], jitter: float, seed: float) -> list[float]:
    """A vector close to ``v`` — same speaker, different utterance."""
    return [x + jitter * math.sin(seed + i) for i, x in enumerate(v)]


class TestItFindsTheObviousSpeakerCount:
    def test_three_separated_voices_yield_three_speakers(self) -> None:
        """The base case the whole node exists for. If this over- or under-splits,
        every downstream participant count is wrong."""
        turns = _turns(
            [
                (f"t{i}", float(i), _near(v, 0.02, i))
                for i, v in enumerate([A, A, A, B, B, B, C, C, C])
            ]
        )
        r = cluster_speakers(turns)
        assert r.num_speakers == 3
        assert r.method.startswith("ahc(k_enum")
        # Same-voice turns share a label; different-voice turns do not.
        labels = [r.labels[f"t{i}"] for i in range(9)]
        assert labels[0] == labels[1] == labels[2]
        assert labels[3] == labels[4] == labels[5]
        assert labels[6] == labels[7] == labels[8]
        assert len({labels[0], labels[3], labels[6]}) == 3

    def test_speaker_numbering_follows_first_utterance(self) -> None:
        """SPEAKER_00 is whoever spoke FIRST, deterministically.

        Arbitrary label order would make two runs of the same asset disagree, and
        `collect-entities` keys participants on `{assetId}:{speaker_id}` — so an
        unstable label silently creates a second persona for one person.
        """
        turns = _turns(
            [
                ("late", 100.0, _near(B, 0.01, 1)),
                ("early", 1.0, _near(A, 0.01, 2)),
                ("late2", 101.0, _near(B, 0.01, 3)),
                ("early2", 2.0, _near(A, 0.01, 4)),
                ("late3", 102.0, _near(B, 0.01, 5)),
                ("early3", 3.0, _near(A, 0.01, 6)),
            ]
        )
        r = cluster_speakers(turns)
        assert r.num_speakers == 2
        assert r.labels["early"] == "SPEAKER_00"
        assert r.labels["late"] == "SPEAKER_01"


class TestTheSingleSpeakerShortCircuit:
    def test_a_monologue_is_one_speaker_not_an_enumerated_two(self) -> None:
        """`single_speaker_threshold` fires BEFORE enumeration.

        Scoring will always "find" a best k >= 2 because it only ever compares
        2..max_k — on a monologue that is structure that is not there, and it would
        split one presenter into two personas.
        """
        turns = _turns([(f"t{i}", float(i), _near(A, 0.005, i)) for i in range(8)])
        r = cluster_speakers(turns)
        assert r.single_speaker_detected is True
        assert r.num_speakers == 1
        assert r.method == "single_speaker(auto)"
        assert set(r.labels.values()) == {"SPEAKER_00"}

    def test_the_threshold_is_configurable_and_respected(self) -> None:
        """Set it to 0 and the short circuit can never fire, so the same monologue
        goes down the enumeration path. This pins that the short circuit is the
        threshold's doing and not an accident of the data."""
        turns = _turns([(f"t{i}", float(i), _near(A, 0.005, i)) for i in range(8)])
        r = cluster_speakers(turns, ClusterConfig(single_speaker_threshold=0.0))
        assert r.single_speaker_detected is False
        assert r.method.startswith("ahc(")

    def test_one_turn_is_one_speaker(self) -> None:
        turns = _turns([("only", 0.0, A)])
        r = cluster_speakers(turns)
        assert r.num_speakers == 1
        assert r.method == "single(n=1)"


class TestTurnsWithNoEmbedding:
    def test_they_are_assigned_by_overlap_rather_than_left_unlabelled(self) -> None:
        """A turn too short to embed still gets a speaker, from DIARIZATION OVERLAP.

        This assertion was inverted. It used to require `"short" not in r.labels` and
        called an absent label "honest" — but m2cv6 assigns every such sentence by
        maximal temporal overlap against the labelled turns, which is why it reports
        zero unattributed sentences on every asset where this pipeline reported 5 of
        23, 18 of 45 and 10 of 48. The turn is still listed in `unclusterable`,
        because it took no part in DECIDING the speaker set — that distinction is the
        thing worth keeping, and `assigned_by_overlap` now counts it.
        """
        turns = _turns(
            [
                ("short", 0.0, None),
                ("a1", 1.0, _near(A, 0.01, 1)),
                ("a2", 2.0, _near(A, 0.01, 2)),
                ("a3", 3.0, _near(A, 0.01, 3)),
                ("b1", 4.0, _near(B, 0.01, 4)),
                ("b2", 5.0, _near(B, 0.01, 5)),
                ("b3", 6.0, _near(B, 0.01, 6)),
            ]
        )
        r = cluster_speakers(turns)
        assert r.unclusterable == ["short"]
        assert r.labels["short"] in ("SPEAKER_00", "SPEAKER_01")
        assert r.assigned_by_overlap == 1
        # "short" sits at 0.0-0.5, immediately before the A turns, so the nearest
        # labelled speech is A's — an assignment, not a coin toss.
        assert r.labels["short"] == r.labels["a1"]
        assert r.num_speakers == 2

    def test_no_embeddings_at_all_is_not_a_crash(self) -> None:
        r = cluster_speakers(_turns([("x", 0.0, None), ("y", 1.0, None)]))
        assert r.method == "none(no-embeddings)"
        assert r.num_speakers == 0
        assert r.unclusterable == ["x", "y"]


class TestOutlierTrimming:
    def test_the_removal_cap_is_a_proportion_of_turns(self) -> None:
        """``max_outlier_fraction`` is the binding constraint, not the percentile.

        m2cv6 flags by percentile FIRST and then hard-caps the count at
        ``floor(n * max_outlier_fraction)``. At the reference scale the cap is what
        decides: the observed external run reported ``n_outliers_removed: 7`` on 263
        sentences, and floor(263 * 0.03) = 7.

        The cap exists because the percentile alone is wildly disproportionate on a
        small asset — at p97 with 6 turns the interpolated cutoff sits between the 4th
        and 5th value, so the largest is always flagged, i.e. 17% removed when 3% was
        configured. A cluster one turn lighter can then fall under
        ``min_turns_per_speaker`` and dissolve a genuine speaker.
        """
        from clustering import _outlier_mask

        # Spread so every turn has a distinct mean distance and the percentile bites.
        vectors = [_near(A, 0.02 * i, i) for i in range(40)]

        _, removed = _outlier_mask(vectors, percentile=97.0, max_fraction=0.03)
        assert removed == int(40 * 0.03) == 1

        # Below the point where 3% is a whole turn, nothing is removed at all.
        _, removed_small = _outlier_mask(vectors[:20], percentile=97.0, max_fraction=0.03)
        assert removed_small == 0

        # p100 flags nothing, so the cap never even applies.
        _, removed_p100 = _outlier_mask(vectors, percentile=100.0, max_fraction=0.03)
        assert removed_p100 == 0

    def test_the_cap_beats_an_aggressive_percentile(self) -> None:
        """A percentile of 50 asks for half the asset; the cap still allows 3%.

        This is the assertion that changed most. It used to expect an aggressive
        percentile to trim aggressively, which was true of the previous
        count-from-percentile implementation and is NOT true of m2cv6 — there the
        fraction cap is applied after the percentile and dominates it.
        """
        from clustering import _outlier_mask

        vectors = [_near(A, 0.02 * i, i) for i in range(40)]

        _, capped = _outlier_mask(vectors, percentile=50.0, max_fraction=0.03)
        assert capped == 1, "the 3% cap overrides a percentile asking for 50%"

        _, uncapped = _outlier_mask(vectors, percentile=50.0, max_fraction=1.0)
        assert uncapped > capped, "raising the cap is the only way to trim more"

    def test_it_never_leaves_fewer_than_four_turns(self) -> None:
        """m2cv6's second guard. Four turns is the floor for a distance distribution
        to mean anything, so the trim yields rather than emptying the asset."""
        from clustering import _outlier_mask

        vectors = [_near(A, 0.02 * i, i) for i in range(6)]
        keep, removed = _outlier_mask(vectors, percentile=0.0, max_fraction=1.0)
        assert sum(keep) >= 4
        assert removed == 2

    def test_an_asset_too_small_to_judge_is_left_alone(self) -> None:
        from clustering import _outlier_mask

        keep, removed = _outlier_mask(
            [_near(A, 0.02 * i, i) for i in range(3)], percentile=50.0, max_fraction=1.0
        )
        assert keep == [True, True, True]
        assert removed == 0

    def test_a_removed_outlier_is_reassigned_not_abandoned(self) -> None:
        """m2cv6 maps every removed turn back to its nearest speaker centroid.

        Dropping it would lose a speaker attribution for a turn whose words are still
        in the transcript — the same defect class as the unembeddable turn above.
        """
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(20)]
            + [(f"b{i}", float(30 + i), _near(B, 0.01, i)) for i in range(20)]
        )
        r = cluster_speakers(turns, ClusterConfig(max_outlier_fraction=0.1))

        assert r.outliers_removed > 0
        assert r.assigned_outlier_by_centroid == r.outliers_removed
        # Every turn still carries a label, outliers included.
        assert len(r.labels) == len(turns)

    def test_trimming_does_not_invent_or_lose_speakers_here(self) -> None:
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(10)]
            + [(f"b{i}", float(20 + i), _near(B, 0.01, i)) for i in range(10)]
        )
        r = cluster_speakers(turns, ClusterConfig(outlier_global_percentile=90.0))
        assert r.num_speakers == 2


class TestMinimumClusterSize:
    def test_a_cluster_below_min_turns_is_dissolved(self) -> None:
        """`min_turns_per_speaker=3` means a two-turn cluster is not a speaker.

        Those turns lose their label rather than being merged into a neighbour: a
        wrong attribution is worse than an absent one, because `speaker-identify`
        would bind a real person to someone else's words.
        """
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(6)]
            + [("c1", 50.0, _near(C, 0.01, 1)), ("c2", 51.0, _near(C, 0.01, 2))]
        )
        r = cluster_speakers(turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=3))
        assert r.num_speakers == 1
        assert "c1" not in r.labels
        assert "c2" not in r.labels

    def test_the_dissolved_turns_are_reported_by_id(self) -> None:
        """Losing the label is the decision; losing the FACT was the defect.

        A dissolved turn has a real voiceprint and clustered away from every surviving
        speaker. A turn with no voiceprint carries no such evidence. Both used to arrive
        downstream as nothing more than an empty `speaker_id`, so
        `build-diarization-output` treated a short dissolved turn as a backchannel and gave
        it the time-adjacent speaker's identity — the outcome the duration bound exists to
        prevent, reached by a route the duration bound cannot see.
        """
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(6)]
            + [("c1", 50.0, _near(C, 0.01, 1)), ("c2", 51.0, _near(C, 0.01, 2))]
        )
        r = cluster_speakers(turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=3))
        assert sorted(r.dissolved) == ["c1", "c2"]
        assert all(t not in r.labels for t in r.dissolved)

    def test_nothing_is_reported_dissolved_when_every_cluster_survives(self) -> None:
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(4)]
            + [(f"b{i}", 50.0 + i, _near(B, 0.01, i)) for i in range(4)]
        )
        r = cluster_speakers(turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=3))
        assert r.num_speakers == 2
        assert r.dissolved == []

    def test_the_all_below_floor_fallback_dissolves_nothing(self) -> None:
        """When every candidate cluster is under the floor the code keeps them all as one
        speaker, so no turn is dissolved and the report must not claim otherwise."""
        turns = _turns(
            [("a1", 0.0, _near(A, 0.01, 1)), ("a2", 1.0, _near(A, 0.01, 2))]
            + [("c1", 50.0, _near(C, 0.01, 1)), ("c2", 51.0, _near(C, 0.01, 2))]
        )
        r = cluster_speakers(turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=3))
        assert r.num_speakers == 1
        assert r.dissolved == []
        assert set(r.labels) == {"a1", "a2", "c1", "c2"}

    def test_min_cluster_size_below_min_turns_per_speaker_decides_nothing(self) -> None:
        """The two floors are ANDed at one point, so the effective floor is their max. At the
        shipped defaults (2 and 3) `min_cluster_size` cannot bind, which is why an operator
        lowering it to rescue a small speaker sees no change."""
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(6)]
            + [("c1", 50.0, _near(C, 0.01, 1)), ("c2", 51.0, _near(C, 0.01, 2))]
        )

        floor_two = cluster_speakers(
            turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=2)
        )
        floor_one = cluster_speakers(
            turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=1)
        )

        assert floor_two.num_speakers == floor_one.num_speakers == 1
        assert sorted(floor_two.dissolved) == sorted(floor_one.dissolved) == ["c1", "c2"]

    def test_min_cluster_size_binds_only_above_the_turn_floor(self) -> None:
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(6)]
            + [(f"c{i}", 50.0 + i, _near(C, 0.01, i)) for i in range(4)]
        )

        both_low = cluster_speakers(
            turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=2)
        )
        size_high = cluster_speakers(
            turns, ClusterConfig(min_turns_per_speaker=3, min_cluster_size=5)
        )

        assert both_low.num_speakers == 2, "4 turns clears a floor of 3"
        assert size_high.num_speakers == 1, "and fails a floor of 5"


class TestAKnobThatDoesNothingSaysSo:
    def test_apply_snorm_is_refused_rather_than_silently_ignored(self) -> None:
        """It was declared, plumbed through the handler, and read by nothing — so a run with it
        set true scored exactly as one with it false and reported no difference."""
        with pytest.raises(ValueError, match="apply_snorm is declared but not implemented"):
            ClusterConfig(apply_snorm=True)

    def test_leaving_it_false_is_fine(self) -> None:
        assert ClusterConfig(apply_snorm=False).apply_snorm is False
        assert ClusterConfig().apply_snorm is False

    def test_m2cv6_defaults_keep_a_two_turn_speaker_out(self) -> None:
        """Pins the real defaults: min_cluster_size=2 AND min_turns_per_speaker=3,
        so the effective floor is 3 — not pyannote's static 15, which would erase
        most secondary speakers in a news programme."""
        cfg = ClusterConfig()
        assert cfg.min_cluster_size == 2
        assert cfg.min_turns_per_speaker == 3
        assert cfg.max_k == 50
        assert cfg.sil_weight == 0.6
        assert cfg.ch_weight == 0.4
        assert cfg.outlier_global_percentile == 97.0
        assert cfg.single_speaker_threshold == 0.2
        assert cfg.apply_snorm is False


class TestForcedK:
    def test_num_speakers_bypasses_enumeration(self) -> None:
        turns = _turns(
            [
                (f"t{i}", float(i), _near(v, 0.02, i))
                for i, v in enumerate([A, A, A, B, B, B, C, C, C])
            ]
        )
        r = cluster_speakers(turns, ClusterConfig(num_speakers=2))
        assert r.method == "ahc(maxclust=2,user_override)"
        assert r.k_selected == 2

    def test_forced_k_cannot_exceed_the_turn_count(self) -> None:
        turns = _turns([("a", 0.0, A), ("b", 1.0, B)])
        r = cluster_speakers(turns, ClusterConfig(num_speakers=50, single_speaker_threshold=0.0))
        assert r.k_selected <= 2


class TestTheMethodStringIsProvenance:
    def test_it_reports_enumeration_the_way_m2cv6_does(self) -> None:
        """m2cv6 emits e.g. `ahc(k_enum  k=6)` and that string reaches the
        transcript document. Matching it keeps a native run diffable against an
        external one during parity testing."""
        turns = _turns(
            [(f"t{i}", float(i), _near(v, 0.02, i)) for i, v in enumerate([A, A, A, B, B, B])]
        )
        r = cluster_speakers(turns)
        assert r.method.startswith("ahc(k_enum")
        assert f"k={r.k_selected}" in r.method
        assert r.scores, "every enumerated k should record its score"


class TestConfigValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"num_speakers": 0},
            {"max_k": 1},
            {"min_cluster_size": 0},
            {"outlier_global_percentile": 101.0},
            {"outlier_global_percentile": -1.0},
        ],
    )
    def test_a_malformed_config_is_refused_at_construction(self, kwargs: dict) -> None:
        """Refused when built, not when used: a bad k or percentile discovered
        mid-clustering would already have burned the embedding step's cost."""
        with pytest.raises(ValueError):
            ClusterConfig(**kwargs)


class TestGeometryEdgeCases:
    def test_a_zero_vector_does_not_attract_neighbours(self) -> None:
        """A zero embedding has no direction. Treating its distance as 0.0 would make
        it look maximally similar to everything and pull unrelated turns together."""
        turns = _turns(
            [(f"a{i}", float(i), _near(A, 0.01, i)) for i in range(4)]
            + [(f"b{i}", float(10 + i), _near(B, 0.01, i)) for i in range(4)]
            + [("zero", 99.0, [0.0] * 8)]
        )
        r = cluster_speakers(turns)
        # The zero vector is clusterable (non-empty) but must not merge A with B.
        a_labels = {r.labels[f"a{i}"] for i in range(4) if f"a{i}" in r.labels}
        b_labels = {r.labels[f"b{i}"] for i in range(4) if f"b{i}" in r.labels}
        assert a_labels and b_labels
        assert a_labels != b_labels

    def test_mismatched_embedding_widths_are_refused(self) -> None:
        """Two different embedding widths in one asset means two different models
        ran. Averaging across them is meaningless, so it fails loudly."""
        turns = [
            Turn("a", 0.0, 1.0, [1.0] * 8),
            Turn("b", 1.0, 2.0, [1.0] * 4),
            Turn("c", 2.0, 3.0, [1.0] * 8),
        ]
        with pytest.raises(ValueError, match="width mismatch"):
            cluster_speakers(turns, ClusterConfig(single_speaker_threshold=0.0))


class TestSingleSpeakerNeedsBothCriteria:
    """The divergence that cost a real speaker on a real asset.

    m2cv6's ``_detect_single_speaker`` requires the final dendrogram height
    ``Z[-1,2] < single_speaker_threshold`` **and** the mean pairwise distance
    ``< single_speaker_mean_dist``. This module previously tested the mean pairwise
    distance ALONE against ``single_speaker_threshold`` (0.20) — the wrong statistic
    against the wrong threshold. Measured consequence: the 608 s Brandon asset reported
    1 speaker where m2cv6 reported 2.
    """

    @staticmethod
    def _two_moderately_separated() -> list[Turn]:
        """Two clusters whose MEAN pairwise distance is under 0.20 but not under 0.12.

        This is the band the old single-criterion check collapsed. It is not a contrived
        geometry — two speakers recorded on the same channel sit here routinely.
        """
        near_a = _vec(1.0, 0.0, 0.0)
        near_b = _vec(1.0, 0.95, 0.0)
        return _turns(
            [(f"a{i}", float(i), _near(near_a, 0.004, i)) for i in range(6)]
            + [(f"b{i}", float(20 + i), _near(near_b, 0.004, i)) for i in range(6)]
        )

    def test_the_band_between_the_two_thresholds_is_two_speakers(self) -> None:
        from clustering import _agglomerate_all, _detect_single_speaker

        turns = self._two_moderately_separated()
        vectors = [t.embedding or [] for t in turns]
        _, heights = _agglomerate_all(vectors)
        is_single, final_height, mean_pairwise = _detect_single_speaker(
            heights, vectors, ClusterConfig()
        )

        # The geometry the regression depends on: the mean sits BELOW the threshold the
        # old code compared it against (0.20) and ABOVE the one m2cv6 uses (0.12). If
        # this stops holding, the test proves nothing.
        assert mean_pairwise < 0.20, "otherwise the old check would not have fired either"
        assert mean_pairwise >= 0.12, "otherwise m2cv6 would also call this one speaker"
        assert is_single is False

        # NOTE: for two tight clusters the dendrogram height and the mean move together,
        # so this case cannot attribute the fix to one criterion alone — it demonstrates
        # that the PAIR rejects a geometry the old single test accepted. The two tests
        # below isolate each criterion using synthetic heights.
        assert final_height >= 0.20

        r = cluster_speakers(turns)
        assert r.single_speaker_detected is False
        assert r.num_speakers == 2

    def test_a_genuine_monologue_still_collapses(self) -> None:
        """The guard must not simply disable single-speaker detection."""
        turns = _turns([(f"t{i}", float(i), _near(A, 0.004, i)) for i in range(8)])
        r = cluster_speakers(turns)

        assert r.single_speaker_detected is True
        assert r.num_speakers == 1
        assert r.method == "single_speaker(auto)"

    def test_a_low_mean_alone_is_not_enough(self) -> None:
        from clustering import _detect_single_speaker

        # Mean below its threshold, dendrogram height above its own.
        vectors = [_near(A, 0.004, i) for i in range(6)]
        is_single, _, _ = _detect_single_speaker(
            [0.05, 0.5], vectors, ClusterConfig(single_speaker_threshold=0.2)
        )
        assert is_single is False, "Z[-1,2]=0.5 is above 0.2, so it is not one speaker"

    def test_a_low_height_alone_is_not_enough(self) -> None:
        from clustering import _detect_single_speaker

        vectors = [A, B, C, _vec(1, 1, 0)]
        is_single, _, mean_pairwise = _detect_single_speaker([0.01], vectors, ClusterConfig())
        assert mean_pairwise >= 0.12
        assert is_single is False


class TestTheThreeEmbeddingTiers:
    """``high`` clusters, ``low`` is assigned to a centroid, absent is assigned by overlap.

    Every tier ends up with a speaker, which is the whole point: m2cv6 reports zero
    unattributed sentences and this pipeline reported 5 of 23, 18 of 45 and 10 of 48.
    """

    @staticmethod
    def _mixed() -> list[Turn]:
        high = [
            Turn(f"a{i}", float(i), float(i) + 2.0, _near(A, 0.01, i), QUALITY_HIGH)
            for i in range(3)
        ] + [
            Turn(f"b{i}", float(20 + i), float(20 + i) + 2.0, _near(B, 0.01, i), QUALITY_HIGH)
            for i in range(3)
        ]
        # A short reply that clearly resembles B, too brief for a trusted voiceprint.
        soft = [Turn("soft-b", 40.0, 40.4, _near(B, 0.02, 9), QUALITY_LOW)]
        # No embedding at all, sitting inside A's speech.
        absent = [Turn("absent-a", 1.2, 1.4, None)]
        return high + soft + absent

    def test_a_low_quality_turn_does_not_vote_on_the_speaker_count(self) -> None:
        """It is assigned, not clustered — so it cannot create a speaker of its own."""
        turns = self._mixed()
        r = cluster_speakers(turns)

        assert r.num_speakers == 2
        assert r.assigned_soft_by_centroid == 1
        assert "soft-b" in r.labels

    def test_a_low_quality_turn_lands_on_the_nearest_centroid(self) -> None:
        turns = self._mixed()
        r = cluster_speakers(turns)

        assert r.labels["soft-b"] == r.labels["b0"], (
            "a soft embedding near B must be assigned to B, which is what makes the "
            "tier useful rather than merely non-empty"
        )

    def test_an_absent_embedding_lands_by_temporal_overlap(self) -> None:
        turns = self._mixed()
        r = cluster_speakers(turns)

        assert r.assigned_by_overlap == 1
        assert r.labels["absent-a"] == r.labels["a0"], (
            "the turn at 1.2-1.4 sits inside A's speech, so overlap places it with A"
        )

    def test_every_turn_receives_a_speaker(self) -> None:
        turns = self._mixed()
        r = cluster_speakers(turns)

        assert set(r.labels) == {t.turn_id for t in turns}
        assert all(v.startswith("SPEAKER_") for v in r.labels.values())

    def test_the_counts_explain_how_each_turn_was_labelled(self) -> None:
        """A transcript with no gaps is not evidence of good clustering if most
        sentences were placed by overlap. The provenance has to be reportable."""
        turns = self._mixed()
        r = cluster_speakers(turns)

        total = (
            r.assigned_by_cluster
            + r.assigned_soft_by_centroid
            + r.assigned_by_overlap
            + r.assigned_outlier_by_centroid
        )
        assert total == len(r.labels)
        assert r.assigned_by_cluster == 6

    def test_a_soft_turn_alone_cannot_be_clustered(self) -> None:
        """With no HIGH embedding there are no centroids, so there is nothing to
        assign against. Refuse rather than invent SPEAKER_00."""
        r = cluster_speakers([Turn("only-soft", 0.0, 0.4, A, QUALITY_LOW)])

        assert r.method == "none(no-embeddings)"
        assert r.labels == {}
        assert r.num_speakers == 0


class TestDualKSelection:
    """``combined`` and ``elbow`` are computed independently; disagreement is broken by
    ``k_selection_method``. Previously this module computed a single un-normalised blend
    and called it ``elbow``, which is neither of m2cv6's two methods."""

    @staticmethod
    def _three() -> list[Turn]:
        return _turns(
            [
                (f"t{i}", float(i), _near(v, 0.02, i))
                for i, v in enumerate([A, A, A, B, B, B, C, C, C])
            ]
        )

    def test_agreement_is_reported_as_such(self) -> None:
        r = cluster_speakers(self._three(), ClusterConfig(min_turns_per_speaker=3))

        assert r.method == "ahc(k_enum  k=3)"
        assert "agree" in r.selection_reason

    def test_the_agree_reason_carries_m2cv6s_sil_AND_ch_terms(self) -> None:
        """Ours omitted `ch=`, so diffing the two diagnostics read as a disagreement about k.

        m2cv6's literal is
        ``f"combined+elbow agree  k={k}  sil={sil:.4f}  ch={ch:.2f}"`` — two decimals on the
        Calinski-Harabasz term, four on the silhouette, double spaces between fields.
        """
        r = cluster_speakers(self._three(), ClusterConfig(min_turns_per_speaker=3))

        assert re.fullmatch(
            r"combined\+elbow agree  k=\d+  sil=-?\d\.\d{4}  ch=-?\d+\.\d{2}",
            r.selection_reason,
        ), r.selection_reason

    def test_a_disagreement_reason_carries_the_sil_term_too(self) -> None:
        from clustering import _agglomerate_all, _select_k

        turns = self._three()
        vectors = [t.embedding or [] for t in turns]
        labels_by_k, _ = _agglomerate_all(vectors)
        for method, head in (
            ("elbow", "elbow selected (disagreement)"),
            ("combined", "combined selected (disagreement)"),
        ):
            _, reason, _, _ = _select_k(
                vectors, labels_by_k, ClusterConfig(k_selection_method=method)
            )
            if "disagreement" not in reason:
                continue
            assert reason.startswith(head), reason
            assert re.search(r"sil=-?\d\.\d{4}", reason), reason

    def test_the_method_string_is_m2cv6s_literal_including_the_double_space(self) -> None:
        """It is published as ``clustering_method`` and diffed against m2cv6's."""
        r = cluster_speakers(self._three(), ClusterConfig(min_turns_per_speaker=3))
        assert r.method == "ahc(k_enum  k=3)"

    def test_the_k_penalty_discourages_extra_speakers(self) -> None:
        """A large penalty must move the combined answer toward fewer speakers."""
        from clustering import _agglomerate_all, _select_k

        turns = self._three()
        vectors = [t.embedding or [] for t in turns]
        labels_by_k, _ = _agglomerate_all(vectors)

        k_free, _, _, _ = _select_k(
            vectors, labels_by_k, ClusterConfig(k_penalty=0.0, k_selection_method="combined")
        )
        k_penalised, _, _, _ = _select_k(
            vectors, labels_by_k, ClusterConfig(k_penalty=5.0, k_selection_method="combined")
        )
        assert k_penalised <= k_free

    def test_the_elbow_prefers_the_lowest_k_on_the_plateau(self) -> None:
        """That is the definition, and it is what makes it differ from an argmax."""
        from clustering import _agglomerate_all, _select_k

        turns = self._three()
        vectors = [t.embedding or [] for t in turns]
        labels_by_k, _ = _agglomerate_all(vectors)

        # A plateau wide enough to admit every k means the elbow is the smallest.
        k_wide, _, _, _ = _select_k(
            vectors,
            labels_by_k,
            ClusterConfig(k_selection_method="elbow", elbow_plateau_pct=1.0),
        )
        assert k_wide == 2

    def test_an_unreliable_silhouette_is_flagged_not_hidden(self) -> None:
        from clustering import _agglomerate_all, _select_k

        turns = self._three()
        vectors = [t.embedding or [] for t in turns]
        labels_by_k, _ = _agglomerate_all(vectors)

        _, reason, _, unreliable = _select_k(
            vectors, labels_by_k, ClusterConfig(unreliable_silhouette=1.1)
        )
        assert unreliable is True
        assert "unreliable" in reason

    def test_an_invalid_selection_method_is_refused(self) -> None:
        with pytest.raises(ValueError, match="k_selection_method"):
            ClusterConfig(k_selection_method="knee")


class TestOneAgglomerationServesEveryK:
    """The linkage runs once. Re-running it per candidate k is the same O(n^3) work up
    to 49 times, and it is also the only way to obtain ``Z[-1,2]``."""

    def test_labels_are_available_for_every_k(self) -> None:
        from clustering import _agglomerate_all

        vectors = [_near(A, 0.01, i) for i in range(5)]
        labels_by_k, heights = _agglomerate_all(vectors)

        assert sorted(labels_by_k) == [1, 2, 3, 4, 5]
        assert len(heights) == 4, "n-1 merges for n points"
        assert len(set(labels_by_k[1])) == 1
        assert len(set(labels_by_k[5])) == 5

    def test_merge_heights_are_non_decreasing_for_average_linkage(self) -> None:
        from clustering import _agglomerate_all

        vectors = [_near(A, 0.01, i) for i in range(4)] + [_near(B, 0.01, i) for i in range(4)]
        _, heights = _agglomerate_all(vectors)

        assert heights[-1] == max(heights), (
            "the final merge joins the two most distant clusters, which is what makes "
            "Z[-1,2] a meaningful single-speaker test"
        )


class TestTrimmedCentroids:
    """Two-pass centroids: a draft mean, then a mean over the inliers. One atypical
    turn otherwise drags a speaker's centroid toward whoever it resembles, and every
    later assignment inherits the error."""

    def test_an_outlying_member_moves_the_centroid_less_after_trimming(self) -> None:
        from clustering import _cosine_distance, _trimmed_centroid

        cluster = [_near(A, 0.01, i) for i in range(9)] + [_vec(0.4, 0.9, 0.0)]

        untrimmed = _trimmed_centroid(cluster, trim_percentile=100.0, min_turns_for_trim=5)
        trimmed = _trimmed_centroid(cluster, trim_percentile=90.0, min_turns_for_trim=5)

        assert _cosine_distance(trimmed, A) < _cosine_distance(untrimmed, A)

    def test_a_small_cluster_is_not_trimmed(self) -> None:
        """Trimming 10% of 3 turns removes a third of the evidence, not periphery."""
        from clustering import _centroid, _normalise, _trimmed_centroid

        cluster = [_near(A, 0.01, i) for i in range(3)]
        assert _trimmed_centroid(cluster, trim_percentile=50.0, min_turns_for_trim=5) == _normalise(
            _centroid(cluster)
        )

    def test_the_centroid_is_unit_length(self) -> None:
        from clustering import _trimmed_centroid

        c = _trimmed_centroid(
            [_near(A, 0.01, i) for i in range(9)],
            trim_percentile=90.0,
            min_turns_for_trim=5,
        )
        assert math.isclose(math.sqrt(sum(x * x for x in c)), 1.0, abs_tol=1e-9)


class TestOverlapAssignment:
    def test_maximal_overlap_wins(self) -> None:
        from clustering import _speaker_by_overlap

        diarization = [
            {"start": 0.0, "end": 10.0, "speaker": "SPEAKER_00"},
            {"start": 10.0, "end": 20.0, "speaker": "SPEAKER_01"},
        ]
        assert _speaker_by_overlap(9.0, 14.0, diarization) == "SPEAKER_01"
        assert _speaker_by_overlap(1.0, 6.0, diarization) == "SPEAKER_00"

    def test_a_sentence_inside_silence_falls_back_to_the_nearest_midpoint(self) -> None:
        """It overlaps nothing, and its words still belong to somebody."""
        from clustering import _speaker_by_overlap

        diarization = [
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
            {"start": 100.0, "end": 105.0, "speaker": "SPEAKER_01"},
        ]
        assert _speaker_by_overlap(96.0, 97.0, diarization) == "SPEAKER_01"

    def test_no_diarization_at_all_yields_no_speaker(self) -> None:
        from clustering import _speaker_by_overlap

        assert _speaker_by_overlap(0.0, 1.0, []) is None

    def test_adjacent_same_speaker_segments_are_merged(self) -> None:
        """Without the merge, a sentence in the pause between two turns of ONE speaker
        overlaps neither and has to be guessed at."""
        from clustering import _build_diarization

        turns = [
            (Turn("a1", 0.0, 2.0), "SPEAKER_00"),
            (Turn("a2", 2.3, 4.0), "SPEAKER_00"),
            (Turn("b1", 10.0, 12.0), "SPEAKER_01"),
        ]
        merged = _build_diarization(turns, merge_gap=0.5)

        assert len(merged) == 2
        assert merged[0] == {"start": 0.0, "end": 4.0, "speaker": "SPEAKER_00"}

    def test_a_gap_wider_than_the_merge_gap_is_not_merged(self) -> None:
        from clustering import _build_diarization

        turns = [
            (Turn("a1", 0.0, 2.0), "SPEAKER_00"),
            (Turn("a2", 5.0, 7.0), "SPEAKER_00"),
        ]
        assert len(_build_diarization(turns, merge_gap=0.5)) == 2
