"""Every archetype × every type it could be bound to, through the real gate.

The AC: *every archetype template instantiates and passes publish validation against
each seeded system type and a minimal synthetic type; unbindable sections land hidden
with explanations.* That is a matrix, and it is the row that makes the wizard's output
trustworthy — a plan that does not survive the publish gate is a plan that lands the
author in a draft they cannot ship.

Three things make this test real rather than decorative:

1. **The archetype bodies are the SHIPPED ones**, read off the seed catalog by the
   manifest's declared kind (reusing `test_view_semantics_shipped_seeds`' loader, which
   exists because a name-pattern glob silently missed all four archetypes once).
2. **The field sets are the catalog's own**, read from the ``entity.person`` and
   ``entity.location`` blocks in ``schema/domain/catalog.py``. Hand-written ones drift the moment a field is added,
   and a stale field set here goes green on the wrong facts.
3. **The gate is the real gate** — ``validate_definition`` then
   ``publish_gate_findings`` with the facts wired so the field and relationship rules
   ARM rather than skip. A matrix run with `field_sets=None` would pass on every cell
   by skipping every rule it exists to exercise, which is the false-green shape this
   epic keeps producing.

**Only `person` and `location` are seeded.** `organization` / `story` / `topic` are
importable templates, not seeds, so a matrix that asserted them would be asserting a
tenant's optional import. They are covered as *imported* types in a separate row, using
the shipped relationship catalog, and the difference is stated rather than blurred.

"""

from __future__ import annotations

import pytest
from domain.view_definitions import validate_definition
from domain.view_semantics import (
    FieldSet,
    RelationshipContract,
    ResolutionInputs,
    blocking_findings,
    publish_gate_findings,
)
from domain.wizard_rules import (
    ARCHETYPE_TEMPLATES,
    detect_signals,
    plan_view,
)

from .test_view_semantics_shipped_seeds import (
    _seed_bodies,
    _seeded_field_sets,
    _shipped_relationship_catalog,
)

#: The four archetype bodies, keyed by their entry id. The seeds (`*-entity-view`) are
#: not archetypes and are not part of this matrix — they are already covered by
#: `test_view_semantics_shipped_seeds`.
_ARCHETYPE_BODIES = {
    entry_id: body
    for entry_id, body in _seed_bodies()
    if entry_id in set(ARCHETYPE_TEMPLATES.values())
}

#: The synthetic floor: one required string field, nothing else. A type this minimal is
#: the hardest cell in the matrix — every field- and relationship-bound section in every
#: archetype has to hide, and the result still has to publish.
_MINIMAL_TYPE = "widget"
_MINIMAL_FIELD_SETS = {_MINIMAL_TYPE: FieldSet(names=frozenset({"name"}), types={"name": "string"})}

#: What a FRESH ACCOUNT's relationship catalog contains: `part-of`, and only `part-of`.
#:
#: Built here rather than filtered out of `_shipped_relationship_catalog()`, because
#: `part-of` is not a shipped RESOURCE — it is the catalog block `relationship.part-of`
#: (location→location, `hierarchy=True`) the schema seeder writes, so the resource loader
#: cannot see it. Filtering for it silently produced an EMPTY catalog and the hierarchy cell
#: went green on the wrong facts until this was written out.
_SEEDED_CATALOG = {
    "part-of": RelationshipContract(
        id="part-of",
        source_types=frozenset({"location"}),
        target_types=frozenset({"location"}),
        hierarchy=True,
        edge_fields=frozenset({"note"}),
    )
}


def _inputs(field_sets, relationship_types) -> ResolutionInputs:
    """Facts wired so the rules ARM.

    Note which cells exercise which fact: the SEEDED cells strip nearly every
    relationship binding before the gate sees it (a fresh account holds only `part-of`), so
    the ``edge_fields`` and ``asset_predicate_fields`` facts here are load-bearing for the
    IMPORTED-catalog and cloned-seed rows in ``TestTheGateIsActuallyArmedInThisMatrix``,
    not for the parametrized grid. The grid's own arming is proved by the two corruption
    rows in that class.

    ``relationship_catalog_authoritative=True`` deliberately: the wizard authors a
    TENANT-scope draft, which is exactly the case where the tenant's own catalog is what
    its pages resolve against. Running the matrix as platform-scope would silence the
    endpoint and existence rules and prove less than it looks.
    """
    return ResolutionInputs(
        field_sets=field_sets,
        relationship_types=relationship_types,
        relationship_catalog_authoritative=True,
        asset_predicate_fields=frozenset(
            {"title", "externalId", "tags", "language", "contentDate"}
        ),
    )


def _facts_for(type_id: str):
    """The facts a FRESH ACCOUNT holds for one type.

    Resolved here rather than parametrized so the test ids stay stable strings: a
    `frozenset` in a parametrize id renders in iteration order, which differs per xdist
    worker and makes the whole module fail collection with "different tests collected".
    """
    if type_id == _MINIMAL_TYPE:
        return _MINIMAL_FIELD_SETS, {}
    return _seeded_field_sets(), dict(_SEEDED_CATALOG)


#: (archetype entry id, entity type id) — the two seeded types plus the synthetic floor.
_CELLS = [
    (entry_id, type_id)
    for entry_id in sorted(_ARCHETYPE_BODIES)
    for type_id in (*sorted(_seeded_field_sets()), _MINIMAL_TYPE)
]


def test_the_matrix_is_not_empty_and_covers_all_four_archetypes():
    """The guard the seed loader's own history demands: a glob that silently matches
    nothing turns every parametrized row below into a pass."""
    assert set(_ARCHETYPE_BODIES) == set(ARCHETYPE_TEMPLATES.values())
    # 4 archetypes × (person, location, narrative-location, character, production-location,
    # widget)
    assert len(_CELLS) == 24


@pytest.mark.parametrize("entry_id,type_id", _CELLS)
class TestEveryArchetypeAgainstEveryType:
    def test_the_plan_instantiates(self, entry_id, type_id):
        """A definition, with no placeholder left in it. ``${entity_type_id}`` is the one
        variable the archetypes declare and the wizard's own type answers it."""
        plan = _plan_for(entry_id, type_id)
        assert plan.unresolved_placeholders == frozenset()
        assert plan.definition is not None
        assert plan.definition["entityTypeId"] == type_id

    def test_it_is_structurally_valid(self, entry_id, type_id):
        plan = _plan_for(entry_id, type_id)
        errors = validate_definition(plan.definition)
        assert errors == [], [e.to_dict() for e in errors]

    def test_it_passes_the_publish_gate(self, entry_id, type_id):
        """The AC's headline. A plan that cannot publish is a plan that strands the
        author in an unshippable draft."""
        plan = _plan_for(entry_id, type_id)
        field_sets, catalog = _facts_for(type_id)
        findings = publish_gate_findings(plan.definition, _inputs(field_sets, catalog))
        blocking = blocking_findings(findings)
        assert blocking == [], [f.to_dict() for f in blocking]

    def test_every_hidden_section_carries_a_reason(self, entry_id, type_id):
        plan = _plan_for(entry_id, type_id)
        for section in plan.sections:
            assert section.hidden == (section.hidden_reason is not None), section.section_id

    def test_something_visible_survives(self, entry_id, type_id):
        """The publish gate refuses a page with no visible CONTENT section
        (``ENTITYVIEW-025``), so "hide what cannot bind" must never hide everything. Every
        archetype ships a metadata table for exactly this reason, and this row is what
        stops a future archetype shipping without one."""
        plan = _plan_for(entry_id, type_id)
        assert plan.visible_sections

    def test_the_explanation_accounts_for_the_hidden_ones(self, entry_id, type_id):
        plan = _plan_for(entry_id, type_id)
        explanation = plan.explanation()
        for section in plan.sections:
            if section.hidden:
                assert section.section_id in explanation, section.section_id


def _plan_for(entry_id: str, type_id: str, field_sets=None, catalog=None):
    """The plan for one matrix cell. Facts default to what a fresh account holds."""
    if field_sets is None or catalog is None:
        field_sets, catalog = _facts_for(type_id)
    signals = detect_signals(
        type_id,
        field_sets=field_sets,
        relationship_types=catalog,
        asset_predicate_fields=frozenset({"title"}),
    )
    return plan_view(_ARCHETYPE_BODIES[entry_id], signals)


class TestTheGateIsActuallyArmedInThisMatrix:
    """Positive controls, because the matrix's own docstring makes a claim about itself.

    Two of the review's blocking findings were that this file passed with
    ``field_sets=None`` and with ``relationship_catalog_authoritative=False`` — i.e. the
    rows above went green while every rule they exist to exercise was SKIPPED. A matrix
    that cannot fail proves nothing, so these rows prove the inputs arm the rules by
    corrupting a binding and requiring the gate to catch it.
    """

    def test_a_wrongly_typed_field_binding_IS_caught_with_these_inputs(self):
        """If this passes clean, the field rules are skipping and every cell above is
        vacuous."""
        field_sets, catalog = _facts_for("person")
        plan = _plan_for(ARCHETYPE_TEMPLATES["event"], "person")
        definition = plan.definition
        assert definition is not None
        corrupted = [dict(section) for section in definition["sections"]]
        for section in corrupted:
            if section.get("component") == "timeline":
                section["visible"] = True
                section["bindings"] = {"fields": ["name"]}  # a string, not a date
        blocking = blocking_findings(
            publish_gate_findings(
                {**definition, "sections": corrupted}, _inputs(field_sets, catalog)
            )
        )
        assert any(finding.code == "ENTITYVIEW-022" for finding in blocking), [
            f.to_dict() for f in blocking
        ]

    def test_a_missing_relationship_IS_caught_with_these_inputs(self):
        field_sets, catalog = _facts_for("location")
        plan = _plan_for(ARCHETYPE_TEMPLATES["hierarchy"], "location")
        definition = plan.definition
        assert definition is not None
        corrupted = [dict(section) for section in definition["sections"]]
        for section in corrupted:
            if isinstance(section.get("relationshipProfile"), dict):
                section["relationshipProfile"] = {"relationshipType": "notARelationship"}
        blocking = blocking_findings(
            publish_gate_findings(
                {**definition, "sections": corrupted}, _inputs(field_sets, catalog)
            )
        )
        assert any(finding.code == "ENTITYVIEW-019" for finding in blocking), [
            f.to_dict() for f in blocking
        ]

    def test_the_imported_catalog_cells_exercise_a_SURVIVING_relationship_binding(self):
        """On a fresh account the only relationship is ``part-of``, so nearly every
        relationship-bound section is stripped before the gate sees it — which is why the
        matrix also runs an IMPORTED catalog, where bindings survive and the endpoint and
        edge-field rules actually run."""
        catalog = _shipped_relationship_catalog()
        field_sets = {
            "person": FieldSet(
                names=frozenset({"name", "birthDate"}),
                types={"name": "string", "birthDate": "date"},
            )
        }
        plan = _plan_for(ARCHETYPE_TEMPLATES["event"], "person", field_sets, catalog)
        definition = plan.definition
        assert definition is not None
        # The participants section survives (hasParticipant is imported and touches person)
        participants = next(
            section for section in plan.sections if section.section_id == "participants"
        )
        assert participants.hidden is False
        assert "relationshipProfile" in participants.body
        blocking = blocking_findings(
            publish_gate_findings(definition, _inputs(field_sets, catalog))
        )
        assert blocking == [], [f.to_dict() for f in blocking]

    def test_a_cloned_shipped_SEED_also_publishes(self):
        """The wizard's other entry point is template-clone, and the shipped seeds carry
        two real defects the drift plane already found on a live account: a
        ``savedFilters`` on a non-filterable field (``location``) and ``edgeFields`` the
        contract does not carry (``person``). A plan built from one has to prune them."""
        catalog = _shipped_relationship_catalog()
        seeds = {
            entry_id: body for entry_id, body in _seed_bodies() if entry_id.endswith("-entity-view")
        }
        for entry_id, type_id in (
            ("location-entity-view", "location"),
            ("person-entity-view", "person"),
        ):
            field_sets = {
                type_id: FieldSet(
                    names=frozenset(
                        {"name", "birthDate", "coordinates", "address", "timezone", "role"}
                    ),
                    types={
                        "name": "string",
                        "birthDate": "date",
                        "coordinates": "geoPoint",
                        "address": "string",
                        "timezone": "string",
                        "role": "enum",
                    },
                )
            }
            signals = detect_signals(
                type_id,
                field_sets=field_sets,
                relationship_types=catalog,
                asset_predicate_fields=frozenset(
                    {"title", "externalId", "tags", "language", "contentDate"}
                ),
            )
            plan = plan_view(seeds[entry_id], signals)
            assert plan.definition is not None, entry_id
            blocking = blocking_findings(
                publish_gate_findings(plan.definition, _inputs(field_sets, catalog))
            )
            assert blocking == [], (entry_id, [f.to_dict() for f in blocking])


class TestTheHardCellsSayWhatTheyHide:
    """The cells the matrix is actually about: an archetype whose sections the type cannot
    bind. These are asserted by NAME rather than by count, because a count passes when
    the wrong section hides."""

    def test_the_event_archetype_on_a_minimal_type_hides_its_whole_body(self):
        plan = _plan_for(ARCHETYPE_TEMPLATES["event"], _MINIMAL_TYPE)
        hidden = {
            section.section_id: section.hidden_reason for section in plan.sections if section.hidden
        }
        # schedule (no date), venue (no geoPoint), participants (no relationship)
        assert "schedule" in hidden
        assert "venue" in hidden
        assert "participants" in hidden
        # …and details + assets survive, so the page still publishes.
        visible = {section.section_id for section in plan.visible_sections}
        assert {"details", "assets"} <= visible

    def test_the_hierarchy_archetype_binds_part_of_on_a_seeded_location(self):
        """`location` is the one seeded type with a hierarchy contract (`part-of`
        location→location), so this is the matrix cell where the hierarchy archetype is
        fully bindable on a fresh account."""
        plan = _plan_for(ARCHETYPE_TEMPLATES["hierarchy"], "location")
        assert plan.recommendation.archetype == "hierarchy"
        assert not [s for s in plan.sections if s.hidden], [
            (s.section_id, s.hidden_reason) for s in plan.sections if s.hidden
        ]

    def test_the_hierarchy_archetype_on_person_hides_both_relationship_sections(self):
        """`part-of` is location→location, so it does not touch `person`. A hierarchy
        archetype bound to a person keeps its children and sequence strips — hidden,
        with the reason — rather than deleting them."""
        plan = _plan_for(ARCHETYPE_TEMPLATES["hierarchy"], "person")
        hidden = {s.section_id for s in plan.sections if s.hidden}
        assert {"children", "sequence"} <= hidden

    def test_an_imported_type_can_bind_more_than_a_seeded_one(self):
        """`organization` is a TEMPLATE, not a seed. With its relationship types imported
        the media archetype's related list binds; on a bare account it would not. The
        distinction is asserted rather than blurred, because a matrix that treated
        importable content as seeded would overstate what a fresh deployment can do."""
        catalog = _shipped_relationship_catalog()
        field_sets = {"organization": FieldSet(names=frozenset({"name"}), types={"name": "string"})}
        with_import = _plan_for(ARCHETYPE_TEMPLATES["media"], "organization", field_sets, catalog)
        without = _plan_for(ARCHETYPE_TEMPLATES["media"], "organization", field_sets, {})
        related_with = next(s for s in with_import.sections if s.section_id == "related")
        related_without = next(s for s in without.sections if s.section_id == "related")
        # Direction, not merely difference: an inequality assertion passes if the two ever
        # swap, which would mean the import made things WORSE.
        assert related_with.hidden is False
        assert related_without.hidden is True
        assert related_without.hidden_reason == "relationshipNotAvailable"
