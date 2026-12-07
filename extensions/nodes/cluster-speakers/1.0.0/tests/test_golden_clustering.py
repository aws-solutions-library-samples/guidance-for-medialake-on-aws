"""Sharing one distance matrix must not move a single number.

The node timed out on a 61-minute asset — 269 s of a 300 s budget, using 176 MB of 1024 MB, so
CPU-bound. Measured at 435 utterances, before the fix:

    agglomerate 4.71s   silhouette 122.86s   CH 0.56s

96% of the cost was recomputing cosine distances that had already been computed: the matrix was
built inside ``_agglomerate_all`` and discarded, while ``_silhouette`` rebuilt every pair for each
of up to 49 candidate k values. Sharing one matrix is pure memoisation.

"Pure memoisation cannot change a value" is nonetheless a CLAIM, and the stakes are high enough to
verify rather than assert: ``merge_heights[-1]`` is the first of m2cv6's two single-speaker
criteria, and the silhouettes choose k. A change in either moves the speaker count, which is the
one output nobody would notice was wrong.

So ``golden_clustering.json`` was captured from the implementation BEFORE the change, and this
holds the optimised code to it exactly — no tolerance, because memoisation admits none.

The fixture deliberately includes degenerate shapes (identical vectors, two exactly-equal groups,
zero vectors, mutually orthogonal vectors). Those are where exact ties occur, and a tie is decided
solely by the merge loop's scan order — the one thing an optimisation is most likely to disturb
without changing any arithmetic.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from clustering import _agglomerate_all, _distance_matrix, _silhouette

_GOLDEN = Path(__file__).parent / "golden_clustering.json"


def _golden() -> dict:
    return json.loads(_GOLDEN.read_text(encoding="utf-8"))


def test_the_fixture_exists_and_is_not_empty() -> None:
    """Guard the fixture — an empty parametrize would pass every case below vacuously."""
    assert _GOLDEN.is_file(), f"missing {_GOLDEN}"
    golden = _golden()
    assert len(golden) >= 10, f"only {len(golden)} cases captured"
    assert any("identical" in name or "orthogonal" in name for name in golden), (
        "the degenerate cases are the ones that exercise tie-breaking; without them this "
        "fixture cannot catch a reordered merge"
    )


@pytest.mark.parametrize("case", sorted(_golden()), ids=lambda name: name)
class TestNothingMoved:
    def test_the_merge_heights_are_identical(self, case: str) -> None:
        """``merge_heights[-1]`` IS m2cv6's Z[-1,2] single-speaker criterion."""
        entry = _golden()[case]
        _, heights = _agglomerate_all(entry["vectors"])
        assert heights == entry["merge_heights"], (
            "the dendrogram changed; merge_heights[-1] decides single-speaker detection"
        )

    def test_every_k_gets_identical_labels(self, case: str) -> None:
        """Labels are positional cluster ids, so they encode the merge ORDER as well as the
        partition — which is exactly what a reordered scan would disturb."""
        entry = _golden()[case]
        labels_by_k, _ = _agglomerate_all(entry["vectors"])
        actual = {str(k): v for k, v in sorted(labels_by_k.items())}
        assert actual == entry["labels_by_k"]

    def test_every_silhouette_is_identical(self, case: str) -> None:
        """The silhouettes choose k, so a drift here changes the speaker count."""
        entry = _golden()[case]
        vectors = entry["vectors"]
        labels_by_k, _ = _agglomerate_all(vectors)
        for k_str, expected in entry["silhouette_by_k"].items():
            actual = _silhouette(vectors, labels_by_k[int(k_str)])
            assert actual == expected, f"silhouette at k={k_str}: {actual!r} != {expected!r}"


@pytest.mark.parametrize("case", sorted(_golden()), ids=lambda name: name)
class TestPassingTheMatrixChangesNothing:
    """The two call paths must agree: with a shared matrix, and building its own.

    Distinct from the golden comparison above. That one pins the VALUES against history; this
    one pins that the optimisation's fast path and its fallback are the same function — so a
    future edit to one cannot silently diverge from the other.
    """

    def test_agglomerate_agrees_with_and_without_a_shared_matrix(self, case: str) -> None:
        vectors = _golden()[case]["vectors"]
        own = _agglomerate_all(vectors)
        shared = _agglomerate_all(vectors, dist=_distance_matrix(vectors))
        assert own == shared

    def test_silhouette_agrees_with_and_without_a_shared_matrix(self, case: str) -> None:
        vectors = _golden()[case]["vectors"]
        labels_by_k, _ = _agglomerate_all(vectors)
        dist = _distance_matrix(vectors)
        for k in labels_by_k:
            if 2 <= k <= min(50, len(vectors)):
                assert _silhouette(vectors, labels_by_k[k]) == _silhouette(
                    vectors, labels_by_k[k], dist=dist
                )


class TestTheMatrixItself:
    def test_it_is_symmetric_with_a_zero_diagonal(self) -> None:
        vectors = _golden()["clustered_n33_k3_s3"]["vectors"]
        dist = _distance_matrix(vectors)
        n = len(vectors)
        assert all(dist[i][i] == 0.0 for i in range(n))
        assert all(dist[i][j] == dist[j][i] for i in range(n) for j in range(n))

    def test_each_entry_is_the_cosine_distance_it_replaced(self) -> None:
        """Memoisation of a specific function, not an approximation of it."""
        from clustering import _cosine_distance

        vectors = _golden()["clustered_n17_k2_s2"]["vectors"]
        dist = _distance_matrix(vectors)
        for i in range(len(vectors)):
            for j in range(len(vectors)):
                if i != j:
                    assert dist[i][j] == _cosine_distance(vectors[i], vectors[j])

    def test_a_single_vector_gives_a_one_by_one_matrix(self) -> None:
        assert _distance_matrix([[1.0, 0.0]]) == [[0.0]]

    def test_no_vectors_gives_an_empty_matrix(self) -> None:
        assert _distance_matrix([]) == []
