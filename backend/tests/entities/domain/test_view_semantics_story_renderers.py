"""The ``parts`` and ``proposals`` relationship renderers.

Each reads the edge metadata of exactly one relationship type, so each is legal only on a
``relationship-list`` bound to that type; anywhere else it is ENTITYVIEW-046. The rule needs
no catalog, so it holds even when the relationship catalog is not authoritative.
"""

from __future__ import annotations

import pytest
from domain.view_semantics import (
    CODE_STORY_RENDERER,
    STORY_RENDERER_RELATIONSHIP_TYPES,
    RelationshipContract,
    ResolutionInputs,
    blocking_findings,
    validate_semantics,
)

CATALOG = {
    "part-of-story": RelationshipContract(
        id="part-of-story",
        source_types=frozenset({"interview", "monologue"}),
        target_types=frozenset({"story"}),
    ),
    "possibly-same-story": RelationshipContract(
        id="possibly-same-story",
        source_types=frozenset({"story"}),
        target_types=frozenset({"story"}),
    ),
    "has-key-entity": RelationshipContract(
        id="has-key-entity",
        source_types=frozenset({"story"}),
        target_types=frozenset({"person", "organization", "topic", "location"}),
    ),
}

RESOLVED = ResolutionInputs(relationship_types=CATALOG)


def _story_view(section: dict) -> dict:
    return {"schemaVersion": "1", "entityTypeId": "story", "scope": "tenant", "sections": [section]}


def _section(component: str, relationship_type: str, renderer: str) -> dict:
    return {
        "id": "s",
        "component": component,
        "relationshipProfile": {"relationshipType": relationship_type, "renderer": renderer},
    }


def _codes(findings) -> list[str]:
    return [f.code for f in findings]


def test_the_code_is_046() -> None:
    assert CODE_STORY_RENDERER == "ENTITYVIEW-046"
    assert STORY_RENDERER_RELATIONSHIP_TYPES == {
        "parts": "part-of-story",
        "proposals": "possibly-same-story",
    }


@pytest.mark.parametrize(
    ("relationship_type", "renderer"),
    [("part-of-story", "parts"), ("possibly-same-story", "proposals")],
)
def test_each_renderer_is_clean_on_its_own_binding(relationship_type: str, renderer: str) -> None:
    findings = validate_semantics(
        _story_view(_section("relationship-list", relationship_type, renderer)), RESOLVED
    )
    assert findings == []


@pytest.mark.parametrize(
    ("relationship_type", "renderer"),
    [
        ("has-key-entity", "parts"),
        ("possibly-same-story", "parts"),
        ("has-key-entity", "proposals"),
        ("part-of-story", "proposals"),
    ],
)
def test_a_renderer_on_another_type_is_refused(relationship_type: str, renderer: str) -> None:
    findings = validate_semantics(
        _story_view(_section("relationship-list", relationship_type, renderer)), RESOLVED
    )
    assert _codes(findings) == ["ENTITYVIEW-046"]
    assert findings[0].field == "sections.0.relationshipProfile.renderer"
    assert blocking_findings(findings) == findings


@pytest.mark.parametrize(
    ("relationship_type", "renderer"),
    [("part-of-story", "parts"), ("possibly-same-story", "proposals")],
)
def test_a_renderer_on_a_relationship_table_is_refused(
    relationship_type: str, renderer: str
) -> None:
    findings = validate_semantics(
        _story_view(_section("relationship-table", relationship_type, renderer)), RESOLVED
    )
    assert "ENTITYVIEW-046" in _codes(findings)


def test_the_rule_holds_without_an_authoritative_catalog() -> None:
    """Catalog-free: the binding is judged by its own words, so a stale catalog does not
    disarm it."""
    stale = ResolutionInputs(relationship_types=CATALOG, relationship_catalog_authoritative=False)
    findings = validate_semantics(
        _story_view(_section("relationship-list", "has-key-entity", "parts")), stale
    )
    assert _codes(findings) == ["ENTITYVIEW-046"]


@pytest.mark.parametrize("renderer", ["list", "table", "cards", "chips", "timeline"])
def test_other_renderers_are_untouched(renderer: str) -> None:
    findings = validate_semantics(
        _story_view(_section("relationship-list", "has-key-entity", renderer)), RESOLVED
    )
    assert findings == []
