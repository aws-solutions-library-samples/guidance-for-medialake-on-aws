"""ENTITYVIEW-047 — a relationship-sourced map must face types that can carry a point.

A ``map`` section with a ``relationshipProfile`` plots one pin per counterpart, from the
``geo`` its type's display role projected. Bound to a relationship whose far side has
no geo-capable type, it would publish cleanly and render an empty map forever. The rule
judges that against two injected facts — the relationship catalog and the set of
geo-capable types — and skips when either is unknown.

"""

from __future__ import annotations

from domain.view_semantics import (
    CODE_MAP_SOURCE,
    RelationshipContract,
    ResolutionInputs,
    validate_semantics,
)

_CATALOG = {
    "depicts": RelationshipContract(
        id="depicts",
        source_types=frozenset({"location"}),
        target_types=frozenset({"narrative-location"}),
        edge_fields=frozenset({"depictionType", "depictionScope", "startDate", "endDate"}),
    ),
    "basedIn": RelationshipContract(
        id="basedIn",
        source_types=frozenset({"person"}),
        target_types=frozenset({"location"}),
        edge_fields=frozenset({"locationRole", "note"}),
    ),
}

_RESOLVED = ResolutionInputs(
    relationship_types=_CATALOG,
    geo_types=frozenset({"location"}),
)


def _map_view(entity_type_id: str, relationship_type: str, **profile) -> dict:
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "sections": [
            {
                "id": "where",
                "component": "map",
                "relationshipProfile": {"relationshipType": relationship_type, **profile},
            }
        ],
    }


def _map_source_findings(definition: dict, inputs: ResolutionInputs = _RESOLVED) -> list:
    return [f for f in validate_semantics(definition, inputs) if f.code == CODE_MAP_SOURCE]


class TestARelationshipSourcedMap:
    def test_a_narrative_location_mapping_its_depictions_publishes(self):
        """The motivating case: the far side of `depicts` is a location, which has a point."""
        assert _map_source_findings(_map_view("narrative-location", "depicts")) == []

    def test_a_location_mapping_the_people_based_there_is_refused(self):
        findings = _map_source_findings(_map_view("location", "basedIn"))
        assert len(findings) == 1
        assert findings[0].field == "sections.0.relationshipProfile.relationshipType"
        assert "['person']" in findings[0].message
        assert findings[0].severity == "blocking"

    def test_a_person_mapping_where_they_are_based_publishes(self):
        assert _map_source_findings(_map_view("person", "basedIn")) == []

    def test_a_counterpart_filter_narrows_the_far_side_first(self):
        """The filter is how an author says which far types the section is about."""
        catalog = {
            "mentions": RelationshipContract(
                id="mentions",
                source_types=frozenset({"story"}),
                target_types=frozenset({"person", "location", "topic"}),
            )
        }
        inputs = ResolutionInputs(relationship_types=catalog, geo_types=frozenset({"location"}))
        located = _map_view("story", "mentions", counterpartTypes=["location"])
        unlocated = _map_view("story", "mentions", counterpartTypes=["person", "topic"])
        assert _map_source_findings(located, inputs) == []
        assert len(_map_source_findings(unlocated, inputs)) == 1


class TestTheRuleNeverGuesses:
    def test_unknown_geo_types_skip_the_rule(self):
        inputs = ResolutionInputs(relationship_types=_CATALOG, geo_types=None)
        assert _map_source_findings(_map_view("location", "basedIn"), inputs) == []

    def test_a_non_authoritative_catalog_skips_the_rule(self):
        """A platform view resolves against N tenant catalogs it cannot see."""
        inputs = ResolutionInputs(
            relationship_types=_CATALOG,
            geo_types=frozenset({"location"}),
            relationship_catalog_authoritative=False,
        )
        assert _map_source_findings(_map_view("location", "basedIn"), inputs) == []

    def test_an_unknown_relationship_is_rule_019s_finding_not_this_one(self):
        codes = {f.code for f in validate_semantics(_map_view("location", "nope"), _RESOLVED)}
        assert "ENTITYVIEW-019" in codes
        assert CODE_MAP_SOURCE not in codes

    def test_a_map_with_no_source_is_left_to_the_renderers_authoring_state(self):
        definition = {
            "schemaVersion": "1",
            "entityTypeId": "location",
            "scope": "tenant",
            "sections": [{"id": "where", "component": "map"}],
        }
        assert _map_source_findings(definition) == []

    def test_a_timeline_on_the_same_relationship_is_not_a_map(self):
        definition = _map_view("location", "basedIn")
        definition["sections"][0]["component"] = "timeline"
        assert _map_source_findings(definition) == []
