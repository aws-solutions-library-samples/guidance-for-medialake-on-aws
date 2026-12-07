"""The deployment-environment resolver.

The distinction under test is the one that makes an eligibility answer honest:
**undeclared is not empty.** A deployment that never declares its capabilities
must produce "cannot be verified", not "you are missing pipelines" — the second is
specific, actionable-looking and false.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.availability import EntryState, Outcome, evaluate
from templates.infra.environment import (
    deployment_capabilities,
    deployment_platform_version,
    deployment_region,
    request_env,
)


class TestCapabilityDeclaration:
    def test_a_declared_list_is_parsed(self, monkeypatch) -> None:
        monkeypatch.setenv("PLATFORM_CAPABILITIES", "pipelines,agents, prompts ")
        assert deployment_capabilities() == frozenset({"pipelines", "agents", "prompts"})

    def test_an_absent_variable_is_unknown_not_empty(self, monkeypatch) -> None:
        monkeypatch.delenv("PLATFORM_CAPABILITIES", raising=False)
        assert deployment_capabilities() is None

    def test_a_blank_variable_is_unknown_not_empty(self, monkeypatch) -> None:
        """A blank value is a wiring mistake, not a deployment asserting nothing."""
        monkeypatch.setenv("PLATFORM_CAPABILITIES", "  ,  ")
        assert deployment_capabilities() is None


class TestPlatformVersionDeclaration:
    def test_declared(self, monkeypatch) -> None:
        monkeypatch.setenv("PLATFORM_VERSION", "2.0.0")
        assert deployment_platform_version() == "2.0.0"

    def test_absent_is_unknown(self, monkeypatch) -> None:
        monkeypatch.delenv("PLATFORM_VERSION", raising=False)
        assert deployment_platform_version() is None


class TestRegion:
    def test_read_from_the_lambda_runtime(self, monkeypatch) -> None:
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        assert deployment_region() == "eu-west-1"

    def test_falls_back_to_the_sdk_default(self, monkeypatch) -> None:
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
        assert deployment_region() == "us-west-2"


class TestRequestEnv:
    def test_integrations_are_always_unknown_here(self, monkeypatch) -> None:
        """Answering them approximately would duplicate the bindings resolution."""
        monkeypatch.setenv("PLATFORM_CAPABILITIES", "pipelines")
        assert request_env("t-1").integrations is None

    def test_carries_the_requesting_tenant(self) -> None:
        assert request_env("t-9").tenant_id == "t-9"


class TestUnknownVersusMissing:
    """The two must not produce the same refusal."""

    @staticmethod
    def _decide(entry: EntryState, **env_kwargs):
        from templates.domain.availability import RequestEnv

        return evaluate("import", entry, RequestEnv(tenant_id="t-1", **env_kwargs))

    def test_an_undeclared_deployment_says_unverifiable(self) -> None:
        decision = self._decide(EntryState(required_capabilities=frozenset({"pipelines"})))
        assert decision.outcome is Outcome.BLOCKED
        assert decision.gate == "required_capabilities"
        assert "cannot be verified" in decision.detail
        # Crucially NOT phrased as an absence the tenant could act on.
        assert "missing capabilities" not in decision.detail

    def test_a_declared_deployment_names_what_is_actually_missing(self) -> None:
        decision = self._decide(
            EntryState(required_capabilities=frozenset({"pipelines", "widgets"})),
            capabilities=frozenset({"pipelines"}),
        )
        assert decision.gate == "required_capabilities"
        assert decision.detail == "missing capabilities: widgets"

    def test_a_declared_deployment_that_satisfies_everything_allows(self) -> None:
        decision = self._decide(
            EntryState(required_capabilities=frozenset({"pipelines"})),
            capabilities=frozenset({"pipelines", "agents"}),
        )
        assert decision.outcome is Outcome.ALLOW

    def test_an_entry_requiring_nothing_is_unaffected_by_unknown_ness(self) -> None:
        """The order in the gate matters: no requirement passes before the lookup.

        Otherwise an undeclared deployment would flag every entry in the catalog,
        including the ones with no environment requirements at all.
        """
        assert self._decide(EntryState()).outcome is Outcome.ALLOW

    @pytest.mark.parametrize(
        ("field", "noun"),
        [("required_capabilities", "capabilities"), ("required_integrations", "integrations")],
    )
    def test_both_set_gates_behave_the_same_way(self, field, noun) -> None:
        decision = self._decide(EntryState(**{field: frozenset({"x"})}))
        assert decision.outcome is Outcome.BLOCKED
        assert f"deployment {noun} are not declared" in decision.detail
