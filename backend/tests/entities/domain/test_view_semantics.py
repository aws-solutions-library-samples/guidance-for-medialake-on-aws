"""The semantic validator's rules, one class per rule.

Pure-domain: no AWS, no moto, no fixtures beyond a definition factory. Every row
asserts on the returned findings list, and every rule has BOTH directions — a
violation that fires and a legal shape that does not. A rule with only the
negative direction passes just as well when it refuses everything.

The two properties that carry the most weight, because they are the ones a green
suite could otherwise hide:

* **skipping is not passing.** Field-level rules skip when the type's field set is
  unresolvable, and `unresolved_field_set` reports it. A test that only checked
  "no findings" would call an unchecked definition valid.
* **a draft may violate the publish-only rules.** `validate_semantics` must NOT
  fire them, or the editor becomes unusable mid-composition.

"""

from __future__ import annotations

import pytest
from domain.view_semantics import (
    CODE_DUPLICATE_SECTION_ID,
    COMPONENT_CONTRACTS,
    MAX_VISIBLE_SECTIONS,
    SEVERITY_BLOCKING,
    SEVERITY_WARNING,
    WORKFLOW_RULE_IS_ADVISORY,
    FieldSet,
    RelationshipContract,
    ResolutionInputs,
    blocking_findings,
    publish_gate_findings,
    table_row_types,
    unresolved_field_set,
    validate_semantics,
)


def _definition(**overrides):
    """A minimal SEMANTICALLY valid definition: one visible content section."""
    base = {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "sections": [
            {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
        ],
    }
    base.update(overrides)
    return base


def _codes(findings) -> list[str]:
    return [f.code for f in findings]


PERSON_FIELDS = FieldSet(
    names=frozenset({"name", "birthDate", "coordinates", "score"}),
    types={
        "name": "string",
        "birthDate": "date",
        "coordinates": "geoPoint",
        "score": "number",
    },
)

CATALOG = {
    "appearsIn": RelationshipContract(
        id="appearsIn",
        source_types=frozenset({"person"}),
        target_types=frozenset({"organization"}),
    ),
    "partOf": RelationshipContract(
        id="partOf",
        source_types=frozenset({"location"}),
        target_types=frozenset({"location"}),
    ),
    "retired": RelationshipContract(id="retired", deprecated=True),
}

#: The tenant's filterable ASSET fields — a DIFFERENT universe from the entity
#: type's fields, which is the whole point: ``savedFilters`` filter assets.
#: ``role`` is deliberately here and deliberately NOT a person field.
ASSET_PREDICATES = frozenset({"role", "assetType", "createdAt"})

RESOLVED = ResolutionInputs(
    field_sets={"person": PERSON_FIELDS},
    relationship_types=CATALOG,
    asset_predicate_fields=ASSET_PREDICATES,
)


# ---------------------------------------------------------------------------


class TestTheBaselineIsClean:
    def test_a_minimal_definition_has_no_findings(self):
        assert validate_semantics(_definition(), RESOLVED) == []

    def test_and_it_passes_the_publish_gate(self):
        assert blocking_findings(publish_gate_findings(_definition(), RESOLVED)) == []

    def test_an_empty_definition_is_not_a_crash(self):
        # The revalidation worker runs this over STORED bodies of any age.
        assert validate_semantics({}, RESOLVED) == []
        assert validate_semantics(None, RESOLVED) == []


class TestInertConfiguration:
    """ENTITYVIEW-012 — a section must not carry a block its component ignores."""

    def test_a_relationship_profile_on_a_field_group_is_inert(self):
        # Two shipped seeds did exactly this and the sections rendered nothing.
        # The closed schema cannot express it.
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "t",
                        "component": "field-group",
                        "bindings": {"fields": ["birthDate"]},
                        "relationshipProfile": {"relationshipType": "appearsIn"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-012" in _codes(findings)
        assert findings[0].field == "sections.0.relationshipProfile"

    def test_a_relationship_profile_on_a_timeline_or_map_is_a_source_not_inert(self):
        for component in ("timeline", "map"):
            findings = validate_semantics(
                _definition(
                    sections=[
                        {
                            "id": "t",
                            "component": component,
                            "relationshipProfile": {"relationshipType": "appearsIn"},
                        }
                    ]
                ),
                RESOLVED,
            )
            assert not [
                f
                for f in findings
                if f.code == "ENTITYVIEW-012" and "relationshipProfile" in f.field
            ], component

    def test_a_size_preset_off_the_map_is_inert(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "g",
                        "component": "field-group",
                        "bindings": {"fields": ["birthDate"]},
                        "style": {"size": "hero"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert [f.field for f in findings if f.code == "ENTITYVIEW-012"] == [
            "sections.0.style.size"
        ]

    def test_empty_handling_flags_are_inert_where_nothing_honours_them(self):
        for component in ("timeline", "map", "sequence-strip", "hierarchy-cards", "entity-graph"):
            findings = validate_semantics(
                _definition(
                    sections=[
                        {
                            "id": "t",
                            "component": component,
                            "hideEmptyFields": False,
                            "hideWhenEmpty": True,
                        }
                    ]
                ),
                RESOLVED,
            )
            assert {f.field for f in findings if f.code == "ENTITYVIEW-012"} >= {
                "sections.0.hideEmptyFields",
                "sections.0.hideWhenEmpty",
            }, component

    def test_an_asset_gallery_honours_hide_when_empty_but_not_hide_empty_fields(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "g",
                        "component": "asset-gallery",
                        "hideEmptyFields": True,
                        "hideWhenEmpty": True,
                    }
                ]
            ),
            RESOLVED,
        )
        assert [f.field for f in findings if f.code == "ENTITYVIEW-012"] == [
            "sections.0.hideEmptyFields"
        ]

    def test_the_components_that_read_rows_or_fields_honour_both_flags(self):
        for component, extra in (
            ("metadata-table", {"bindings": {"namespace": "ns"}}),
            ("field-group", {"bindings": {"fields": ["birthDate"]}}),
            ("relationship-list", {"relationshipProfile": {"relationshipType": "appearsIn"}}),
            ("relationship-table", {"relationshipProfile": {"relationshipType": "appearsIn"}}),
            ("asset-table", {}),
        ):
            findings = validate_semantics(
                _definition(
                    sections=[
                        {
                            "id": "s",
                            "component": component,
                            "hideEmptyFields": False,
                            "hideWhenEmpty": True,
                            **extra,
                        }
                    ]
                ),
                RESOLVED,
            )
            assert not [f for f in findings if f.code == "ENTITYVIEW-012"], component

    def test_page_wide_section_defaults_are_never_inert(self):
        findings = validate_semantics(
            _definition(
                sectionDefaults={"hideEmptyFields": False, "hideWhenEmpty": True},
                sections=[{"id": "t", "component": "timeline"}],
            ),
            RESOLVED,
        )
        assert not [f for f in findings if f.code == "ENTITYVIEW-012"]

    def test_a_metadata_table_may_name_the_fields_it_shows_without_a_warning(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "m",
                        "component": "metadata-table",
                        "bindings": {"namespace": "ns", "fields": ["runtime", "synopsis"]},
                    }
                ]
            ),
            RESOLVED,
        )
        assert findings == []

    def test_a_relationship_profile_on_the_inline_entity_graph_is_inert(self):
        """`entity-graph` is EVERY relationship type at once — which is the whole reason
        it exists beside the per-type sections — so binding it to one is a contradiction,
        and the section would render the same neighbourhood either way."""
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "eg",
                        "component": "entity-graph",
                        "relationshipProfile": {"relationshipType": "appearsIn"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-012" in _codes(findings)
        assert findings[0].field == "sections.0.relationshipProfile"

    def test_but_a_relationship_profile_on_a_relationship_table_is_consumed(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-table",
                        "relationshipProfile": {"relationshipType": "appearsIn"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-012" not in _codes(findings)

    def test_saved_filters_on_a_non_asset_section_are_inert(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "t",
                        "component": "timeline",
                        "savedFilters": [{"label": "x", "predicate": {"field": "score"}}],
                    }
                ]
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-012" in _codes(findings)

    def test_an_EMPTY_saved_filters_block_is_still_inert(self):
        """Presence, not truthiness — symmetric with ``relationshipProfile``. One
        rule reading truthiness while its twin reads presence is how the two drift,
        and an empty block on a timeline is still configuration the runtime ignores.
        """
        findings = validate_semantics(
            _definition(sections=[{"id": "t", "component": "timeline", "savedFilters": []}]),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-012"]
        assert findings[0].field == "sections.0.savedFilters"

    def test_a_relationship_profile_on_hierarchy_cards_is_NOT_inert(self):
        """The inversion the review forced, and the reason it matters.

        ``hierarchy-cards`` issues zero requests, which is what made a
        ``relationshipProfile`` on it look inert — but ``hierarchyCards()`` reads
        ``relationshipProfile.relationshipType`` to select WHICH ancestry chain to
        draw. Refusing it made the shipped ``entity-view-archetype-hierarchy``
        un-importable by any tenant: its first section is exactly this shape, at
        ``scope: tenant`` where no relaxation applies.

        ``partOf`` is location↔location, so a Person view still gets the endpoint
        finding — a different rule, correctly firing.
        """
        findings = validate_semantics(
            {
                "schemaVersion": "1",
                "entityTypeId": "location",
                "sections": [
                    {
                        "id": "h",
                        "component": "hierarchy-cards",
                        "relationshipProfile": {"relationshipType": "partOf"},
                    }
                ],
            },
            ResolutionInputs(relationship_types=CATALOG),
        )
        assert _codes(findings) == []


class TestGrouping:
    """ENTITYVIEW-013 — all-or-nothing, and every named group must exist."""

    def test_a_placement_naming_a_missing_group_is_refused(self):
        findings = validate_semantics(
            _definition(
                groups=[{"id": "g1", "label": "Details"}],
                sections=[{"id": "a", "component": "field-group", "placement": {"group": "ghost"}}],
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-013"]
        assert findings[0].rule == "group-exists"

    def test_mixing_grouped_and_groupless_content_sections_is_refused(self):
        findings = validate_semantics(
            _definition(
                groups=[{"id": "g1", "label": "Details"}],
                sections=[
                    {"id": "a", "component": "field-group", "placement": {"group": "g1"}},
                    {"id": "b", "component": "timeline", "placement": {"zone": "b"}},
                ],
            ),
            RESOLVED,
        )
        rules = [f.rule for f in findings]
        assert "all-or-nothing-grouping" in rules
        assert findings[0].field == "sections.1.placement"

    def test_a_fully_groupless_zoned_view_is_legal(self):
        # DESIGN's Location reference: groupless, zone-assigning. A later change
        # relaxed the contract specifically to allow it.
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "a", "component": "field-group", "placement": {"zone": "a"}},
                    {"id": "b", "component": "timeline", "placement": {"zone": "b"}},
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_fully_grouped_view_is_legal(self):
        findings = validate_semantics(
            _definition(
                groups=[{"id": "g1", "label": "D"}],
                sections=[
                    {"id": "a", "component": "field-group", "placement": {"group": "g1"}},
                    {"id": "b", "component": "timeline", "placement": {"group": "g1"}},
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_rail_section_is_outside_the_grouping_question(self):
        # The rail is not in the content region, so it neither needs a group nor
        # breaks all-or-nothing.
        findings = validate_semantics(
            _definition(
                groups=[{"id": "g1", "label": "D"}],
                sections=[
                    {"id": "rail", "component": "field-group", "placement": {"rail": True}},
                    {"id": "a", "component": "timeline", "placement": {"group": "g1"}},
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []


class TestGraphRules:
    def test_a_default_depth_outside_the_allowed_subset_is_refused(self):
        findings = validate_semantics(
            _definition(
                graph={
                    "enabled": True,
                    "defaultDepth": 4,
                    "allowedDepths": [1, 2],
                    "launchPoints": {"headerAction": True},
                }
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-014"]

    def test_a_default_depth_inside_the_subset_is_legal(self):
        findings = validate_semantics(
            _definition(
                graph={
                    "enabled": True,
                    "defaultDepth": 2,
                    "allowedDepths": [1, 2],
                    "launchPoints": {"headerAction": True},
                }
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_an_enabled_graph_with_no_launch_point_is_refused(self):
        findings = validate_semantics(_definition(graph={"enabled": True}), RESOLVED)
        assert _codes(findings) == ["ENTITYVIEW-015"]
        assert findings[0].rule == "launch-point-required"

    def test_a_disabled_graph_needs_no_launch_point(self):
        assert validate_semantics(_definition(graph={"enabled": False}), RESOLVED) == []

    def test_launcher_section_without_a_graph_launcher_section_is_refused(self):
        findings = validate_semantics(
            _definition(graph={"enabled": True, "launchPoints": {"launcherSection": True}}),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-015"]
        assert findings[0].rule == "launcher-section-required"

    def test_launcher_section_with_one_is_legal(self):
        findings = validate_semantics(
            _definition(
                graph={"enabled": True, "launchPoints": {"launcherSection": True}},
                sections=[
                    {"id": "bio", "component": "field-group"},
                    {"id": "g", "component": "graph-launcher"},
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_hidden_graph_launcher_does_not_satisfy_the_requirement(self):
        findings = validate_semantics(
            _definition(
                graph={"enabled": True, "launchPoints": {"launcherSection": True}},
                sections=[
                    {"id": "bio", "component": "field-group"},
                    {"id": "g", "component": "graph-launcher", "visible": False},
                ],
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-015" in _codes(findings)

    def test_an_unknown_allow_list_member_is_refused(self):
        findings = validate_semantics(
            _definition(
                graph={
                    "enabled": True,
                    "launchPoints": {"headerAction": True},
                    "relationshipTypeAllowList": ["appearsIn", "nope"],
                }
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-019"]
        assert findings[0].field == "graph.relationshipTypeAllowList.1"


class TestActionSlots:
    def test_an_orphaned_section_slot_is_refused(self):
        findings = validate_semantics(
            _definition(
                actions=[
                    {
                        "placement": "section",
                        "actionType": "workflow-trigger",
                        "workflowId": "wf-1",
                        "sectionId": "ghost",
                    }
                ]
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-016" in _codes(findings)

    def test_a_header_slot_needs_no_section(self):
        findings = validate_semantics(
            _definition(
                actions=[
                    {"placement": "header", "actionType": "workflow-trigger", "workflowId": "w"}
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_selection_slot_on_a_non_asset_section_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "bio", "component": "field-group"}],
                actions=[
                    {
                        "placement": "selection",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "bio",
                    }
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-017"]

    @pytest.mark.parametrize("component", ["asset-gallery", "asset-table"])
    def test_a_selection_slot_on_an_asset_section_is_legal(self, component):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "a", "component": component}],
                actions=[
                    {
                        "placement": "selection",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "a",
                    }
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    # -- ENTITYVIEW-039, the row placement's containment rule ----------

    @pytest.mark.parametrize(
        "component",
        [
            "field-group",
            "metadata-table",
            "asset-gallery",
            "relationship-list",
            "sequence-strip",
            "hierarchy-cards",
            "timeline",
            "map",
            "graph-launcher",
            "help-block",
        ],
    )
    def test_a_row_slot_on_a_section_with_no_rows_is_refused(self, component):
        """The sibling of 017, and it exists for the same reason: without it a row slot on
        any of these published cleanly and then NOTHING drew it. A silent drop is worse than
        a refusal — the author sees a saved action and no affordance, with nothing anywhere
        naming why.

        Note the list is deliberately not "components with no repeating items":
        ``asset-gallery``, ``relationship-list`` and ``sequence-strip`` all repeat items
        with a counterpart id, and are still refused, because a "row" is the table-row
        container the UX contract puts the per-row ``⋯`` overflow in and they have none.
        Widening ``offers_rows`` later is safe; it must be done in step with a renderer
        that actually draws the affordance.
        """
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                    {"id": "x", "component": component},
                ],
                actions=[
                    {
                        "placement": "row",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "x",
                    }
                ],
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-039" in _codes(findings)

    @pytest.mark.parametrize("component", ["asset-table", "relationship-table"])
    def test_a_row_slot_on_a_table_section_is_legal(self, component):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "t", "component": component}],
                actions=[
                    {
                        "placement": "row",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "t",
                    }
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_the_row_rule_blocks_the_publish(self):
        """BLOCKING, not advisory. Unlike ENTITYVIEW-027 this is fully decidable from the
        document alone — the section and its component are both right there — so there is
        no unperformable-lookup argument for letting it through."""
        from domain.view_semantics import SEVERITY_BLOCKING

        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                    {"id": "g", "component": "asset-gallery"},
                ],
                actions=[
                    {
                        "placement": "row",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "g",
                    }
                ],
            ),
            RESOLVED,
        )
        row_findings = [f for f in findings if f.code == "ENTITYVIEW-039"]
        assert len(row_findings) == 1
        assert row_findings[0].severity == SEVERITY_BLOCKING
        assert row_findings[0].field == "actions.0.sectionId"
        assert row_findings[0].rule == "row-on-row-section"

    def test_an_orphaned_row_slot_reports_the_ORPHAN_not_the_component(self):
        """One finding, not two. A section that does not exist has no component to judge, so
        016 fires and 039 must not pile a second, misleading sentence on top of it."""
        findings = validate_semantics(
            _definition(
                actions=[
                    {
                        "placement": "row",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "ghost",
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-016"]

    def test_a_hidden_table_section_still_accepts_a_row_slot(self):
        """Containment is structural. Whether the section renders is a different question
        (rules 024/025 own visibility), and refusing here would make toggling a section
        invisible silently invalidate an unrelated action."""
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                    {"id": "t", "component": "asset-table", "visible": False},
                ],
                actions=[
                    {
                        "placement": "row",
                        "actionType": "workflow-trigger",
                        "workflowId": "w",
                        "sectionId": "t",
                    }
                ],
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_the_row_component_set_is_exactly_the_two_tables(self):
        """A pin on the SET, not on a behaviour, because narrowing it is a contract change
        and widening it must be done in step with the renderer. A component added to
        ``COMPONENT_CONTRACTS`` with ``offers_rows=True`` and no row affordance would
        otherwise pass every other row above."""
        from domain.view_semantics import ROW_COMPONENTS

        assert frozenset({"asset-table", "relationship-table"}) == ROW_COMPONENTS

    def test_row_and_selection_legality_are_different_questions(self):
        """`asset-gallery` offers selection and no rows; `relationship-table` offers rows
        and no selection. If either rule were written against the other's set, one of these
        two would be wrong."""
        from domain.view_semantics import ASSET_COMPONENTS, ROW_COMPONENTS

        assert "asset-gallery" in ASSET_COMPONENTS
        assert "asset-gallery" not in ROW_COMPONENTS
        assert "relationship-table" in ROW_COMPONENTS
        assert "relationship-table" not in ASSET_COMPONENTS


class TestWorkflowReferencesAreAdvisory:
    """ENTITYVIEW-027 — cannot be blocking until the workflow projection exists."""

    def test_no_projection_means_no_finding_at_all(self):
        # `known_workflow_ids=None` is the state until 3.6. A reference cannot be
        # refuted, so it must not be reported as broken.
        findings = validate_semantics(
            _definition(
                actions=[
                    {"placement": "header", "actionType": "workflow-trigger", "workflowId": "wf"}
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_with_a_projection_an_unknown_workflow_warns_but_does_not_block(self):
        inputs = ResolutionInputs(
            field_sets={"person": PERSON_FIELDS},
            relationship_types=CATALOG,
            known_workflow_ids=frozenset({"wf-known"}),
        )
        findings = validate_semantics(
            _definition(
                actions=[
                    {
                        "placement": "header",
                        "actionType": "workflow-trigger",
                        "workflowId": "wf-missing",
                    }
                ]
            ),
            inputs,
        )
        assert _codes(findings) == ["ENTITYVIEW-027"]
        assert findings[0].severity == SEVERITY_WARNING
        assert blocking_findings(findings) == []

    def test_the_advisory_flag_is_the_one_place_that_changes(self):
        # The workflow projection flips WORKFLOW_RULE_IS_ADVISORY; this row pins the current
        # state so the promotion is deliberate rather than incidental.
        assert WORKFLOW_RULE_IS_ADVISORY is True

    def test_a_known_workflow_produces_nothing(self):
        inputs = ResolutionInputs(relationship_types=CATALOG, known_workflow_ids=frozenset({"wf"}))
        findings = validate_semantics(
            _definition(
                actions=[
                    {"placement": "header", "actionType": "workflow-trigger", "workflowId": "wf"}
                ]
            ),
            inputs,
        )
        assert _codes(findings) == []


class TestRelationshipRules:
    def test_an_unpublished_relationship_type_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {"relationshipType": "invented"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-019"]

    def test_a_deprecated_relationship_type_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {"relationshipType": "retired"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-019"]
        assert "deprecated" in findings[0].message

    def test_a_relationship_that_cannot_touch_this_type_is_refused(self):
        # `partOf` is location→location; a Person view binding it can never have
        # rows, which is the reader-visible consequence the message states.
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {"relationshipType": "partOf"},
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-020"]

    def test_a_counterpart_filter_outside_the_endpoint_set_is_refused(self):
        # `appearsIn` is person -> organization; asking the section for `location`
        # counterparts is a filter that leaves it without rows (ENTITYVIEW-045).
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {
                            "relationshipType": "appearsIn",
                            "counterpartTypes": ["organization", "location"],
                        },
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-045"]
        assert findings[0].field == "sections.0.relationshipProfile.counterpartTypes"
        assert "['location']" in findings[0].message

    def test_a_counterpart_filter_inside_the_endpoint_set_is_clean(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {
                            "relationshipType": "appearsIn",
                            "counterpartTypes": ["organization"],
                        },
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_either_endpoint_satisfies_the_rule(self):
        # Direction is DERIVED at render from these same sets, so
        # requiring one specific side here would contradict the renderer.
        findings = validate_semantics(
            {
                "schemaVersion": "1",
                "entityTypeId": "organization",
                "sections": [
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {"relationshipType": "appearsIn"},
                    }
                ],
            },
            ResolutionInputs(relationship_types=CATALOG),
        )
        assert _codes(findings) == []

    def test_no_catalog_means_the_rules_skip(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-list",
                        "relationshipProfile": {"relationshipType": "invented"},
                    }
                ]
            ),
            ResolutionInputs(relationship_types=None),
        )
        assert _codes(findings) == []

    def test_preview_size_above_page_size_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-table",
                        "relationshipProfile": {
                            "relationshipType": "appearsIn",
                            "pageSize": 10,
                            "previewSize": 25,
                        },
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-018"]

    def test_preview_size_within_page_size_is_legal(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "r",
                        "component": "relationship-table",
                        "relationshipProfile": {
                            "relationshipType": "appearsIn",
                            "pageSize": 25,
                            "previewSize": 5,
                        },
                    }
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []


class TestEdgeMetadataAgainstTheRelationshipContract:
    """ENTITYVIEW-028 — the AC's "edge-metadata against relationship contracts".

    ``edgeFields`` selects the columns the relationship table renders, one
    per entry. A name the edge does not carry ships a permanently empty column
    under a confident header, which is why this blocks rather than warns.
    """

    _WITH_EDGES = ResolutionInputs(
        relationship_types={
            "appearsIn": RelationshipContract(
                id="appearsIn",
                source_types=frozenset({"person"}),
                target_types=frozenset({"organization"}),
                edge_fields=frozenset({"role", "credit", "year"}),
            ),
            "unknownEdges": RelationshipContract(
                id="unknownEdges",
                source_types=frozenset({"person"}),
                edge_fields=None,
            ),
            "noEdges": RelationshipContract(
                id="noEdges",
                source_types=frozenset({"person"}),
                edge_fields=frozenset(),
            ),
        }
    )

    @staticmethod
    def _bound(relationship_type: str, edge_fields: list[str]) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r",
                    "component": "relationship-table",
                    "relationshipProfile": {
                        "relationshipType": relationship_type,
                        "edgeFields": edge_fields,
                    },
                }
            ],
        }

    def test_declared_edge_fields_are_legal(self):
        definition = self._bound("appearsIn", ["role", "year"])
        assert _codes(validate_semantics(definition, self._WITH_EDGES)) == []

    def test_an_undeclared_edge_field_is_refused(self):
        definition = self._bound("appearsIn", ["role", "invented"])
        findings = validate_semantics(definition, self._WITH_EDGES)
        assert _codes(findings) == ["ENTITYVIEW-028"]
        # Addressed to the offending ENTRY, not the section: the inspector marks
        # one chip, and the second entry is the bad one.
        assert findings[0].field == "sections.0.relationshipProfile.edgeFields.1"
        assert "invented" in findings[0].message

    def test_every_undeclared_entry_is_reported(self):
        definition = self._bound("appearsIn", ["nope", "role", "alsoNope"])
        findings = validate_semantics(definition, self._WITH_EDGES)
        assert [f.field for f in findings] == [
            "sections.0.relationshipProfile.edgeFields.0",
            "sections.0.relationshipProfile.edgeFields.2",
        ]

    def test_unknown_edge_metadata_skips_the_rule(self):
        """``None`` = the relationship schema could not be resolved. Never-false-flag
        applies here exactly as it does to entity field sets."""
        definition = self._bound("unknownEdges", ["anything", "at", "all"])
        assert _codes(validate_semantics(definition, self._WITH_EDGES)) == []

    def test_a_relationship_with_NO_edge_metadata_refuses_every_entry(self):
        """The distinction ``None`` exists to preserve: an empty frozenset is a
        POSITIVE claim that this relationship carries no edge metadata, and then
        every entry really is wrong."""
        definition = self._bound("noEdges", ["role"])
        findings = validate_semantics(definition, self._WITH_EDGES)
        assert _codes(findings) == ["ENTITYVIEW-028"]
        assert "none" in findings[0].message

    def test_a_deprecated_type_does_not_hide_its_edge_field_problems(self):
        """The row is PRESENT, so its edge metadata is knowable — an author
        migrating off a deprecated type should see the column problems in the same
        pass rather than discovering them one save at a time."""
        inputs = ResolutionInputs(
            relationship_types={
                "retiredWithEdges": RelationshipContract(
                    id="retiredWithEdges",
                    source_types=frozenset({"person"}),
                    deprecated=True,
                    edge_fields=frozenset({"role"}),
                )
            }
        )
        findings = validate_semantics(self._bound("retiredWithEdges", ["invented"]), inputs)
        assert _codes(findings) == ["ENTITYVIEW-019", "ENTITYVIEW-028"]

    def test_the_rule_needs_no_field_set(self):
        """Edge metadata belongs to the RELATIONSHIP, not to the entity type, so an
        unresolvable entity field set must not silence it."""
        definition = self._bound("appearsIn", ["invented"])
        assert _codes(validate_semantics(definition, self._WITH_EDGES)) == ["ENTITYVIEW-028"]

    def test_a_non_authoritative_catalog_skips_it_with_the_rest(self):
        """It is a catalog-derived rule, so it relaxes with the others for a
        platform-scope definition."""
        untrusted = ResolutionInputs(
            relationship_types=self._WITH_EDGES.relationship_types,
            relationship_catalog_authoritative=False,
        )
        assert _codes(validate_semantics(self._bound("appearsIn", ["invented"]), untrusted)) == []


class TestTableColumns:
    """``relationshipProfile.tableColumns`` — the columns a relationship table draws.

    Three rules read it: an ``edge`` column names the link's fields (``028``, the same rule
    ``edgeFields`` gets), a ``target`` or ``length`` column names the linked entity's
    fields (``049``), and the list is inert on a component that draws no table (``012``).
    """

    _INPUTS = ResolutionInputs(
        field_sets={
            "person": PERSON_FIELDS,
            "interview": FieldSet(names=frozenset({"startTime", "endTime", "format"})),
            "story": FieldSet(names=frozenset({"startAt", "endAt"})),
        },
        relationship_types={
            "hasParticipant": RelationshipContract(
                id="hasParticipant",
                source_types=frozenset({"interview", "story"}),
                target_types=frozenset({"person"}),
                edge_fields=frozenset({"role", "note"}),
            ),
            "mixedWithAssets": RelationshipContract(
                id="mixedWithAssets",
                source_types=frozenset({"interview", "asset"}),
                target_types=frozenset({"person"}),
                edge_fields=frozenset({"role"}),
            ),
            "mixedWithScenes": RelationshipContract(
                id="mixedWithScenes",
                source_types=frozenset({"interview", "scene"}),
                target_types=frozenset({"person"}),
                edge_fields=frozenset({"role"}),
            ),
        },
    )

    @staticmethod
    def _table(columns: list[dict], *, component="relationship-table", **profile) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r",
                    "component": component,
                    "relationshipProfile": {
                        "relationshipType": "hasParticipant",
                        "tableColumns": columns,
                        **profile,
                    },
                }
            ],
        }

    def test_a_mixed_table_of_declared_fields_is_legal(self):
        definition = self._table(
            [
                {"source": "type"},
                {"source": "target", "fields": ["startTime", "startAt"], "label": "Start"},
                {"source": "target", "fields": ["endTime", "endAt"], "label": "End"},
                {
                    "source": "length",
                    "fields": ["startTime", "startAt"],
                    "endFields": ["endTime", "endAt"],
                },
                {"source": "edge", "fields": ["role"]},
                {"source": "linked"},
            ]
        )
        assert _codes(validate_semantics(definition, self._INPUTS)) == []

    def test_an_edge_column_is_judged_like_edge_fields(self):
        definition = self._table([{"source": "edge", "fields": ["role", "invented"]}])
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-028"]
        assert findings[0].field == "sections.0.relationshipProfile.tableColumns.0.fields.1"

    def test_a_list_with_no_declared_name_is_refused(self):
        definition = self._table(
            [
                {"source": "target", "fields": ["invented", "alsoInvented"]},
                {"source": "length", "fields": ["startAt"], "endFields": ["nope"]},
            ]
        )
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-049", "ENTITYVIEW-049"]
        # Addressed to the LIST: no one name in it is the wrong one, the whole list is.
        assert [f.field for f in findings] == [
            "sections.0.relationshipProfile.tableColumns.0.fields",
            "sections.0.relationshipProfile.tableColumns.1.endFields",
        ]
        assert findings[0].rule == "target-field-exists"
        assert findings[0].severity == SEVERITY_BLOCKING
        assert "alsoInvented" in findings[0].message

    def test_one_declared_name_carries_its_alternatives(self):
        """The list is tried in order, so a name that is there for another type is not a
        mistake. Judging each name refused `startTime, startAt, startsAt` on a table
        filtered to interviews, which is exactly what the list is for."""
        columns = [
            {"source": "target", "fields": ["startTime", "startAt", "startsAt"]},
            {
                "source": "length",
                "fields": ["startTime", "startsAt"],
                "endFields": ["endsAt", "endTime"],
            },
        ]
        assert _codes(validate_semantics(self._table(columns), self._INPUTS)) == []
        filtered = self._table(columns, counterpartTypes=["interview"])
        assert _codes(validate_semantics(filtered, self._INPUTS)) == []

    def test_a_field_of_the_page_type_is_not_a_field_of_the_rows(self):
        """``birthDate`` is a PERSON field; the rows are interviews and stories."""
        definition = self._table([{"source": "target", "fields": ["birthDate"]}])
        assert _codes(validate_semantics(definition, self._INPUTS)) == ["ENTITYVIEW-049"]

    def test_a_counterpart_filter_narrows_the_types_judged(self):
        """With the section filtered to stories, an interview-only field is always empty."""
        columns = [{"source": "target", "fields": ["startTime"]}]
        assert _codes(validate_semantics(self._table(columns), self._INPUTS)) == []
        filtered = self._table(columns, counterpartTypes=["story"])
        assert _codes(validate_semantics(filtered, self._INPUTS)) == ["ENTITYVIEW-049"]

    @staticmethod
    def _with_scenes(definition: dict) -> dict:
        """``scene`` is a reachable row type that has no field set in ``_INPUTS``."""
        definition["sections"][0]["relationshipProfile"]["relationshipType"] = "mixedWithScenes"
        return definition

    def test_an_unresolved_type_and_no_known_type_declaring_the_name_is_an_advisory(self):
        """``scene`` is not installed and could be the type that declares the name, so the
        write stands, but the list is said to be unchecked against it."""
        definition = self._with_scenes(self._table([{"source": "target", "fields": ["startTmie"]}]))
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-050"]
        assert findings[0].severity == SEVERITY_WARNING
        assert findings[0].rule == "target-field-exists-partial"
        assert findings[0].field == "sections.0.relationshipProfile.tableColumns.0.fields"
        assert "startTmie" in findings[0].message
        assert "scene is not installed and was not checked" in findings[0].message
        assert blocking_findings(findings) == []

    def test_the_advisory_names_every_unchecked_type(self):
        inputs = ResolutionInputs(
            field_sets={"person": PERSON_FIELDS, "interview": FieldSet(names=frozenset({"a"}))},
            relationship_types={
                "multi": RelationshipContract(
                    id="multi",
                    source_types=frozenset({"interview", "scene", "event"}),
                    target_types=frozenset({"person"}),
                    edge_fields=frozenset(),
                )
            },
        )
        definition = self._table([{"source": "target", "fields": ["zzz"]}])
        definition["sections"][0]["relationshipProfile"]["relationshipType"] = "multi"
        message = validate_semantics(definition, inputs)[0].message
        assert "['event', 'scene'] are not installed and were not checked" in message

    def test_the_advisory_judges_the_end_fields_of_a_length_column_too(self):
        definition = self._with_scenes(
            self._table([{"source": "length", "fields": ["startTime"], "endFields": ["endTmie"]}])
        )
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-050"]
        assert findings[0].field == "sections.0.relationshipProfile.tableColumns.0.endFields"

    def test_an_unresolved_type_and_a_known_type_declaring_a_name_is_clean(self):
        definition = self._with_scenes(
            self._table([{"source": "target", "fields": ["startTmie", "startTime"]}])
        )
        assert _codes(validate_semantics(definition, self._INPUTS)) == []

    def test_every_type_known_and_no_name_declared_is_still_refused(self):
        definition = self._table([{"source": "target", "fields": ["startTmie"]}])
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-049"]
        assert findings[0].severity == SEVERITY_BLOCKING

    def test_no_known_reachable_type_judges_nothing(self):
        """Neither row type resolved (or no field sets at all): the lookup cannot be made."""
        definition = self._table([{"source": "target", "fields": ["invented"]}])
        unresolved = ResolutionInputs(
            field_sets={"person": PERSON_FIELDS},
            relationship_types=self._INPUTS.relationship_types,
        )
        assert _codes(validate_semantics(definition, unresolved)) == []
        none_at_all = ResolutionInputs(
            field_sets=None, relationship_types=self._INPUTS.relationship_types
        )
        assert _codes(validate_semantics(definition, none_at_all)) == []

    def test_an_asset_endpoint_is_not_a_type_the_names_are_judged_against(self):
        """``asset`` is not an entity type and an asset row has no entity fields, so it
        neither declares a name nor makes the rule skip."""
        definition = self._table([{"source": "target", "fields": ["invented"]}])
        definition["sections"][0]["relationshipProfile"]["relationshipType"] = "mixedWithAssets"
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-049"]
        assert "['interview']" in findings[0].message

    def test_the_resolver_is_told_which_types_to_read_fields_for(self):
        catalog = self._INPUTS.relationship_types
        columns = [{"source": "length", "fields": ["startTime"], "endFields": ["endTime"]}]
        assert table_row_types(self._table(columns), catalog, "person") == {"interview", "story"}
        narrowed = self._table(columns, counterpartTypes=["story"])
        assert table_row_types(narrowed, catalog, "person") == {"story"}
        assets = self._table(columns)
        assets["sections"][0]["relationshipProfile"]["relationshipType"] = "mixedWithAssets"
        assert table_row_types(assets, catalog, "person") == {"interview"}
        # No target or length column: nothing extra to read.
        assert (
            table_row_types(
                self._table([{"source": "edge", "fields": ["role"]}]), catalog, "person"
            )
            == frozenset()
        )
        assert table_row_types(self._table(columns), None, "person") == frozenset()

    def test_no_field_sets_at_all_skips_the_rule(self):
        inputs = ResolutionInputs(relationship_types=self._INPUTS.relationship_types)
        definition = self._table([{"source": "target", "fields": ["invented"]}])
        assert _codes(validate_semantics(definition, inputs)) == []

    def test_a_non_authoritative_catalog_skips_both_field_rules(self):
        untrusted = ResolutionInputs(
            field_sets=self._INPUTS.field_sets,
            relationship_types=self._INPUTS.relationship_types,
            relationship_catalog_authoritative=False,
        )
        definition = self._table(
            [
                {"source": "edge", "fields": ["invented"]},
                {"source": "target", "fields": ["invented"]},
            ]
        )
        assert _codes(validate_semantics(definition, untrusted)) == []

    def test_columns_on_a_component_that_draws_no_table_are_inert(self):
        definition = self._table([{"source": "type"}], component="relationship-list")
        findings = validate_semantics(definition, self._INPUTS)
        assert _codes(findings) == ["ENTITYVIEW-012"]
        assert findings[0].field == "sections.0.relationshipProfile.tableColumns"

    def test_only_the_table_draws_columns(self):
        assert [
            name for name, contract in COMPONENT_CONTRACTS.items() if contract.draws_table_columns
        ] == ["relationship-table"]

    def test_a_stored_body_of_any_shape_is_not_a_crash(self):
        definition = self._table(["not-an-object", {"source": "target", "fields": "startTime"}])
        assert isinstance(validate_semantics(definition, self._INPUTS), list)


class TestANonAuthoritativeCatalogProvesNothing:
    """``relationship_catalog_authoritative=False`` — the platform-scope posture.

    Relationship types are imported per tenant; only ``partOf`` is system-seeded.
    A ``scope: platform`` definition is written against a partition holding almost
    none of them and later resolved against N tenant catalogs its author cannot
    read. Two verified facts about the shipped content set the WIDTH of the
    relaxation:

    * ``shotAt`` — bound by both auto-hydrated seeds — is defined nowhere in the
      repo, so absence proves nothing;
    * the shipped ``affiliatedWith`` is ``person → organization`` and excludes
      ``location``, whose own page binds it, while a live account holds an
      imported copy that INCLUDES location. So a present row's endpoints prove
      nothing either.

    Hence the whole contract family (existence, deprecation, endpoint legality)
    goes quiet and only catalog-free rules stay armed. Per-tenant enforcement is
    the drift plane, which re-validates each tenant's resolved view
    against that tenant's own catalog.
    """

    _UNTRUSTED = ResolutionInputs(
        relationship_types=CATALOG, relationship_catalog_authoritative=False
    )

    @staticmethod
    def _bound(relationship_type: str, entity_type_id: str = "person") -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": entity_type_id,
            "sections": [
                {
                    "id": "r",
                    "component": "relationship-list",
                    "relationshipProfile": {"relationshipType": relationship_type},
                }
            ],
        }

    @pytest.mark.parametrize(
        ("relationship_type", "would_be"),
        [
            ("invented", "ENTITYVIEW-019"),
            ("retired", "ENTITYVIEW-019"),
            ("partOf", "ENTITYVIEW-020"),
        ],
    )
    def test_no_catalog_derived_rule_fires(self, relationship_type, would_be):
        """Each row also states what the AUTHORITATIVE reading returns, so the two
        postures are pinned against each other and neither can drift alone."""
        definition = self._bound(relationship_type)
        assert _codes(validate_semantics(definition, self._UNTRUSTED)) == []
        assert _codes(
            validate_semantics(definition, ResolutionInputs(relationship_types=CATALOG))
        ) == [would_be]

    def test_the_catalog_free_rule_stays_armed(self):
        """``previewSize > pageSize`` is arithmetic on the definition itself — no
        catalog, no tenant, no excuse. A relaxation that swallowed this would be
        turning off the wrong thing."""
        definition = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r",
                    "component": "relationship-table",
                    "relationshipProfile": {
                        "relationshipType": "invented",
                        "pageSize": 10,
                        "previewSize": 25,
                    },
                }
            ],
        }
        assert _codes(validate_semantics(definition, self._UNTRUSTED)) == ["ENTITYVIEW-018"]

    def test_the_graph_allow_list_relaxes_the_same_way(self):
        definition = _definition(
            graph={
                "enabled": True,
                "launchPoints": {"headerAction": True},
                "relationshipTypeAllowList": ["invented", "retired"],
            }
        )
        assert _codes(validate_semantics(definition, self._UNTRUSTED)) == []
        assert _codes(validate_semantics(definition, RESOLVED)) == [
            "ENTITYVIEW-019",
            "ENTITYVIEW-019",
        ]

    def test_the_strict_reading_is_the_default(self):
        """The relaxation has to be asked for explicitly, in exactly one place."""
        assert ResolutionInputs().relationship_catalog_authoritative is True


class TestFieldRulesRunOnlyOnAnAuthoritativeFieldSet:
    """The never-false-flag rule, from both sides."""

    def test_a_bound_field_that_does_not_exist_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "b", "component": "field-group", "bindings": {"fields": ["nope"]}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-021"]

    def test_an_unresolvable_field_set_SKIPS_the_rule_rather_than_failing_it(self):
        inputs = ResolutionInputs(field_sets=None, relationship_types=CATALOG)
        definition = _definition(
            sections=[{"id": "b", "component": "field-group", "bindings": {"fields": ["nope"]}}]
        )
        assert validate_semantics(definition, inputs) == []
        # And the caller can TELL it was skipped — otherwise "no findings" would
        # read as "checked and clean".
        assert unresolved_field_set(definition, inputs) is True

    def test_a_type_missing_from_the_map_also_skips(self):
        inputs = ResolutionInputs(field_sets={"location": PERSON_FIELDS})
        definition = _definition(
            sections=[{"id": "b", "component": "field-group", "bindings": {"fields": ["nope"]}}]
        )
        assert validate_semantics(definition, inputs) == []
        assert unresolved_field_set(definition, inputs) is True

    def test_a_resolved_field_set_reports_itself_as_resolved(self):
        assert unresolved_field_set(_definition(), RESOLVED) is False

    def test_a_map_bound_to_a_non_geo_field_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "m", "component": "map", "bindings": {"fields": ["name"]}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-022"]

    def test_a_map_bound_to_a_geo_point_is_legal(self):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "m", "component": "map", "bindings": {"fields": ["coordinates"]}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_timeline_bound_to_a_string_is_refused(self):
        findings = validate_semantics(
            _definition(
                sections=[{"id": "t", "component": "timeline", "bindings": {"fields": ["name"]}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-022"]

    def test_a_timeline_bound_to_a_date_is_legal(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "t", "component": "timeline", "bindings": {"fields": ["birthDate"]}}
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    @staticmethod
    def _filtered(field_name: str) -> dict:
        return _definition(
            sections=[
                {
                    "id": "a",
                    "component": "asset-table",
                    "savedFilters": [{"label": "chip", "predicate": {"field": field_name}}],
                }
            ]
        )

    def test_a_predicate_on_an_unfilterable_asset_field_is_refused(self):
        findings = validate_semantics(self._filtered("invented"), RESOLVED)
        assert _codes(findings) == ["ENTITYVIEW-023"]
        assert "filterable asset field" in findings[0].message

    def test_a_predicate_on_a_filterable_asset_field_is_legal(self):
        assert _codes(validate_semantics(self._filtered("role"), RESOLVED)) == []

    def test_a_predicate_is_judged_against_ASSET_fields_not_the_entity_type(self):
        """The category error this rule used to make. ``savedFilters`` live only on
        asset sections and filter ASSETS, so the entity type's fields are the wrong
        universe: judging against them refused the shipped Location gallery's
        ``role`` filter (correct asset authoring) and accepted ``name`` (a person
        field that may not be filterable on an asset at all)."""
        assert "role" not in PERSON_FIELDS.names
        assert "name" in PERSON_FIELDS.names
        assert _codes(validate_semantics(self._filtered("role"), RESOLVED)) == []
        assert _codes(validate_semantics(self._filtered("name"), RESOLVED)) == ["ENTITYVIEW-023"]

    def test_an_unknown_asset_predicate_set_skips_the_rule(self):
        """No ``ASSETPRED#`` row = unknown. Never-false-flag applies here too, and
        the platform default set is deliberately not substituted: guessing a set in
        order to refuse an author is exactly what the rule must not do."""
        unknown = ResolutionInputs(field_sets={"person": PERSON_FIELDS}, relationship_types=CATALOG)
        assert unknown.asset_predicate_fields is None
        assert _codes(validate_semantics(self._filtered("invented"), unknown)) == []

    def test_an_EMPTY_asset_predicate_set_is_authoritative(self):
        """Row-absent and fields-empty are distinct, mirroring the read plane: an
        existing empty set means capabilities said nothing is filterable, so every
        chip really would claim to filter and fail."""
        empty = ResolutionInputs(
            field_sets={"person": PERSON_FIELDS},
            relationship_types=CATALOG,
            asset_predicate_fields=frozenset(),
        )
        assert _codes(validate_semantics(self._filtered("role"), empty)) == ["ENTITYVIEW-023"]


class TestBindingShape:
    def test_a_namespace_binding_must_be_a_string(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "m", "component": "metadata-table", "bindings": {"namespace": ["x"]}}
                ]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-011"]

    def test_an_unknown_binding_key_warns_under_its_OWN_code(self):
        """A typo is surfaced without refusing — and under ENTITYVIEW-029, not as a
        severity variant of the blocking shape rule: a client branching on the code
        must be able to tell a refusal from an advisory without string-matching
        ``rule``."""
        findings = validate_semantics(
            _definition(
                sections=[{"id": "b", "component": "field-group", "bindings": {"feilds": ["name"]}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-029"]
        assert findings[0].severity == SEVERITY_WARNING
        assert blocking_findings(findings) == []

    @pytest.mark.parametrize(
        ("component", "key"),
        [
            ("asset-gallery", "assetType"),
            ("asset-table", "assetType"),
            ("relationship-list", "direction"),
            ("relationship-table", "direction"),
            ("sequence-strip", "direction"),
        ],
    )
    def test_the_opaque_bindings_components_really_read_are_not_warned_about(self, component, key):
        """``assetType`` opens the asset chip and ``direction`` is precedence #1 in
        relationship direction resolution — both load-bearing, both shipped. Warning
        on them would put a spurious finding on every correctly-authored asset
        section and every direction override."""
        findings = validate_semantics(
            _definition(sections=[{"id": "b", "component": component, "bindings": {key: "x"}}]),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_absent_bindings_are_never_an_error(self):
        # Every component renders a designed unbound state — the whole
        # empty-state grammar depends on that, so this rule fires on WRONG only.
        findings = validate_semantics(
            _definition(sections=[{"id": "b", "component": "field-group"}]), RESOLVED
        )
        assert _codes(findings) == []

    @pytest.mark.parametrize("value", [None, []])
    def test_an_EMPTY_field_binding_is_absence_not_wrongness(self, value):
        """Clearing the last field from a field-group in the editor leaves
        ``fields: []``; refusing that makes autosave start failing mid-edit, and the
        UI has no reason to delete the key instead."""
        findings = validate_semantics(
            _definition(
                sections=[{"id": "b", "component": "field-group", "bindings": {"fields": value}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_a_field_binding_of_the_wrong_TYPE_is_still_refused(self):
        """The pin for the row above: absence is tolerated, nonsense is not."""
        findings = validate_semantics(
            _definition(
                sections=[{"id": "b", "component": "field-group", "bindings": {"fields": {"a": 1}}}]
            ),
            RESOLVED,
        )
        assert _codes(findings) == ["ENTITYVIEW-011"]


class TestThePublishGate:
    def test_the_visible_section_budget_blocks_above_the_cap(self):
        sections = [
            {"id": f"s{i}", "component": "field-group"} for i in range(MAX_VISIBLE_SECTIONS + 1)
        ]
        findings = publish_gate_findings(_definition(sections=sections), RESOLVED)
        assert "ENTITYVIEW-024" in _codes(findings)

    def test_exactly_the_cap_is_allowed(self):
        sections = [
            {"id": f"s{i}", "component": "field-group"} for i in range(MAX_VISIBLE_SECTIONS)
        ]
        findings = publish_gate_findings(_definition(sections=sections), RESOLVED)
        assert "ENTITYVIEW-024" not in _codes(findings)

    def test_hidden_sections_do_not_count_toward_the_budget(self):
        sections = [{"id": "v", "component": "field-group"}] + [
            {"id": f"h{i}", "component": "field-group", "visible": False}
            for i in range(MAX_VISIBLE_SECTIONS + 5)
        ]
        findings = publish_gate_findings(_definition(sections=sections), RESOLVED)
        assert "ENTITYVIEW-024" not in _codes(findings)

    def test_a_page_of_only_chrome_cannot_publish(self):
        findings = publish_gate_findings(
            _definition(
                graph={"enabled": True, "launchPoints": {"launcherSection": True}},
                sections=[
                    {"id": "g", "component": "graph-launcher"},
                    {"id": "h", "component": "help-block", "helpText": {"body": "hi"}},
                ],
            ),
            RESOLVED,
        )
        assert "ENTITYVIEW-025" in _codes(findings)

    def test_the_inline_entity_graph_IS_content_unlike_the_launcher(self):
        """The launcher is a button and a page of only buttons has nothing to read; the
        inline panel renders the related entities themselves, so it does."""
        findings = publish_gate_findings(
            _definition(sections=[{"id": "eg", "component": "entity-graph"}]),
            RESOLVED,
        )
        assert "ENTITYVIEW-025" not in _codes(findings)

    def test_a_bare_entity_graph_section_needs_no_configuration_at_all(self):
        """Depth and the table/graph mode are READER state on the panel, so an
        unconfigured section is the correctly-authored one — no unknown-binding warning,
        no missing-config finding."""
        findings = validate_semantics(
            _definition(sections=[{"id": "eg", "component": "entity-graph"}]),
            RESOLVED,
        )
        assert _codes(findings) == []

    def test_one_visible_content_section_is_enough(self):
        findings = publish_gate_findings(_definition(), RESOLVED)
        assert "ENTITYVIEW-025" not in _codes(findings)

    def test_a_hidden_content_section_does_not_satisfy_the_requirement(self):
        findings = publish_gate_findings(
            _definition(sections=[{"id": "b", "component": "field-group", "visible": False}]),
            RESOLVED,
        )
        assert "ENTITYVIEW-025" in _codes(findings)

    def test_a_title_binding_naming_a_missing_field_blocks_publish(self):
        findings = publish_gate_findings(_definition(header={"titleBinding": "nope"}), RESOLVED)
        assert "ENTITYVIEW-026" in _codes(findings)

    def test_a_resolvable_title_binding_is_fine(self):
        findings = publish_gate_findings(_definition(header={"titleBinding": "name"}), RESOLVED)
        assert "ENTITYVIEW-026" not in _codes(findings)

    def test_an_absent_title_binding_is_fine(self):
        # The renderer's identity precedence falls back to the type name — a
        # designed state, not a broken one.
        findings = publish_gate_findings(_definition(header={}), RESOLVED)
        assert "ENTITYVIEW-026" not in _codes(findings)

    def test_the_title_rule_skips_on_an_unresolvable_field_set(self):
        findings = publish_gate_findings(
            _definition(header={"titleBinding": "nope"}),
            ResolutionInputs(field_sets=None),
        )
        assert "ENTITYVIEW-026" not in _codes(findings)


class TestADraftMayViolateThePublishOnlyRules:
    """The editor must stay usable mid-composition."""

    def test_save_time_validation_does_not_fire_the_budget_rule(self):
        sections = [
            {"id": f"s{i}", "component": "field-group"} for i in range(MAX_VISIBLE_SECTIONS + 5)
        ]
        assert "ENTITYVIEW-024" not in _codes(
            validate_semantics(_definition(sections=sections), RESOLVED)
        )

    def test_save_time_validation_does_not_require_a_content_section(self):
        # An author who has placed only a help block so far must be able to save.
        assert "ENTITYVIEW-025" not in _codes(
            validate_semantics(
                _definition(sections=[{"id": "h", "component": "help-block"}]), RESOLVED
            )
        )

    def test_save_time_validation_does_not_check_the_title_binding(self):
        assert "ENTITYVIEW-026" not in _codes(
            validate_semantics(_definition(header={"titleBinding": "nope"}), RESOLVED)
        )

    def test_but_the_publish_gate_runs_every_save_time_rule_too(self):
        # One call, one predicate: the gate is a SUPERSET, never a different set.
        findings = publish_gate_findings(_definition(graph={"enabled": True}), RESOLVED)
        assert "ENTITYVIEW-015" in _codes(findings)


class TestFindingShape:
    def test_every_finding_serializes_with_a_code_path_rule_and_severity(self):
        findings = validate_semantics(_definition(graph={"enabled": True}), RESOLVED)
        payload = findings[0].to_dict()
        assert set(payload) == {"code", "field", "rule", "message", "severity"}
        assert payload["code"].startswith("ENTITYVIEW-")
        assert payload["severity"] == SEVERITY_BLOCKING

    def test_every_component_in_the_contract_enum_has_a_contract(self):
        # The table must cover the closed 12-key enum, or a section of an
        # uncovered component silently skips every rule.
        import json
        from pathlib import Path

        schema = json.loads(
            (
                Path(__file__).resolve().parents[3]
                / "src/entities/domain/view_definition_schema.json"
            ).read_text()
        )
        enum = set(schema["$defs"]["section"]["properties"]["component"]["enum"])
        assert enum == set(COMPONENT_CONTRACTS)

    def test_no_two_rules_share_a_code(self):
        # A shared code means a client cannot tell two rules apart — the catalog's
        # stated reason for allocating a new code per rule.
        from domain import view_semantics

        codes = [
            getattr(view_semantics, name)
            for name in dir(view_semantics)
            if name.startswith("CODE_")
        ]
        assert len(codes) == len(set(codes))


# ---------------------------------------------------------------------------
# Section ids are UNIQUELY addressable
# ---------------------------------------------------------------------------


class TestSectionIdsMustBeUnique:
    """asks that section subtrees stay ADDRESSABLE by stable ids so a later per-section
    regeneration has a sound target. Addressable means UNIQUELY addressable, and nothing enforced
    it: the JSON Schema cannot (``uniqueItems`` compares whole objects, not one key), the prompt's
    rule 7 asks a model nicely, and a duplicated id passed the structural stage, the generation
    loop AND the write gate.

    The consequence is not a cosmetic one. Every rule that resolves a ``sectionId`` — 015's graph
    launcher, 016's action slot, 039's row placement — takes the FIRST match, so a duplicate makes
    those verdicts arbitrary rather than wrong, and a future per-section rebuild would have no way
    to say which subtree it meant.
    """

    def test_a_duplicated_section_id_is_refused(self):
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"id": "bio", "component": "metadata-table"},
            ]
        )

        findings = validate_semantics(
            definition, ResolutionInputs(field_sets={"person": PERSON_FIELDS})
        )

        assert CODE_DUPLICATE_SECTION_ID in _codes(findings)

    def test_it_is_BLOCKING_at_save_strictness_not_only_at_publish(self):
        """An ambiguous id is not a document a later stage can improve on, and the editor would
        otherwise let an author keep saving one."""
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"id": "bio", "component": "metadata-table"},
            ]
        )

        findings = blocking_findings(
            validate_semantics(definition, ResolutionInputs(field_sets={"person": PERSON_FIELDS}))
        )

        assert CODE_DUPLICATE_SECTION_ID in _codes(findings)

    def test_it_points_at_the_SECOND_occurrence(self):
        """An author fixing this wants the copy, not the original they meant to keep."""
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"id": "details", "component": "metadata-table"},
                {"id": "bio", "component": "help-block"},
            ]
        )

        finding = next(
            f
            for f in validate_semantics(definition, ResolutionInputs())
            if f.code == CODE_DUPLICATE_SECTION_ID
        )

        assert finding.field == "sections.2.id"
        assert "'bio'" in finding.message

    def test_THREE_copies_report_twice_not_once(self):
        """One finding per offending copy, so a document with two duplicates does not read as
        having one problem."""
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"id": "bio", "component": "metadata-table"},
                {"id": "bio", "component": "help-block"},
            ]
        )

        codes = _codes(validate_semantics(definition, ResolutionInputs()))

        assert codes.count(CODE_DUPLICATE_SECTION_ID) == 2

    def test_UNIQUE_ids_produce_no_finding(self):
        """The counterweight. Without it, a rule that flagged every section would pass the rows
        above."""
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"id": "details", "component": "metadata-table"},
            ]
        )

        codes = _codes(
            validate_semantics(definition, ResolutionInputs(field_sets={"person": PERSON_FIELDS}))
        )

        assert CODE_DUPLICATE_SECTION_ID not in codes

    def test_a_MISSING_id_is_left_to_the_structural_stage(self):
        """`required: [id]` and `minLength: 1` already refuse it. Reporting it here as well would
        give one defect two codes, and the second one would name a rule the author did not break.
        """
        definition = _definition(
            sections=[
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["name"]}},
                {"component": "metadata-table"},
                {"id": "", "component": "help-block"},
            ]
        )

        codes = _codes(validate_semantics(definition, ResolutionInputs()))

        assert CODE_DUPLICATE_SECTION_ID not in codes

    def test_the_shipped_seeds_all_have_unique_section_ids(self):
        """The rule is BLOCKING and it refuses documents that were previously publishable, so the
        platform's own content has to satisfy it. If a shipped body ever failed this, the rule
        would break deploy-time hydration rather than protect anyone.
        """
        import json
        from pathlib import Path

        root = (
            Path(__file__).resolve().parents[4]
            / "extensions"
            / "templates"
            / "resources"
            / "entity-views"
        )
        bodies = sorted(root.glob("*/*/body.json"))
        assert bodies, "no shipped entity-view bodies found — the glob moved"

        for path in bodies:
            document = json.loads(path.read_text(encoding="utf-8"))
            ids = [
                section["id"]
                for section in document.get("sections", [])
                if isinstance(section, dict) and isinstance(section.get("id"), str)
            ]
            assert len(ids) == len(set(ids)), f"{path.name} declares a duplicate section id"


class TestFactsStripAndSegmentBar:
    """The two components' declared bindings: accepted when declared, warned when not."""

    @staticmethod
    def _unknown(findings):
        return [f.field for f in findings if f.code == "ENTITYVIEW-029"]

    def test_a_facts_strip_declares_namespace_and_fields_and_no_relationship(self):
        contract = COMPONENT_CONTRACTS["facts-strip"]
        assert contract.field_bindings == ("fields",)
        assert contract.namespace_bindings == ("namespace",)
        assert not contract.consumes_relationship_profile
        assert contract.is_content

    def test_a_bound_facts_strip_has_no_unknown_binding(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "facts",
                        "component": "facts-strip",
                        "bindings": {"namespace": "ns", "fields": ["name"]},
                    }
                ]
            )
        )
        assert self._unknown(findings) == []

    def test_an_unknown_binding_key_on_a_facts_strip_is_warned(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "facts",
                        "component": "facts-strip",
                        "bindings": {"fields": ["name"], "direction": "incoming"},
                    }
                ]
            )
        )
        assert self._unknown(findings) == ["sections.0.bindings.direction"]

    def test_a_facts_strip_field_the_type_lacks_is_refused_like_a_field_group(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {"id": "facts", "component": "facts-strip", "bindings": {"fields": ["nope"]}}
                ]
            ),
            RESOLVED,
        )
        assert [f.rule for f in findings if f.rule == "field-exists"] == ["field-exists"]

    def test_a_segment_bar_reads_a_profile_and_declares_its_range_fields(self):
        contract = COMPONENT_CONTRACTS["segment-bar"]
        assert contract.consumes_relationship_profile
        assert set(contract.opaque_bindings) == {"direction", "startField", "endField"}
        assert contract.is_content

    def test_a_segment_bar_with_range_fields_has_no_unknown_binding(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "who",
                        "component": "segment-bar",
                        "relationshipProfile": {"relationshipType": "has-participant"},
                        "bindings": {
                            "startField": "from",
                            "endField": "to",
                            "direction": "outgoing",
                        },
                    }
                ]
            )
        )
        assert self._unknown(findings) == []

    def test_an_unknown_binding_key_on_a_segment_bar_is_warned(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "who",
                        "component": "segment-bar",
                        "relationshipProfile": {"relationshipType": "has-participant"},
                        "bindings": {"startFeild": "from"},
                    }
                ]
            )
        )
        assert self._unknown(findings) == ["sections.0.bindings.startFeild"]

    def test_a_profile_on_a_facts_strip_is_inert_configuration(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "facts",
                        "component": "facts-strip",
                        "bindings": {"fields": ["name"]},
                        "relationshipProfile": {"relationshipType": "has-participant"},
                    }
                ]
            )
        )
        assert "ENTITYVIEW-012" in _codes(findings)

    def test_tiles_is_accepted_on_a_relationship_list_without_a_renderer_finding(self):
        findings = validate_semantics(
            _definition(
                sections=[
                    {
                        "id": "related",
                        "component": "relationship-list",
                        "relationshipProfile": {
                            "relationshipType": "has-participant",
                            "renderer": "tiles",
                        },
                    }
                ]
            )
        )
        assert "story-renderer" not in [f.rule for f in findings]
        assert [
            f for f in findings if f.severity == SEVERITY_BLOCKING and "renderer" in f.field
        ] == []


class TestLayoutPlacement:
    """ENTITYVIEW-048 — a zone or span the region's column preset cannot honour (advisory)."""

    @staticmethod
    def _layout(findings):
        return [f for f in findings if f.code == "ENTITYVIEW-048"]

    @staticmethod
    def _section(placement, id_="s"):
        return {
            "id": id_,
            "component": "field-group",
            "bindings": {"fields": ["name"]},
            "placement": placement,
        }

    def test_the_new_values_are_accepted_under_the_presets_that_have_them(self):
        definition = _definition(
            groups=[{"id": "g", "label": "G", "columns": "three"}],
            sections=[self._section({"group": "g", "zone": "c", "span": 3})],
        )
        assert self._layout(validate_semantics(definition, RESOLVED)) == []

    def test_a_design_written_before_columns_existed_is_never_flagged(self):
        definition = _definition(
            sections=[
                self._section({"zone": "a", "span": 2}, "x"),
                self._section({"zone": "b", "span": 1}, "y"),
            ]
        )
        assert self._layout(validate_semantics(definition, RESOLVED)) == []

    def test_zone_c_under_two_columns_is_an_advisory_warning_not_an_error(self):
        findings = self._layout(
            validate_semantics(_definition(sections=[self._section({"zone": "c"})]), RESOLVED)
        )
        assert [(f.field, f.severity) for f in findings] == [
            ("sections.0.placement.zone", "warning")
        ]
        assert "zone 'b'" in findings[0].message

    def test_zone_b_under_one_column_names_the_zone_it_draws_in(self):
        definition = _definition(columns="one", sections=[self._section({"zone": "b"})])
        findings = self._layout(validate_semantics(definition, RESOLVED))
        assert [f.rule for f in findings] == ["zone-not-in-preset"]
        assert "zone 'a'" in findings[0].message

    def test_span_wider_than_the_region_is_a_clamp_warning(self):
        for preset, expected in (("two", 2), ("wide-left", 2), ("wide-right", 2), ("one", 1)):
            definition = _definition(columns=preset, sections=[self._section({"span": 3})])
            findings = self._layout(validate_semantics(definition, RESOLVED))
            assert [f.rule for f in findings] == ["span-clamped"], preset
            assert f"drawn {expected} wide" in findings[0].message, preset

    def test_a_group_preset_governs_its_own_sections_only(self):
        definition = _definition(
            columns="three",
            groups=[{"id": "g", "label": "G", "columns": "one"}],
            sections=[
                self._section({"group": "g", "zone": "b"}, "in-group"),
                {
                    "id": "loose",
                    "component": "field-group",
                    "bindings": {"fields": ["name"]},
                    "placement": {"zone": "c"},
                },
            ],
        )
        fields = [f.field for f in self._layout(validate_semantics(definition, RESOLVED))]
        assert fields == ["sections.0.placement.zone"]

    def test_a_rail_placement_has_no_zone_to_judge(self):
        definition = _definition(sections=[self._section({"rail": True})])
        assert self._layout(validate_semantics(definition, RESOLVED)) == []
