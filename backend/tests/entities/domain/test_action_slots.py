"""The per-slot action-set evaluation.

`domain/action_slots.py` is the thing standing between an authored action slot and a
reader's screen, and every one of its branches is a decision about whether to offer
something that might not work. So the suite is organised by the AC's three intersection
terms rather than by function, and each term has BOTH directions: a row that proves the
term withholds, and a row that proves it does not withhold when satisfied. A suite that
only proved withholding would pass with `evaluate_action_slots` returning `[]`.
"""

from __future__ import annotations

import pytest
from domain.action_slots import (
    ACTION_TYPE_WORKFLOW_TRIGGER,
    EXECUTE_PERMISSION,
    PLACEMENTS_EVALUATED,
    SECTION_BEARING_PLACEMENTS,
    WITHHELD_MALFORMED,
    WITHHELD_NO_WORKFLOW,
    WITHHELD_NOT_PERMITTED,
    WITHHELD_ORPHAN_SECTION,
    WITHHELD_RESERVED_CONFIRMATION,
    WITHHELD_RESERVED_PARAMETERS,
    WITHHELD_RESERVED_RULES,
    WITHHELD_UNKNOWN_ACTION_TYPE,
    WITHHELD_UNPLACEABLE,
    WITHHELD_WORKFLOW_DELETED,
    EvaluatedActionSlot,
    evaluate_action_slots,
    referenced_workflow_ids_for_evaluation,
    slot_id,
)

# ---------------------------------------------------------------------------
# Fixtures-as-functions (no pytest fixtures: every body here is one literal)
# ---------------------------------------------------------------------------

_SECTION_ID = "linked-assets"


def _slot(placement: str = "header", **overrides) -> dict:
    slot: dict = {
        "placement": placement,
        "actionType": ACTION_TYPE_WORKFLOW_TRIGGER,
        "workflowId": "wf-1",
    }
    if placement in SECTION_BEARING_PLACEMENTS:
        slot["sectionId"] = _SECTION_ID
    slot.update(overrides)
    return slot


def _definition(*actions: dict, sections: list[dict] | None = None) -> dict:
    return {
        "schemaVersion": "1",
        "entityTypeId": "location",
        "sections": (
            sections
            if sections is not None
            else [{"id": _SECTION_ID, "component": "asset-table", "visible": True}]
        ),
        "actions": list(actions),
    }


def _offer(definition, *, may_execute: bool = True, deleted: frozenset[str] = frozenset()):
    return evaluate_action_slots(definition, may_execute=may_execute, deleted_workflows=deleted)


# ---------------------------------------------------------------------------
# The empty cases — "empty slots render nothing" (AC)
# ---------------------------------------------------------------------------


class TestNothingToOffer:
    @pytest.mark.parametrize(
        "definition",
        [
            None,
            {},
            {"actions": None},
            {"actions": []},
            {"actions": "header"},
            [],
            "not-a-definition",
        ],
        ids=[
            "none",
            "empty-body",
            "actions-null",
            "actions-empty",
            "actions-not-a-list",
            "body-is-a-list",
            "body-is-a-string",
        ],
    )
    def test_no_actions_yields_no_slots_and_no_census(self, definition):
        """A body of any shape produces an empty answer, never an exception.

        These are STORED published bodies, read on a page open. A body written before a
        contract tightening must produce "nothing to offer", because the alternative is a
        500 on somebody's entity page.
        """
        assert _offer(definition) == ([], {})

    def test_a_definition_whose_every_slot_is_withheld_offers_nothing(self):
        offered, census = _offer(_definition(_slot()), may_execute=False)
        assert offered == []
        assert census == {WITHHELD_NOT_PERMITTED: 1}

    def test_a_malformed_action_entry_is_COUNTED_not_dropped(self):
        """A non-dict entry is not a slot, and is still reported.

        Dropping it before the loop was the first cut, and it cost two things: the census —
        the only place an operator can see that a body carries junk — and the ``slotId``
        index, which both this module and the context-summary contract promise is the RAW
        ``actions`` index. Filtering shifts every later slot's id.
        """
        definition = _definition(_slot())
        definition["actions"] = ["header", None, 7, definition["actions"][0]]

        offered, census = _offer(definition)

        assert [s.workflow_id for s in offered] == ["wf-1"]
        assert census == {WITHHELD_MALFORMED: 3}

    def test_the_slot_id_survives_a_malformed_sibling(self):
        """The index is over the RAW array, so junk at position 0 does not renumber slot 1."""
        definition = _definition(_slot())
        definition["actions"] = ["junk", definition["actions"][0]]

        offered, _ = _offer(definition)

        assert [s.slot_id for s in offered] == ["header:1"]


# ---------------------------------------------------------------------------
# Term 1 — platform authorization
# ---------------------------------------------------------------------------


class TestPlatformAuthorizationTerm:
    def test_the_permission_is_spelled_the_way_the_launch_route_is_gated(self):
        """A constant, not a literal, because an offer keyed on a capability the launch
        route does not check is an affordance that 403s. ``route_permissions.py`` gates
        ``("POST", "pipelines/*/executions")`` on exactly this."""
        assert EXECUTE_PERMISSION == "pipelines:execute"

    def test_without_the_permission_every_placement_is_withheld(self):
        definition = _definition(*(_slot(p) for p in PLACEMENTS_EVALUATED))

        offered, census = _offer(definition, may_execute=False)

        assert offered == []
        assert census == {WITHHELD_NOT_PERMITTED: len(PLACEMENTS_EVALUATED)}

    def test_with_the_permission_the_same_definition_offers_all_four(self):
        definition = _definition(*(_slot(p) for p in PLACEMENTS_EVALUATED))

        offered, census = _offer(definition)

        assert [s.placement for s in offered] == list(PLACEMENTS_EVALUATED)
        assert census == {}

    def test_the_refusal_outranks_every_other_reason(self):
        """An unpermitted caller is told nothing about the document.

        The census is what an operator reads, and a caller with no claim on the launch
        route must not cause a log line naming which workflow was deleted or which section
        is orphaned — those are facts about the definition, and the branch order is what
        keeps them out of reach.
        """
        definition = _definition(
            _slot("row", sectionId="does-not-exist", workflowId="wf-gone"),
            _slot("header", visibilityRules=[{"any": "rule"}]),
        )

        _, census = _offer(definition, may_execute=False, deleted=frozenset({"wf-gone"}))

        assert census == {WITHHELD_NOT_PERMITTED: 2}


# ---------------------------------------------------------------------------
# Term 2 — the author's visibility rules (RESERVED in v1)
# ---------------------------------------------------------------------------


class TestVisibilityRulesTerm:
    """RESERVED means NOT EVALUATED, and the only honest response to a restriction we
    cannot apply is to withhold the action — never to render it while ignoring the rule.
    """

    def test_a_non_empty_rule_list_withholds(self):
        offered, census = _offer(_definition(_slot(visibilityRules=[{"field": "status"}])))

        assert offered == []
        assert census == {WITHHELD_RESERVED_RULES: 1}

    def test_an_unparseable_rule_block_withholds_too(self):
        """A shape the contract does not admit is all the more reason to withhold: a rule
        we cannot even parse is certainly one we are not applying."""
        offered, census = _offer(_definition(_slot(visibilityRules={"field": "status"})))

        assert offered == []
        assert census == {WITHHELD_RESERVED_RULES: 1}

    @pytest.mark.parametrize(
        "rules", [None, [], {}], ids=["absent-null", "empty-list", "empty-dict"]
    )
    def test_an_empty_rule_block_is_not_a_restriction(self, rules):
        """The editor may well round-trip an empty list. Withholding on that would hide
        every action authored through a UI that initialises the field."""
        offered, census = _offer(_definition(_slot(visibilityRules=rules)))

        assert [s.workflow_id for s in offered] == ["wf-1"]
        assert census == {}

    def test_a_confirmation_block_WITHHOLDS(self):
        """The one RESERVED field whose omission changes what a single CLICK does.

        An author writing `confirmation` on a slot bound to a destructive pipeline is asking
        for a second press; the renderer gives them a menu item that posts immediately. The
        first cut checked only `visibilityRules`, so an imported definition's confirmation
        promise became a one-click launch of a real pipeline.
        """
        offered, census = _offer(_definition(_slot(confirmation={"prompt": "sure?"})))

        assert offered == []
        assert census == {WITHHELD_RESERVED_CONFIRMATION: 1}

    def test_a_parameter_form_ref_WITHHOLDS(self):
        """Same class, lower stakes — the pipeline gets NO parameters rather than the wrong
        ones. Withheld anyway: "the author asked for something we do not do" is one rule."""
        offered, census = _offer(_definition(_slot(parameterFormRef="form-1")))

        assert offered == []
        assert census == {WITHHELD_RESERVED_PARAMETERS: 1}

    @pytest.mark.parametrize(
        "field,value",
        [
            ("visibilityRules", []),
            ("visibilityRules", None),
            ("confirmation", {}),
            ("confirmation", None),
            ("parameterFormRef", ""),
            ("parameterFormRef", "   "),
            ("parameterFormRef", None),
        ],
    )
    def test_an_empty_reserved_field_is_not_a_restriction(self, field, value):
        """An editor that round-trips an empty value must not silence every action authored
        through it."""
        offered, _ = _offer(_definition(_slot(**{field: value})))

        assert [s.workflow_id for s in offered] == ["wf-1"]

    def test_reserved_fields_never_reach_the_wire(self):
        """A slot that carries NONE of the three reserved fields emits exactly four keys.

        The complement of the three rows above: those prove a set field withholds, this
        proves the evaluated slot's shape cannot grow a reserved key by accident — a renderer
        that received one would eventually read it and honour half a contract.
        """
        offered, _ = _offer(_definition(_slot()))

        assert len(offered) == 1
        assert set(offered[0].to_dict()) == {"slotId", "placement", "actionType", "workflowId"}


# ---------------------------------------------------------------------------
# Term 3 — workflow existence, refuted on EVIDENCE only
# ---------------------------------------------------------------------------


class TestWorkflowExistenceTerm:
    def test_a_tombstoned_workflow_is_withheld(self):
        offered, census = _offer(
            _definition(_slot(workflowId="wf-gone")), deleted=frozenset({"wf-gone"})
        )

        assert offered == []
        assert census == {WITHHELD_WORKFLOW_DELETED: 1}

    def test_an_unknown_workflow_is_OFFERED(self):
        """The deliberate inversion. The projection is event-fed with no backfill, so
        "never heard of it" is not evidence of deletion — treating it as evidence would
        hide every workflow created before the story-3.6 worker deployed. The launch is
        re-authorized by the domain that owns existence, so the bounded cost of being
        wrong is one attributed refusal.
        """
        offered, census = _offer(
            _definition(_slot(workflowId="wf-never-seen")), deleted=frozenset()
        )

        assert [s.workflow_id for s in offered] == ["wf-never-seen"]
        assert census == {}

    def test_only_the_tombstoned_sibling_is_withheld(self):
        """One deleted workflow must not close the whole menu."""
        definition = _definition(
            _slot(workflowId="wf-live"),
            _slot(workflowId="wf-gone"),
            _slot(workflowId="wf-also-live"),
        )

        offered, census = _offer(definition, deleted=frozenset({"wf-gone"}))

        assert [s.workflow_id for s in offered] == ["wf-live", "wf-also-live"]
        assert census == {WITHHELD_WORKFLOW_DELETED: 1}

    def test_the_same_workflow_bound_twice_is_withheld_twice(self):
        definition = _definition(
            _slot(workflowId="wf-gone", label="A"), _slot(workflowId="wf-gone", label="B")
        )

        offered, census = _offer(definition, deleted=frozenset({"wf-gone"}))

        assert offered == []
        assert census == {WITHHELD_WORKFLOW_DELETED: 2}

    def test_a_blank_workflow_id_can_never_be_launched(self):
        """`workflowId` is required by the schema, so this is a body predating that — and
        an unlaunchable slot must not be drawn."""
        for bad in ("", None, 7):
            offered, census = _offer(_definition(_slot(workflowId=bad)))
            assert offered == []
            # Its OWN reason, not the action-type one: the census is what an operator reads,
            # and "a future action type rode in" and "this slot names no workflow" are
            # unrelated defects with unrelated remedies.
            assert census == {WITHHELD_NO_WORKFLOW: 1}


# ---------------------------------------------------------------------------
# Placement and containment
# ---------------------------------------------------------------------------


class TestPlacement:
    def test_the_reserved_placement_is_never_drawn(self):
        """`relationship-contextual` is RESERVED by the definition contract. The publish
        gate lets it through (the enum admits it), so the RUNTIME is the only place that
        can record that nothing will draw it."""
        offered, census = _offer(_definition(_slot("relationship-contextual")))

        assert offered == []
        assert census == {WITHHELD_UNPLACEABLE: 1}

    @pytest.mark.parametrize("placement", ["", None, "footer", "HEADER", 3])
    def test_an_unknown_placement_is_withheld(self, placement):
        offered, census = _offer(_definition(_slot(placement=placement)))

        assert offered == []
        assert census == {WITHHELD_UNPLACEABLE: 1}

    def test_a_non_workflow_action_type_is_withheld(self):
        """v1's enum has one member and is expected to grow. A future action type must not
        silently ride into a workflow menu."""
        offered, census = _offer(_definition(_slot(actionType="script-trigger")))

        assert offered == []
        assert census == {WITHHELD_UNKNOWN_ACTION_TYPE: 1}

    @pytest.mark.parametrize("placement", sorted(SECTION_BEARING_PLACEMENTS))
    def test_a_section_bearing_slot_whose_section_is_gone_is_withheld(self, placement):
        """ENTITYVIEW-016 refuses this at publish, so reaching it here means the body
        predates the rule or a later publish removed the section. Either way there is no
        container to draw it in."""
        offered, census = _offer(_definition(_slot(placement, sectionId="removed")))

        assert offered == []
        assert census == {WITHHELD_ORPHAN_SECTION: 1}

    @pytest.mark.parametrize("placement", sorted(SECTION_BEARING_PLACEMENTS))
    def test_a_section_bearing_slot_with_no_section_id_is_withheld(self, placement):
        offered, census = _offer(_definition(_slot(placement, sectionId=None)))

        assert offered == []
        assert census == {WITHHELD_ORPHAN_SECTION: 1}

    def test_a_header_slot_needs_no_section_and_is_offered_without_one(self):
        definition = _definition(_slot("header"), sections=[])

        offered, _ = _offer(definition)

        assert len(offered) == 1
        assert offered[0].section_id is None

    def test_a_header_slot_that_names_a_section_does_not_echo_it(self):
        """The page's own slot belongs to no section, so a stray sectionId is dropped
        rather than passed to a renderer that might route on it."""
        offered, _ = _offer(_definition(_slot("header", sectionId=_SECTION_ID)))

        assert "sectionId" not in offered[0].to_dict()

    @pytest.mark.parametrize("placement", sorted(SECTION_BEARING_PLACEMENTS))
    def test_a_slot_on_a_HIDDEN_section_is_withheld(self, placement):
        """The hole the publish rules do not close, and cannot.

        ``ENTITYVIEW-016`` resolves a slot's owner against EVERY section, deliberately —
        hiding a section is a presentation choice and must not invalidate an unrelated action
        (there is a row in `test_view_semantics.py` asserting exactly that). But the renderer
        filters ``visible !== false`` out of the composition, so nothing draws a hidden
        section's container, and a slot offered into it is the silent drop 016 / 017 / 039 all
        exist to prevent — reachable by one visibility toggle.

        So the runtime asks the narrower question: is there something to draw this in on THIS
        render.
        """
        definition = _definition(
            _slot(placement),
            sections=[{"id": _SECTION_ID, "component": "asset-table", "visible": False}],
        )

        offered, census = _offer(definition)

        assert offered == []
        assert census == {WITHHELD_ORPHAN_SECTION: 1}

    def test_an_omitted_visible_flag_still_renders(self):
        """The contract's default is visible, so absence must not withhold. Read as
        "anything but an explicit ``false``", matching the frontend's ``visible !== false``
        rather than a truthiness test."""
        definition = _definition(
            _slot("section"),
            sections=[{"id": _SECTION_ID, "component": "asset-table"}],
        )

        offered, _ = _offer(definition)

        assert len(offered) == 1

    def test_a_hidden_section_does_not_withhold_a_HEADER_slot(self):
        """The header belongs to the page, so a hidden section is none of its business."""
        definition = _definition(
            _slot("header"),
            sections=[{"id": _SECTION_ID, "component": "asset-table", "visible": False}],
        )

        offered, _ = _offer(definition)

        assert len(offered) == 1

    def test_containment_is_not_judged_on_component_here(self):
        """Whether a `selection` slot's section can actually offer selection is
        ENTITYVIEW-017's job at PUBLISH, and `row` is ENTITYVIEW-039's. This module checks
        only that the section EXISTS — duplicating the component rule here would put the
        same judgement in two places that could disagree, and the runtime's copy would be
        the one nobody sees fail."""
        definition = _definition(
            _slot("selection"),
            _slot("row"),
            sections=[{"id": _SECTION_ID, "component": "metadata-table", "visible": True}],
        )

        offered, census = _offer(definition)

        assert [s.placement for s in offered] == ["selection", "row"]
        assert census == {}


# ---------------------------------------------------------------------------
# The wire shape
# ---------------------------------------------------------------------------


class TestWireShape:
    def test_slot_id_is_the_raw_definition_index(self):
        """Over the RAW index, so a surviving slot's id does not move when a sibling is
        withheld — which is what lets a caller comparing two summaries see that slot 2
        disappeared rather than that every id shifted by one."""
        definition = _definition(
            _slot("header", workflowId="wf-gone"),
            _slot("header", workflowId="wf-live"),
        )

        offered, _ = _offer(definition, deleted=frozenset({"wf-gone"}))

        assert [s.slot_id for s in offered] == ["header:1"]

    def test_slot_id_composition(self):
        assert slot_id("row", 4) == "row:4"

    def test_label_is_omitted_rather_than_nulled(self):
        offered, _ = _offer(_definition(_slot()))

        assert offered[0].label is None
        assert "label" not in offered[0].to_dict()

    @pytest.mark.parametrize("label", ["", None, 7], ids=["blank", "null", "not-a-string"])
    def test_an_unusable_label_is_dropped_not_echoed(self, label):
        offered, _ = _offer(_definition(_slot(label=label)))

        assert "label" not in offered[0].to_dict()

    def test_an_authored_label_rides_through_verbatim(self):
        """As entered; escaping is the component boundary's job."""
        offered, _ = _offer(_definition(_slot(label="<Re-transcode> & archive")))

        assert offered[0].to_dict()["label"] == "<Re-transcode> & archive"

    def test_the_full_wire_shape_of_a_section_bearing_slot(self):
        offered, _ = _offer(_definition(_slot("selection", label="Archive selected")))

        assert offered[0].to_dict() == {
            "slotId": "selection:0",
            "placement": "selection",
            "actionType": ACTION_TYPE_WORKFLOW_TRIGGER,
            "workflowId": "wf-1",
            "label": "Archive selected",
            "sectionId": _SECTION_ID,
        }

    def test_action_type_is_normalised_to_the_constant(self):
        """Not echoed from the body: only one value can reach here (everything else is
        withheld), so echoing would let a body's casing decide the wire value."""
        offered, _ = _offer(_definition(_slot()))

        assert offered[0].action_type == ACTION_TYPE_WORKFLOW_TRIGGER

    def test_definition_order_is_preserved(self):
        definition = _definition(
            _slot("selection", workflowId="wf-c"),
            _slot("header", workflowId="wf-a"),
            _slot("row", workflowId="wf-b"),
        )

        offered, _ = _offer(definition)

        assert [s.workflow_id for s in offered] == ["wf-c", "wf-a", "wf-b"]

    def test_evaluated_slot_is_frozen(self):
        offered, _ = _offer(_definition(_slot()))

        with pytest.raises((AttributeError, TypeError)):
            offered[0].workflow_id = "wf-2"  # type: ignore[misc]

    def test_dataclass_is_directly_constructible_for_consumers(self):
        """The route builds dicts from these; a consumer test needs to build one."""
        slot = EvaluatedActionSlot(
            slot_id="header:0",
            placement="header",
            action_type=ACTION_TYPE_WORKFLOW_TRIGGER,
            workflow_id="wf-1",
        )
        assert slot.to_dict()["slotId"] == "header:0"


# ---------------------------------------------------------------------------
# The tombstone-lookup set — which reads the route is about to pay for
# ---------------------------------------------------------------------------


class TestWorkflowIdsForEvaluation:
    def test_it_covers_the_ids_that_could_be_offered(self):
        definition = _definition(
            _slot("header", workflowId="wf-a"),
            _slot("row", workflowId="wf-b"),
        )

        assert referenced_workflow_ids_for_evaluation(definition) == frozenset({"wf-a", "wf-b"})

    def test_it_deduplicates(self):
        definition = _definition(
            _slot("header", workflowId="wf-a", label="one"),
            _slot("section", workflowId="wf-a", label="two"),
        )

        assert referenced_workflow_ids_for_evaluation(definition) == frozenset({"wf-a"})

    def test_it_does_not_pay_a_read_for_a_slot_already_withheld_on_placement(self):
        """A read per id is a point read on a page-open path, so the set must not include
        ids belonging to slots nothing could draw."""
        definition = _definition(
            _slot("relationship-contextual", workflowId="wf-reserved"),
            _slot("header", actionType="script-trigger", workflowId="wf-other-type"),
            _slot("header", workflowId="wf-real"),
        )

        assert referenced_workflow_ids_for_evaluation(definition) == frozenset({"wf-real"})

    def test_it_is_deliberately_broader_than_the_drift_plane_is_narrow(self):
        """`view_drift.referenced_workflow_ids` must still ACCUSE on a slot no renderer
        will draw — an author has to fix it — while this one must not pay for it. Same
        body, different answers, and that divergence is the reason they are two functions.
        """
        from domain.view_drift import referenced_workflow_ids

        definition = _definition(_slot("relationship-contextual", workflowId="wf-reserved"))

        assert referenced_workflow_ids(definition) == frozenset({"wf-reserved"})
        assert referenced_workflow_ids_for_evaluation(definition) == frozenset()

    @pytest.mark.parametrize("definition", [None, {}, {"actions": None}, {"actions": [{}]}, "x"])
    def test_a_body_of_any_shape_yields_an_empty_set(self, definition):
        assert referenced_workflow_ids_for_evaluation(definition) == frozenset()


# ---------------------------------------------------------------------------
# The census — the operator's only view of what was refused
# ---------------------------------------------------------------------------


class TestCensus:
    def test_reasons_are_counted_not_itemised(self):
        """Counts, never slot ids or workflow ids: logs are retained, and "reader X was
        refused workflow Y" is a durable fact about a person's permissions that the
        question "why did this reader see nothing" does not need."""
        definition = _definition(
            _slot("header", workflowId="wf-gone"),
            _slot("section", workflowId="wf-gone"),
            _slot("relationship-contextual"),
        )

        _, census = _offer(definition, deleted=frozenset({"wf-gone"}))

        assert census == {WITHHELD_WORKFLOW_DELETED: 2, WITHHELD_UNPLACEABLE: 1}
        assert all(isinstance(v, int) for v in census.values())

    def test_a_fully_offered_definition_has_an_empty_census(self):
        _, census = _offer(_definition(_slot()))

        assert census == {}
