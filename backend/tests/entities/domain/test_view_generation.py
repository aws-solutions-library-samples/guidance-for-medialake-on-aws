"""The generation loop: validate → EXACTLY ONE repair → fallback.

Organised by the AC's clauses, because every one of them is a claim about a BRANCH:

* output must conform, and the semantic validator is the authority;
* exactly one repair, with structured errors fed back;
* still-invalid falls back, and the fallback is always valid;
* the bundle is pinned and a mid-flight change restarts against current;
* a model-service failure has its own recovery branch;
* the result is always a draft.

Every collaborator is a callable, so the whole contract runs without AWS, a provider or a
token — and every row can assert HOW MANY times the model was asked, which is the only way
"exactly one repair" is testable at all.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest
from domain.view_generation import (
    CODE_GENERATED_SCOPE_CHOICE,
    CODE_GENERATED_TYPE_MISMATCH,
    GENERATION_OUTCOMES,
    MAX_EXEMPLARS,
    MAX_NOTE_ENTRIES,
    MAX_NOTE_LENGTH,
    MAX_REPAIRS,
    MAX_RESTARTS,
    OUTCOME_FELL_BACK_INVALID,
    OUTCOME_FELL_BACK_UNPARSEABLE,
    OUTCOME_GENERATED,
    OUTCOME_MODEL_UNAVAILABLE,
    OUTCOME_REPAIRED,
    OUTCOME_STALE_RESTART_EXHAUSTED,
    RATIONALE_DOCUMENT_TARGETS,
    REPAIR_FINDING_LIMIT,
    GenerationBundle,
    GenerationNotes,
    ModelAnswer,
    build_generation_messages,
    build_repair_messages,
    bundle_fingerprint,
    generation_provenance_record,
    parse_candidate,
    parse_notes,
    request_conformance_findings,
    run_generation,
    section_ids_of,
    split_answer,
)
from domain.view_semantics import SEVERITY_BLOCKING

# ---------------------------------------------------------------------------
# Fixtures-as-functions
# ---------------------------------------------------------------------------

_GOOD = {"schemaVersion": "1", "entityTypeId": "person", "sections": [], "actions": []}
_FALLBACK = {"schemaVersion": "1", "entityTypeId": "person", "sections": [{"id": "bio"}]}


@dataclass(frozen=True)
class _Finding:
    """Stands in for `SemanticFinding` — the loop reads it duck-typed on purpose."""

    code: str = "ENTITYVIEW-021"
    field: str = "sections.0.bindings.fields"
    message: str = "field 'nope' is not on this type"


def _bundle(**overrides) -> GenerationBundle:
    base = {
        "entity_type_id": "person",
        "definition_schema": {"type": "object"},
        "field_types": {"name": "string", "role": "string"},
        "relationship_contracts": {"appearsIn": {"sourceTypes": ["person"]}},
        "presentation": {"titleField": "name"},
        "component_catalog": {"field-group": {"fieldBindings": ["fields"]}},
        "answers": {"startingPoint": "ai"},
        "exemplars": ({"schemaVersion": "1", "entityTypeId": "person"},),
        "recommended_archetype": "media",
        "detected_signals": ("participant",),
        "queryable_predicates": ("tags",),
    }
    base.update(overrides)
    return GenerationBundle(**base)


class _Recorder:
    """A scripted `invoke`, counting calls and capturing every message list."""

    def __init__(self, *answers: ModelAnswer):
        self.answers = list(answers)
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, messages: list[dict[str, str]]) -> ModelAnswer:
        self.calls.append(messages)
        return self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]

    @property
    def count(self) -> int:
        return len(self.calls)


def _answer(text: str, *, ok: bool = True, model_id: str = "anthropic.claude") -> ModelAnswer:
    return ModelAnswer(ok=ok, text=text, model_id=model_id)


def _json(obj) -> str:
    return json.dumps(obj)


def _run(invoke, validate, *, bundle=None, fallback=None, builds=None):
    """Drive the loop. ``builds`` supplies a SEQUENCE of bundles for the restart rows."""
    made = bundle if bundle is not None else _bundle()
    sequence = list(builds) if builds is not None else None
    calls = {"n": 0}

    def build() -> GenerationBundle:
        if sequence is None:
            return made
        index = min(calls["n"], len(sequence) - 1)
        calls["n"] += 1
        return sequence[index]

    return run_generation(
        build_bundle=build,
        invoke=invoke,
        validate=validate,
        fallback=(fallback if fallback is not None else (lambda: dict(_FALLBACK))),
    )


# ---------------------------------------------------------------------------
# The good case
# ---------------------------------------------------------------------------


class TestAConformantFirstAnswer:
    def test_is_returned_and_costs_ONE_model_call(self):
        invoke = _Recorder(_answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [])

        assert result.definition == _GOOD
        assert result.outcome == OUTCOME_GENERATED
        assert invoke.count == 1
        assert result.used_model is True

    def test_the_fallback_is_NOT_planned_when_it_is_not_needed(self):
        """A successful generation must not pay for a plan it discards. The fallback is a
        second registry resolve plus a Templates read, so this is a real cost."""
        planned = {"n": 0}

        def fallback():
            planned["n"] += 1
            return dict(_FALLBACK)

        _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [], fallback=fallback)

        assert planned["n"] == 0

    def test_the_validator_is_the_authority_not_the_parser(self):
        """A document that PARSES and is refused by the semantic gate is not accepted. This is
        the clause a JSON-Schema-only check would pass — which is why the models service's
        own contract executor is deliberately not the gate here."""
        invoke = _Recorder(_answer(_json(_GOOD)), _answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [_Finding()])

        assert result.definition == _FALLBACK
        assert result.used_model is False


# ---------------------------------------------------------------------------
# EXACTLY one repair
# ---------------------------------------------------------------------------


class TestExactlyOneRepair:
    def test_the_allowance_is_a_named_constant_of_one(self):
        """The requirement is "exactly one repair attempt". A constant makes the word checkable
        rather than implied by a loop bound nobody counts."""
        assert MAX_REPAIRS == 1

    def test_an_invalid_first_answer_is_repaired_once_and_ACCEPTED(self):
        invoke = _Recorder(_answer(_json({"bad": True})), _answer(_json(_GOOD)))
        seen: list = []

        def validate(candidate):
            seen.append(candidate)
            return [] if candidate == _GOOD else [_Finding()]

        result = _run(invoke, validate)

        assert result.definition == _GOOD
        assert result.outcome == OUTCOME_REPAIRED
        assert invoke.count == 2
        assert result.used_model is True

    def test_a_STILL_invalid_repair_is_not_repaired_again(self):
        """The second refusal ends the run. A loop here would be a model spending tokens
        against a catalog it cannot satisfy."""
        invoke = _Recorder(_answer(_json({"bad": 1})), _answer(_json({"bad": 2})))

        result = _run(invoke, lambda _c: [_Finding()])

        assert invoke.count == 2
        assert result.outcome == OUTCOME_FELL_BACK_INVALID
        assert result.definition == _FALLBACK

    def test_the_repair_turn_feeds_the_findings_back_STRUCTURED(self):
        """ "with structured errors fed back" — the code and the path, not just "invalid"."""
        invoke = _Recorder(_answer(_json({"bad": True})), _answer(_json(_GOOD)))
        finding = _Finding(
            code="ENTITYVIEW-022", field="sections.1.bindings.fields", message="wrong type"
        )

        _run(invoke, lambda c: [] if c == _GOOD else [finding])

        repair_text = invoke.calls[1][-1]["content"]
        assert "ENTITYVIEW-022" in repair_text
        assert "sections.1.bindings.fields" in repair_text
        assert "wrong type" in repair_text

    def test_the_repair_turn_shows_the_model_its_OWN_prior_answer(self):
        invoke = _Recorder(_answer('here you go {"bad": true}'), _answer(_json(_GOOD)))

        _run(invoke, lambda c: [] if c == _GOOD else [_Finding()])

        roles = [m["role"] for m in invoke.calls[1]]
        assert "assistant" in roles
        assistant = next(m for m in invoke.calls[1] if m["role"] == "assistant")
        assert assistant["content"] == 'here you go {"bad": true}'

    def test_an_UNPARSEABLE_first_answer_still_gets_its_repair(self):
        """Prose is a wrong answer, not a broken seam — so the one repair applies."""
        invoke = _Recorder(_answer("I think you want a person page."), _answer(_json(_GOOD)))

        result = _run(invoke, lambda c: [] if c == _GOOD else [_Finding()])

        assert invoke.count == 2
        assert result.outcome == OUTCOME_REPAIRED

    def test_an_unparseable_prior_answer_is_omitted_rather_than_sent_empty(self):
        """Some providers reject an empty turn outright, and an empty assistant message
        teaches nothing."""
        invoke = _Recorder(_answer("   "), _answer(_json(_GOOD)))

        _run(invoke, lambda c: [] if c == _GOOD else [_Finding()])

        assert all(m["role"] != "assistant" for m in invoke.calls[1])


# ---------------------------------------------------------------------------
# The fallback is always valid, and always there
# ---------------------------------------------------------------------------


class TestTheFallbackIsAlwaysThere:
    @pytest.mark.parametrize(
        "answers,expected",
        [
            ([_answer("prose", ok=True), _answer("more prose")], OUTCOME_FELL_BACK_UNPARSEABLE),
            ([_answer(_json({"x": 1})), _answer(_json({"y": 2}))], OUTCOME_FELL_BACK_INVALID),
            ([_answer("", ok=False)], OUTCOME_MODEL_UNAVAILABLE),
        ],
        ids=["unparseable", "invalid", "seam-down"],
    )
    def test_every_failing_branch_still_returns_a_definition(self, answers, expected):
        """ "the fallback is always valid". `definition` is never None, so the route
        has no "generation failed" branch to write and the author never lands on nothing."""
        result = _run(_Recorder(*answers), lambda _c: [_Finding()])

        assert result.definition == _FALLBACK
        assert result.outcome == expected
        assert result.used_model is False

    def test_prose_and_a_refused_document_are_DIFFERENT_outcomes(self):
        """They point at different remedies — the prompt versus the catalog — so collapsing
        them would cost an operator the one distinction worth having."""
        prose = _run(_Recorder(_answer("nope"), _answer("still nope")), lambda _c: [_Finding()])
        refused = _run(
            _Recorder(_answer(_json({"a": 1})), _answer(_json({"b": 2}))),
            lambda _c: [_Finding()],
        )

        assert prose.outcome != refused.outcome

    def test_the_residual_findings_ride_along_for_the_provenance_record(self):
        last = _Finding(code="ENTITYVIEW-026", message="title binding names a missing field")
        invoke = _Recorder(_answer(_json({"a": 1})), _answer(_json({"b": 2})))

        result = _run(invoke, lambda _c: [last])

        assert [f.code for f in result.residual_findings] == ["ENTITYVIEW-026"]


# ---------------------------------------------------------------------------
# The model-service failure branch
# ---------------------------------------------------------------------------


class TestTheSeamNotAnswering:
    def test_a_failed_first_call_is_NOT_repaired(self):
        """A repair turn is for a model that answered badly. Re-asking a seam that is down
        is a retry, and the gateway owns retries — doing it here would spend the author's
        one repair on a timeout."""
        invoke = _Recorder(_answer("", ok=False))

        result = _run(invoke, lambda _c: [])

        assert invoke.count == 1
        assert result.outcome == OUTCOME_MODEL_UNAVAILABLE

    def test_a_failed_REPAIR_call_falls_back_and_says_unavailable(self):
        """The document was bad AND the seam then died. The seam is the more actionable
        fact, and the residual findings are still recorded."""
        invoke = _Recorder(_answer(_json({"bad": 1})), _answer("", ok=False))

        result = _run(invoke, lambda _c: [_Finding()])

        assert result.outcome == OUTCOME_MODEL_UNAVAILABLE
        assert result.residual_findings

    def test_an_unavailable_seam_is_distinct_from_a_bad_answer(self):
        """`ok=False` and "text the validator refuses" are different facts with different
        sentences: the author is told the model was unavailable rather than told their type
        produced a poor draft."""
        down = _run(_Recorder(_answer("", ok=False)), lambda _c: [])
        bad = _run(
            _Recorder(_answer(_json({"a": 1})), _answer(_json({"b": 2}))),
            lambda _c: [_Finding()],
        )

        assert down.outcome == OUTCOME_MODEL_UNAVAILABLE
        assert bad.outcome != OUTCOME_MODEL_UNAVAILABLE


# ---------------------------------------------------------------------------
# The pin, and the mid-flight republish
# ---------------------------------------------------------------------------


class TestTheBundleIsPinned:
    def test_the_allowance_is_ONE_restart(self):
        assert MAX_RESTARTS == 1

    def test_identical_facts_fingerprint_identically(self):
        assert bundle_fingerprint(_bundle()) == bundle_fingerprint(_bundle())

    @pytest.mark.parametrize(
        "overrides",
        [
            {"field_types": {"name": "string"}},
            {"relationship_contracts": {}},
            {"presentation": {"titleField": "role"}},
            {"queryable_predicates": ()},
            {"entity_type_id": "location"},
        ],
        ids=["fields", "contracts", "presentation", "predicates", "type"],
    )
    def test_a_change_to_any_TENANT_FACT_moves_the_fingerprint(self, overrides):
        assert bundle_fingerprint(_bundle(**overrides)) != bundle_fingerprint(_bundle())

    @pytest.mark.parametrize(
        "overrides",
        [
            {"answers": {"startingPoint": "ai", "scanning": True}},
            {"exemplars": ()},
            {"recommended_archetype": "hierarchy"},
            {"detected_signals": ("geo",)},
            {"definition_schema": {"type": "object", "required": ["schemaVersion"]}},
            {"component_catalog": {}},
        ],
        ids=["answers", "exemplars", "archetype", "signals", "schema", "catalog"],
    )
    def test_the_author_INPUTS_and_platform_content_do_NOT_move_it(self, overrides):
        """The fingerprint answers "did the TENANT's facts move under us". An author's own
        answers changing is not a republish, and a run that called itself stale because the
        author answered a question would restart forever."""
        assert bundle_fingerprint(_bundle(**overrides)) == bundle_fingerprint(_bundle())

    def test_a_mid_flight_change_RESTARTS_against_current(self):
        """The AC's clause. The second build is the current facts, and the run re-asks with
        a prompt built from them."""
        moved = _bundle(field_types={"name": "string", "role": "string", "born": "date"})
        invoke = _Recorder(_answer(_json({"bad": 1})), _answer(_json(_GOOD)))

        result = _run(
            invoke,
            lambda c: [] if c == _GOOD else [_Finding()],
            builds=[_bundle(), moved, moved, moved, moved],
        )

        assert result.restarts == 1
        assert result.outcome in (OUTCOME_GENERATED, OUTCOME_REPAIRED)
        assert any(a.kind == "restart-stale" for a in result.attempts)

    def test_a_CLEAN_document_about_moved_facts_also_restarts(self):
        """A document that validated against facts that have since changed is a clean
        document about the wrong type."""
        moved = _bundle(presentation={"titleField": "role"})
        invoke = _Recorder(_answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [], builds=[_bundle(), moved, moved, moved])

        assert result.restarts == 1
        assert invoke.count == 2

    def test_facts_that_keep_moving_FALL_BACK_rather_than_looping(self):
        """An author republishing repeatedly must not be able to hold a request open."""
        builds = [_bundle(field_types={f"f{n}": "string"}) for n in range(12)]
        invoke = _Recorder(_answer(_json({"bad": 1})))

        result = _run(invoke, lambda _c: [_Finding()], builds=builds)

        assert result.outcome == OUTCOME_STALE_RESTART_EXHAUSTED
        assert result.definition == _FALLBACK
        assert result.restarts == MAX_RESTARTS

    def test_stable_facts_never_restart(self):
        invoke = _Recorder(_answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [])

        assert result.restarts == 0
        assert all(a.kind != "restart-stale" for a in result.attempts)


# ---------------------------------------------------------------------------
# The prompt
# ---------------------------------------------------------------------------


class TestThePrompt:
    def test_the_schema_rides_in_the_SYSTEM_turn(self):
        """So a provider that treats the last user message as the operative question still
        has the constraint in view — the same reasoning the models service's own contract
        executor gives."""
        messages = build_generation_messages(_bundle(definition_schema={"title": "ViewDef"}))

        system = next(m for m in messages if m["role"] == "system")
        assert "ViewDef" in system["content"]

    def test_it_enumerates_the_closed_catalogs_the_model_may_use(self):
        """The rule "the model cannot invent components, fields, or relationships" is made
        RARE by enumeration and made SAFE by the validator. This is the enumeration half."""
        messages = build_generation_messages(_bundle())
        text = " ".join(m["content"] for m in messages)

        assert "field-group" in text  # component catalog
        assert "appearsIn" in text  # relationship registry
        assert '"name"' in text  # the type's own fields
        assert "tags" in text  # queryable predicates

    def test_it_asks_for_CLONE_AND_ADAPT_and_supplies_something_to_clone(self):
        messages = build_generation_messages(_bundle())
        text = " ".join(m["content"] for m in messages).lower()

        assert "clone" in text and "adapt" in text
        assert "exemplar" in text

    def test_it_says_so_when_there_is_nothing_to_clone(self):
        """Better than an empty exemplar block, which reads as "an empty document is a fine
        starting point"."""
        messages = build_generation_messages(_bundle(exemplars=()))
        text = " ".join(m["content"] for m in messages)

        assert "none available" in text

    def test_it_forbids_action_slots_outright(self):
        """There is no workflow catalogue anywhere, so any id the model invents
        fails the publish gate. Telling it to author none beats letting it guess."""
        text = " ".join(m["content"] for m in build_generation_messages(_bundle()))

        assert "actions" in text
        assert "NO action slots" in text
        assert "empty array" in text

    def test_it_forbids_choosing_a_scope(self):
        """A model that could set `scope: platform` would be choosing to write into the
        SYSTEM partition."""
        text = " ".join(m["content"] for m in build_generation_messages(_bundle()))

        assert "scope" in text

    def test_no_entity_DATA_reaches_the_prompt(self):
        """The bundle describes a TYPE. A sample entity would leak tenant content into a
        model prompt for no gain — a definition binds field NAMES."""
        bundle = _bundle()
        text = " ".join(m["content"] for m in build_generation_messages(bundle))

        # The bundle has no field to carry an instance, which is the point: assert the
        # SHAPE rather than the absence of a particular string.
        assert not hasattr(bundle, "sample_entity")
        assert "entityId" not in text

    def test_the_exemplar_cap_is_a_named_constant(self):
        assert MAX_EXEMPLARS == 3

    def test_the_repair_prompt_keeps_the_original_rules_and_schema(self):
        """A repair turn that dropped the schema would be asking for a correction against
        nothing."""
        messages = build_repair_messages(
            _bundle(definition_schema={"title": "ViewDef"}), "{}", [_Finding()]
        )

        system = next(m for m in messages if m["role"] == "system")
        assert "ViewDef" in system["content"]

    def test_the_repair_prompt_truncates_a_huge_finding_list_and_SAYS_SO(self):
        """A message listing two hundred findings is one the model cannot act on — and it
        must not be led to believe the list is complete."""
        findings = [_Finding(field=f"sections.{n}") for n in range(80)]

        messages = build_repair_messages(_bundle(), "{}", findings)
        text = messages[-1]["content"]

        assert "sections.0" in text
        assert "sections.79" not in text
        assert "80 problems in total" in text

    def test_the_repair_prompt_does_not_claim_truncation_when_it_did_not_truncate(self):
        messages = build_repair_messages(_bundle(), "{}", [_Finding()])

        assert "in total" not in messages[-1]["content"]

    def test_the_finding_limit_is_a_named_constant(self):
        assert REPAIR_FINDING_LIMIT == 25


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


class TestParsing:
    @pytest.mark.parametrize(
        "text",
        [
            '{"a": 1}',
            'Here you go:\n```json\n{"a": 1}\n```',
            '```\n{"a": 1}\n```\nHope that helps.',
            'Sure! {"a": 1} Let me know if you need changes.',
            '\n\n  {"a": 1}  \n',
        ],
        ids=["bare", "fenced", "fenced-with-trailer", "inline-prose", "whitespace"],
    )
    def test_it_recovers_the_object_from_what_models_actually_send(self, text):
        assert parse_candidate(text) == {"a": 1}

    def test_it_recovers_a_NESTED_object_correctly(self):
        """First `{` to LAST `}` — a naive first-to-first would truncate every real
        definition, which is nested three levels deep."""
        assert parse_candidate('x {"a": {"b": [1, 2]}} y') == {"a": {"b": [1, 2]}}

    @pytest.mark.parametrize(
        "text",
        [
            "no json here",
            "",
            "{ not json at all",
            '[{"a": 1}]',
            '```json\n[{"a": 1}]\n```',
            "42",
            '"a string"',
            "null",
            None,
            123,
            {"already": "parsed"},
        ],
        ids=[
            "prose",
            "empty",
            "malformed",
            "array",
            "fenced-array",
            "number",
            "string",
            "null-literal",
            "none",
            "int",
            "dict",
        ],
    )
    def test_anything_that_is_not_an_object_is_a_MISS(self, text):
        """Deliberately intolerant of an array or a scalar. "The model returned a list of
        sections" is a wrong answer that must reach the repair turn rather than be reshaped
        here into something plausible — reshaping would put a second author of the document
        in this module."""
        assert parse_candidate(text) is None


# ---------------------------------------------------------------------------
# The provenance record (persisted here, rendered by the rebuild surface)
# ---------------------------------------------------------------------------


class TestTheProvenanceRecord:
    def test_it_records_what_the_LOOP_observed(self):
        invoke = _Recorder(_answer(_json({"bad": 1})), _answer(_json(_GOOD), model_id="m2"))
        result = _run(invoke, lambda c: [] if c == _GOOD else [_Finding(), _Finding()])

        record = generation_provenance_record(result, bundle=_bundle(), now="2026-08-15T00:00:00Z")

        assert record["outcome"] == OUTCOME_REPAIRED
        assert record["usedModel"] is True
        assert record["modelId"] == "m2"
        assert record["generatedAt"] == "2026-08-15T00:00:00Z"
        assert [a["kind"] for a in record["attempts"]] == ["initial", "repair"]
        assert record["attempts"][0]["findingCount"] == 2
        assert record["attempts"][1]["findingCount"] == 0

    def test_it_records_the_pin_and_the_restarts(self):
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [])

        record = generation_provenance_record(result, bundle=_bundle(), now="now")

        assert record["bundleFingerprint"] == bundle_fingerprint(_bundle())
        assert record["restarts"] == 0

    def test_a_FALLBACK_says_it_did_not_use_the_model(self):
        """The one question a surface must be able to answer without knowing the outcome
        vocabulary: is this document the model's or the rules'?"""
        result = _run(_Recorder(_answer("", ok=False)), lambda _c: [])

        record = generation_provenance_record(result, bundle=_bundle(), now="now")

        assert record["usedModel"] is False
        assert record["outcome"] == OUTCOME_MODEL_UNAVAILABLE

    def test_it_records_the_residual_findings_the_author_should_see(self):
        invoke = _Recorder(_answer(_json({"a": 1})), _answer(_json({"b": 2})))
        result = _run(invoke, lambda _c: [_Finding(code="ENTITYVIEW-019")])

        record = generation_provenance_record(result, bundle=_bundle(), now="now")

        assert record["residualFindings"][0]["code"] == "ENTITYVIEW-019"
        assert record["residualFindings"][0]["field"]

    def test_it_truncates_a_huge_residual_list(self):
        findings = [_Finding(field=f"s.{n}") for n in range(90)]
        invoke = _Recorder(_answer(_json({"a": 1})), _answer(_json({"b": 2})))
        result = _run(invoke, lambda _c: findings)

        record = generation_provenance_record(result, bundle=_bundle(), now="now")

        assert len(record["residualFindings"]) == REPAIR_FINDING_LIMIT

    def test_it_does_NOT_fabricate_the_three_fields_the_model_was_never_asked_for(self):
        """The provenance record names five things; three of them (uncalibrated confidence, assumptions,
        rationale per major choice) are the MODEL's to supply and a v1 ad-hoc invocation
        does not ask for them. Absent beats invented — a confidence score this code made up
        is worse than no score, because an author would believe it."""
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [])

        record = generation_provenance_record(result, bundle=_bundle(), now="now")

        assert "confidence" not in record
        assert "assumptions" not in record
        assert "rationale" not in record

    def test_the_outcome_is_always_in_the_declared_vocabulary(self):
        """So 6.2's renderer can be exhaustive over it."""
        for answers, validate in [
            ([_answer(_json(_GOOD))], lambda _c: []),
            (
                [_answer(_json({"a": 1})), _answer(_json(_GOOD))],
                lambda c: [] if c == _GOOD else [_Finding()],
            ),
            ([_answer(_json({"a": 1})), _answer(_json({"b": 2}))], lambda _c: [_Finding()]),
            ([_answer("prose"), _answer("prose")], lambda _c: [_Finding()]),
            ([_answer("", ok=False)], lambda _c: []),
        ]:
            result = _run(_Recorder(*answers), validate)
            assert result.outcome in GENERATION_OUTCOMES


# ---------------------------------------------------------------------------
# The bundle the run was PINNED to comes back on the result
# ---------------------------------------------------------------------------


class TestTheResultCarriesItsBundle:
    """The provenance record's archetype/signals/exemplar count are claims about what the
    model was TOLD, so they must come from the bundle the prompt was built from — not from
    whatever the caller's builder returns next.

    The loop calls ``build_bundle`` more than once BY DESIGN (every staleness probe is a
    build), so a route that recorded "the last bundle I built" would be describing a bundle
    no prompt ever used. That is the regression these rows exist for.
    """

    def test_the_pinned_bundle_rides_on_a_generated_result(self):
        pinned = _bundle(recommended_archetype="event", detected_signals=("hierarchy",))
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [], bundle=pinned)

        assert result.bundle is pinned

    def test_the_pinned_bundle_rides_on_a_fallback_too(self):
        """The fallback branches are the ones where the record matters most — they are what
        an author reads when they got the rules draft instead of a generated one."""
        pinned = _bundle(recommended_archetype="custom")
        result = _run(
            _Recorder(_answer("prose"), _answer("still prose")), lambda _c: [], bundle=pinned
        )

        assert result.outcome == OUTCOME_FELL_BACK_UNPARSEABLE
        assert result.bundle is pinned

    def test_the_pinned_bundle_rides_on_an_unavailable_seam(self):
        pinned = _bundle()
        result = _run(_Recorder(_answer("", ok=False)), lambda _c: [], bundle=pinned)

        assert result.outcome == OUTCOME_MODEL_UNAVAILABLE
        assert result.bundle is pinned

    def test_a_restart_pins_to_the_SECOND_bundle_not_the_first(self):
        """The whole point of a restart is that the first bundle was stale. Reporting it as
        the pinned one would describe the run by the facts it ABANDONED.
        """
        stale = _bundle(field_types={"name": "string"}, recommended_archetype="custom")
        current = _bundle(
            field_types={"name": "string", "startDate": "date"}, recommended_archetype="event"
        )
        # Round 1 validates clean, the probe sees `current` → restart. Round 2 builds
        # `current`, its own probe agrees, so the run returns pinned to `current`.
        result = _run(
            _Recorder(_answer(_json(_GOOD))),
            lambda _c: [],
            builds=[stale, current, current, current],
        )

        assert result.restarts == 1
        assert result.bundle is current
        record = generation_provenance_record(result, bundle=result.bundle, now="now")
        assert record["recommendedArchetype"] == "event"

    def test_the_pinned_bundle_and_the_fingerprint_agree(self):
        """Two facts about one run. If they could disagree, the record would say "these are
        the facts" beside a hash of different ones."""
        pinned = _bundle()
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [], bundle=pinned)

        assert result.fingerprint == bundle_fingerprint(result.bundle)


# ---------------------------------------------------------------------------
# Does the candidate answer the REQUEST? (the two questions the gate cannot ask)
# ---------------------------------------------------------------------------


class TestRequestConformance:
    """``validate_and_gate`` judges whether a document is SOUND. On every other write path
    the author supplied the document, so "is this the document that was asked for" is a
    tautology. Here it is not, and both ways it can fail are live:

    * the exemplars ARE whole documents carrying their own ``entityTypeId`` and the
      instruction is to clone them, so a carried-through type is the expected mistake;
    * ``scope: platform`` is refused by the gate with ENTITYVIEW-005, so without a finding
      the run would 403 an author whose fallback was sitting right there.
    """

    def test_the_matching_type_and_scope_produce_no_findings(self):
        candidate = {"entityTypeId": "person", "scope": "tenant"}

        assert (
            request_conformance_findings(candidate, entity_type_id="person", scope="tenant") == []
        )

    def test_an_omitted_scope_is_fine(self):
        """Rule 6 of the prompt says not to set one. Obeying it must not be a finding."""
        candidate = {"entityTypeId": "person"}

        assert (
            request_conformance_findings(candidate, entity_type_id="person", scope="tenant") == []
        )

    def test_a_carried_through_entity_type_is_refused(self):
        """The document is VALID and is a page for the wrong type — and `validate_and_gate`
        would happily key the row on it, replacing a view the author never touched."""
        candidate = {"entityTypeId": "organization", "scope": "tenant"}

        findings = request_conformance_findings(candidate, entity_type_id="person", scope="tenant")

        assert [f.code for f in findings] == [CODE_GENERATED_TYPE_MISMATCH]
        assert findings[0].field == "entityTypeId"
        assert findings[0].severity == SEVERITY_BLOCKING
        # The message names the type the author asked for, because the repair turn is the
        # only chance the model gets to be told.
        assert "'person'" in findings[0].message

    def test_a_missing_entity_type_is_refused_as_a_mismatch(self):
        """`None != 'person'`. Structurally the JSON Schema would also refuse it, but the
        loop validates BEFORE the gate, so this has to hold on its own."""
        findings = request_conformance_findings({}, entity_type_id="person", scope="tenant")

        assert [f.code for f in findings] == [CODE_GENERATED_TYPE_MISMATCH]

    def test_a_model_chosen_platform_scope_is_refused(self):
        candidate = {"entityTypeId": "person", "scope": "platform"}

        findings = request_conformance_findings(candidate, entity_type_id="person", scope="tenant")

        assert [f.code for f in findings] == [CODE_GENERATED_SCOPE_CHOICE]
        assert findings[0].field == "scope"
        assert "'tenant'" in findings[0].message

    def test_both_can_fire_at_once(self):
        candidate = {"entityTypeId": "organization", "scope": "platform"}

        findings = request_conformance_findings(candidate, entity_type_id="person", scope="tenant")

        assert [f.code for f in findings] == [
            CODE_GENERATED_TYPE_MISMATCH,
            CODE_GENERATED_SCOPE_CHOICE,
        ]

    def test_a_platform_scope_request_accepts_a_platform_scope_document(self):
        """The check is "did the model CHOOSE", not "is platform forbidden". The installer
        path writes platform-scope views legitimately; a rule that hard-coded `tenant` would
        refuse the one caller allowed to do it."""
        candidate = {"entityTypeId": "person", "scope": "platform"}

        assert (
            request_conformance_findings(candidate, entity_type_id="person", scope="platform") == []
        )

    def test_the_findings_are_not_a_normalisation(self):
        """Deliberately NOT rewritten. A rewritten `entityTypeId` leaves the OTHER type's
        field bindings in place — a document that validates against a field set it was not
        written for. The candidate is left exactly as the model wrote it."""
        candidate = {"entityTypeId": "organization", "scope": "platform"}
        snapshot = dict(candidate)

        request_conformance_findings(candidate, entity_type_id="person", scope="tenant")

        assert candidate == snapshot

    def test_a_non_mapping_candidate_yields_nothing_rather_than_raising(self):
        """The loop parses first, so this is unreachable through `run_generation` — but a
        pure function that raised on a shape would be a crash where the loop expects a list.
        """
        assert request_conformance_findings(None, entity_type_id="person", scope="tenant") == []
        assert request_conformance_findings([], entity_type_id="person", scope="tenant") == []

    def test_the_two_codes_are_distinct_and_new(self):
        """One code for two different repairs would make the repair message ambiguous."""
        assert CODE_GENERATED_TYPE_MISMATCH != CODE_GENERATED_SCOPE_CHOICE
        assert CODE_GENERATED_TYPE_MISMATCH == "ENTITYVIEW-040"
        assert CODE_GENERATED_SCOPE_CHOICE == "ENTITYVIEW-041"

    def test_a_conformance_finding_survives_the_loop_into_the_record(self):
        """End to end: the model carries an exemplar's type through twice, so the run falls
        back — and the record names the code, which is what tells an operator the prompt (not
        the catalog) is what needs work."""
        wrong = {"schemaVersion": "1", "entityTypeId": "organization", "sections": []}

        def validate(candidate):
            return request_conformance_findings(candidate, entity_type_id="person", scope="tenant")

        result = _run(_Recorder(_answer(_json(wrong)), _answer(_json(wrong))), validate)

        assert result.outcome == OUTCOME_FELL_BACK_INVALID
        assert result.definition == _FALLBACK
        record = generation_provenance_record(result, bundle=result.bundle, now="now")
        assert [f["code"] for f in record["residualFindings"]] == [CODE_GENERATED_TYPE_MISMATCH]


# ---------------------------------------------------------------------------
# A CLEAN document about facts that have moved is not a success
# ---------------------------------------------------------------------------


class TestTheCleanPathRespectsStaleness:
    """The dangerous half of the restart clause, because it looks like success.

    The invalid path always fell back when the restart allowance was spent. The CLEAN path
    returned the model's document — validated against facts that had since changed — as
    ``generated``. The write then re-resolves against CURRENT facts and can refuse it, on the
    one branch that never computed a fallback: the author gets a 422 instead of a draft.
    """

    def test_a_clean_document_restarts_once_when_the_facts_move(self):
        stale = _bundle(field_types={"name": "string"})
        current = _bundle(field_types={"name": "string", "startDate": "date"})
        invoke = _Recorder(_answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [], builds=[stale, current, current, current])

        assert result.restarts == 1
        assert result.outcome == OUTCOME_GENERATED
        assert result.bundle is current

    def test_a_clean_document_FALLS_BACK_when_the_facts_keep_moving(self):
        """Not returned as `generated`. The document is about facts that no longer hold, and
        the fallback is planned from the facts as they are now."""
        builds = [_bundle(field_types={f"f{n}": "string"}) for n in range(12)]
        invoke = _Recorder(_answer(_json(_GOOD)))

        result = _run(invoke, lambda _c: [], builds=builds)

        assert result.outcome == OUTCOME_STALE_RESTART_EXHAUSTED
        assert result.definition == _FALLBACK
        assert result.used_model is False
        assert result.restarts == MAX_RESTARTS

    def test_it_does_not_spend_a_repair_on_a_clean_stale_document(self):
        """There is nothing to repair: the document was fine, the world moved. Asking again
        would be paying for the same answer against facts that may move again."""
        builds = [_bundle(field_types={f"f{n}": "string"}) for n in range(12)]
        invoke = _Recorder(_answer(_json(_GOOD)))

        _run(invoke, lambda _c: [], builds=builds)

        # One invocation per round, and no repair turn.
        assert invoke.count == MAX_RESTARTS + 1

    def test_a_clean_document_about_UNMOVED_facts_is_still_generated(self):
        """The counterweight. Without this row, falling back on every clean answer would pass
        the rows above."""
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [])

        assert result.outcome == OUTCOME_GENERATED
        assert result.definition == _GOOD
        assert result.restarts == 0


# ---------------------------------------------------------------------------
# The repair turn for an answer that never reached the validator
# ---------------------------------------------------------------------------


class TestTheReparseTurn:
    def test_an_unparseable_answer_gets_the_REPARSE_turn_not_the_repair_turn(self):
        """Telling a model "that document was refused by the platform validator" above an
        empty problem list is a false statement about a document that never reached the
        validator — and it sends the model hunting for a binding problem in an answer whose
        only problem was that it was prose."""
        invoke = _Recorder(_answer("I cannot help with that."), _answer("Still prose."))

        _run(invoke, lambda _c: [_Finding()])

        second = json.dumps(invoke.calls[1])
        assert "No JSON object could be read" in second
        assert "refused by the platform validator" not in second

    def test_the_reparse_turn_does_NOT_list_findings_it_does_not_have(self):
        invoke = _Recorder(_answer("prose"), _answer("prose"))

        _run(invoke, lambda _c: [_Finding()])

        assert "ENTITYVIEW-" not in json.dumps(invoke.calls[1])

    def test_a_REFUSED_document_still_gets_the_findings_fed_back(self):
        """The counterweight: the reparse branch must not swallow the repair branch."""
        invoke = _Recorder(_answer(_json({"a": 1})), _answer(_json(_GOOD)))

        _run(invoke, lambda c: [] if c == _GOOD else [_Finding()])

        second = json.dumps(invoke.calls[1])
        assert "refused by the platform validator" in second
        assert "ENTITYVIEW-021" in second

    def test_it_echoes_the_prior_answer_but_BOUNDS_it(self):
        """The failure this turn exists for includes a model that wrote pages of explanation.
        Echoing all of it back crowds out the one instruction that matters."""
        from domain.view_generation import _REPARSE_ECHO_LIMIT, build_reparse_messages

        messages = build_reparse_messages(_bundle(), "x" * (_REPARSE_ECHO_LIMIT * 3))

        assistant = [m for m in messages if m["role"] == "assistant"]
        assert assistant, "the prior answer was dropped entirely"
        assert len(assistant[-1]["content"]) <= _REPARSE_ECHO_LIMIT + 1

    def test_an_EMPTY_prior_answer_is_omitted_rather_than_sent_as_an_empty_turn(self):
        """Some providers reject an empty message outright."""
        from domain.view_generation import build_reparse_messages

        messages = build_reparse_messages(_bundle(), "   ")

        assert all(m["role"] != "assistant" for m in messages)


# ---------------------------------------------------------------------------
# The record reports what happened, and only that
# ---------------------------------------------------------------------------


class TestTheRecordIsHonestAboutInvocations:
    def test_a_restart_marker_is_an_attempt_but_NOT_an_invocation(self):
        """An operator reading "3 attempts" against a bill showing one model call would be
        right to distrust the record. `invoked` is stored so a surface can answer "how many
        times did we ask a model?" without knowing this list's vocabulary."""
        builds = [_bundle(field_types={f"f{n}": "string"}) for n in range(12)]
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [], builds=builds)

        record = generation_provenance_record(result, bundle=result.bundle, now="now")
        markers = [a for a in record["attempts"] if a["kind"] == "restart-stale"]
        calls = [a for a in record["attempts"] if a["invoked"]]

        assert markers, "the restart was not recorded at all"
        assert all(marker["invoked"] is False for marker in markers)
        assert len(calls) == MAX_RESTARTS + 1

    def test_a_real_attempt_is_marked_invoked(self):
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [])

        record = generation_provenance_record(result, bundle=result.bundle, now="now")

        assert [a["invoked"] for a in record["attempts"]] == [True]

    def test_the_seam_telemetry_reaches_the_record(self):
        """The provenance record asks for model metadata. An earlier cut collected tokens and latency in the
        gateway, carried them as far as `ModelAnswer`, and dropped them — measured, discarded,
        and absent from the record that asked for them."""
        answer = ModelAnswer(
            ok=True,
            text=_json(_GOOD),
            model_id="m-1",
            telemetry={"inputTokens": 900, "outputTokens": 120, "latencyMs": 4210},
        )
        result = _run(_Recorder(answer), lambda _c: [])

        record = generation_provenance_record(result, bundle=result.bundle, now="now")

        assert record["telemetry"] == {
            "inputTokens": 900,
            "outputTokens": 120,
            "latencyMs": 4210,
        }

    def test_an_ABSENT_telemetry_block_is_omitted_rather_than_reported_as_empty(self):
        """`{}` reads as a measurement of zero."""
        result = _run(_Recorder(_answer(_json(_GOOD))), lambda _c: [])

        record = generation_provenance_record(result, bundle=result.bundle, now="now")

        assert "telemetry" not in record

    def test_the_telemetry_is_the_call_that_PRODUCED_the_document(self):
        """On a repair, the repair's numbers — not the first attempt's. A record that reported
        the discarded call's token count would be describing a document it did not produce."""
        first = ModelAnswer(
            ok=True, text=_json({"a": 1}), model_id="m-1", telemetry={"latencyMs": 1}
        )
        repair = ModelAnswer(ok=True, text=_json(_GOOD), model_id="m-2", telemetry={"latencyMs": 2})
        result = _run(_Recorder(first, repair), lambda c: [] if c == _GOOD else [_Finding()])

        assert result.outcome == OUTCOME_REPAIRED
        assert result.telemetry == {"latencyMs": 2}


# ---------------------------------------------------------------------------
# The model's own account of its choices (the provenance record's other three fields)
# ---------------------------------------------------------------------------


class TestTheEnvelope:
    """Generation first asked for a bare definition. It now asks for `{definition, notes}` — and the
    reader has to accept BOTH, because a model that ignores the envelope has still done the
    useful part, and every draft generated before 6.2 exists as a bare definition.
    """

    def test_an_envelope_yields_the_definition_and_the_notes(self):
        answer = {
            "definition": _GOOD,
            "notes": {"confidence": 0.7, "assumptions": ["no asset plane was described"]},
        }

        definition, notes = split_answer(answer)

        assert definition == _GOOD
        assert notes.confidence == 0.7
        assert notes.assumptions == ("no asset plane was described",)

    def test_a_BARE_definition_is_still_the_definition(self):
        """Refusing it would spend the one repair on a wrapper rather than on the page."""
        definition, notes = split_answer(_GOOD)

        assert definition == _GOOD
        assert notes.is_empty

    def test_the_discriminator_is_the_KEY_not_a_shape_guess(self):
        """A definition cannot itself have a `definition` key — the schema is closed — so the
        key is a sound discriminator and a shape heuristic would not be."""
        definition, _notes = split_answer({"definition": {"entityTypeId": "x"}, "notes": {}})

        assert definition == {"entityTypeId": "x"}

    def test_a_NON_MAPPING_definition_key_is_not_an_envelope(self):
        """`{"definition": "see above"}` is prose wearing the envelope's key. Treating it as an
        envelope would hand the loop `None` and report an unparseable answer for a document that
        may be right there."""
        definition, notes = split_answer({"definition": "see above", "entityTypeId": "person"})

        assert definition == {"definition": "see above", "entityTypeId": "person"}
        assert notes.is_empty

    def test_a_non_dict_answer_yields_nothing(self):
        assert split_answer(None) == (None, GenerationNotes())
        assert split_answer([{"a": 1}]) == (None, GenerationNotes())

    def test_the_loop_carries_the_notes_onto_a_generated_result(self):
        envelope = {"definition": _GOOD, "notes": {"confidence": 0.42, "openQuestions": ["which?"]}}
        result = _run(_Recorder(_answer(_json(envelope))), lambda _c: [])

        assert result.outcome == OUTCOME_GENERATED
        assert result.definition == _GOOD
        assert result.notes.confidence == 0.42
        assert result.notes.open_questions == ("which?",)

    def test_the_loop_carries_the_REPAIR_turn_notes_not_the_first_attempt_s(self):
        """The notes describe the document that was ACCEPTED. Carrying the refused attempt's
        account would explain a document nobody received."""
        bad = {"definition": {"a": 1}, "notes": {"confidence": 0.9}}
        good = {"definition": _GOOD, "notes": {"confidence": 0.3}}
        result = _run(
            _Recorder(_answer(_json(bad)), _answer(_json(good))),
            lambda c: [] if c == _GOOD else [_Finding()],
        )

        assert result.outcome == OUTCOME_REPAIRED
        assert result.notes.confidence == 0.3

    def test_a_FALLBACK_carries_NO_notes(self):
        """The model's rationale is about a document that was thrown away. Attaching it to the
        archetype draft would credit the rules' output to the model's reasoning."""
        envelope = {"definition": {"a": 1}, "notes": {"confidence": 0.99, "assumptions": ["x"]}}
        result = _run(_Recorder(_answer(_json(envelope))), lambda _c: [_Finding()])

        assert result.used_model is False
        assert result.notes.is_empty
        record = generation_provenance_record(result, bundle=result.bundle, now="now")
        assert "modelNotes" not in record

    def test_the_notes_reach_the_record_in_their_OWN_object(self):
        """Not mixed in beside `restarts` and `attempts`: those are OBSERVATIONS and these are
        an unverified account, and a `confidence` sitting next to a measured `findingCount` would
        read as one."""
        envelope = {
            "definition": _GOOD,
            "notes": {
                "confidence": 0.55,
                "assumptions": ["the type has no asset plane"],
                "rationale": [{"target": "document", "why": "adapted the media archetype"}],
                "openQuestions": ["should the gallery be first?"],
            },
        }
        result = _run(_Recorder(_answer(_json(envelope))), lambda _c: [])

        record = generation_provenance_record(result, bundle=result.bundle, now="now")

        assert record["modelNotes"] == {
            "confidence": 0.55,
            "assumptions": ["the type has no asset plane"],
            "rationale": [{"target": "document", "why": "adapted the media archetype"}],
            "openQuestions": ["should the gallery be first?"],
        }
        # And nothing leaked up to the top level, where it would look measured.
        assert "confidence" not in record


class TestParsingTheNotes:
    def test_an_absent_block_is_empty_notes_not_a_crash(self):
        assert parse_notes(None).is_empty
        assert parse_notes("high confidence").is_empty
        assert parse_notes({}).is_empty

    @pytest.mark.parametrize("value", [0.0, 0.5, 1.0, 1, 0])
    def test_a_number_in_range_is_kept(self, value):
        assert parse_notes({"confidence": value}).confidence == float(value)

    @pytest.mark.parametrize("value", ["high", None, [], {}, 1.5, -0.1, 42])
    def test_anything_else_is_ABSENT_not_coerced(self, value):
        """Inventing a number from a word would put this function's guess on a record that says
        the model said it. Out of range says the model was not answering the question asked, so
        clamping would record a number it never gave."""
        assert parse_notes({"confidence": value}).confidence is None

    def test_a_BOOLEAN_confidence_is_absent_not_1_point_0(self):
        """`isinstance(True, int)` is true in Python, so without the bool guard a model
        answering `"confidence": true` would be recorded as total certainty it never claimed."""
        assert parse_notes({"confidence": True}).confidence is None
        assert parse_notes({"confidence": False}).confidence is None

    def test_note_lines_drop_non_strings_and_blanks(self):
        notes = parse_notes({"assumptions": ["real", "", "   ", 7, None, {"a": 1}, "also real"]})

        assert notes.assumptions == ("real", "also real")

    def test_note_lines_are_whitespace_normalised(self):
        """A model that returns a wrapped paragraph should not put newlines through a record a
        surface renders inline."""
        notes = parse_notes({"assumptions": ["one\n  two\tthree"]})

        assert notes.assumptions == ("one two three",)

    def test_note_lines_are_BOUNDED_in_count(self):
        notes = parse_notes({"openQuestions": [f"q{n}" for n in range(50)]})

        assert len(notes.open_questions) == MAX_NOTE_ENTRIES

    def test_a_long_entry_is_TRUNCATED_not_dropped(self):
        """A clipped assumption is still a signal; a missing one is not."""
        notes = parse_notes({"assumptions": ["x" * (MAX_NOTE_LENGTH * 3)]})

        assert len(notes.assumptions) == 1
        assert len(notes.assumptions[0]) == MAX_NOTE_LENGTH + 1
        assert notes.assumptions[0].endswith("…")

    def test_snake_case_open_questions_are_accepted_too(self):
        """The prompt asks for `openQuestions`; a model that answers `open_questions` has still
        answered, and refusing it would drop the field for a naming preference."""
        assert parse_notes({"open_questions": ["why?"]}).open_questions == ("why?",)

    def test_rationale_keeps_entries_pointing_at_a_REAL_section(self):
        notes = parse_notes(
            {"rationale": [{"target": "bio", "why": "the type declares a description"}]},
            section_ids=("bio", "assets"),
        )

        assert notes.rationale == (("bio", "the type declares a description"),)

    def test_rationale_DROPS_an_entry_about_a_section_that_does_not_exist(self):
        """Rendering it would send the author looking for a section that is not there. "The model
        explained a section it did not write" is a defect in its answer, not information."""
        notes = parse_notes(
            {"rationale": [{"target": "ghosts", "why": "seemed useful"}]},
            section_ids=("bio",),
        )

        assert notes.rationale == ()

    @pytest.mark.parametrize("target", list(RATIONALE_DOCUMENT_TARGETS))
    def test_the_document_level_targets_are_always_legal(self, target):
        """The header and the graph block are not sections, and "why this archetype" is about the
        whole document — none of them could be expressed as a section id."""
        notes = parse_notes({"rationale": [{"target": target, "why": "because"}]}, section_ids=())

        assert notes.rationale == ((target, "because"),)

    def test_rationale_drops_malformed_entries_without_dropping_the_good_ones(self):
        notes = parse_notes(
            {
                "rationale": [
                    "not an object",
                    {"target": "bio"},
                    {"why": "no target"},
                    {"target": "bio", "why": ""},
                    {"target": 7, "why": "bad target type"},
                    {"target": "bio", "why": "kept"},
                ]
            },
            section_ids=("bio",),
        )

        assert notes.rationale == (("bio", "kept"),)

    def test_rationale_is_bounded_and_truncated_like_the_other_lines(self):
        notes = parse_notes(
            {"rationale": [{"target": "document", "why": "y" * (MAX_NOTE_LENGTH * 2)}] * 40},
            section_ids=(),
        )

        assert len(notes.rationale) == MAX_NOTE_ENTRIES
        assert notes.rationale[0][1].endswith("…")

    def test_a_non_string_section_id_cannot_widen_the_allowed_set(self):
        """`section_ids` comes off a model-supplied document, so it is not trusted either."""
        notes = parse_notes(
            {"rationale": [{"target": "7", "why": "because"}]}, section_ids=(7, None, "bio")
        )

        assert notes.rationale == ()

    def test_the_payload_omits_absent_claims_rather_than_defaulting_them(self):
        """An empty `assumptions: []` on the record would read as "the model considered this and
        had none", which is a different statement from "it did not answer"."""
        assert parse_notes({"confidence": 0.5}).to_payload() == {"confidence": 0.5}
        assert parse_notes({}).to_payload() == {}


class TestSectionIdsAreAddressable:
    """Section subtrees stay addressable by stable ids. This is the one reader of that
    property, and it is what scopes a rationale entry to something that exists."""

    def test_it_reads_the_ids_in_document_order(self):
        definition = {"sections": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}

        assert section_ids_of(definition) == ("a", "b", "c")

    @pytest.mark.parametrize(
        "definition",
        [None, {}, {"sections": None}, {"sections": {}}, {"sections": ["x"]}],
        ids=["none", "empty", "null-sections", "mapping-sections", "string-section"],
    )
    def test_a_document_without_readable_sections_yields_nothing(self, definition):
        assert section_ids_of(definition) == ()

    def test_a_section_with_no_id_is_SKIPPED_not_represented_by_a_blank(self):
        """A blank target would match a blank rationale target and pass the allow-list."""
        definition = {"sections": [{"id": "a"}, {"component": "map"}, {"id": ""}, {"id": 7}]}

        assert section_ids_of(definition) == ("a",)
