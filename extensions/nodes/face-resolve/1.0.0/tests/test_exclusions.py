"""The pairwise keep-distinct rule (person-faces D-4).

The same cases live in face-suggest 1.2.0 and face-resolve 1.2.0, because ``exclusions.py``
is copied into both nodes verbatim; a change to one copy must change the other.
"""

from __future__ import annotations

from exclusions import MAX_CO_RESOLVED, co_resolved_ids, exclusion_pairs, is_constrained


def _row(cluster_id: str, *entity_ids: str, suppressed: bool = False) -> dict:
    matches = [{"entity_id": e, "suppressed": suppressed and i == 0} for i, e in enumerate(entity_ids)]
    return {"cluster_id": cluster_id, "collection_matches": matches}


def test_the_other_clusters_top_matches_are_co_resolved():
    rows = [_row("c1", "p1", "p9"), _row("c2", "p2", "p1"), _row("c3")]
    assert co_resolved_ids(rows, "c1") == ["p2"]
    assert co_resolved_ids(rows, "c2") == ["p1"]
    assert co_resolved_ids(rows, "c3") == ["p1", "p2"]


def test_a_suppressed_top_match_is_not_a_resolution():
    rows = [_row("c1", "p1"), _row("c2", "p2", suppressed=True)]
    assert co_resolved_ids(rows, "c1") == []


def test_ids_are_deduplicated_and_capped():
    rows = [_row(f"c{n}", f"p{n % 3}") for n in range(10)]
    assert co_resolved_ids(rows, "c0") == ["p1", "p2", "p0"]
    many = [_row(f"c{n}", f"p{n}") for n in range(MAX_CO_RESOLVED + 50)]
    assert len(co_resolved_ids(many, "zz")) == MAX_CO_RESOLVED
    # The bound is the resolve request's; a local check reads every co-resolved id.
    assert len(co_resolved_ids(many, "zz", limit=None)) == MAX_CO_RESOLVED + 50


def test_an_exclusion_constrains_only_against_a_co_resolved_identity():
    pairs = exclusion_pairs([{"entityId": "p1", "otherEntityId": "elsewhere"}])
    assert not is_constrained("p1", ["p2"], pairs)
    pairs = exclusion_pairs([{"entityId": "p2", "otherEntityId": "p1"}])
    assert is_constrained("p1", ["p2"], pairs)
    assert is_constrained("p2", ["p1"], pairs)


def test_exclusion_pairs_ignore_incomplete_rows():
    assert exclusion_pairs([{"entityId": "p1"}, {"entityId": "p1", "otherEntityId": "p1"}]) == set()
