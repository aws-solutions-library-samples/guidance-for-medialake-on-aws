"""``relationshipProfile.via`` — a second hop, validated like the first.

A narrative scene's "Shot at" reads ``represents`` (production scene → narrative scene,
incoming) and then ``uses-location`` (production scene → location, outgoing) from each
production scene. The rows are the SECOND hop's edges, so its existence (019), its
reachability from the first hop (020), its edge fields (028) and its counterpart filter
(045) are judged against the second contract; a map plots the second hop's far side
(046); and the two components that draw only the first hop find ``via`` inert (012).

"""

from __future__ import annotations

from domain.view_semantics import (
    CODE_COUNTERPART_TYPE,
    CODE_EDGE_FIELD,
    CODE_INERT_CONFIG,
    CODE_MAP_SOURCE,
    CODE_RELATIONSHIP_ENDPOINT,
    CODE_RELATIONSHIP_UNKNOWN,
    RelationshipContract,
    ResolutionInputs,
    validate_semantics,
)

_CATALOG = {
    "represents": RelationshipContract(
        id="represents",
        source_types=frozenset({"production-scene"}),
        target_types=frozenset({"narrative-scene"}),
        edge_fields=frozenset({"note"}),
    ),
    "uses-location": RelationshipContract(
        id="uses-location",
        source_types=frozenset({"production-scene"}),
        target_types=frozenset({"location"}),
        edge_fields=frozenset({"note"}),
    ),
    "scheduled-on": RelationshipContract(
        id="scheduled-on",
        source_types=frozenset({"production-scene"}),
        target_types=frozenset({"shoot-day"}),
        edge_fields=frozenset({"note"}),
    ),
    "set-in": RelationshipContract(
        id="set-in",
        source_types=frozenset({"narrative-scene"}),
        target_types=frozenset({"narrative-location"}),
        edge_fields=frozenset({"note"}),
    ),
    "depicts": RelationshipContract(
        id="depicts",
        source_types=frozenset({"location", "person", "asset"}),
        target_types=frozenset({"narrative-location", "character"}),
        edge_fields=frozenset({"depictionType", "depictionScope", "startDate", "endDate"}),
    ),
}

_RESOLVED = ResolutionInputs(relationship_types=_CATALOG, geo_types=frozenset({"location"}))


def _view(component: str = "relationship-list", **profile) -> dict:
    base = {"relationshipType": "represents"}
    base.update(profile)
    return {
        "schemaVersion": "1",
        "entityTypeId": "narrative-scene",
        "scope": "tenant",
        "sections": [{"id": "shot-at", "component": component, "relationshipProfile": base}],
    }


def _via(relationship_type: str = "uses-location", direction: str = "outgoing") -> dict:
    return {"relationshipType": relationship_type, "direction": direction}


def _findings(definition: dict, inputs: ResolutionInputs = _RESOLVED) -> list:
    return list(validate_semantics(definition, inputs))


class TestALegalSecondHop:
    def test_shot_at_from_a_narrative_scene_publishes_clean(self):
        findings = _findings(_view(via=_via(), edgeFields=["note"], counterpartTypes=["location"]))
        assert findings == []

    def test_a_map_on_the_second_hop_faces_its_points(self):
        """046 reads the SECOND hop's far side: locations, which carry a point."""
        assert [f for f in _findings(_view("map", via=_via())) if f.code == CODE_MAP_SOURCE] == []


class TestTheSecondHopIsJudgedLikeTheFirst:
    def test_an_unknown_via_type_is_019_at_the_via_path(self):
        findings = _findings(_view(via=_via("shotAt")))
        assert [(f.code, f.field) for f in findings] == [
            (CODE_RELATIONSHIP_UNKNOWN, "sections.0.relationshipProfile.via.relationshipType")
        ]

    def test_a_deprecated_via_type_is_019_and_still_judged(self):
        catalog = dict(_CATALOG)
        catalog["uses-location"] = RelationshipContract(
            id="uses-location",
            source_types=frozenset({"production-scene"}),
            target_types=frozenset({"location"}),
            edge_fields=frozenset({"note"}),
            deprecated=True,
        )
        findings = _findings(
            _view(via=_via(), edgeFields=["take"]),
            ResolutionInputs(relationship_types=catalog, geo_types=frozenset({"location"})),
        )
        assert {f.code for f in findings} == {CODE_RELATIONSHIP_UNKNOWN, CODE_EDGE_FIELD}

    def test_a_second_hop_no_first_hop_counterpart_can_start_is_020(self):
        """`set-in` starts from a narrative scene; the first hop reaches production scenes."""
        findings = _findings(_view(via=_via("set-in")))
        assert [(f.code, f.field) for f in findings] == [
            (CODE_RELATIONSHIP_ENDPOINT, "sections.0.relationshipProfile.via.relationshipType")
        ]
        assert "['production-scene']" in findings[0].message

    def test_the_direction_is_honoured_not_derived(self):
        """Read incoming, `uses-location` starts from a LOCATION — not reachable here."""
        findings = _findings(_view(via=_via("uses-location", "incoming")))
        assert [f.code for f in findings] == [CODE_RELATIONSHIP_ENDPOINT]

    def test_edge_fields_are_the_second_hops(self):
        ok = _findings(_view(via=_via(), edgeFields=["note"]))
        assert ok == []
        bad = _findings(
            _view(via=_via("depicts"), relationshipType="represents", edgeFields=["note"])
        )
        assert CODE_EDGE_FIELD in {f.code for f in bad}

    def test_the_counterpart_filter_is_the_second_hops_far_side(self):
        findings = _findings(_view(via=_via(), counterpartTypes=["shoot-day"]))
        assert [(f.code, f.field) for f in findings] == [
            (CODE_COUNTERPART_TYPE, "sections.0.relationshipProfile.counterpartTypes")
        ]

    def test_a_map_on_a_second_hop_without_points_is_046_at_the_via_path(self):
        findings = [
            f
            for f in _findings(_view("map", via=_via("scheduled-on")))
            if f.code == CODE_MAP_SOURCE
        ]
        assert [f.field for f in findings] == [
            "sections.0.relationshipProfile.via.relationshipType"
        ]
        assert "['shoot-day']" in findings[0].message


class TestComponentsThatDrawOnlyTheFirstHop:
    def test_via_is_inert_on_hierarchy_cards_and_the_sequence_strip(self):
        for component in ("hierarchy-cards", "sequence-strip"):
            findings = _findings(_view(component, via=_via()))
            inert = [f for f in findings if f.code == CODE_INERT_CONFIG]
            assert [f.field for f in inert] == ["sections.0.relationshipProfile.via"], component


class TestANonAuthoritativeCatalogStaysSilent:
    def test_a_platform_view_judges_no_hop(self):
        inputs = ResolutionInputs(
            relationship_types=_CATALOG,
            relationship_catalog_authoritative=False,
            geo_types=frozenset({"location"}),
        )
        assert _findings(_view(via=_via("shotAt")), inputs) == []
