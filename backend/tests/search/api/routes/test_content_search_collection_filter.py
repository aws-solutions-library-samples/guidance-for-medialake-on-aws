"""``filters.collectionId`` narrows every lane to the members of one collection.

An exact match on the document's ``collection_ids`` through the ``content.collectionId``
binding. Who may read a collection is decided by Collections: the route asks once per request
(``infra.collection_access_gateway``, tested in
``tests/search/infra/test_collection_access_gateway.py``) and a collection the caller cannot
read compiles to ``match_none`` on every lane.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel

from tests.search.api.routes.test_content_search_route import (
    TITLE,
    _bindings,
    _post,
    _profile,
    wired,  # noqa: F401 — pytest fixture
)


def _with_collection_binding(_tenant: str, projection: str) -> BindingProjection:
    base = _bindings(projection)
    extra = FieldBinding(
        field_id="content.collectionId",
        projection=projection,
        projection_revision=1,
        mapping_type="keyword",
        operation_fields={Operation.FILTER: "collection_ids"},
        logical_name="Collection",
    )
    return BindingProjection(
        projection=base.projection,
        revision=base.revision,
        manifest_hash=base.manifest_hash,
        bindings={**base.bindings, "content.collectionId": extra},
    )


def _lane(channel_id: str, projection: str) -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection=projection,
        kind=ChannelKind.LEXICAL,
        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
    )


class _Readability:
    """Stands in for the signed call to Collections: records the ids asked about."""

    def __init__(self, readable: bool) -> None:
        self.readable = readable
        self.asked: list[str] = []

    def __call__(self, collection_id: str) -> bool:
        self.asked.append(collection_id)
        return self.readable


@pytest.fixture
def readability():
    check = _Readability(True)
    with patch(
        "routes.content_search.collection_access_gateway.readability_for",
        return_value=check,
    ):
        yield check


@pytest.fixture
def three_lanes(wired, readability):  # noqa: F811
    store, gateway = wired
    store.latest_binding_projection.side_effect = _with_collection_binding
    store.list_profiles.return_value = [
        _profile(
            targets=("assets", "segments", "entities"),
            channels=(
                _lane("assets", "asset"),
                _lane("segments", "segment"),
                _lane("entity", "entity"),
            ),
        )
    ]
    return store, gateway


def _bodies(gateway) -> dict[str, dict]:
    requests = gateway.execute_channels.call_args.args[0]
    return {r.channel_id: r.body for r in requests if r.dispatchable}


def _filters(body: dict) -> list[dict]:
    return body["query"]["bool"]["filter"]


def test_every_lane_gets_an_exact_term_on_collection_ids(three_lanes):
    _store, gateway = three_lanes
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}})
    assert resp["statusCode"] == 200, resp["body"]
    bodies = _bodies(gateway)
    assert set(bodies) == {"assets", "segments", "entity"}
    for lane, body in bodies.items():
        assert {"term": {"collection_ids": "col-1"}} in _filters(body), lane


def test_the_plan_names_the_filter(three_lanes):
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}})
    applied = json.loads(resp["body"])["data"]["searchPlan"]["appliedFilters"]
    collection = [f for f in applied if f["fieldId"] == "content.collectionId"]
    assert len(collection) == 1
    assert collection[0]["value"] == "col-1"
    assert collection[0]["source"] == "user"


def test_a_search_without_the_filter_has_no_collection_clause(three_lanes):
    _store, gateway = three_lanes
    _post({"q": "x"})
    for body in _bodies(gateway).values():
        assert not any("collection_ids" in json.dumps(f) for f in _filters(body))


def test_the_filter_need_not_be_a_facet_of_the_profile(three_lanes):
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}})
    degradations = json.loads(resp["body"])["data"]["searchPlan"]["degradations"]
    assert not [d for d in degradations if d.get("fieldId") == "content.collectionId"]


def test_a_lane_with_no_binding_is_named_and_returns_nothing(wired, readability):  # noqa: F811
    store, gateway = wired
    store.latest_binding_projection.side_effect = lambda _t, p: _bindings(p)
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}})
    assert resp["statusCode"] == 200, resp["body"]
    degradations = json.loads(resp["body"])["data"]["searchPlan"]["degradations"]
    assert ("projectionBindingMissing", "content.collectionId") in {
        (d["reason"], d["fieldId"]) for d in degradations
    }
    for body in _bodies(gateway).values():
        assert {"match_none": {}} in _filters(body)


@pytest.mark.parametrize("bad", ["", "   ", 7, ["col-1"], {"id": "col-1"}, "x" * 129])
def test_a_collection_id_that_is_not_one_short_string_is_a_400(three_lanes, bad):
    resp = _post({"q": "x", "filters": {"collectionId": bad}})
    assert resp["statusCode"] == 400, resp["body"]
    assert "collectionId" in resp["body"]


# --- the caller's access to the collection ---------------------------------------------------


def test_a_collection_the_caller_cannot_read_matches_nothing_on_every_lane(
    three_lanes, readability
):
    _store, gateway = three_lanes
    readability.readable = False
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}})
    assert resp["statusCode"] == 200, resp["body"]
    bodies = _bodies(gateway)
    assert set(bodies) == {"assets", "segments", "entity"}
    for lane, body in bodies.items():
        assert {"match_none": {}} in _filters(body), lane
        assert {"term": {"collection_ids": "col-1"}} not in _filters(body), lane


def test_the_path_route_is_checked_too(three_lanes, readability):
    _store, gateway = three_lanes
    readability.readable = False
    resp = _post({"q": "x"}, path="/search/collections/col-1")
    assert resp["statusCode"] == 200, resp["body"]
    for body in _bodies(gateway).values():
        assert {"match_none": {}} in _filters(body)


def test_the_check_runs_once_per_request_whatever_the_lane_count(three_lanes, readability):
    _post({"q": "x", "filters": {"collectionId": "col-1"}})
    assert readability.asked == ["col-1"]


def test_no_check_without_the_filter(three_lanes, readability):
    _post({"q": "x"})
    assert readability.asked == []


def test_the_readability_keys_the_materialized_ordering(three_lanes, readability):
    """A cursor of a caller who can read the collection must not page for one who cannot."""
    from routes import content_search

    keys = []
    real = content_search.result_set_key

    def spy(**kwargs):
        keys.append(kwargs["filters"])
        return real(**kwargs)

    with patch.object(content_search, "result_set_key", side_effect=spy):
        _post({"q": "x", "filters": {"collectionId": "col-1"}})
        readability.readable = False
        _post({"q": "x", "filters": {"collectionId": "col-1"}})
    assert [k["collectionReadable"] for k in keys] == [True, False]


def test_the_id_is_part_of_the_materialized_ordering_key(three_lanes):
    from routes import content_search

    assert "collectionId" in content_search._FILTER_KEYS


# --- POST /search/collections/{id}: the Gateway's search_collection tool ----------------------

_PATH = "/search/collections/col-1"


def test_the_path_collection_becomes_the_filter(three_lanes):
    _store, gateway = three_lanes
    resp = _post({"q": "x"}, path=_PATH)
    assert resp["statusCode"] == 200, resp["body"]
    bodies = _bodies(gateway)
    assert set(bodies) == {"assets", "segments", "entity"}
    for lane, body in bodies.items():
        assert {"term": {"collection_ids": "col-1"}} in _filters(body), lane


def test_other_filters_are_kept_beside_the_path_collection(three_lanes):
    _store, gateway = three_lanes
    body = {"q": "x", "filters": {"values": {"asset.assetType": ["Video"]}}}
    resp = _post(body, path=_PATH)
    assert resp["statusCode"] == 200, resp["body"]
    for lane_body in _bodies(gateway).values():
        assert {"term": {"collection_ids": "col-1"}} in _filters(lane_body)


def test_the_same_collection_in_the_body_is_accepted(three_lanes):
    resp = _post({"q": "x", "filters": {"collectionId": "col-1"}}, path=_PATH)
    assert resp["statusCode"] == 200, resp["body"]


def test_another_collection_in_the_body_is_a_400(three_lanes):
    resp = _post({"q": "x", "filters": {"collectionId": "col-2"}}, path=_PATH)
    assert resp["statusCode"] == 400, resp["body"]
    assert "collection" in resp["body"]


def test_a_body_that_is_not_an_object_is_a_400(three_lanes):
    resp = _post(["x"], path=_PATH)
    assert resp["statusCode"] == 400, resp["body"]
