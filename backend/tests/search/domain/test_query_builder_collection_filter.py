"""The ``collectionId`` filter: an exact match on ``collection_ids`` with a readable-collection hook."""

from __future__ import annotations

from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.plan import FilterSource
from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel, SearchProfile
from domain.query_builder import COLLECTION_FIELD_ID, build_query

TITLE = "fld-system-asset-title"


def _bindings(*, bound: bool = True) -> BindingProjection:
    fields = {
        TITLE: FieldBinding(
            field_id=TITLE,
            projection="asset",
            projection_revision=1,
            mapping_type="text",
            operation_fields={Operation.KEYWORD: "title"},
        )
    }
    if bound:
        fields[COLLECTION_FIELD_ID] = FieldBinding(
            field_id=COLLECTION_FIELD_ID,
            projection="asset",
            projection_revision=1,
            mapping_type="keyword",
            operation_fields={Operation.FILTER: "collection_ids"},
        )
    return BindingProjection(projection="asset", revision=1, manifest_hash="h", bindings=fields)


def _profile() -> SearchProfile:
    return SearchProfile(
        profile_id="sp-1",
        tenant_id="t-1",
        name="Assets",
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
    )


def _build(**kw):
    return build_query(
        tenant_id="t-1",
        parsed=parse("x"),
        profile=_profile(),
        bindings=kw.pop("bindings", _bindings()),
        **kw,
    )


def _filters(built) -> list[dict]:
    return built.body["query"]["bool"]["filter"]


def test_an_exact_term_on_collection_ids():
    built = _build(collection_id="col-1")
    assert {"term": {"collection_ids": "col-1"}} in _filters(built)


def test_the_filter_is_exact_and_case_sensitive():
    built = _build(collection_id="Col-1")
    assert {"term": {"collection_ids": "Col-1"}} in _filters(built)
    assert not any("wildcard" in str(f) or "prefix" in str(f) for f in _filters(built))


def test_no_collection_id_adds_no_clause():
    built = _build()
    assert not any("collection_ids" in str(f) for f in _filters(built))


def test_the_clause_is_narrowing_so_vector_lanes_receive_it():
    built = _build(collection_id="col-1")
    assert {"term": {"collection_ids": "col-1"}} in built.narrowing


def test_the_plan_records_a_user_filter():
    built = _build(collection_id="col-1")
    applied = [f for f in built.plan.applied_filters if f.field_id == COLLECTION_FIELD_ID]
    assert len(applied) == 1
    assert applied[0].value == "col-1"
    assert applied[0].source is FilterSource.USER


def test_the_tenant_filter_is_still_present():
    built = _build(collection_id="col-1")
    assert {"term": {"tenant_id": "t-1"}} in _filters(built)


def test_a_collection_the_caller_cannot_read_matches_nothing():
    seen: list[str] = []

    def readable(collection_id: str) -> bool:
        seen.append(collection_id)
        return False

    built = _build(collection_id="col-secret", collection_readable=readable)
    assert seen == ["col-secret"]
    assert {"match_none": {}} in _filters(built)
    assert not any("collection_ids" in str(f) for f in _filters(built))


def test_a_collection_the_caller_can_read_is_the_exact_match():
    built = _build(collection_id="col-1", collection_readable=lambda _cid: True)
    assert {"term": {"collection_ids": "col-1"}} in _filters(built)
    assert {"match_none": {}} not in _filters(built)


def test_the_hook_is_not_consulted_without_a_collection_id():
    def readable(_collection_id: str) -> bool:
        raise AssertionError("called")

    _build(collection_readable=readable)


def test_an_unbound_projection_is_named_and_matches_nothing():
    built = _build(collection_id="col-1", bindings=_bindings(bound=False))
    assert {"match_none": {}} in _filters(built)
    reasons = {(d.reason, d.field_id) for d in built.plan.degradations}
    assert ("projectionBindingMissing", COLLECTION_FIELD_ID) in reasons
