"""Tests for the operator diagnostics gate.

The flag widens what a response discloses, so the tests care mostly about it being OFF —
including for every value someone might plausibly set expecting it to mean yes.
"""

from __future__ import annotations

import pytest
from infra.diagnostics import CHANNEL_RANKS_ENV, channel_ranks_enabled


class TestChannelRanksGate:
    def test_it_is_off_when_unset(self, monkeypatch):
        """The default must be off: an operator who has never heard of this flag must
        not be disclosing retrieval depth.

        Clears the variable rather than assuming the ambient environment does not set it —
        otherwise a shell or CI runner that exports it turns the one test named for the
        unset case into a test of whatever happened to be set.
        """
        monkeypatch.delenv(CHANNEL_RANKS_ENV, raising=False)
        assert channel_ranks_enabled() is False

    def test_only_the_exact_lowercase_true_enables_it(self, monkeypatch):
        monkeypatch.setenv(CHANNEL_RANKS_ENV, "true")
        assert channel_ranks_enabled() is True

    @pytest.mark.parametrize(
        "value",
        ["1", "yes", "on", "True", "TRUE", " true", "true ", "enabled", "", "false", "0"],
    )
    def test_every_other_spelling_is_off(self, monkeypatch, value):
        """A permissive parse is the wrong trade for a disclosure flag.

        Accepting "1" or "yes" means a value copied from a different convention, or set
        carelessly, turns disclosure on without anyone deciding to. Requiring one
        spelling makes the enabled state something someone typed on purpose.
        """
        monkeypatch.setenv(CHANNEL_RANKS_ENV, value)
        assert channel_ranks_enabled() is False

    def test_it_is_read_per_call_not_cached(self, monkeypatch):
        """So flipping it is a configuration change, not a cold start."""
        # Same precondition as above: the OFF half of this test is only meaningful if the
        # variable is genuinely absent when it runs.
        monkeypatch.delenv(CHANNEL_RANKS_ENV, raising=False)
        assert channel_ranks_enabled() is False
        monkeypatch.setenv(CHANNEL_RANKS_ENV, "true")
        assert channel_ranks_enabled() is True
        monkeypatch.delenv(CHANNEL_RANKS_ENV)
        assert channel_ranks_enabled() is False


class TestTheRouterBudgetIsConfigurable:
    """The knob a real deployment proved was needed.

    The budget had been a module constant justified by a 1.5 s generation measurement
    taken on an Apple Silicon dev machine. On a warm, provisioned arm64 Lambda at 2 vCPU
    the same generation takes 3.4–6.5 s, so the original 2500 ms budget abandoned every
    single call: the deployment fused with profile weights on every query and reported it
    only in a log line. Hardware-dependent tuning cannot live in a constant, and the
    default has to be one under which enabling the feature actually enables it.
    """

    @staticmethod
    def _reload():
        """Re-import the gateway so the import-time budget is recomputed."""
        import importlib

        from infra import intent_router_gateway

        return importlib.reload(intent_router_gateway)

    def test_the_default_is_unchanged_when_unset(self, monkeypatch):
        from infra import intent_router_gateway as g

        monkeypatch.delenv(g.ROUTER_BUDGET_MS_ENV, raising=False)
        reloaded = self._reload()
        assert reloaded.ROUTER_BUDGET_MS == reloaded.DEFAULT_ROUTER_BUDGET_MS == 8000

    def test_a_valid_override_is_applied(self, monkeypatch):
        from infra import intent_router_gateway as g

        monkeypatch.setenv(g.ROUTER_BUDGET_MS_ENV, "9000")
        assert self._reload().ROUTER_BUDGET_MS == 9000

    def test_the_socket_timeout_follows_the_budget(self, monkeypatch):
        """Otherwise the number reported is not the number applied.

        The boto client is built once from the budget, which is the whole reason this is
        read at import rather than per call.
        """
        from infra import intent_router_gateway as g

        monkeypatch.setenv(g.ROUTER_BUDGET_MS_ENV, "7000")
        reloaded = self._reload()
        assert reloaded._BOTO_CONFIG.read_timeout == pytest.approx(7.0)

    @pytest.mark.parametrize("bad", ["", "   ", "abc", "2.5", "9000ms"])
    def test_an_unusable_value_falls_back_to_the_default(self, monkeypatch, bad):
        from infra import intent_router_gateway as g

        monkeypatch.setenv(g.ROUTER_BUDGET_MS_ENV, bad)
        assert self._reload().ROUTER_BUDGET_MS == 8000

    @pytest.mark.parametrize("bad", ["0", "-1", "-9000"])
    def test_a_non_positive_value_is_refused(self, monkeypatch, bad):
        """Zero would time out instantly — indistinguishable from the router being off,
        but costing an invocation to discover. Not a setting anyone can have meant."""
        from infra import intent_router_gateway as g

        monkeypatch.setenv(g.ROUTER_BUDGET_MS_ENV, bad)
        assert self._reload().ROUTER_BUDGET_MS == 8000

    def teardown_method(self):
        """Restore the module to its unset-env state for every later test in the process."""
        import importlib
        import os

        from infra import intent_router_gateway as g

        os.environ.pop(g.ROUTER_BUDGET_MS_ENV, None)
        importlib.reload(g)
