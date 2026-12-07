"""``filters.entities`` is a first-class request member the PROFILE decides what to do with.

The client sends ``{ids, typeIds}``; the server resolves them to the
profile's logical entity fields at its ``linkDepth`` and applies them to every MEDIA lane
under ``assetCombination: and`` — never to the entity lane, whose documents carry no
``entity_ids`` — or to nothing under ``none``. Either way the plan says what happened.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    EntitySettings,
    KeywordFieldBinding,
    SearchChannel,
)

from tests.search.api.routes.test_content_search_route import (
    TITLE,
    _bindings,
    _post,
    _profile,
    wired,  # noqa: F401 — pytest fixture
)

ENTITY_FIELDS = {
    "asset.entities": "entity_ids",
    "asset.entityTypes": "entity_types",
    "asset.entitiesDirect": "entity_ids_direct",
    "asset.entityTypesDirect": "entity_types_direct",
}


def _media_bindings(_tenant: str, projection: str) -> BindingProjection:
    """Both media projections bind the four entity fields; the entity projection does not."""
    base = _bindings(projection)
    if projection == "entity":
        return base
    extra = {
        logical: FieldBinding(
            field_id=logical,
            projection=projection,
            projection_revision=1,
            mapping_type="keyword",
            operation_fields={Operation.FILTER: physical, Operation.FACET: physical},
            logical_name=logical,
        )
        for logical, physical in ENTITY_FIELDS.items()
    }
    return BindingProjection(
        projection=base.projection,
        revision=base.revision,
        manifest_hash=base.manifest_hash,
        bindings={**base.bindings, **extra},
    )


def _three_lane_profile(entities: EntitySettings | None = None):
    return _profile(
        targets=("assets", "segments", "entities"),
        entities=entities or EntitySettings(),
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
            SearchChannel(
                channel_id="entity",
                projection="entity",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
    )


@pytest.fixture
def three_lanes(wired):  # noqa: F811
    store, gateway = wired
    store.latest_binding_projection.side_effect = _media_bindings
    store.list_profiles.return_value = [_three_lane_profile()]
    return store, gateway


def _bodies(gateway) -> dict[str, dict]:
    requests = gateway.execute_channels.call_args.args[0]
    return {r.channel_id: r.body for r in requests if r.dispatchable}


def _terms(body: dict) -> dict[str, list]:
    """Every `terms` clause in a compiled body, as field -> values."""
    found: dict[str, list] = {}

    def walk(node):
        if isinstance(node, dict):
            t = node.get("terms")
            if isinstance(t, dict):
                for k, v in t.items():
                    found[k] = v
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(body)
    return found


def _plan(resp) -> dict:
    return json.loads(resp["body"])["data"]["searchPlan"]


class TestAndNarrowsEveryMediaLaneAndNotTheEntityLane:
    def test_ids_and_types_become_terms_on_both_media_projections(self, three_lanes):
        _store, gateway = three_lanes
        resp = _post(
            {
                "q": "x",
                "filters": {"entities": {"ids": ["e-2", "e-1", "e-1"], "typeIds": ["person"]}},
            }
        )
        assert resp["statusCode"] == 200, resp["body"]
        bodies = _bodies(gateway)
        for lane in ("assets", "segments"):
            terms = _terms(bodies[lane])
            assert terms["entity_ids"] == ["e-1", "e-2"], lane
            assert terms["entity_types"] == ["person"], lane
        # The entity lane's documents have no entity_ids: the selection never reaches it.
        assert "entity_ids" not in _terms(bodies["entity"])
        assert "entity_types" not in _terms(bodies["entity"])

    def test_the_plan_reports_the_selection_and_the_lanes_it_narrowed(self, three_lanes):
        resp = _post({"q": "x", "filters": {"entities": {"ids": ["e-1"]}}})
        report = _plan(resp)["entityFilter"]
        assert report == {
            "ids": ["e-1"],
            "typeIds": [],
            "assetCombination": "and",
            "linkDepth": "related",
            "appliedToChannels": ["assets", "segments"],
        }

    def test_no_selection_means_no_report(self, three_lanes):
        resp = _post({"q": "x"})
        assert "entityFilter" not in _plan(resp)

    def test_the_entity_fields_need_not_be_facets(self, three_lanes):
        """A profile capability, not a clicked facet: no `fieldNotExposedByProfile`."""
        resp = _post({"q": "x", "filters": {"entities": {"ids": ["e-1"]}}})
        reasons = {(d["reason"], d["fieldId"]) for d in _plan(resp)["degradations"]}
        assert ("fieldNotExposedByProfile", "asset.entities") not in reasons


class TestNoneLeavesMediaUntouched:
    def test_no_terms_and_the_plan_says_nothing_was_narrowed(self, three_lanes):
        store, gateway = three_lanes
        store.list_profiles.return_value = [
            _three_lane_profile(EntitySettings(asset_combination="none"))
        ]
        resp = _post({"q": "x", "filters": {"entities": {"ids": ["e-1"], "typeIds": ["person"]}}})
        assert resp["statusCode"] == 200
        for body in _bodies(gateway).values():
            assert "entity_ids" not in _terms(body)
        report = _plan(resp)["entityFilter"]
        assert report["assetCombination"] == "none"
        assert report["appliedToChannels"] == []
        assert report["ids"] == ["e-1"]


class TestLinkDepthChoosesTheField:
    def test_direct_binds_to_the_direct_fields(self, three_lanes):
        store, gateway = three_lanes
        store.list_profiles.return_value = [
            _three_lane_profile(EntitySettings(link_depth="direct"))
        ]
        resp = _post({"q": "x", "filters": {"entities": {"ids": ["e-1"], "typeIds": ["topic"]}}})
        assert resp["statusCode"] == 200
        terms = _terms(_bodies(gateway)["assets"])
        assert terms["entity_ids_direct"] == ["e-1"]
        assert terms["entity_types_direct"] == ["topic"]
        assert "entity_ids" not in terms
        assert _plan(resp)["entityFilter"]["linkDepth"] == "direct"


class TestALaneThatCannotEvaluateItSaysSo:
    def test_a_projection_without_the_field_reports_its_lane(self, three_lanes):
        store, _gateway = three_lanes

        def only_assets(tenant, projection):
            full = _media_bindings(tenant, projection)
            if projection != "segment":
                return full
            return BindingProjection(
                projection=full.projection,
                revision=full.revision,
                manifest_hash=full.manifest_hash,
                bindings={k: v for k, v in full.bindings.items() if k not in ENTITY_FIELDS},
            )

        store.latest_binding_projection.side_effect = only_assets
        resp = _post({"q": "x", "filters": {"entities": {"ids": ["e-1"]}}})
        reports = [
            d
            for d in _plan(resp)["degradations"]
            if d["reason"] == "projectionBindingMissing" and d["fieldId"] == "asset.entities"
        ]
        assert reports and reports[0]["channelId"] == "segments"


class TestValidation:
    @pytest.mark.parametrize(
        "entities",
        [
            pytest.param(["e-1"], id="not-an-object"),
            pytest.param({"ids": "e-1"}, id="ids-not-a-list"),
            pytest.param({"ids": [""]}, id="empty-id"),
            pytest.param({"ids": [1]}, id="non-string-id"),
            pytest.param({"names": ["x"]}, id="unknown-member"),
            pytest.param({"ids": [f"e-{i}" for i in range(33)]}, id="too-many-ids"),
        ],
    )
    def test_malformed_selections_are_a_400(self, three_lanes, entities):
        resp = _post({"q": "x", "filters": {"entities": entities}})
        assert resp["statusCode"] == 400, resp["body"]

    def test_a_type_outside_the_profiles_scope_types_is_a_400(self, three_lanes):
        store, _gateway = three_lanes
        store.list_profiles.return_value = [
            _three_lane_profile(EntitySettings(scope_types=("person",)))
        ]
        resp = _post({"q": "x", "filters": {"entities": {"typeIds": ["topic"]}}})
        assert resp["statusCode"] == 400
        assert "person" in resp["body"]

    def test_a_type_inside_scope_types_passes(self, three_lanes):
        store, _gateway = three_lanes
        store.list_profiles.return_value = [
            _three_lane_profile(EntitySettings(scope_types=("person",)))
        ]
        assert (
            _post({"q": "x", "filters": {"entities": {"typeIds": ["person"]}}})["statusCode"] == 200
        )

    def test_an_empty_selection_is_not_a_filter(self, three_lanes):
        resp = _post({"q": "x", "filters": {"entities": {"ids": [], "typeIds": []}}})
        assert resp["statusCode"] == 200
        assert "entityFilter" not in _plan(resp)


class TestTheOrderingKeysOnTheSelection:
    def test_the_key_carries_the_normalized_selection_and_the_profiles_mode(self, three_lanes):
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post({"q": "x", "filters": {"entities": {"ids": ["b", "a", "a"]}}})
        assert key.call_args.kwargs["filters"]["entities"] == {
            "ids": ["a", "b"],
            "typeIds": [],
            "assetCombination": "and",
            "linkDepth": "related",
        }

    def test_no_selection_keys_as_before(self, three_lanes):
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post({"q": "x"})
        assert key.call_args.kwargs["filters"]["entities"] == {}
