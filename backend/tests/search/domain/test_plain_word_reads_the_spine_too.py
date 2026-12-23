"""A plain word searches the combined text beside the named fields, at a low weight.

A quoted phrase has always read the combined text field (the spine), so a loose value or a
tenant's own searchable field was found by phrase and missed by a plain word. A bare word now
adds one more clause over the spine, inside the same ``must`` slot, so there is still one query
shape. The weight is query-level because a field weight inside ``combined_fields`` cannot go
below 1.0.

Whether a loose value reaches the spine at all (the block's switch) is the indexer's and the
mapping generator's concern and is covered by their tests; these tests read the compiled query.
"""

from __future__ import annotations

from typing import Any

from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel, SearchProfile
from domain.query_builder import SPINE_FIELD_ID, build_query

TITLE = "asset.title"


def _binding(field_id: str, physical: str) -> FieldBinding:
    return FieldBinding(
        field_id=field_id,
        projection="asset",
        projection_revision=1,
        mapping_type="text",
        operation_fields={Operation.KEYWORD: physical},
    )


def _bindings() -> BindingProjection:
    return BindingProjection(
        projection="asset",
        revision=1,
        manifest_hash="h",
        bindings={
            TITLE: _binding(TITLE, "title"),
            SPINE_FIELD_ID: _binding(SPINE_FIELD_ID, "search_text"),
        },
    )


def _profile(*fields: KeywordFieldBinding) -> SearchProfile:
    return SearchProfile(
        profile_id="sp-1",
        tenant_id="t-1",
        name="Assets",
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=fields,
            ),
        ),
    )


def _inner(query: str, *fields: KeywordFieldBinding) -> dict[str, Any]:
    built = build_query(
        tenant_id="t-1",
        parsed=parse(query, allow_negation=True),
        profile=_profile(*fields),
        bindings=_bindings(),
    )
    return built.body["query"]["bool"]["must"][0]["bool"]


def _score(clause: dict[str, Any], doc: dict[str, str]) -> float:
    """Score a document against the compiled clause: sum the matching clauses' weights.

    Enough of BM25F to compare ranks: a field counts when it holds every query word, scaled
    by its field weight and the clause's own boost.
    """
    if "bool" in clause:
        return sum(_score(c, doc) for c in clause["bool"]["should"])
    body = clause["combined_fields"]
    words = body["query"].split()
    total = 0.0
    for spec in body["fields"]:
        name, _, weight = spec.partition("^")
        text = doc.get(name, "").split()
        if all(word in text for word in words):
            total += float(weight or 1.0) * body.get("boost", 1.0)
    return total


NAMED = KeywordFieldBinding(field_id=TITLE, boost=3.0)
SPINE = KeywordFieldBinding(field_id=SPINE_FIELD_ID, boost=1.0)


def _must(query: str, *fields: KeywordFieldBinding) -> dict[str, Any]:
    return _inner(query, *fields)["must"][0]


def test_a_plain_word_adds_one_low_weight_clause_over_the_spine() -> None:
    clause = _must("melancholy", NAMED)
    named, spine = clause["bool"]["should"]
    assert named["combined_fields"]["fields"] == ["title^3.0"]
    assert spine["combined_fields"]["fields"] == ["search_text"]
    assert spine["combined_fields"]["query"] == "melancholy"
    assert spine["combined_fields"]["boost"] < 1.0
    assert clause["bool"]["minimum_should_match"] == 1


def test_a_word_held_only_by_the_spine_is_found() -> None:
    """A loose value or a tenant searchable field lives in the spine (copy_to)."""
    clause = _must("melancholy", NAMED)
    assert _score(clause, {"title": "sunset", "search_text": "sunset melancholy"}) > 0
    assert _score(clause, {"title": "sunset", "search_text": "sunset"}) == 0


def test_a_named_field_hit_outranks_a_loose_hit() -> None:
    clause = _must("melancholy", NAMED)
    named_hit = {"title": "melancholy", "search_text": "melancholy"}
    loose_hit = {"title": "sunset", "search_text": "sunset melancholy"}
    assert _score(clause, named_hit) > _score(clause, loose_hit) > 0


def test_a_listed_spine_is_the_low_weight_clause_not_a_double_count() -> None:
    clause = _must("melancholy", NAMED, SPINE)
    named, spine = clause["bool"]["should"]
    assert named["combined_fields"]["fields"] == ["title^3.0"]
    assert spine["combined_fields"]["fields"] == ["search_text"]


def test_a_profile_binding_only_the_spine_keeps_the_single_clause() -> None:
    clause = _must("melancholy", SPINE)
    assert clause["combined_fields"]["fields"] == ["search_text"]


def test_an_excluded_word_is_excluded_from_the_spine_too() -> None:
    inner = _inner("sunset -melancholy", NAMED)
    exclusion = inner["must_not"][0]["bool"]["should"]
    assert [c["combined_fields"]["fields"] for c in exclusion] == [["title^3.0"], ["search_text"]]
