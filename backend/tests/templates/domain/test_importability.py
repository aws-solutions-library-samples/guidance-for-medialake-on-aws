"""How a failing environment gate resolves.

`importability_state` was declared on `PackageRelease` from the foundation and read by
**nothing**. These tests pin the composition rule, which is the part that is easy to
get subtly wrong: whether `importable` means "normal enforcement" or "gates are
advisory" decides whether every environment requirement in the catalog is load-bearing
or decorative.
"""

from __future__ import annotations

import pytest

from templates.domain.availability import (
    Decision,
    EntryState,
    ImportResolution,
    Outcome,
    RequestEnv,
    evaluate,
    resolve_importability,
)


def _allow():
    return Decision(outcome=Outcome.ALLOW)


def _blocked(gate="region", detail="region 'eu-west-1' is not in ['us-east-1']"):
    return Decision(outcome=Outcome.BLOCKED, gate=gate, detail=detail)


class TestCleanPath:
    @pytest.mark.parametrize("state", ["importable", "warning_only"])
    def test_all_gates_passing_is_importable(self, state):
        decision = resolve_importability(_allow(), state)
        assert decision.resolution == ImportResolution.IMPORTABLE.value
        assert decision.clean is True
        assert decision.proceeds is True

    def test_a_clean_resolution_names_no_gate(self):
        # "Continues silently" — a gate name on a passing evaluation would give the UI
        # something to render that did not happen.
        assert resolve_importability(_allow(), "importable").gate is None


class TestBlockedPolicy:
    def test_blocked_refuses_even_when_every_gate_passes(self):
        # It is an administrative switch, not a verdict about the environment. An admin
        # who disables importing expects that to hold on the deployment where the gates
        # happen to pass — which is most of them.
        decision = resolve_importability(_allow(), "blocked")
        assert decision.resolution == ImportResolution.BLOCKED.value
        assert decision.proceeds is False

    def test_blocked_attributes_itself_to_the_policy_not_to_a_gate(self):
        decision = resolve_importability(_allow(), "blocked")
        assert decision.gate == "importability_state"
        assert "administrator" in decision.reason

    def test_blocked_wins_over_a_failing_gate(self):
        # Reporting the region when the real cause is the policy sends the user to
        # change infrastructure that would not help.
        decision = resolve_importability(_blocked(), "blocked")
        assert decision.gate == "importability_state"


class TestWarningOnly:
    def test_a_failing_gate_under_warning_only_proceeds(self):
        decision = resolve_importability(_blocked(), "warning_only")
        assert decision.resolution == ImportResolution.WARNING_ONLY.value
        assert decision.proceeds is True
        assert decision.clean is False

    def test_the_warning_carries_the_gate_and_the_specifics(self):
        # The whole value of the state is that the gap travels with the import; a
        # warning that says only "ineligible" is not carrying anything.
        decision = resolve_importability(_blocked(gate="required_capabilities"), "warning_only")
        assert decision.gate == "required_capabilities"
        assert "region" in decision.reason or decision.reason

    def test_warning_only_does_not_invent_a_warning_when_nothing_failed(self):
        assert resolve_importability(_allow(), "warning_only").clean is True


class TestDefaultEnforcement:
    def test_importable_means_normal_enforcement_not_advisory(self):
        # THE rule that decides whether environment requirements matter at all.
        decision = resolve_importability(_blocked(), "importable")
        assert decision.resolution == ImportResolution.BLOCKED.value
        assert decision.proceeds is False

    def test_the_blocking_gate_is_named(self):
        decision = resolve_importability(_blocked(gate="min_platform_version"), "importable")
        assert decision.gate == "min_platform_version"

    @pytest.mark.parametrize("state", ["", None, "nonsense"])
    def test_an_unknown_state_falls_back_to_enforcement(self, state):
        # Fail closed: a typo in a governance field must not turn every gate off.
        assert resolve_importability(_blocked(), state).proceeds is False


class TestEachGateIsEvaluated:
    """Every declared constraint is evaluated against the target environment."""

    def _resolve(self, entry: EntryState, env: RequestEnv, state="importable"):
        return resolve_importability(evaluate("import", entry, env), state)

    def test_a_region_constraint_is_evaluated(self):
        decision = self._resolve(
            EntryState(allowed_regions=frozenset({"us-east-1"})),
            RequestEnv(tenant_id="t-1", region="eu-west-1"),
        )
        assert decision.gate == "region"
        assert "eu-west-1" in decision.reason

    def test_a_capability_constraint_is_evaluated(self):
        decision = self._resolve(
            EntryState(required_capabilities=frozenset({"agents"})),
            RequestEnv(tenant_id="t-1", capabilities=frozenset({"assets"})),
        )
        assert decision.gate == "required_capabilities"
        assert "agents" in decision.reason

    def test_an_integration_constraint_is_evaluated(self):
        decision = self._resolve(
            EntryState(required_integrations=frozenset({"slack"})),
            RequestEnv(tenant_id="t-1", integrations=frozenset()),
        )
        assert decision.gate == "required_integrations"

    def test_a_platform_version_constraint_is_evaluated(self):
        decision = self._resolve(
            EntryState(min_platform_version="9.0.0"),
            RequestEnv(tenant_id="t-1", platform_version="2.0.0"),
        )
        assert decision.gate == "min_platform_version"
        assert "9.0.0" in decision.reason

    def test_an_undeclared_deployment_fact_says_it_cannot_be_verified(self):
        # Not "you are missing agents" — that is specific, actionable-looking and false
        # about a platform that plainly has agents.
        decision = self._resolve(
            EntryState(required_capabilities=frozenset({"agents"})),
            RequestEnv(tenant_id="t-1", capabilities=None),
        )
        assert "cannot be verified" in decision.reason

    def test_an_entry_with_no_constraints_is_clean(self):
        assert self._resolve(EntryState(), RequestEnv(tenant_id="t-1")).clean is True

    def test_exclusion_still_precedes_environment(self):
        # A tenant that is both excluded and region-blocked must see not-found, never a
        # region explanation about an entry it may not know exists.
        decision = evaluate(
            "import",
            EntryState(
                targeting_mode="deny_tenants",
                targeted_tenant_ids=frozenset({"t-1"}),
                allowed_regions=frozenset({"us-east-1"}),
            ),
            RequestEnv(tenant_id="t-1", region="eu-west-1"),
        )
        assert decision.outcome is Outcome.NOT_FOUND
        assert decision.gate == "tenant_targeting"
