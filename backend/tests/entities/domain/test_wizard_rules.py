"""Wizard recommendation rules — the ladder, the signals, the explanation.

Table-tested, because the rules' headline claim is *determinism*: identical inputs always
produce the same explainable draft. So the rows below are (facts → archetype) pairs and
(facts → per-section justification) pairs, and the module they exercise has no I/O to
stub.

Two claims get their own attention because they are the ones a heuristic would get
wrong and a green suite would not notice:

* **A single date is not an event.** The ladder tests an INTERVAL (two temporal fields
  or a ``timerange``), because nothing in the registry distinguishes "a thing that
  happens" from "a thing with a date on it" — a person has a birth date.
* **Absent facts SKIP.** An unresolved field set is not "this type has no fields"; a
  non-authoritative relationship catalog is not "no relationships". Both must produce
  an ``unknown`` reason, never an accusation.

"""

from __future__ import annotations

import pytest
from domain.view_semantics import FieldSet, RelationshipContract
from domain.wizard_rules import (
    ARCHETYPE_CUSTOM,
    ARCHETYPE_EVENT,
    ARCHETYPE_HIERARCHY,
    ARCHETYPE_MEDIA,
    ARCHETYPE_TEMPLATES,
    ARCHETYPES,
    HIDDEN_REASON_FIELDS_NOT_AVAILABLE,
    HIDDEN_REASON_NO_GEO_FIELD,
    HIDDEN_REASON_NO_HIERARCHY,
    HIDDEN_REASON_NO_INTERVAL,
    HIDDEN_REASON_NO_RELATIONSHIP,
    HIDDEN_REASON_NO_TEMPORAL_FIELD,
    HIDDEN_REASON_UNKNOWN_FIELDS,
    HIDDEN_REASON_UNKNOWN_RELATIONSHIPS,
    SIGNAL_ASSET_PLANE,
    SIGNAL_BASELINE,
    SIGNAL_CHROME,
    SIGNAL_GEO_FIELD,
    SIGNAL_HIERARCHY_CONTRACT,
    SIGNAL_INTERVAL_FIELDS,
    SIGNAL_PARTICIPANT_RELATIONSHIPS,
    SIGNAL_RELATIONSHIP_REACH,
    SIGNAL_TEMPORAL_FIELD,
    TypeSignals,
    detect_signals,
    plan_view,
    recommend_archetype,
)


def _rel(rel_id: str, *, hierarchy: bool = False, deprecated: bool = False, types=("thing",)):
    return RelationshipContract(
        id=rel_id,
        source_types=frozenset(types),
        target_types=frozenset(types),
        deprecated=deprecated,
        hierarchy=hierarchy,
    )


def _signals(**overrides) -> TypeSignals:
    base = {"entity_type_id": "thing", "field_types": {}, "relationships": {}}
    base.update(overrides)
    return TypeSignals(**base)


# ---------------------------------------------------------------------------
# The ladder
# ---------------------------------------------------------------------------


class TestTheArchetypeLadder:
    @pytest.mark.parametrize(
        "signals,expected",
        [
            # 1. hierarchy wins outright, even with everything else present.
            (
                _signals(
                    field_types={"start": "date", "end": "date", "where": "geoPoint"},
                    relationships={"partOf": _rel("partOf", hierarchy=True), "at": _rel("at")},
                    asset_plane_known=True,
                ),
                ARCHETYPE_HIERARCHY,
            ),
            # 2. an interval + something to participate.
            (
                _signals(
                    field_types={"start": "date", "end": "date"},
                    relationships={"at": _rel("at")},
                ),
                ARCHETYPE_EVENT,
            ),
            # a `timerange` is an interval on its own.
            (
                _signals(field_types={"window": "timerange"}, relationships={"at": _rel("at")}),
                ARCHETYPE_EVENT,
            ),
            # 3. relationship reach alone.
            (_signals(relationships={"at": _rel("at")}), ARCHETYPE_MEDIA),
            # 3. a readable asset plane alone.
            (_signals(asset_plane_known=True), ARCHETYPE_MEDIA),
            # 4. the explicit else.
            (_signals(), ARCHETYPE_CUSTOM),
        ],
    )
    def test_the_rung_that_holds_is_the_first_one(self, signals, expected):
        assert recommend_archetype(signals).archetype == expected

    def test_a_single_date_is_not_an_event(self):
        """A person has a birth date. The registry cannot tell "a thing that happens"
        from "a thing with a date on it", so the ladder tests an INTERVAL — and this row
        is the reason that distinction exists rather than the simpler temporal test."""
        person_ish = _signals(
            field_types={"name": "string", "birthDate": "date"},
            relationships={"appearsIn": _rel("appearsIn")},
        )
        assert recommend_archetype(person_ish).archetype == ARCHETYPE_MEDIA

    def test_an_interval_with_nobody_to_participate_is_not_an_event_either(self):
        both_halves = _signals(field_types={"start": "date", "end": "date"})
        assert recommend_archetype(both_halves).archetype == ARCHETYPE_CUSTOM

    def test_a_timecode_field_is_not_temporal_for_this_purpose(self):
        """``timecode`` is a legal declared type that the ``timeline`` component's own
        contract refuses (ENTITYVIEW-022), so proposing a timeline off one would produce
        a draft the publish gate blocks. The wizard and the gate must agree."""
        signals = _signals(
            field_types={"in": "timecode", "out": "timecode"},
            relationships={"at": _rel("at")},
        )
        assert signals.temporal_fields == ()
        assert recommend_archetype(signals).archetype == ARCHETYPE_MEDIA

    def test_a_deprecated_relationship_is_not_reach(self):
        signals = _signals(relationships={"old": _rel("old", deprecated=True)})
        assert signals.relationship_reach == 0
        assert recommend_archetype(signals).archetype == ARCHETYPE_CUSTOM

    def test_every_archetype_names_a_shipped_template(self):
        """The recommendation has to be addressable — the wizard fetches the body by
        entry id — so a renamed seed must break a test rather than a deployment."""
        for archetype, entry_id in ARCHETYPE_TEMPLATES.items():
            assert entry_id.startswith("entity-view-archetype-"), archetype
        assert (
            recommend_archetype(_signals()).base_template == ARCHETYPE_TEMPLATES[ARCHETYPE_CUSTOM]
        )

    def test_each_rejected_rung_records_why(self):
        """The wizard's review step shows the alternative bases and why each was not chosen.
        A rejection with no reason would leave the surface inventing one."""
        recommendation = recommend_archetype(_signals())
        assert [archetype for archetype, _ in recommendation.rejected] == [
            ARCHETYPE_HIERARCHY,
            ARCHETYPE_EVENT,
            ARCHETYPE_MEDIA,
        ]
        assert dict(recommendation.rejected)[ARCHETYPE_HIERARCHY] == HIDDEN_REASON_NO_HIERARCHY

    def test_the_event_rejection_names_WHICH_half_was_missing(self):
        no_interval = recommend_archetype(_signals(relationships={"at": _rel("at")}))
        assert dict(no_interval.rejected)[ARCHETYPE_EVENT] == HIDDEN_REASON_NO_TEMPORAL_FIELD
        no_participants = recommend_archetype(_signals(field_types={"a": "date", "b": "date"}))
        assert dict(no_participants.rejected)[ARCHETYPE_EVENT] == HIDDEN_REASON_NO_RELATIONSHIP

    def test_identical_inputs_produce_identical_output(self):
        """The headline determinism claim, asserted on the whole payload rather than on
        the archetype alone — a plan that differed only in its explanation would still
        break determinism."""
        signals = _signals(
            field_types={"start": "date", "end": "date"}, relationships={"at": _rel("at")}
        )
        first = plan_view(_ARCHETYPE_EVENT_BODY, signals).to_dict()
        second = plan_view(_ARCHETYPE_EVENT_BODY, signals).to_dict()
        assert first == second


# ---------------------------------------------------------------------------
# Facts in, signals out
# ---------------------------------------------------------------------------


class TestDetectSignals:
    def test_it_reads_the_same_inputs_the_validator_takes(self):
        signals = detect_signals(
            "episode",
            field_sets={
                "episode": FieldSet(names=frozenset({"airDate"}), types={"airDate": "date"})
            },
            relationship_types={"partOf": _rel("partOf", hierarchy=True, types=("episode",))},
            asset_predicate_fields=frozenset({"title"}),
        )
        assert signals.temporal_fields == ("airDate",)
        assert signals.hierarchy_relationships == ("partOf",)
        assert signals.asset_plane_known is True

    def test_an_unresolved_field_set_is_UNKNOWN_not_empty(self):
        """Empty means "this type genuinely has no fields", a very different claim that
        would hide every field-bound section as unbindable."""
        signals = detect_signals("thing", field_sets=None)
        assert signals.field_types is None
        assert signals.geo_fields == ()

    def test_a_type_missing_from_a_resolved_field_set_map_is_also_unknown(self):
        signals = detect_signals("thing", field_sets={"other": FieldSet(names=frozenset())})
        assert signals.field_types is None

    def test_a_non_authoritative_catalog_is_unknown_rather_than_empty(self):
        """A platform-scope authoring pass is written against SYSTEM and resolved later
        against N tenant catalogs, so absence there proves nothing — the same reasoning
        `relationship_catalog_authoritative` already carries in the validator."""
        signals = detect_signals(
            "thing",
            relationship_types={"at": _rel("at")},
            relationship_catalog_authoritative=False,
        )
        assert signals.relationships is None

    def test_only_relationships_touching_this_type_count(self):
        signals = detect_signals(
            "person",
            relationship_types={
                "mine": _rel("mine", types=("person",)),
                "theirs": _rel("theirs", types=("widget",)),
            },
        )
        assert set(signals.relationships or {}) == {"mine"}

    def test_an_unconstrained_contract_touches_everything(self):
        """A contract that declares no endpoints declares no restriction. Excluding it
        would hide a relationship the author may legitimately bind."""
        unconstrained = RelationshipContract(id="any")
        signals = detect_signals("person", relationship_types={"any": unconstrained})
        assert set(signals.relationships or {}) == {"any"}

    def test_an_absent_asset_predicate_set_is_unknown_not_false(self):
        assert detect_signals("thing").asset_plane_known is None

    def test_detected_lists_every_signal_that_holds(self):
        signals = _signals(
            field_types={"a": "date", "b": "date", "where": "geoPoint"},
            relationships={"at": _rel("at"), "partOf": _rel("partOf", hierarchy=True)},
            asset_plane_known=True,
        )
        assert signals.detected() == (
            SIGNAL_BASELINE,
            SIGNAL_HIERARCHY_CONTRACT,
            SIGNAL_TEMPORAL_FIELD,
            SIGNAL_INTERVAL_FIELDS,
            SIGNAL_GEO_FIELD,
            SIGNAL_PARTICIPANT_RELATIONSHIPS,
            SIGNAL_RELATIONSHIP_REACH,
            SIGNAL_ASSET_PLANE,
        )


# ---------------------------------------------------------------------------
# The section plan
# ---------------------------------------------------------------------------

_ARCHETYPE_EVENT_BODY = {
    "schemaVersion": "1",
    "entityTypeId": "${entity_type_id}",
    "scope": "tenant",
    "arrangement": "stacked",
    "header": {"titleBinding": "name"},
    "graph": {"enabled": True, "defaultDepth": 2},
    "sections": [
        {"id": "schedule", "component": "timeline", "bindings": {"fields": ["start", "end"]}},
        {
            "id": "participants",
            "component": "relationship-table",
            "relationshipProfile": {"relationshipType": "hasParticipant"},
        },
        {"id": "venue", "component": "map", "bindings": {"fields": ["where"]}},
        {"id": "assets", "component": "asset-gallery"},
        {"id": "details", "component": "metadata-table"},
        {"id": "graph", "component": "graph-launcher"},
    ],
}


def _plan(**overrides):
    return plan_view(_ARCHETYPE_EVENT_BODY, _signals(**overrides))


class TestEverySectionCarriesItsSignal:
    def test_each_component_family_names_the_fact_it_needs(self):
        plan = _plan(
            field_types={"start": "date", "end": "date", "where": "geoPoint"},
            relationships={"hasParticipant": _rel("hasParticipant")},
            asset_plane_known=True,
        )
        by_id = {section.section_id: section for section in plan.sections}
        assert by_id["schedule"].signal == SIGNAL_TEMPORAL_FIELD
        assert by_id["venue"].signal == SIGNAL_GEO_FIELD
        assert by_id["participants"].signal == SIGNAL_PARTICIPANT_RELATIONSHIPS
        assert by_id["assets"].signal == SIGNAL_ASSET_PLANE
        assert by_id["details"].signal == SIGNAL_BASELINE
        # CHROME, not relationship reach. The launcher is never hidden (a rule), but it must
        # not claim a signal either: returning reach put a green "many relationship types"
        # chip on the launcher of a type with NO relationships, naming a signal absent from
        # the plan's own `detected_signals`.
        assert by_id["graph"].signal == SIGNAL_CHROME
        assert not [section for section in plan.sections if section.hidden]

    def test_the_archetype_section_order_is_preserved(self):
        """It is a designed composition, and re-ordering it here would make the wizard's
        output differ from the same template imported directly."""
        plan = _plan()
        assert [section.section_id for section in plan.sections] == [
            "schedule",
            "participants",
            "venue",
            "assets",
            "details",
            "graph",
        ]


class TestUnbindableSectionsAreHiddenAndExplained:
    def test_a_map_without_a_geo_field_is_hidden_with_that_reason(self):
        plan = _plan(field_types={"start": "date"})
        venue = next(s for s in plan.sections if s.section_id == "venue")
        assert venue.hidden is True
        assert venue.hidden_reason == HIDDEN_REASON_NO_GEO_FIELD
        # Hidden, NOT deleted: the archetype expected something this type does not have,
        # and that is the fact the author most needs in order to add it.
        assert venue.body["visible"] is False

    def test_a_timeline_without_a_temporal_field_is_hidden(self):
        plan = _plan(field_types={"name": "string"})
        schedule = next(s for s in plan.sections if s.section_id == "schedule")
        assert (schedule.hidden, schedule.hidden_reason) == (True, HIDDEN_REASON_NO_TEMPORAL_FIELD)

    def test_a_relationship_section_naming_an_unavailable_type_is_hidden(self):
        plan = _plan(relationships={"somethingElse": _rel("somethingElse")})
        participants = next(s for s in plan.sections if s.section_id == "participants")
        assert (participants.hidden, participants.hidden_reason) == (
            True,
            HIDDEN_REASON_NO_RELATIONSHIP,
        )

    def test_the_NAMED_relationship_is_what_is_checked(self):
        """A section pointed at `hasParticipant` needs `hasParticipant`, not "any
        relationship" — the fallback to the family applies only when it names none."""
        plan = _plan(relationships={"hasParticipant": _rel("hasParticipant")})
        participants = next(s for s in plan.sections if s.section_id == "participants")
        assert participants.hidden is False

    def test_an_unknown_field_set_hides_with_an_UNKNOWN_reason_not_an_accusation(self):
        plan = _plan(field_types=None)
        for section_id in ("schedule", "venue"):
            section = next(s for s in plan.sections if s.section_id == section_id)
            assert (section.hidden, section.hidden_reason) == (True, HIDDEN_REASON_UNKNOWN_FIELDS)

    def test_an_unknown_relationship_catalog_hides_with_its_own_reason(self):
        plan = _plan(relationships=None)
        participants = next(s for s in plan.sections if s.section_id == "participants")
        assert (participants.hidden, participants.hidden_reason) == (
            True,
            HIDDEN_REASON_UNKNOWN_RELATIONSHIPS,
        )
        # …and the graph launcher is NOT hidden on an unknown catalog: it is chrome, the
        # publish gate has its own launch-point rule, and hiding it would remove the
        # reader's only way into the graph on a type whose catalog merely failed to read.
        graph = next(s for s in plan.sections if s.section_id == "graph")
        assert graph.hidden is False

    def test_an_asset_section_is_never_hidden(self):
        """No per-type asset fact exists; assets attach at runtime. A type with none
        today has some tomorrow, and an asset section binds nothing type-specific."""
        plan = _plan(asset_plane_known=None)
        assets = next(s for s in plan.sections if s.section_id == "assets")
        assert assets.hidden is False

    def test_the_graph_launcher_is_never_hidden(self):
        """Not an omission. ``graph.launchPoints.launcherSection`` is a document-level
        claim the publish gate checks against the presence of a VISIBLE launcher
        (ENTITYVIEW-015), so hiding it would make the archetype's own graph block
        self-contradictory and refuse the publish."""
        plan = _plan(relationships={})
        graph = next(s for s in plan.sections if s.section_id == "graph")
        assert graph.hidden is False


class TestHidingIsNotEnoughOnItsOwn:
    """The wizard matrix's finding, pinned at the rule level.

    ``_is_visible`` gates only the visible-section budget, the content requirement and
    the graph-launcher rule — every FIELD and RELATIONSHIP rule judges all sections. So a
    hidden section still pointing at a relationship type this tenant does not have is a
    blocking ``ENTITYVIEW-019``, and the plan would strand the author in an unpublishable
    draft. The reference comes off, and is reported.
    """

    def test_a_hidden_relationship_section_loses_its_profile_and_says_so(self):
        plan = _plan(relationships={"somethingElse": _rel("somethingElse")})
        participants = next(s for s in plan.sections if s.section_id == "participants")
        assert "relationshipProfile" not in participants.body
        assert participants.dropped_binding == "hasParticipant"
        # Everything else about the section survives — it is a placeholder, not a hole.
        assert participants.body["component"] == "relationship-table"
        assert participants.body["id"] == "participants"

    def test_a_hidden_field_section_loses_its_fields_and_says_which(self):
        plan = _plan(field_types={"name": "string"})
        venue = next(s for s in plan.sections if s.section_id == "venue")
        assert "bindings" not in venue.body
        assert venue.dropped_binding == "where"

    def test_the_definition_carries_no_reference_the_gate_would_refuse(self):
        plan = _plan(field_types={"name": "string"}, relationships={})
        assert plan.definition is not None
        for section in plan.definition["sections"]:
            if section.get("visible") is False:
                assert "relationshipProfile" not in section
                assert not (section.get("bindings") or {}).get("fields")


class TestRebindingIsTheWholeJob:
    """An archetype names ``startDate``/``endDate``; a tenant's type says ``airDate``.

    Hiding the timeline there would refuse to do the one thing the author came for, so a
    field-bound section is re-pointed at this type's own fields of the required KIND. Only
    ``map`` and ``timeline`` are re-pointed — those are the two components whose contract
    names a required field type; re-pointing a ``field-group`` would be choosing which of
    a type's fields an author cares about, which is a guess rather than a rule.
    """

    def test_a_timeline_is_re_pointed_at_this_types_temporal_fields(self):
        plan = _plan(
            field_types={"airDate": "date", "recordedOn": "datetime"},
            relationships={"hasParticipant": _rel("hasParticipant")},
        )
        schedule = next(s for s in plan.sections if s.section_id == "schedule")
        assert schedule.hidden is False
        assert schedule.body["bindings"]["fields"] == ["airDate", "recordedOn"]
        assert schedule.rebound_binding == "airDate, recordedOn"

    def test_a_timeline_binds_at_most_two_dates(self):
        """The interval shape every shipped timeline uses. A timeline of eight dates is a
        table."""
        plan = _plan(field_types={f"d{i}": "date" for i in range(8)})
        schedule = next(s for s in plan.sections if s.section_id == "schedule")
        assert len(schedule.body["bindings"]["fields"]) == 2

    def test_a_map_is_re_pointed_at_this_types_geo_fields(self):
        plan = _plan(field_types={"placedAt": "geoPoint"})
        venue = next(s for s in plan.sections if s.section_id == "venue")
        assert venue.body["bindings"]["fields"] == ["placedAt"]
        assert venue.rebound_binding == "placedAt"

    def test_an_archetype_binding_that_already_fits_is_left_alone(self):
        """An author who imported the matching schema gets the composition verbatim —
        re-pointing it would silently reorder their own design."""
        plan = _plan(field_types={"start": "date", "end": "date", "where": "geoPoint"})
        schedule = next(s for s in plan.sections if s.section_id == "schedule")
        assert schedule.body["bindings"]["fields"] == ["start", "end"]
        assert schedule.rebound_binding is None

    def test_nothing_is_re_pointed_on_an_unknown_field_set(self):
        plan = _plan(field_types=None)
        assert all(section.rebound_binding is None for section in plan.sections)


class TestThePlanRecord:
    def test_it_records_what_FR_28_asks_for(self):
        plan = _plan(
            field_types={"start": "date", "end": "date"},
            relationships={"hasParticipant": _rel("hasParticipant")},
        )
        payload = plan.to_dict()
        assert payload["entity_type_id"] == "thing"
        assert payload["archetype"] == ARCHETYPE_EVENT
        assert payload["base_template"] == ARCHETYPE_TEMPLATES[ARCHETYPE_EVENT]
        assert payload["relationship_profiles"] == {"participants": "hasParticipant"}
        assert payload["graph_default"] == {"enabled": True, "defaultDepth": 2}
        assert payload["explanation"]
        assert [section["section_id"] for section in payload["sections"]]

    def test_the_graph_default_is_the_archetype_verbatim(self):
        """Not re-decided: the publish gate owns the depth and launch-point rules, and a
        second opinion here would be a second place they can diverge."""
        assert _plan().graph_default == _ARCHETYPE_EVENT_BODY["graph"]

    def test_the_explanation_names_the_deciding_signals_and_the_hidden_sections(self):
        plan = _plan(
            field_types={"start": "date", "end": "date"},
            relationships={"hasParticipant": _rel("hasParticipant")},
        )
        explanation = plan.explanation()
        assert "event archetype" in explanation
        assert "time interval" in explanation
        assert "venue" in explanation  # the map, hidden for want of a geoPoint
        assert "deterministic" in explanation

    def test_the_explanation_says_when_nothing_is_hidden(self):
        plan = _plan(
            field_types={"start": "date", "end": "date", "where": "geoPoint"},
            relationships={"hasParticipant": _rel("hasParticipant")},
        )
        assert "Every section in this archetype binds" in plan.explanation()

    def test_the_placeholder_is_substituted_and_the_definition_is_built(self):
        plan = _plan()
        assert plan.definition is not None
        assert plan.definition["entityTypeId"] == "thing"
        assert plan.unresolved_placeholders == frozenset()

    def test_an_unfillable_placeholder_leaves_NO_definition(self):
        """The wizard collects those values. A definition with a raw token in it
        would be a draft whose every field rule keys off a string that is not a type."""
        body = dict(_ARCHETYPE_EVENT_BODY)
        body["header"] = {"titleBinding": "${title_field}"}
        plan = plan_view(body, _signals())
        assert plan.unresolved_placeholders == frozenset({"title_field"})
        assert plan.definition is None
        assert "only you can supply" in plan.explanation()

    def test_a_non_dict_body_plans_nothing_rather_than_raising(self):
        plan = plan_view("not a body", _signals())
        assert plan.sections == ()
        assert plan.recommendation.archetype == ARCHETYPE_CUSTOM


class TestTheReferencesInsideABindableSection:
    """``edgeFields`` and ``savedFilters`` are references too, and both are blocking.

    The shipped event archetype binds ``edgeFields: ["role"]``; a tenant catalog whose
    ``hasParticipant`` contract carries other columns turned that archetype's participants
    section into an ``ENTITYVIEW-028`` refusal. Same shape
    for ``savedFilters`` on a non-filterable asset field (``ENTITYVIEW-023``), which the
    shipped ``location`` seed really carries.
    """

    def _plan_with(self, section, **facts):
        body = {
            "schemaVersion": "1",
            "entityTypeId": "${entity_type_id}",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [{"id": "details", "component": "metadata-table"}, section],
        }
        return plan_view(body, _signals(**facts))

    def test_an_unknown_edge_field_is_pruned_and_reported(self):
        contract = RelationshipContract(
            id="hasParticipant",
            source_types=frozenset({"thing"}),
            target_types=frozenset({"thing"}),
            edge_fields=frozenset({"note"}),
        )
        plan = self._plan_with(
            {
                "id": "participants",
                "component": "relationship-table",
                "relationshipProfile": {
                    "relationshipType": "hasParticipant",
                    "edgeFields": ["role", "note"],
                },
            },
            relationships={"hasParticipant": contract},
        )
        section = next(s for s in plan.sections if s.section_id == "participants")
        assert section.hidden is False
        assert section.body["relationshipProfile"]["edgeFields"] == ["note"]
        assert section.dropped_binding == "edgeFields.role"

    def test_the_key_comes_off_when_nothing_survives(self):
        contract = RelationshipContract(
            id="rel", source_types=frozenset({"thing"}), edge_fields=frozenset()
        )
        plan = self._plan_with(
            {
                "id": "related",
                "component": "relationship-list",
                "relationshipProfile": {"relationshipType": "rel", "edgeFields": ["nope"]},
            },
            relationships={"rel": contract},
        )
        section = next(s for s in plan.sections if s.section_id == "related")
        assert "edgeFields" not in section.body["relationshipProfile"]

    def test_unknown_edge_fields_are_left_alone(self):
        """``edge_fields=None`` means nobody resolved them. Pruning on a guess would
        delete an author's correct configuration."""
        contract = RelationshipContract(id="rel", source_types=frozenset({"thing"}))
        plan = self._plan_with(
            {
                "id": "related",
                "component": "relationship-list",
                "relationshipProfile": {"relationshipType": "rel", "edgeFields": ["whatever"]},
            },
            relationships={"rel": contract},
        )
        section = next(s for s in plan.sections if s.section_id == "related")
        assert section.body["relationshipProfile"]["edgeFields"] == ["whatever"]
        assert section.dropped_binding is None

    def _table(self, columns: list, edge_fields) -> dict:
        contract = RelationshipContract(
            id="hasParticipant",
            source_types=frozenset({"thing"}),
            target_types=frozenset({"thing"}),
            edge_fields=edge_fields,
        )
        plan = self._plan_with(
            {
                "id": "participants",
                "component": "relationship-table",
                "relationshipProfile": {
                    "relationshipType": "hasParticipant",
                    "tableColumns": columns,
                },
            },
            relationships={"hasParticipant": contract},
        )
        return next(s for s in plan.sections if s.section_id == "participants")

    def test_an_edge_table_column_keeps_only_the_fields_the_link_carries(self):
        """The same reference as ``edgeFields``, in a table column (``ENTITYVIEW-028``)."""
        section = self._table(
            [
                {"source": "type"},
                {"source": "target", "fields": ["startTime"], "label": "Start"},
                {"source": "edge", "fields": ["role", "note"], "label": "Role"},
                {"source": "edge", "fields": ["billing"]},
            ],
            frozenset({"note"}),
        )

        assert section.body["relationshipProfile"]["tableColumns"] == [
            {"source": "type"},
            {"source": "target", "fields": ["startTime"], "label": "Start"},
            {"source": "edge", "fields": ["note"], "label": "Role"},
        ]
        assert section.dropped_binding == "tableColumns.role, tableColumns.billing"

    def test_table_columns_come_off_when_no_column_survives(self):
        section = self._table([{"source": "edge", "fields": ["role"]}], frozenset())

        assert "tableColumns" not in section.body["relationshipProfile"]

    def test_table_columns_are_left_alone_when_the_edge_shape_is_unknown(self):
        columns = [{"source": "edge", "fields": ["whatever"]}]
        section = self._table(columns, None)

        assert section.body["relationshipProfile"]["tableColumns"] == columns
        assert section.dropped_binding is None

    def test_a_saved_filter_on_a_non_filterable_field_is_pruned(self):
        plan = self._plan_with(
            {
                "id": "gallery",
                "component": "asset-gallery",
                "savedFilters": [{"field": "role", "value": "x"}, {"field": "title", "value": "y"}],
            },
            asset_plane_known=True,
            asset_predicate_fields=frozenset({"title"}),
        )
        section = next(s for s in plan.sections if s.section_id == "gallery")
        assert section.body["savedFilters"] == [{"field": "title", "value": "y"}]
        assert section.dropped_binding == "savedFilters.role"

    def test_saved_filters_are_left_alone_when_the_predicate_set_is_unknown(self):
        plan = self._plan_with(
            {
                "id": "gallery",
                "component": "asset-gallery",
                "savedFilters": [{"field": "role", "value": "x"}],
            },
            asset_predicate_fields=None,
        )
        section = next(s for s in plan.sections if s.section_id == "gallery")
        assert section.body["savedFilters"] == [{"field": "role", "value": "x"}]


class TestTotalityAndTheThirdFieldState:
    def test_a_scalar_sections_key_plans_nothing_rather_than_raising(self):
        plan = plan_view({"schemaVersion": "1", "sections": "nope", "graph": 7}, _signals())
        assert plan.sections == ()
        assert plan.graph_default == {}

    def test_an_empty_type_id_is_not_instantiable(self):
        """``${entity_type_id}`` would substitute to ``""``, which the structural gate
        refuses — claiming that plan is instantiable hands the wizard an unusable draft."""
        plan = plan_view(
            {"schemaVersion": "1", "entityTypeId": "${entity_type_id}", "sections": []},
            TypeSignals(entity_type_id=""),
        )
        assert plan.definition is None

    def test_resolved_NAMES_with_no_declared_types_is_unknown_not_empty(self):
        """The third state: the artifact resolved but carries no capabilities block, so
        the names are known and the TOKENS are not. Reading it as "declares nothing"
        accused a type of having no geo field when nobody had looked."""
        signals = TypeSignals(
            entity_type_id="thing", field_types={}, field_names=frozenset({"where"})
        )
        assert signals.types_known is False
        plan = plan_view(_ARCHETYPE_EVENT_BODY, signals)
        venue = next(s for s in plan.sections if s.section_id == "venue")
        assert (venue.hidden, venue.hidden_reason) == (True, HIDDEN_REASON_UNKNOWN_FIELDS)

    def test_a_genuinely_fieldless_type_is_still_empty_not_unknown(self):
        signals = TypeSignals(entity_type_id="thing", field_types={}, field_names=frozenset())
        assert signals.types_known is True

    def test_a_field_group_naming_a_missing_field_is_hidden(self):
        body = {
            "schemaVersion": "1",
            "entityTypeId": "thing",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [
                {"id": "details", "component": "metadata-table"},
                {"id": "bio", "component": "field-group", "bindings": {"fields": ["nope"]}},
            ],
        }
        plan = plan_view(body, _signals(field_types={"name": "string"}))
        bio = next(s for s in plan.sections if s.section_id == "bio")
        assert (bio.hidden, bio.hidden_reason) == (True, HIDDEN_REASON_FIELDS_NOT_AVAILABLE)


class TestTheRejectionReasonsArePrecise:
    def test_a_type_with_a_date_but_no_interval_is_told_that(self):
        """The review step renders this. Telling an author with a ``birthDate`` that their type "has
        no date field" sends them to add one that is already there."""
        one_date = _signals(field_types={"birthDate": "date"}, relationships={"at": _rel("at")})
        assert dict(recommend_archetype(one_date).rejected)[ARCHETYPE_EVENT] == (
            HIDDEN_REASON_NO_INTERVAL
        )

    def test_a_type_with_no_date_at_all_is_told_THAT(self):
        none = _signals(relationships={"at": _rel("at")})
        assert dict(recommend_archetype(none).rejected)[ARCHETYPE_EVENT] == (
            HIDDEN_REASON_NO_TEMPORAL_FIELD
        )

    def test_the_rejection_order_is_the_documented_ladder(self):
        rejected = [archetype for archetype, _ in recommend_archetype(_signals()).rejected]
        assert tuple(rejected) == ARCHETYPES[:-1]


class TestTheDetectedSignalsRideOnThePlan:
    def test_the_plan_reports_every_signal_not_just_the_deciding_ones(self):
        """The review step renders these as the schema-signal chips, so they ride on the
        plan rather than being recomputed by the surface."""
        plan = _plan(
            field_types={"a": "date", "b": "date", "where": "geoPoint"},
            relationships={"hasParticipant": _rel("hasParticipant")},
        )
        payload = plan.to_dict()
        assert SIGNAL_GEO_FIELD in payload["detected_signals"]
        assert SIGNAL_INTERVAL_FIELDS in payload["detected_signals"]
        assert payload["detected_signals"][0] == SIGNAL_BASELINE


class TestBindabilityAsksAWiderQuestionThanTheLadder:
    """A hierarchy contract does not make a type an event; it does make a relationship
    list bindable.

    ``participant_relationships`` (non-hierarchy) is the LADDER's signal, and
    ``live_relationships`` (all non-deprecated) is what section bindability asks — a
    "parts of this" list bound to ``partOf`` is a correct composition, and hiding it would
    refuse the platform's own hierarchy vocabulary.
    """

    def test_a_relationship_list_may_bind_a_hierarchy_contract(self):
        body = {
            "schemaVersion": "1",
            "entityTypeId": "thing",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [
                {"id": "details", "component": "metadata-table"},
                {
                    "id": "parts",
                    "component": "relationship-list",
                    "relationshipProfile": {"relationshipType": "partOf"},
                },
            ],
        }
        plan = plan_view(body, _signals(relationships={"partOf": _rel("partOf", hierarchy=True)}))
        parts = next(s for s in plan.sections if s.section_id == "parts")
        assert parts.hidden is False

    def test_but_a_hierarchy_contract_alone_still_does_not_make_an_event(self):
        signals = _signals(
            field_types={"a": "date", "b": "date"},
            relationships={"partOf": _rel("partOf", hierarchy=True)},
        )
        # The hierarchy rung catches it first, which is the point of the ladder's order.
        assert recommend_archetype(signals).archetype == ARCHETYPE_HIERARCHY
        assert signals.participant_relationships == ()
        assert signals.live_relationships == ("partOf",)

    def test_hierarchy_cards_still_require_a_HIERARCHY_contract(self):
        body = {
            "schemaVersion": "1",
            "entityTypeId": "thing",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [
                {"id": "details", "component": "metadata-table"},
                {
                    "id": "children",
                    "component": "hierarchy-cards",
                    "relationshipProfile": {"relationshipType": "mentions"},
                },
            ],
        }
        plan = plan_view(body, _signals(relationships={"mentions": _rel("mentions")}))
        children = next(s for s in plan.sections if s.section_id == "children")
        assert (children.hidden, children.hidden_reason) == (True, HIDDEN_REASON_NO_RELATIONSHIP)

    def test_an_id_less_section_gets_a_key_that_cannot_collide(self):
        body = {
            "schemaVersion": "1",
            "entityTypeId": "thing",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [
                {"component": "metadata-table"},
                {"id": "section-0", "component": "metadata-table"},
            ],
        }
        plan = plan_view(body, _signals())
        assert [s.section_id for s in plan.sections] == ["#0", "section-0"]


# ---------------------------------------------------------------------------
# A map with no point of its own maps its located counterparts
# ---------------------------------------------------------------------------

_DEPICTS = RelationshipContract(
    id="depicts",
    source_types=frozenset({"location"}),
    target_types=frozenset({"narrative-location"}),
    edge_fields=frozenset(
        {"depictionType", "depictionScope", "startDate", "endDate", "description", "note"}
    ),
)


def _story_place_signals(**overrides) -> TypeSignals:
    base = {
        "entity_type_id": "narrative-location",
        "field_types": {"name": "string", "scriptName": "string"},
        "field_names": frozenset({"name", "scriptName"}),
        "relationships": {"depicts": _DEPICTS},
        "geo_types": frozenset({"location"}),
    }
    base.update(overrides)
    return TypeSignals(**base)


def _venue(plan):
    return next(section for section in plan.sections if section.section_id == "venue")


class TestAMapIsRepointedAtAGeoCapableRelationship:
    def test_a_story_place_maps_its_depictions_instead_of_hiding_the_map(self):
        venue = _venue(plan_view(_ARCHETYPE_EVENT_BODY, _story_place_signals()))
        assert venue.hidden is False
        assert venue.rebound_binding == "depicts"
        assert venue.body["relationshipProfile"] == {
            "relationshipType": "depicts",
            "edgeFields": ["startDate", "endDate"],
        }
        # The own-fields binding named a field this type does not have; it comes off.
        assert "bindings" not in venue.body

    def test_a_type_with_its_own_point_keeps_its_own_fields_map(self):
        signals = _story_place_signals(
            field_types={"name": "string", "where": "geoPoint"},
            field_names=frozenset({"name", "where"}),
        )
        venue = _venue(plan_view(_ARCHETYPE_EVENT_BODY, signals))
        assert "relationshipProfile" not in venue.body
        assert venue.body["bindings"] == {"fields": ["where"]}

    def test_unknown_geo_types_propose_nothing_and_the_map_hides(self):
        venue = _venue(plan_view(_ARCHETYPE_EVENT_BODY, _story_place_signals(geo_types=None)))
        assert venue.hidden is True
        assert venue.hidden_reason == HIDDEN_REASON_NO_GEO_FIELD

    def test_a_relationship_facing_nothing_located_is_not_proposed(self):
        """The far side is judged as ENTITYVIEW-047 judges it."""
        venue = _venue(
            plan_view(_ARCHETYPE_EVENT_BODY, _story_place_signals(geo_types=frozenset({"person"})))
        )
        assert venue.hidden is True
        assert "relationshipProfile" not in venue.body

    def test_the_proposal_is_deterministic(self):
        first = plan_view(_ARCHETYPE_EVENT_BODY, _story_place_signals()).to_dict()
        second = plan_view(_ARCHETYPE_EVENT_BODY, _story_place_signals()).to_dict()
        assert first == second
