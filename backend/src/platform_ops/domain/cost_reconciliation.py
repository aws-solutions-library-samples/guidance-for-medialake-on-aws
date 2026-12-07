"""Reconciling what we computed spend to be against what AWS actually billed.

Every other piece of the cost pipeline is self-consistent by construction: a rate
is fetched, multiplied by a quantity, quantised to twelve places, and stored. It
can be internally perfect and still be wrong about money — a rate table that went
stale, a region-keyed override that never matched, a retry that recorded a second
fact, a dimension nobody thought to price. Nothing inside the pipeline can detect
any of those, because the pipeline is the thing being wrong. Only an external
authority can, and for AWS spend the external authority is the bill.

So this module compares two totals for one closed period and decides whether the
difference is tolerable. It is pure: it performs no I/O, knows nothing about Cost
Explorer or Athena, and holds no pricing. Both totals arrive as ``Decimal``.

WHY A CLOSED WINDOW, NEVER "TODAY"
----------------------------------
AWS cost for an in-progress day is partial and keeps growing for hours after the
day ends. Comparing our facts against it would report drift that is really just
settlement lag, every single run, and the alarm would be ignored inside a week.
:func:`closed_window_ending` therefore reconciles a whole UTC day that finished at
least ``settlement_days`` ago. That lag is a config value, not a constant here,
because how long an account takes to settle is an account fact, not a code fact.

WHY DRIFT IS ASYMMETRIC UNDER ACCOUNT SCOPE
-------------------------------------------
The direction of the difference means different things depending on what the
billed figure covers, and conflating them is what makes a reconciler cry wolf.

When the billed total is scoped to Media Lake — via cost allocation tags — both
directions are real findings: computing more than was billed means we
double-counted or over-priced, computing less means facts are missing.

When it is not, the billed total is the whole account's spend on that service,
which may include workloads that have nothing to do with us. Then
``computed < billed`` is the expected, uninformative case: of course the account
spent more than we did. But ``computed > billed`` is still a hard defect, because
we cannot legitimately have consumed more of a service than the account was
billed for in total. :class:`ReconciliationScope` carries that distinction and
:meth:`Reconciliation.is_actionable` applies it, so an account-scoped deployment
alarms on the direction that is always a bug and stays quiet about the direction
that is always ambiguous.

WHY MISSING DATA IS NOT DRIFT
-----------------------------
A late CUR delivery, a Cost Explorer call that returns no rows, an Athena query
against a namespace with no partitions yet — each yields "no number", and the
tempting shortcut is to treat that as zero. Then the first run after a deploy
reports 100% drift and someone silences the alarm. Absence is modelled explicitly
as :attr:`ReconciliationStatus.BILLED_DATA_MISSING` /
:attr:`COMPUTED_DATA_MISSING`, which are surfaced, logged, and NOT counted as
drift. An input that did not arrive is an operational problem with a different
fix than a pricing error, and the two must not share an alarm.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

# Rendered in place of a ratio that has no meaning (a caller that needs a numeric
# placeholder for a UI cell or a CSV column). NOT returned by ``drift_ratio``,
# which returns None: division by zero has no answer, and -1 is a REAL
# measurement — computed 0 against a non-zero bill, which happens whenever every
# fact in the window was unpriced. Callers render "n/a" and read the status.
UNDEFINED_RATIO = Decimal(-1)


class ReconciliationScope(StrEnum):
    """What the billed total covers, which decides how to read the difference.

    ``TAGGED`` means the billed figure was filtered to Media Lake's own resources
    by cost allocation tag, so it is comparable in both directions. ``ACCOUNT``
    means it is the account's whole spend on the service and may include foreign
    workloads, so only over-computation is conclusive. See the module docstring.
    """

    TAGGED = "tagged"
    ACCOUNT = "account"


class ReconciliationStatus(StrEnum):
    """The verdict for one window.

    Absence has its own two statuses precisely so that it cannot be mistaken for
    a difference of zero or a difference of everything.
    """

    ALIGNED = "aligned"
    COMPUTED_EXCEEDS_BILLED = "computed_exceeds_billed"
    COMPUTED_BELOW_BILLED = "computed_below_billed"
    BILLED_DATA_MISSING = "billed_data_missing"
    COMPUTED_DATA_MISSING = "computed_data_missing"
    #: The two sides are denominated differently, so no comparison is meaningful.
    #: Its own status rather than an exception: the reconciler must still report,
    #: and rather than a drift figure that is really an FX artifact.
    CURRENCY_MISMATCH = "currency_mismatch"


@dataclass(frozen=True, slots=True)
class SpendWindow:
    """A half-open UTC day range ``[start, end)`` being reconciled.

    Half-open because a closed range invites the classic double-count of a
    boundary day when consecutive windows are stitched together.
    """

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise ValueError(f"window end {self.end} must be after start {self.start}")

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    def as_iso(self) -> tuple[str, str]:
        """``(start, end)`` as ISO dates — the form both AWS cost APIs take."""
        return self.start.isoformat(), self.end.isoformat()


def closed_window_ending(
    now: datetime, *, settlement_days: int, window_days: int = 1
) -> SpendWindow:
    """The most recent window of ``window_days`` ending on the day that settled.

    The last day INCLUDED is ``today - settlement_days``. With
    ``settlement_days=2`` and ``window_days=1`` at any time on the 10th, this is
    ``[08, 09)`` — the whole of the 8th, a day AWS has finished totalling.
    Reconciling the 9th or the 10th would compare our complete facts against a
    partial bill and manufacture drift.

    Args:
        now: Current time; must be timezone-aware so "which UTC day" is not a
            function of where the Lambda happens to run.
        settlement_days: Whole days to leave for AWS cost data to finalise. ``1``
            reconciles yesterday, ``2`` the day before, and so on.
        window_days: Length of the window to reconcile.

    Raises:
        ValueError: If ``now`` is naive, or either day count is not positive.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware; UTC day boundaries depend on it")
    if settlement_days < 1:
        raise ValueError("settlement_days must be at least 1; today's cost is never final")
    if window_days < 1:
        raise ValueError("window_days must be at least 1")
    today_utc = now.astimezone(UTC).date()
    # Exclusive end, so the last included day is today - settlement_days.
    end = today_utc - timedelta(days=settlement_days - 1)
    return SpendWindow(start=end - timedelta(days=window_days), end=end)


@dataclass(frozen=True, slots=True)
class Reconciliation:
    """One window's computed total, billed total, and the verdict between them.

    ``computed`` and ``billed`` are ``None`` when that side produced no data at
    all, which is deliberately distinct from ``Decimal(0)`` meaning "genuinely
    nothing was spent".

    Both sides carry their CURRENCY, and a mismatch short-circuits the comparison.
    Subtracting a EUR bill from a USD total produces a number, and that number
    would be published as drift and alarmed on — a pure FX artifact presented as
    an accounting discrepancy, and one that moves daily with the exchange rate
    while looking exactly like a real defect. Neither side is converted here: the
    reconciler is a read-only auditor, and inventing a rate would make its verdict
    depend on a rate nobody reviewed.
    """

    window: SpendWindow
    scope: ReconciliationScope
    service: str
    computed: Decimal | None
    billed: Decimal | None
    tolerance_ratio: Decimal
    computed_currency: str = "USD"
    billed_currency: str = "USD"

    def __post_init__(self) -> None:
        if self.tolerance_ratio < 0:
            raise ValueError("tolerance_ratio must not be negative")
        for name in ("computed", "billed"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} spend must not be negative, got {value}")

    @property
    def currencies_agree(self) -> bool:
        """Whether the two sides are denominated the same, compared case-blind."""
        return self.computed_currency.strip().upper() == self.billed_currency.strip().upper()

    @property
    def status(self) -> ReconciliationStatus:
        """The verdict. Missing inputs short-circuit before any comparison."""
        if self.computed is None:
            return ReconciliationStatus.COMPUTED_DATA_MISSING
        if self.billed is None:
            return ReconciliationStatus.BILLED_DATA_MISSING
        if not self.currencies_agree:
            # Before every arithmetic branch below, because each one of them
            # would otherwise return a confident verdict about two figures that
            # are not on the same scale.
            return ReconciliationStatus.CURRENCY_MISMATCH
        if self.billed == 0:
            # Nothing to divide by. Spend we recorded against a bill of zero is a
            # real finding; both sides at zero is a quiet, correctly idle window.
            if self.computed == 0:
                return ReconciliationStatus.ALIGNED
            return ReconciliationStatus.COMPUTED_EXCEEDS_BILLED
        if self.drift_ratio.copy_abs() <= self.tolerance_ratio:
            return ReconciliationStatus.ALIGNED
        if self.computed > self.billed:
            return ReconciliationStatus.COMPUTED_EXCEEDS_BILLED
        return ReconciliationStatus.COMPUTED_BELOW_BILLED

    @property
    def drift_absolute(self) -> Decimal | None:
        """``computed - billed``. Signed: positive means we computed more.

        ``None`` when the two sides are denominated differently: the subtraction
        would succeed and mean nothing.
        """
        if self.computed is None or self.billed is None or not self.currencies_agree:
            return None
        return self.computed - self.billed

    @property
    def drift_ratio(self) -> Decimal | None:
        """Signed drift as a fraction of the BILLED total.

        The bill is the denominator because it is the authority; dividing by our
        own figure would let an over-computation flatter itself.

        Returns ``None`` — not a sentinel — when the ratio has no meaning. It used
        to return :data:`UNDEFINED_RATIO` (``Decimal(-1)``), which COLLIDES with a
        real measurement: ``computed == 0`` against ``billed > 0`` is exactly
        ``-1``, and computed spend is legitimately zero whenever every fact in the
        window was unpriced. Both consumers then misread the worst possible drift
        as "no meaning" — the log wrote ``drift_ratio: None`` and the handler
        skipped the ``CostDriftRatio`` datapoint, so the 100%-under case was
        invisible to the graph and to any ratio alarm.
        """
        if (
            self.computed is None
            or self.billed is None
            or self.billed == 0
            or not self.currencies_agree
        ):
            return None
        return (self.computed - self.billed) / self.billed

    @property
    def is_actionable(self) -> bool:
        """Whether this should wake someone up.

        Under ``ACCOUNT`` scope, ``COMPUTED_BELOW_BILLED`` is suppressed: the
        billed total includes workloads that are not ours, so spending less than
        the account did carries no information. Over-computing is actionable under
        every scope — we cannot have used more than the account was billed for.

        Missing data is deliberately NOT actionable here. It is a real problem and
        it is reported, but it belongs to a different alarm with a different
        remedy than a pricing defect, and folding it in here is what trains people
        to ignore drift alerts.
        """
        status = self.status
        if status is ReconciliationStatus.COMPUTED_EXCEEDS_BILLED:
            return True
        if status is ReconciliationStatus.COMPUTED_BELOW_BILLED:
            return self.scope is ReconciliationScope.TAGGED
        return False

    def to_metric_dimensions(self) -> dict[str, str]:
        """Dimensions for the emitted drift metric.

        Scope is a dimension because the same numeric drift means different things
        under each, so a graph that mixed them would be unreadable.
        """
        return {"Service": self.service, "Scope": self.scope.value}

    def to_log_fields(self) -> dict[str, object]:
        """Flat, JSON-safe summary. Amounts are strings — never floats, since the
        whole point of this module is that money survived the round trip."""
        drift = self.drift_absolute
        ratio = self.drift_ratio
        start, end = self.window.as_iso()
        return {
            "window_start": start,
            "window_end": end,
            "service": self.service,
            "scope": self.scope.value,
            "status": self.status.value,
            "computed": None if self.computed is None else format(self.computed, "f"),
            "billed": None if self.billed is None else format(self.billed, "f"),
            # Both currencies always, not only on mismatch: an amount without its
            # unit is what let the two sides be compared at all, and a reader
            # diagnosing a CURRENCY_MISMATCH needs to see which side is which.
            "computed_currency": self.computed_currency,
            "billed_currency": self.billed_currency,
            "drift_absolute": None if drift is None else format(drift, "f"),
            "drift_ratio": None if ratio is None else format(ratio, "f"),
            "tolerance_ratio": format(self.tolerance_ratio, "f"),
            "actionable": self.is_actionable,
        }
