"""Pre-flight spend check — the brake that domain-owned accounting removes.

WHY THIS EXISTS
---------------
When a caller invokes a model through ``POST /v1/models/invoke``, the Models
service can refuse: it sees the request before the spend happens and can enforce
a model allow-list or a tenant budget. When a caller invokes the provider
directly and reports its own cost afterwards — which is what domain-owned cost
facts allow — nothing is positioned to refuse. Precise accounting with no brakes
is a worse failure than imprecise accounting with a cap, because the first one
lets a runaway loop bill a tenant unboundedly and only tells you afterwards.

So a caller that prices its own spend MUST consult this first.

WHAT THIS IS NOT
----------------
This is application-level enforcement, which means a caller that never calls it
is never stopped. That is a real limitation and the reason to prefer AgentCore
Policy (Cedar) where it fits: policy evaluated outside the application cannot be
bypassed by forgetting to check. Treat this as the portable fallback for callers
that have no policy engine in front of them, and pair it with a review rule that
every direct-provider call site consults it.

FAIL MODE IS A DECISION, NOT AN ACCIDENT
----------------------------------------
If the budget lookup itself fails, there is no safe universal default: failing
open lets spend continue unmetered, failing closed can take down a customer-facing
feature because a budget table was briefly unavailable. So ``on_error`` is
required at construction. Making the caller state it is the point — an implicit
default here is how "we thought it was capped" happens.

Usage:
    guard = BudgetGuard(read_budget=repo.get_tenant_budget, on_error=BudgetDecision.ALLOW)
    decision = guard.check(tenant_id=tenant_id, dimension=CostDimension.MODEL_TOKENS)
    if decision is BudgetDecision.DENY:
        raise BudgetExceededError(...)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from shared_utilities.cost import CostDimension, to_decimal

__all__ = [
    "BudgetDecision",
    "BudgetExceededError",
    "BudgetGuard",
    "BudgetState",
]


class BudgetDecision(StrEnum):
    """What the caller should do.

    ``WARN`` exists because a hard cap is often politically impossible to turn on
    first: teams need a period of observing what WOULD have been denied before
    they trust it. Without a warn state, budgets stay off.
    """

    ALLOW = "ALLOW"
    WARN = "WARN"
    DENY = "DENY"


class BudgetExceededError(RuntimeError):
    """Raised by callers that choose to hard-stop on ``DENY``.

    Deliberately not raised by the guard itself: whether exceeding a budget is
    fatal is a product decision belonging to the call site, not to middleware.
    """


@dataclass(frozen=True, slots=True)
class BudgetState:
    """A tenant's cap and consumption for the current period.

    Args:
        limit: Cap in the period, or ``None`` for no cap. ``None`` and ``0`` are
            different: no cap versus a cap of nothing.
        spent: Consumption so far in the period.
        warn_at_fraction: Fraction of ``limit`` at which to warn.
        currency: Informational; comparisons assume both sides share it.
    """

    limit: Decimal | None
    spent: Decimal
    warn_at_fraction: Decimal = Decimal("0.8")
    currency: str = "USD"

    def __post_init__(self) -> None:
        object.__setattr__(self, "limit", None if self.limit is None else to_decimal(self.limit))
        object.__setattr__(self, "spent", to_decimal(self.spent))
        object.__setattr__(self, "warn_at_fraction", to_decimal(self.warn_at_fraction))
        if self.spent < 0:
            raise ValueError("spent must be non-negative")
        if self.limit is not None and self.limit < 0:
            raise ValueError("limit must be non-negative or None")
        if not (Decimal(0) <= self.warn_at_fraction <= Decimal(1)):
            raise ValueError("warn_at_fraction must be between 0 and 1")

    @property
    def remaining(self) -> Decimal | None:
        if self.limit is None:
            return None
        return max(Decimal(0), self.limit - self.spent)

    def decide(self, projected: Decimal = Decimal(0)) -> BudgetDecision:
        """Decide for a projected additional spend.

        ``projected`` lets a caller that can estimate the next call's cost be
        stopped BEFORE crossing the cap rather than just after. Callers that
        cannot estimate pass zero and get a decision on current spend.

        Raises:
            ValueError: If ``projected`` is negative. A negative projection LOWERS
                the total and can turn a DENY into an ALLOW — it removes the cap
                for that call, silently. ``spent`` and ``limit`` are already
                rejected when negative; the same rule belongs on the projection,
                and it is enforced here rather than in ``BudgetGuard.check`` so a
                direct ``BudgetState.decide()`` caller cannot bypass it.
        """
        if projected < 0:
            raise ValueError("projected must be non-negative")
        if self.limit is None:
            return BudgetDecision.ALLOW
        total = self.spent + projected
        if total >= self.limit:
            return BudgetDecision.DENY
        if self.limit > 0 and total >= self.limit * self.warn_at_fraction:
            return BudgetDecision.WARN
        return BudgetDecision.ALLOW


class BudgetGuard:
    """Consults tenant budget state before spend happens.

    Args:
        read_budget: ``(tenant_id, dimension) -> BudgetState | None``. Owned by
            whichever domain holds budget configuration; ``None`` means no budget
            is configured, which is ``ALLOW``.
        on_error: Decision to return when ``read_budget`` raises. Required —
            there is no safe universal default, and an implicit one is how a
            budget silently stops applying.
        on_error_callback: Optional ``(exception) -> None`` for logging and
            metrics. A budget lookup that keeps failing must be visible, because
            in fail-open mode it means the cap is not being applied.
    """

    def __init__(
        self,
        *,
        read_budget: Callable[[str, CostDimension | None], BudgetState | None],
        on_error: BudgetDecision,
        on_error_callback: Callable[[Exception], None] | None = None,
    ) -> None:
        if not isinstance(on_error, BudgetDecision):
            raise TypeError("on_error must be an explicit BudgetDecision")
        self._read_budget = read_budget
        self._on_error = on_error
        self._on_error_callback = on_error_callback

    def check(
        self,
        *,
        tenant_id: str,
        dimension: CostDimension | None = None,
        projected: Any = 0,
    ) -> BudgetDecision:
        """Decide whether ``tenant_id`` may incur ``projected`` more spend.

        Raises:
            ValueError: If ``projected`` is negative (see ``BudgetState.decide``).
                Validated before the budget lookup so a malformed projection fails
                the same way whether or not a budget is configured — otherwise the
                no-budget path would quietly accept it.
        """
        if not tenant_id:
            # No tenant means no budget can be applied and the resulting fact
            # could not be attributed anyway. Refuse rather than guess.
            return BudgetDecision.DENY
        projected_amount = to_decimal(projected)
        if projected_amount < 0:
            raise ValueError("projected must be non-negative")
        try:
            state = self._read_budget(tenant_id, dimension)
        except Exception as exc:
            if self._on_error_callback is not None:
                self._on_error_callback(exc)
            return self._on_error
        if state is None:
            return BudgetDecision.ALLOW
        return state.decide(projected_amount)
