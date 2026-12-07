"""The author's answers as rule input — normalization, base, ordering.

The wizard's rules derive a plan from the SCHEMA alone. This is the second input the review
step names, and it is table-tested for the same reason: the review step promises that the
same schema and the same answers always produce exactly the same draft, so every effect
an answer has must be a rule with a row, not a judgement.

The claims that need their own attention, because each is a place a reasonable
implementation goes wrong quietly:

* **An ordering answer must not brick the wizard.** An author who reorders sections and
  then changes base has named ids the new base does not have. Refusing is wrong (they
  cannot proceed) and silently dropping is wrong (they conclude the wizard ignores them),
  so stale ids are REPORTED.
* **An exclusion is not a hidden section.** Rule-hidden means "your type cannot bind
  this, and it will turn itself on when it can"; answer-excluded means "you said no".
  Conflating them tells an author their own choice was a schema limitation.
* **Turning the graph off must disable the graph BLOCK too.** Excluding the launcher and
  leaving ``graph.enabled`` true composes a draft rule 015 refuses.
* **An explanation only mentions answers that did something.** A list of no-ops reads as
  a list of effects.

"""

from __future__ import annotations

import pytest
from domain.view_semantics import RelationshipContract
from domain.wizard_rules import (
    ARCHETYPE_CUSTOM,
    ARCHETYPE_EVENT,
    ARCHETYPE_MEDIA,
    EXCLUDED_REASON_GRAPH_NOT_WANTED,
    STARTING_POINT_AI,
    STARTING_POINT_BLANK,
    STARTING_POINT_TEMPLATE,
    TypeSignals,
    WizardAnswers,
    answers_from_wire,
    apply_answers,
    base_for_answers,
    compose_definition,
    plan_view,
    recommend_archetype,
)

# ---------------------------------------------------------------------------
# Fixtures shaped like the SHIPPED event archetype
# ---------------------------------------------------------------------------

_BODY = {
    "schemaVersion": "1",
    "entityTypeId": "${entity_type_id}",
    "scope": "tenant",
    "arrangement": "stacked",
    "header": {"titleBinding": "name", "keyArt": False},
    "sections": [
        {
            "id": "schedule",
            "component": "timeline",
            "placement": {"zone": "a", "span": 2},
            "bindings": {"fields": ["startDate", "endDate"]},
        },
        {
            "id": "participants",
            "component": "relationship-table",
            "placement": {"zone": "a"},
            "relationshipProfile": {"relationshipType": "hasParticipant"},
        },
        {
            "id": "venue",
            "component": "map",
            "placement": {"zone": "b"},
            "bindings": {"fields": ["coordinates"]},
        },
        {"id": "assets", "component": "asset-gallery", "placement": {"zone": "b"}},
        {"id": "details", "component": "metadata-table", "placement": {"zone": "b"}},
        {"id": "graph", "component": "graph-launcher", "placement": {"zone": "b"}},
    ],
    "graph": {"enabled": True, "defaultDepth": 2, "allowedDepths": [1, 2, 3]},
}


def _signals() -> TypeSignals:
    """An event-shaped type: an interval, a geo field, a live participant contract."""
    return TypeSignals(
        entity_type_id="sports_game",
        field_types={
            "name": "string",
            "startDate": "date",
            "endDate": "date",
            "coordinates": "geoPoint",
        },
        relationships={
            "hasParticipant": RelationshipContract(
                id="hasParticipant",
                source_types=frozenset({"sports_game"}),
                target_types=frozenset({"team"}),
            )
        },
        asset_plane_known=True,
        asset_predicate_fields=frozenset({"assetType"}),
    )


def _plan(**answer_overrides):
    answers = WizardAnswers(**answer_overrides)
    return apply_answers(plan_view(_BODY, _signals()), answers), answers


def _ids(plan) -> list[str]:
    return [section.section_id for section in plan.sections]


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


class TestAnswersFromWire:
    def test_an_empty_payload_is_the_documented_default(self):
        answers = answers_from_wire({})
        assert answers == WizardAnswers()
        assert answers.starting_point == STARTING_POINT_TEMPLATE
        assert answers.kind is None
        assert answers.graph is True
        # FALSE, and that is the load-bearing default: an untouched run must leave the
        # archetype's own composition alone. It defaulted to True and reordered every plan
        # nobody had answered, then told the author they had asked for it.
        assert answers.scanning is False

    @pytest.mark.parametrize("payload", [None, "nonsense", 7, [], ()])
    def test_a_non_dict_payload_is_the_default_rather_than_a_crash(self, payload):
        assert answers_from_wire(payload) == WizardAnswers()

    def test_it_reads_both_wire_and_stored_key_casing(self):
        """The wire is camelCase and a row written by an older surface may be snake."""
        assert answers_from_wire({"startingPoint": "blank"}).starting_point == "blank"
        assert answers_from_wire({"starting_point": "blank"}).starting_point == "blank"

    @pytest.mark.parametrize("value", ["telepathy", "TEMPLATE", "", "blank "])
    def test_an_unrecognized_starting_point_is_refused_not_defaulted(self, value):
        """Defaulting would silently plan a different draft than the author asked for."""
        with pytest.raises(ValueError, match="startingPoint"):
            answers_from_wire({"startingPoint": value})

    def test_an_unrecognized_kind_is_refused(self):
        with pytest.raises(ValueError, match="kind"):
            answers_from_wire({"kind": "sportsball"})

    def test_an_absent_or_blank_kind_means_the_rules_decide(self):
        assert answers_from_wire({}).kind is None
        assert answers_from_wire({"kind": None}).kind is None
        assert answers_from_wire({"kind": "   "}).kind is None
        assert answers_from_wire({"kind": 7}).kind is None

    def test_priorities_are_deduplicated_first_mention_wins(self):
        """A repeated id in an ORDERING is not an ordering, and first-wins is the only
        reading stable under a client that appends rather than replaces."""
        answers = answers_from_wire({"priorities": ["b", "a", "b", "", None, 7]})
        assert answers.priorities == ("b", "a")

    @pytest.mark.parametrize(
        "value,expected",
        [
            (False, False),
            (True, True),
            ("false", False),
            ("FALSE", False),
            ("0", False),
            ("no", False),
            ("true", True),
            ("1", True),
            (None, True),
            ("maybe", True),
        ],
    )
    def test_string_booleans_are_read_as_booleans(self, value, expected):
        """A form-encoded client sends ``"false"``. Treating that as truthy is the
        classic way a "graph off" answer turns the graph on."""
        assert answers_from_wire({"graph": value}).graph is expected

    def test_it_round_trips_through_the_stored_shape(self):
        answers = WizardAnswers(
            starting_point=STARTING_POINT_BLANK,
            kind=ARCHETYPE_MEDIA,
            priorities=("a", "b"),
            graph=False,
            scanning=False,
        )
        assert answers_from_wire(answers.to_dict()) == answers


# ---------------------------------------------------------------------------
# Which base
# ---------------------------------------------------------------------------


class TestBaseForAnswers:
    def test_taking_the_recommendation_is_not_an_override(self):
        recommendation = recommend_archetype(_signals())
        assert recommendation.archetype == ARCHETYPE_EVENT
        assert base_for_answers(WizardAnswers(), recommendation) == (ARCHETYPE_EVENT, False)

    def test_a_declared_kind_wins_and_is_marked_as_an_override(self):
        """The card has to say "you chose media; the rules read this as an event". A
        surface that could only see the chosen base would present the author's own
        override as the engine's conclusion."""
        recommendation = recommend_archetype(_signals())
        assert base_for_answers(WizardAnswers(kind=ARCHETYPE_MEDIA), recommendation) == (
            ARCHETYPE_MEDIA,
            True,
        )

    def test_a_declared_kind_that_agrees_is_not_an_override(self):
        recommendation = recommend_archetype(_signals())
        assert base_for_answers(WizardAnswers(kind=ARCHETYPE_EVENT), recommendation) == (
            ARCHETYPE_EVENT,
            False,
        )

    def test_blank_means_the_custom_archetype_not_an_empty_document(self):
        """The wizard's promise is that the author never lands on an empty canvas."""
        recommendation = recommend_archetype(_signals())
        assert base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_BLANK), recommendation
        ) == (ARCHETYPE_CUSTOM, True)

    def test_blank_on_a_type_the_rules_already_call_custom_is_not_an_override(self):
        recommendation = recommend_archetype(TypeSignals(entity_type_id="thing"))
        assert recommendation.archetype == ARCHETYPE_CUSTOM
        assert base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_BLANK), recommendation
        ) == (ARCHETYPE_CUSTOM, False)

    def test_blank_outranks_a_declared_kind(self):
        """ "Start from nothing" is a statement about the BASE; "what kind of thing" is a
        statement about the type. The base answer is the one being asked here."""
        recommendation = recommend_archetype(_signals())
        archetype, _ = base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_BLANK, kind=ARCHETYPE_MEDIA),
            recommendation,
        )
        assert archetype == ARCHETYPE_CUSTOM

    def test_the_ai_path_has_no_deterministic_plan_and_NAMES_the_route_that_does(self):
        """The refusal used to name a later phase, which stopped being true when AI generation shipped
        the generation route. It now names that route, because the message is what a client
        that asked for AI on the wrong endpoint actually reads."""
        recommendation = recommend_archetype(_signals())
        with pytest.raises(ValueError, match="wizard/generate"):
            base_for_answers(WizardAnswers(starting_point=STARTING_POINT_AI), recommendation)

    def test_the_ai_path_DOES_have_a_fallback_when_the_generation_route_asks(self):
        """`ai_falls_back=True` is the one caller entitled to a deterministic answer for an
        AI start: the generation fallback IS the archetype draft."""
        recommendation = recommend_archetype(_signals())

        archetype, override = base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_AI), recommendation, ai_falls_back=True
        )

        assert archetype == recommendation.archetype
        # Nothing was overridden — the author asked for AI and the rules supplied the base.
        assert override is False

    def test_an_ANSWERED_archetype_governs_the_ai_fallback_too(self):
        """Step 2 asks "what kind of thing is this?" on every path. An author can answer it,
        return to step 1 and choose AI — and the answer has to still mean something, or the
        review step previews one fallback while the server would compose another."""
        recommendation = recommend_archetype(_signals())
        assert recommendation.archetype != ARCHETYPE_MEDIA, "fixture no longer exercises this"

        archetype, override = base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_AI, kind=ARCHETYPE_MEDIA),
            recommendation,
            ai_falls_back=True,
        )

        assert archetype == ARCHETYPE_MEDIA
        # And it IS an override, so the recommendation card can say what the rules concluded.
        assert override is True

    def test_an_answered_archetype_that_MATCHES_the_recommendation_is_not_an_override(self):
        recommendation = recommend_archetype(_signals())

        _archetype, override = base_for_answers(
            WizardAnswers(starting_point=STARTING_POINT_AI, kind=recommendation.archetype),
            recommendation,
            ai_falls_back=True,
        )

        assert override is False


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


class TestOrdering:
    def test_no_answers_leaves_the_archetypes_own_order(self):
        """``plan_view`` never reorders — a rule that silently re-composed a designed
        template would make the wizard's output differ from the same template imported
        directly. Only an explicit answer may move things, and a DEFAULT is not an answer.
        """
        plan, _ = _plan()
        assert _ids(plan) == ["schedule", "participants", "venue", "assets", "details", "graph"]
        assert plan.answer_notes == ()

    def test_named_sections_lead_in_the_order_they_were_named(self):
        plan, _ = _plan(priorities=("assets", "schedule"))
        assert _ids(plan)[:2] == ["assets", "schedule"]

    def test_unnamed_sections_keep_their_relative_order_behind_the_named_ones(self):
        plan, _ = _plan(priorities=("assets",))
        assert _ids(plan) == ["assets", "schedule", "participants", "venue", "details", "graph"]

    def test_scanning_ranks_the_field_dump_last(self):
        scanning, _ = _plan(scanning=True)
        reading, _ = _plan(scanning=False)
        assert _ids(scanning)[-1] == "details"
        assert _ids(reading)[-1] == "graph", (
            "with scanning off the archetype's own order must survive, or the assertion "
            "above proves nothing"
        )

    def test_the_scanning_note_only_fires_when_something_actually_MOVED(self):
        """An author who pinned the field dump FIRST was told it "sits last" — the note
        tested that a field-dump section existed, not that the demotion happened."""
        pinned, _ = _plan(priorities=("details",), scanning=True)
        assert _ids(pinned)[0] == "details"
        assert "sits last" not in pinned.explanation()

        moved, _ = _plan(scanning=True)
        assert _ids(moved)[-1] == "details"
        assert "details sits last" in moved.explanation()

    def test_an_explicit_priority_outranks_the_scanning_demotion(self):
        """One answer is about this section, the other about the page. The specific one
        wins."""
        plan, _ = _plan(priorities=("details",), scanning=True)
        assert _ids(plan)[0] == "details"

    def test_a_stale_ordering_id_is_reported_and_the_rest_still_applies(self):
        plan, _ = _plan(priorities=("assets", "sequence-strip"))
        assert plan.stale_priorities == ("sequence-strip",)
        assert _ids(plan)[0] == "assets"

    def test_the_definition_is_rebuilt_in_the_final_order(self):
        """The document and the review list must not disagree — the list is a claim
        about what the draft will contain, in the order it will contain it."""
        plan, _ = _plan(priorities=("assets", "schedule"))
        assert plan.definition is not None
        assert [section["id"] for section in plan.definition["sections"]] == _ids(plan)

    def test_ordering_does_not_touch_zone_or_span_placement(self):
        """Layout comes from the archetype. Reordering changes DOCUMENT order — what the
        renderer orders by — and a re-ordered section stays in its column."""
        plan, _ = _plan(priorities=("assets",))
        assets = next(s for s in plan.sections if s.section_id == "assets")
        assert assets.body["placement"] == {"zone": "b"}

    def test_identical_answers_produce_identical_plans(self):
        first, _ = _plan(priorities=("assets", "schedule"), graph=False, scanning=True)
        second, _ = _plan(priorities=("assets", "schedule"), graph=False, scanning=True)
        assert first.to_dict() == second.to_dict()


# ---------------------------------------------------------------------------
# Exclusion
# ---------------------------------------------------------------------------


class TestExclusion:
    def test_graph_off_excludes_the_launcher(self):
        plan, _ = _plan(graph=False)
        launcher = next(s for s in plan.sections if s.section_id == "graph")
        assert launcher.excluded_by_answer is True
        assert launcher.excluded_reason == EXCLUDED_REASON_GRAPH_NOT_WANTED
        assert launcher.included_by_default is False

    def test_an_excluded_section_is_not_marked_hidden(self):
        """Rule-hidden means the type cannot bind it; answer-excluded means the author
        said no. Conflating them tells an author their choice was a schema limitation."""
        plan, _ = _plan(graph=False)
        launcher = next(s for s in plan.sections if s.section_id == "graph")
        assert launcher.hidden is False
        assert launcher.hidden_reason is None

    def test_graph_off_also_disables_the_graph_block(self):
        """Excluding the launcher and leaving ``graph.enabled`` true composes a draft
        rule 015 refuses: graph enabled with no reachable launch point."""
        plan, _ = _plan(graph=False)
        assert plan.graph_default["enabled"] is False
        assert plan.definition is not None
        assert plan.definition["graph"]["enabled"] is False

    def test_graph_on_leaves_the_block_exactly_as_the_archetype_shipped_it(self):
        plan, _ = _plan(graph=True)
        assert plan.graph_default == _BODY["graph"]

    def test_the_excluded_section_still_rides_the_plan_so_it_can_be_turned_back_on(self):
        """The review step's include toggle needs the row. Deleting it would make the
        author's own choice unrecoverable without restarting."""
        plan, _ = _plan(graph=False)
        assert "graph" in _ids(plan)

    def test_excluding_lowers_the_included_count_but_not_the_visible_one(self):
        """``visible_sections`` answers "what could the rules bind"; ``included_sections``
        answers "what is the author about to get". The CTA counts the second."""
        with_graph, _ = _plan(graph=True)
        without, _ = _plan(graph=False)
        assert len(without.included_sections) == len(with_graph.included_sections) - 1
        assert len(without.visible_sections) == len(with_graph.visible_sections)

    def test_a_rule_hidden_section_is_left_alone_by_the_answers(self):
        """A minimal type hides the map. The graph answer must not add a second reason to
        a section that is already out for a schema reason."""
        minimal = TypeSignals(
            entity_type_id="thing",
            field_types={"name": "string"},
            relationships={},
            asset_plane_known=True,
            asset_predicate_fields=frozenset(),
        )
        plan = apply_answers(plan_view(_BODY, minimal), WizardAnswers(graph=False))
        venue = next(s for s in plan.sections if s.section_id == "venue")
        assert venue.hidden is True
        assert venue.excluded_by_answer is False


# ---------------------------------------------------------------------------
# The explanation
# ---------------------------------------------------------------------------


class TestTheExplanation:
    def test_it_names_the_ordering_the_author_applied(self):
        plan, _ = _plan(priorities=("assets", "schedule"))
        assert "assets, schedule" in plan.explanation()
        assert "first, so they lead" in plan.explanation()

    def test_an_ordering_that_names_EVERY_section_is_described_as_an_order(self):
        """Moving the last row necessarily names everything — the ordering is expressed from
        the front, so a change at the end fixes every position before it. Telling the author
        they put all six sections "first" describes a preference they never stated."""
        every = tuple(section["id"] for section in _BODY["sections"])
        plan, _ = _plan(priorities=every)
        assert "You set the section order yourself" in plan.explanation()
        assert "first, so they lead" not in plan.explanation()

    def test_it_does_not_mention_an_ordering_that_did_nothing(self):
        plan, _ = _plan(priorities=())
        assert "first, so they lead" not in plan.explanation()

    def test_a_stale_ordering_is_confessed(self):
        plan, _ = _plan(priorities=("sequence-strip",))
        assert "sequence-strip" in plan.explanation()
        assert "did not apply" in plan.explanation()

    def test_the_determinism_line_includes_the_answers_once_answers_applied(self):
        """The promise the review step makes is about BOTH inputs. Claiming only the
        registry would understate what the author is being told — and claiming the
        answers when none of them changed anything would overstate it."""
        with_answers, _ = _plan(graph=False)
        # Every answer at a value that changes nothing: the archetype's own order, the
        # archetype's own graph block, no ordering.
        inert, _ = _plan(scanning=False, graph=True, priorities=())
        assert "the same answers" in with_answers.explanation()
        assert inert.answer_notes == ()
        assert "the same answers" not in inert.explanation()
        assert "deterministic" in inert.explanation()

    def test_it_explains_the_graph_exclusion(self):
        plan, _ = _plan(graph=False)
        assert "graph exploration off" in plan.explanation()
        assert "graph" in plan.explanation()


# ---------------------------------------------------------------------------
# The can't-bind list
# ---------------------------------------------------------------------------


class TestCannotBind:
    def test_a_type_that_binds_everything_confesses_nothing(self):
        plan, _ = _plan()
        assert plan.cannot_bind() == ()

    def test_a_hidden_section_is_reported_with_its_reason(self):
        minimal = TypeSignals(
            entity_type_id="thing",
            field_types={"name": "string"},
            relationships={},
            asset_plane_known=True,
            asset_predicate_fields=frozenset(),
        )
        rows = apply_answers(plan_view(_BODY, minimal), WizardAnswers()).cannot_bind()
        by_id = {row["section_id"]: row for row in rows}
        assert by_id["venue"]["outcome"] == "hidden"
        assert by_id["venue"]["reason"]

    def test_a_visible_section_that_lost_a_reference_is_reported_too(self):
        """Losing a column is a can't-bind fact — it is the one the mockup's "one thing
        couldn't bind" note is about — and a note that only listed hidden sections would
        let a silently narrowed table through."""
        signals = TypeSignals(
            entity_type_id="sports_game",
            field_types={"name": "string", "startDate": "date", "endDate": "date"},
            relationships={
                "hasParticipant": RelationshipContract(
                    id="hasParticipant",
                    source_types=frozenset({"sports_game"}),
                    target_types=frozenset({"team"}),
                    edge_fields=frozenset({"side"}),
                )
            },
            asset_plane_known=True,
            asset_predicate_fields=frozenset({"assetType"}),
        )
        body = {
            **_BODY,
            "sections": [
                {
                    "id": "participants",
                    "component": "relationship-table",
                    "relationshipProfile": {
                        "relationshipType": "hasParticipant",
                        "edgeFields": ["side", "shirtNumber"],
                    },
                }
            ],
        }
        rows = apply_answers(plan_view(body, signals), WizardAnswers()).cannot_bind()
        assert [row["outcome"] for row in rows] == ["reference-removed"]
        assert "shirtNumber" in (rows[0]["dropped_binding"] or "")


# ---------------------------------------------------------------------------
# The header the review step always renders
# ---------------------------------------------------------------------------


class TestTheComposer:
    """``compose_definition`` is the ONE place a definition is assembled from a plan."""

    def test_removing_the_last_visible_launcher_disables_the_graph_block(self):
        """Rule 015 refuses a graph enabled with no reachable launch point, and there are TWO
        ways to remove the launcher — the ``graph`` answer and the review step's include
        toggle. The invariant lives in the composer so both go through it."""
        plan, _ = _plan()
        definition = compose_definition(plan.definition or {}, plan.sections, excluded=["graph"])
        assert all(section["id"] != "graph" for section in definition["sections"])
        assert definition["graph"]["enabled"] is False

    def test_removing_an_unrelated_section_leaves_the_graph_alone(self):
        plan, _ = _plan()
        definition = compose_definition(plan.definition or {}, plan.sections, excluded=["assets"])
        assert definition["graph"]["enabled"] is True

    def test_it_drops_an_action_slot_that_points_at_a_removed_section(self):
        """An action slot whose ``sectionId`` no longer resolves is a blocking ENTITYVIEW-016.

        The shipped archetypes carry ``actions: []`` today, so this is latent — but the bodies
        come from a live catalog that can re-release, and "the composer handles the one
        reference we happened to hit" is exactly how the graph hole got here.
        """
        body = {
            **_BODY,
            "actions": [
                {"id": "a1", "placement": "section", "sectionId": "assets"},
                {"id": "a2", "placement": "section", "sectionId": "schedule"},
                {"id": "a3", "placement": "header"},
            ],
        }
        plan = apply_answers(plan_view(body, _signals()), WizardAnswers())
        definition = compose_definition(plan.definition or {}, plan.sections, excluded=["assets"])

        assert [action["id"] for action in definition["actions"]] == ["a2", "a3"]

    def test_it_keeps_action_slots_whose_sections_survive(self):
        body = {**_BODY, "actions": [{"id": "a1", "sectionId": "schedule"}]}
        plan = apply_answers(plan_view(body, _signals()), WizardAnswers())
        definition = compose_definition(plan.definition or {}, plan.sections)
        assert [action["id"] for action in definition["actions"]] == ["a1"]

    def test_an_archetype_with_no_graph_block_is_not_given_one(self):
        body = {key: value for key, value in _BODY.items() if key != "graph"}
        plan = apply_answers(plan_view(body, _signals()), WizardAnswers())
        definition = compose_definition(plan.definition or {}, plan.sections, excluded=["graph"])
        assert "graph" not in definition


class TestTheHeaderRidesThePlan:
    def test_the_header_block_is_carried_with_its_authored_keys(self):
        """The review step always shows a header row, and the header is a TOP-LEVEL block
        rather than a section — so it cannot be read out of ``sections``, and reading it
        out of ``definition`` would leave the surface with nothing on exactly the plans
        (unresolved placeholders) where ``definition`` is ``None``."""
        plan, _ = _plan()
        assert plan.header_default == {"titleBinding": "name", "keyArt": False}

    def test_it_survives_a_plan_that_is_not_instantiable(self):
        body = {**_BODY, "header": {"titleBinding": "${title_field}"}}
        plan = apply_answers(plan_view(body, _signals()), WizardAnswers())
        assert plan.definition is None
        assert plan.unresolved_placeholders == frozenset({"title_field"})
        assert plan.header_default == {"titleBinding": "${title_field}"}

    def test_an_archetype_with_no_header_yields_an_empty_block_not_a_crash(self):
        body = {key: value for key, value in _BODY.items() if key != "header"}
        plan = apply_answers(plan_view(body, _signals()), WizardAnswers())
        assert plan.header_default == {}


class TestFieldSetUnknownIsNotAnAccusation:
    def test_answers_still_apply_when_the_registry_is_silent(self):
        """An unresolved field set hides sections with an UNKNOWN reason. The
        author's answers must still work — a resolver outage must not also take the
        wizard's ordering away."""
        unknown = TypeSignals(entity_type_id="thing", field_types=None, relationships=None)
        plan = apply_answers(
            plan_view(_BODY, unknown), WizardAnswers(priorities=("assets",), graph=False)
        )
        assert _ids(plan)[0] == "assets"
        launcher = next(s for s in plan.sections if s.section_id == "graph")
        assert launcher.excluded_by_answer is True
