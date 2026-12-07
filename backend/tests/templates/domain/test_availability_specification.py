"""Shared table-test corpus for the availability specification.

Asserts browse / detail / import agreement across **every** combination of
publication state, availability state, targeting and environment state — and,
crucially, that the two evaluators agree: the point-read evaluator
(:func:`evaluate`) and the compiled OpenSearch clause
(:func:`compile_browse_filter`) must reach the same visibility answer for every
row in the corpus.

Proving that needs the compiled DSL actually *executed*, not merely inspected —
a structural assertion ("the clause mentions deny_tenant_ids") would pass on a
clause that inverts the condition. So this module carries a small interpreter for
exactly the DSL subset the compiler emits (``term``, ``terms``, and ``bool`` with
``must`` / ``should`` / ``must_not`` / ``minimum_should_match``). If the compiler
ever emits a construct the interpreter does not implement, the interpreter
raises rather than silently returning ``True``.
"""

from __future__ import annotations

import itertools
import sys
from pathlib import Path
from typing import Any

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.availability import (
    SPECIFICATION,
    VERBS,
    EntryState,
    Gate,
    Outcome,
    PredicateKind,
    RequestEnv,
    compile_browse_filter,
    entry_state_from_browse_doc,
    entry_visible_to_tenant,
    evaluate,
    gates_for,
    is_visible_to_tenant,
)

TENANT = "t-1"
OTHER = "t-2"

PUBLICATION_STATES = ("published", "draft", "deprecated")
AVAILABILITY_STATES = ("active", "hidden", "disabled", "region_blocked")
TARGETING = (
    ("all_tenants", frozenset()),
    ("allow_tenants", frozenset({TENANT})),
    ("allow_tenants", frozenset({OTHER})),
    ("deny_tenants", frozenset({TENANT})),
    ("deny_tenants", frozenset({OTHER})),
)
ENVIRONMENTS = (
    # (label, entry region restriction, env region)
    ("region_ok", frozenset({"us-east-1"}), "us-east-1"),
    ("region_bad", frozenset({"eu-west-1"}), "us-east-1"),
    ("region_unrestricted", frozenset(), "us-east-1"),
)


def _corpus():
    for pub, avail, (mode, ids), (env_label, regions, region) in itertools.product(
        PUBLICATION_STATES, AVAILABILITY_STATES, TARGETING, ENVIRONMENTS
    ):
        entry = EntryState(
            publication_state=pub,
            availability_state=avail,
            targeting_mode=mode,
            targeted_tenant_ids=ids,
            allowed_regions=regions,
        )
        env = RequestEnv(tenant_id=TENANT, region=region)
        yield pytest.param(
            entry,
            env,
            id=f"{pub}-{avail}-{mode}:{'self' if TENANT in ids else 'other'}-{env_label}",
        )


CORPUS = list(_corpus())


# ---------------------------------------------------------------------------
# Minimal OpenSearch DSL interpreter — only what the compiler emits.
# ---------------------------------------------------------------------------


def _doc_values(doc: dict[str, Any], field: str) -> list[Any]:
    value = doc.get(field)
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return list(value)
    return [value]


def _matches(clause: dict[str, Any], doc: dict[str, Any]) -> bool:
    if "term" in clause:
        ((field, expected),) = clause["term"].items()
        return expected in _doc_values(doc, field)
    if "terms" in clause:
        ((field, expected),) = clause["terms"].items()
        return any(v in set(expected) for v in _doc_values(doc, field))
    if "bool" in clause:
        body = clause["bool"]
        unknown = set(body) - {"must", "should", "must_not", "minimum_should_match", "filter"}
        if unknown:
            raise NotImplementedError(f"bool keys not implemented by this interpreter: {unknown}")
        if not all(_matches(c, doc) for c in body.get("must", [])):
            return False
        if not all(_matches(c, doc) for c in body.get("filter", [])):
            return False
        if any(_matches(c, doc) for c in body.get("must_not", [])):
            return False
        should = body.get("should", [])
        if should:
            minimum = body.get("minimum_should_match", 0)
            if sum(1 for c in should if _matches(c, doc)) < minimum:
                return False
        return True
    raise NotImplementedError(f"clause type not implemented by this interpreter: {sorted(clause)}")


def _browse_doc(entry: EntryState) -> dict[str, Any]:
    """Project an EntryState the way ``build_browse_doc`` would."""
    return {
        "publication_state": entry.publication_state,
        "availability_state": entry.availability_state,
        "tenant_availability_mode": entry.targeting_mode,
        "allow_tenant_ids": sorted(entry.targeted_tenant_ids)
        if entry.targeting_mode == "allow_tenants"
        else [],
        "deny_tenant_ids": sorted(entry.targeted_tenant_ids)
        if entry.targeting_mode == "deny_tenants"
        else [],
        "allowed_regions": sorted(entry.allowed_regions),
    }


def _dsl_says_visible(entry: EntryState, env: RequestEnv) -> bool:
    doc = _browse_doc(entry)
    return all(_matches(clause, doc) for clause in compile_browse_filter(env))


class TestInterpreterIsHonest:
    """A permissive interpreter would make every agreement test vacuous."""

    def test_unknown_clause_raises(self) -> None:
        with pytest.raises(NotImplementedError):
            _matches({"range": {"x": {"gt": 1}}}, {})

    def test_unknown_bool_key_raises(self) -> None:
        with pytest.raises(NotImplementedError):
            _matches({"bool": {"boost": 2}}, {})

    def test_term_and_terms_work(self) -> None:
        assert _matches({"term": {"a": "x"}}, {"a": "x"}) is True
        assert _matches({"term": {"a": "x"}}, {"a": "y"}) is False
        assert _matches({"term": {"a": "x"}}, {"a": ["w", "x"]}) is True
        assert _matches({"terms": {"a": ["x", "y"]}}, {"a": "y"}) is True
        assert _matches({"terms": {"a": ["x", "y"]}}, {"a": "z"}) is False

    def test_must_not_and_minimum_should_match(self) -> None:
        clause = {
            "bool": {
                "should": [{"term": {"m": "a"}}, {"term": {"m": "b"}}],
                "minimum_should_match": 1,
            }
        }
        assert _matches(clause, {"m": "a"}) is True
        assert _matches(clause, {"m": "c"}) is False
        assert _matches({"bool": {"must_not": [{"term": {"m": "a"}}]}}, {"m": "a"}) is False


class TestTwoEvaluatorsAgree:
    """The whole point: one specification, two evaluators, no drift."""

    @pytest.mark.parametrize(("entry", "env"), CORPUS)
    def test_browse_evaluator_matches_compiled_dsl(self, entry, env) -> None:
        expected = evaluate("browse", entry, env).visible
        assert _dsl_says_visible(entry, env) is expected, (
            f"browse evaluator says visible={expected} but the compiled DSL disagrees; "
            f"entry={entry}"
        )

    @pytest.mark.parametrize(("entry", "env"), CORPUS)
    def test_round_trip_through_the_browse_projection_is_stable(self, entry, env) -> None:
        """Re-checking a projected doc must not widen visibility."""
        reconstructed = entry_state_from_browse_doc(_browse_doc(entry))
        assert evaluate("browse", reconstructed, env).visible == (
            evaluate("browse", entry, env).visible
        )


class TestVerbAgreement:
    """Where the verbs must agree, and the two places they must not."""

    @pytest.mark.parametrize(("entry", "env"), CORPUS)
    def test_the_only_per_verb_visibility_difference_is_hidden(self, entry, env) -> None:
        """Not-found must be unanimous, except for ``hidden``, which is browse-only.

        Stated over the *set of verbs that hide the entry* rather than over the
        gate that fired: a ``hidden`` entry whose tenant is also excluded is
        not-found for all three verbs, but browse attributes it to
        ``availability_state`` while detail/import attribute it to
        ``tenant_targeting``. Both are correct — first-failing-gate differs, the
        visibility answer does not.
        """
        hidden_from = {
            verb for verb in VERBS if evaluate(verb, entry, env).outcome is Outcome.NOT_FOUND
        }
        assert hidden_from in (set(), {"browse"}, set(VERBS)), (
            f"visibility must be unanimous or browse-only; hidden from {hidden_from} "
            f"for entry={entry}"
        )
        if hidden_from == {"browse"}:
            assert entry.availability_state == "hidden", (
                "browse-only invisibility is reserved for `hidden`; "
                f"got availability_state={entry.availability_state!r}"
            )

    @pytest.mark.parametrize(("entry", "env"), CORPUS)
    def test_never_403_shaped(self, entry, env) -> None:
        """Only three outcomes exist; nothing may confirm existence to an outsider."""
        for verb in VERBS:
            assert evaluate(verb, entry, env).outcome in {
                Outcome.ALLOW,
                Outcome.NOT_FOUND,
                Outcome.BLOCKED,
            }

    def test_hidden_is_browse_invisible_but_importable(self) -> None:
        entry = EntryState(availability_state="hidden")
        env = RequestEnv(tenant_id=TENANT)
        assert evaluate("browse", entry, env).outcome is Outcome.NOT_FOUND
        assert evaluate("detail", entry, env).outcome is Outcome.ALLOW
        assert evaluate("import", entry, env).outcome is Outcome.ALLOW

    def test_disabled_is_not_found_for_every_verb(self) -> None:
        entry = EntryState(availability_state="disabled")
        env = RequestEnv(tenant_id=TENANT)
        for verb in VERBS:
            assert evaluate(verb, entry, env).outcome is Outcome.NOT_FOUND

    def test_targeting_exclusion_blocks_every_verb(self) -> None:
        entry = EntryState(targeting_mode="deny_tenants", targeted_tenant_ids=frozenset({TENANT}))
        env = RequestEnv(tenant_id=TENANT)
        for verb in VERBS:
            decision = evaluate(verb, entry, env)
            assert decision.outcome is Outcome.NOT_FOUND
            assert decision.gate == "tenant_targeting"


class TestExclusionPrecedesEnvironment:
    """An excluded tenant must never learn an entry exists via a region message."""

    def test_excluded_and_region_blocked_reports_only_not_found(self) -> None:
        entry = EntryState(
            targeting_mode="allow_tenants",
            targeted_tenant_ids=frozenset({OTHER}),
            allowed_regions=frozenset({"eu-west-1"}),
        )
        env = RequestEnv(tenant_id=TENANT, region="us-east-1")
        for verb in VERBS:
            decision = evaluate(verb, entry, env)
            assert decision.outcome is Outcome.NOT_FOUND
            assert decision.gate == "tenant_targeting"
            assert "region" not in decision.detail

    def test_gate_order_puts_every_exclusion_before_every_environment_gate(self) -> None:
        for verb in VERBS:
            effects = [g.effect for g in gates_for(verb)]
            first_env = next(
                (i for i, e in enumerate(effects) if e is Outcome.BLOCKED), len(effects)
            )
            assert all(e is Outcome.NOT_FOUND for e in effects[:first_env])
            assert all(e is Outcome.BLOCKED for e in effects[first_env:])


class TestEnvironmentGatesFlagRatherThanHide:
    """A targeted tenant failing an environment check sees the entry, flagged."""

    @staticmethod
    def _decide(verb, **entry_kwargs):
        env = RequestEnv(
            tenant_id=TENANT,
            region="us-east-1",
            capabilities=frozenset({"have"}),
            integrations=frozenset({"slack"}),
            platform_version="1.0.0",
        )
        return evaluate(verb, EntryState(**entry_kwargs), env)

    @pytest.mark.parametrize(
        ("kwargs", "gate", "needle"),
        [
            ({"allowed_regions": frozenset({"eu-west-1"})}, "region", "us-east-1"),
            ({"required_capabilities": frozenset({"missing"})}, "required_capabilities", "missing"),
            ({"required_integrations": frozenset({"jira"})}, "required_integrations", "jira"),
            ({"min_platform_version": "2.0.0"}, "min_platform_version", "2.0.0"),
        ],
    )
    def test_visible_and_flagged_and_import_names_the_gate(self, kwargs, gate, needle) -> None:
        for verb in ("browse", "detail"):
            decision = self._decide(verb, **kwargs)
            assert decision.outcome is Outcome.BLOCKED
            assert decision.visible is True, "environment failures must not hide the entry"

        imported = self._decide("import", **kwargs)
        assert imported.outcome is Outcome.BLOCKED
        assert imported.importable is False
        assert imported.gate == gate, "the import refusal must name the specific gate"
        assert needle in imported.detail, (
            f"refusal detail must be actionable; got {imported.detail}"
        )

    def test_region_blocked_state_is_flagged_not_hidden(self) -> None:
        decision = self._decide("browse", availability_state="region_blocked")
        assert decision.outcome is Outcome.BLOCKED
        assert decision.visible is True
        assert decision.gate == "region"

    def test_environment_gates_are_absent_from_the_browse_query(self) -> None:
        """Compiling them in would hide entries the product promises to flag."""
        entry = EntryState(allowed_regions=frozenset({"eu-west-1"}))
        env = RequestEnv(tenant_id=TENANT, region="us-east-1")
        assert _dsl_says_visible(entry, env) is True
        assert evaluate("browse", entry, env).outcome is Outcome.BLOCKED


class TestSpecificationIntegrity:
    """Structural guarantees that keep the two evaluators from diverging."""

    def test_every_verb_is_specified(self) -> None:
        assert set(SPECIFICATION) == set(VERBS)

    def test_every_gate_declares_a_known_predicate(self) -> None:
        for verb in VERBS:
            for gate in gates_for(verb):
                assert isinstance(gate, Gate)
                assert gate.predicate in set(PredicateKind)

    def test_every_gate_effect_is_an_exclusion_or_an_environment_flag(self) -> None:
        for verb in VERBS:
            for gate in gates_for(verb):
                assert gate.effect in {Outcome.NOT_FOUND, Outcome.BLOCKED}, (
                    "ALLOW is not a gate effect — it is the absence of any failure"
                )

    def test_browse_compiles_a_clause_for_every_exclusion_gate(self) -> None:
        """A missing clause is a disclosure bug, so count them."""
        exclusions = [g for g in gates_for("browse") if g.effect is Outcome.NOT_FOUND]
        clauses = compile_browse_filter(RequestEnv(tenant_id=TENANT))
        assert len(clauses) == len(exclusions), (
            f"{len(exclusions)} exclusion gates but {len(clauses)} compiled clauses — "
            "an uncompiled exclusion gate is a disclosure"
        )

    def test_unknown_verb_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown availability verb"):
            gates_for("delete")  # type: ignore[arg-type]

    def test_unknown_targeting_mode_fails_closed(self) -> None:
        entry = EntryState(targeting_mode="bogus")
        decision = evaluate("browse", entry, RequestEnv(tenant_id=TENANT))
        assert decision.outcome is Outcome.NOT_FOUND


class TestBackCompatibleHelpers:
    """The old helpers must remain, and must delegate rather than re-decide."""

    def test_is_visible_to_tenant_defaults_to_browse(self) -> None:
        assert (
            is_visible_to_tenant(
                tenant_id=TENANT,
                availability_state="hidden",
                publication_state="published",
                mode="all_tenants",
                tenant_ids=[],
            )
            is False
        )
        assert (
            is_visible_to_tenant(
                tenant_id=TENANT,
                availability_state="hidden",
                publication_state="published",
                mode="all_tenants",
                tenant_ids=[],
                verb="import",
            )
            is True
        )

    def test_entry_visible_to_tenant_uses_detail(self) -> None:
        class _Root:
            publication_state = "published"
            availability_state = "hidden"
            allowed_regions: list[str] = []
            tenant_availability = None

        assert entry_visible_to_tenant(_Root(), TENANT) is True
        assert entry_visible_to_tenant(_Root(), TENANT, verb="browse") is False
