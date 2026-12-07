"""Tests for the pre-flight budget check.

The properties that matter: no cap and a zero cap are different, the fail mode is
whatever the caller declared (never an accident), and a projected spend can stop
a call BEFORE it crosses the cap rather than after.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from shared_utilities.budget_guard import (
    BudgetDecision,
    BudgetGuard,
    BudgetState,
)
from shared_utilities.cost import CostDimension


class TestBudgetState:
    def test_no_limit_always_allows(self) -> None:
        assert BudgetState(limit=None, spent="9999").decide() is BudgetDecision.ALLOW

    def test_a_zero_limit_denies_everything(self) -> None:
        """None and 0 are different: no cap versus a cap of nothing."""
        assert BudgetState(limit=0, spent=0).decide() is BudgetDecision.DENY

    def test_under_budget_allows(self) -> None:
        assert BudgetState(limit=100, spent=10).decide() is BudgetDecision.ALLOW

    def test_warns_at_the_threshold(self) -> None:
        assert BudgetState(limit=100, spent=80).decide() is BudgetDecision.WARN

    def test_denies_at_the_limit(self) -> None:
        assert BudgetState(limit=100, spent=100).decide() is BudgetDecision.DENY

    def test_denies_over_the_limit(self) -> None:
        assert BudgetState(limit=100, spent=150).decide() is BudgetDecision.DENY

    def test_projected_spend_stops_the_call_before_it_crosses(self) -> None:
        """The difference between preventing an overrun and reporting one."""
        state = BudgetState(limit=100, spent=95)
        assert state.decide() is BudgetDecision.WARN
        assert state.decide(Decimal(10)) is BudgetDecision.DENY

    def test_remaining(self) -> None:
        assert BudgetState(limit=100, spent=30).remaining == Decimal(70)
        assert BudgetState(limit=100, spent=150).remaining == Decimal(0)
        assert BudgetState(limit=None, spent=1).remaining is None

    def test_amounts_are_exact(self) -> None:
        assert BudgetState(limit="0.3", spent="0.1").remaining == Decimal("0.2")

    def test_custom_warn_threshold(self) -> None:
        state = BudgetState(limit=100, spent=50, warn_at_fraction="0.5")
        assert state.decide() is BudgetDecision.WARN

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"limit": 10, "spent": -1}, "spent must be non-negative"),
            ({"limit": -1, "spent": 0}, "limit must be non-negative"),
            ({"limit": 10, "spent": 0, "warn_at_fraction": "1.5"}, "warn_at_fraction"),
        ],
    )
    def test_invalid_state_is_rejected(self, kwargs, message) -> None:
        with pytest.raises(ValueError, match=message):
            BudgetState(**kwargs)

    def test_a_negative_projection_is_rejected_rather_than_lowering_the_total(self) -> None:
        """It would remove the cap for that call, silently.

        ``spent`` and ``limit`` are already rejected when negative, but ``decide``
        added ``projected`` to ``spent`` with no sign check — so a caller computing
        a signed delta, a refund, or a subtraction bug could turn a DENY into an
        ALLOW. Enforced on the state rather than only in ``BudgetGuard.check`` so a
        direct caller cannot bypass it.
        """
        state = BudgetState(limit=100, spent=150)
        assert state.decide() is BudgetDecision.DENY
        with pytest.raises(ValueError, match="projected must be non-negative"):
            state.decide(Decimal(-100))

    def test_zero_is_still_a_valid_projection(self) -> None:
        assert BudgetState(limit=100, spent=10).decide(Decimal(0)) is BudgetDecision.ALLOW


class TestGuard:
    def test_no_budget_configured_allows(self) -> None:
        guard = BudgetGuard(read_budget=lambda *_: None, on_error=BudgetDecision.DENY)
        assert guard.check(tenant_id="t-1") is BudgetDecision.ALLOW

    def test_over_budget_denies(self) -> None:
        guard = BudgetGuard(
            read_budget=lambda *_: BudgetState(limit=10, spent=10),
            on_error=BudgetDecision.ALLOW,
        )
        assert guard.check(tenant_id="t-1") is BudgetDecision.DENY

    def test_dimension_reaches_the_reader(self) -> None:
        """So a tenant can cap model spend separately from infrastructure spend."""
        seen: list = []

        def read(tenant_id, dimension):
            seen.append((tenant_id, dimension))
            return None

        BudgetGuard(read_budget=read, on_error=BudgetDecision.ALLOW).check(
            tenant_id="t-1", dimension=CostDimension.MODEL_TOKENS
        )
        assert seen == [("t-1", CostDimension.MODEL_TOKENS)]

    def test_missing_tenant_denies(self) -> None:
        """No tenant means no budget can apply and the fact could not be
        attributed anyway. Refuse rather than guess."""
        guard = BudgetGuard(read_budget=lambda *_: None, on_error=BudgetDecision.ALLOW)
        assert guard.check(tenant_id="") is BudgetDecision.DENY

    def test_a_negative_projection_is_rejected_even_with_no_budget(self) -> None:
        """Validated before the lookup, so a malformed projection fails the same
        way whether or not a budget is configured — otherwise the no-budget path
        would quietly accept it and the bug would only appear once someone set a
        cap."""
        guard = BudgetGuard(read_budget=lambda *_: None, on_error=BudgetDecision.ALLOW)
        with pytest.raises(ValueError, match="projected must be non-negative"):
            guard.check(tenant_id="t-1", projected="-5")


class TestFailModeIsDeclaredNotAccidental:
    def _raising_guard(self, on_error, callback=None) -> BudgetGuard:
        def read(_tenant, _dimension):
            raise RuntimeError("budget table unavailable")

        return BudgetGuard(read_budget=read, on_error=on_error, on_error_callback=callback)

    def test_fail_open_returns_allow(self) -> None:
        assert self._raising_guard(BudgetDecision.ALLOW).check(tenant_id="t-1") is (
            BudgetDecision.ALLOW
        )

    def test_fail_closed_returns_deny(self) -> None:
        assert self._raising_guard(BudgetDecision.DENY).check(tenant_id="t-1") is (
            BudgetDecision.DENY
        )

    def test_the_failure_is_reported(self) -> None:
        """In fail-open mode a persistent lookup failure means the cap is silently
        not being applied, so it has to be visible."""
        seen: list[str] = []
        self._raising_guard(BudgetDecision.ALLOW, callback=lambda exc: seen.append(str(exc))).check(
            tenant_id="t-1"
        )
        assert seen == ["budget table unavailable"]

    def test_on_error_is_required(self) -> None:
        """An implicit default is how "we thought it was capped" happens."""
        with pytest.raises(TypeError):
            BudgetGuard(read_budget=lambda *_: None)  # type: ignore[call-arg]

    def test_on_error_must_be_a_decision(self) -> None:
        with pytest.raises(TypeError, match="must be an explicit BudgetDecision"):
            BudgetGuard(read_budget=lambda *_: None, on_error="allow")  # type: ignore[arg-type]


class TestGuardDoesNotDecidePolicy:
    def test_deny_does_not_raise(self) -> None:
        """Whether exceeding a budget is fatal belongs to the call site, not to
        middleware — a background sweep may want to continue where an interactive
        turn should stop."""
        guard = BudgetGuard(
            read_budget=lambda *_: BudgetState(limit=1, spent=5),
            on_error=BudgetDecision.DENY,
        )
        assert guard.check(tenant_id="t-1") is BudgetDecision.DENY
