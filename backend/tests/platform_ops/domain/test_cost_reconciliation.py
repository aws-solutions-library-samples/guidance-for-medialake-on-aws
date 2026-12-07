"""Tests for the pure cost-reconciliation verdict logic.

The interesting cases here are all the ones where a naive implementation gives a
plausible-looking wrong answer: absence read as zero, a zero bill divided into, an
account-scoped shortfall alarming every night, and a settlement window that
includes a day AWS has not finished totalling.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from domain.cost_reconciliation import (
    UNDEFINED_RATIO,
    Reconciliation,
    ReconciliationScope,
    ReconciliationStatus,
    SpendWindow,
    closed_window_ending,
)

TOLERANCE = Decimal("0.05")


def make(
    computed: str | None,
    billed: str | None,
    *,
    scope: ReconciliationScope = ReconciliationScope.TAGGED,
    tolerance: Decimal = TOLERANCE,
    computed_currency: str = "USD",
    billed_currency: str = "USD",
) -> Reconciliation:
    return Reconciliation(
        window=SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9)),
        scope=scope,
        service="AmazonBedrock",
        computed=None if computed is None else Decimal(computed),
        billed=None if billed is None else Decimal(billed),
        tolerance_ratio=tolerance,
        computed_currency=computed_currency,
        billed_currency=billed_currency,
    )


class TestCurrenciesMustAgreeBeforeAnyComparison:
    """Subtracting a EUR bill from a USD total produces a number, and that number
    would be published as drift and alarmed on — an FX artifact presented as an
    accounting discrepancy, moving daily with the exchange rate while looking
    exactly like a real defect."""

    def test_a_mismatch_is_its_own_status(self) -> None:
        result = make("100.00", "100.00", billed_currency="EUR")
        assert result.status is ReconciliationStatus.CURRENCY_MISMATCH

    def test_a_mismatch_publishes_no_drift(self) -> None:
        result = make("100.00", "50.00", billed_currency="EUR")
        assert result.drift_absolute is None
        assert result.drift_ratio is None

    def test_a_mismatch_is_not_actionable_drift(self) -> None:
        # It is a real problem and it is reported, but as an unusable INPUT rather
        # than as a pricing defect — a different alarm with a different remedy.
        assert make("100.00", "50.00", billed_currency="EUR").is_actionable is False

    def test_the_comparison_still_happens_when_they_agree(self) -> None:
        assert make("100.00", "100.00").status is ReconciliationStatus.ALIGNED

    def test_currency_is_compared_case_and_space_blind(self) -> None:
        # Cost Explorer's Unit is free text; " usd " is the same currency.
        assert make("100.00", "100.00", billed_currency=" usd ").status is (
            ReconciliationStatus.ALIGNED
        )

    def test_missing_data_still_outranks_a_mismatch(self) -> None:
        # Absence is reported as absence: there is nothing to compare, so the
        # currencies are irrelevant.
        assert make(None, "50.00", billed_currency="EUR").status is (
            ReconciliationStatus.COMPUTED_DATA_MISSING
        )

    def test_both_currencies_are_logged(self) -> None:
        fields = make("100.00", "50.00", billed_currency="EUR").to_log_fields()
        assert fields["computed_currency"] == "USD"
        assert fields["billed_currency"] == "EUR"
        assert fields["status"] == "currency_mismatch"


class TestSpendWindow:
    def test_a_single_day_window_is_one_day_long(self) -> None:
        window = SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9))
        assert window.days == 1

    def test_iso_form_is_what_the_cost_apis_take(self) -> None:
        window = SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9))
        assert window.as_iso() == ("2026-08-08", "2026-08-09")

    def test_an_empty_window_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be after start"):
            SpendWindow(start=date(2026, 8, 9), end=date(2026, 8, 9))

    def test_a_backwards_window_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be after start"):
            SpendWindow(start=date(2026, 8, 10), end=date(2026, 8, 9))

    def test_consecutive_windows_do_not_share_a_day(self) -> None:
        # Half-open ranges are the reason stitching windows cannot double-count.
        first = SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9))
        second = SpendWindow(start=first.end, end=date(2026, 8, 10))
        assert first.end == second.start
        assert first.days + second.days == 2


class TestClosedWindowEnding:
    def test_it_skips_the_settlement_lag(self) -> None:
        now = datetime(2026, 8, 10, 3, 0, tzinfo=UTC)
        window = closed_window_ending(now, settlement_days=2)
        assert window.as_iso() == ("2026-08-08", "2026-08-09")

    def test_the_window_never_includes_today(self) -> None:
        now = datetime(2026, 8, 10, 23, 59, tzinfo=UTC)
        window = closed_window_ending(now, settlement_days=1)
        assert window.end <= now.date()

    def test_a_multi_day_window_still_ends_at_the_lag(self) -> None:
        now = datetime(2026, 8, 10, 3, 0, tzinfo=UTC)
        window = closed_window_ending(now, settlement_days=2, window_days=7)
        assert window.as_iso() == ("2026-08-02", "2026-08-09")
        assert window.days == 7

    def test_a_settlement_of_one_reconciles_yesterday(self) -> None:
        now = datetime(2026, 8, 10, 3, 0, tzinfo=UTC)
        assert closed_window_ending(now, settlement_days=1).as_iso() == (
            "2026-08-09",
            "2026-08-10",
        )

    def test_the_utc_day_is_used_not_the_local_one(self) -> None:
        # 22:00 on the 9th in UTC-10 is already the 10th in UTC. Running the same
        # schedule from two regions must reconcile the same day.
        local = datetime(2026, 8, 9, 22, 0, tzinfo=timezone(timedelta(hours=-10)))
        assert closed_window_ending(local, settlement_days=2).as_iso() == (
            "2026-08-08",
            "2026-08-09",
        )

    def test_a_naive_now_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            closed_window_ending(datetime(2026, 8, 10, 3, 0), settlement_days=2)

    def test_zero_settlement_days_is_rejected(self) -> None:
        # Reconciling today would compare complete facts to a partial bill.
        with pytest.raises(ValueError, match="never final"):
            closed_window_ending(datetime.now(UTC), settlement_days=0)

    def test_zero_window_days_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="window_days"):
            closed_window_ending(datetime.now(UTC), settlement_days=2, window_days=0)


class TestAlignedAndDrifting:
    def test_identical_totals_are_aligned(self) -> None:
        assert make("10.00", "10.00").status is ReconciliationStatus.ALIGNED

    def test_drift_inside_tolerance_is_aligned(self) -> None:
        # 4% of 10.00, tolerance 5%.
        assert make("10.40", "10.00").status is ReconciliationStatus.ALIGNED

    def test_a_shortfall_inside_tolerance_is_also_aligned(self) -> None:
        assert make("9.60", "10.00").status is ReconciliationStatus.ALIGNED

    def test_tolerance_is_inclusive_at_the_boundary(self) -> None:
        # Exactly 5% must not flap between runs on a floating boundary.
        assert make("10.50", "10.00").status is ReconciliationStatus.ALIGNED

    def test_over_computation_beyond_tolerance(self) -> None:
        assert make("12.00", "10.00").status is ReconciliationStatus.COMPUTED_EXCEEDS_BILLED

    def test_under_computation_beyond_tolerance(self) -> None:
        assert make("8.00", "10.00").status is ReconciliationStatus.COMPUTED_BELOW_BILLED

    def test_drift_is_signed_and_absolute_amounts_are_exact(self) -> None:
        result = make("12.34", "10.00")
        assert result.drift_absolute == Decimal("2.34")
        assert result.drift_ratio == Decimal("0.234")

    def test_a_shortfall_drifts_negative(self) -> None:
        assert make("8.00", "10.00").drift_absolute == Decimal("-2.00")
        assert make("8.00", "10.00").drift_ratio == Decimal("-0.2")

    def test_the_denominator_is_the_bill_not_our_own_figure(self) -> None:
        # Dividing by computed would report 50% here and flatter the overrun.
        assert make("20.00", "10.00").drift_ratio == Decimal("1")

    def test_no_rounding_is_introduced(self) -> None:
        result = make("0.000000000003", "0.000000000001")
        assert result.drift_absolute == Decimal("0.000000000002")


class TestMissingDataIsNotDrift:
    def test_a_missing_bill_is_its_own_status(self) -> None:
        assert make("10.00", None).status is ReconciliationStatus.BILLED_DATA_MISSING

    def test_missing_computed_facts_are_their_own_status(self) -> None:
        assert make(None, "10.00").status is ReconciliationStatus.COMPUTED_DATA_MISSING

    def test_missing_computed_wins_when_both_are_absent(self) -> None:
        # Our own side is the one we can actually fix, so report it first.
        assert make(None, None).status is ReconciliationStatus.COMPUTED_DATA_MISSING

    def test_absence_is_not_reported_as_a_ratio(self) -> None:
        assert make("10.00", None).drift_ratio is None
        assert make(None, "10.00").drift_ratio is None

    def test_absence_yields_no_absolute_drift(self) -> None:
        assert make("10.00", None).drift_absolute is None
        assert make(None, "10.00").drift_absolute is None

    def test_missing_data_does_not_page_anyone(self) -> None:
        # A late CUR delivery has a different fix than a pricing defect. Folding
        # them into one alarm is how drift alerts get muted.
        assert make("10.00", None).is_actionable is False
        assert make(None, "10.00").is_actionable is False

    def test_a_missing_bill_is_distinguishable_from_a_zero_bill(self) -> None:
        assert make("10.00", None).status is not make("10.00", "0").status


class TestZeroComputedIsAMeasurement:
    """The sentinel collision.

    ``drift_ratio`` used to return ``Decimal(-1)`` to mean "no meaning", and
    ``computed == 0`` against a non-zero bill is a real ratio of exactly ``-1``.
    Computed spend IS legitimately zero whenever every fact in the window was
    unpriced (``computed_spend`` returns ``Decimal(0)``), so the worst possible
    drift — 100% under — was read as undefined by both consumers: the log wrote
    ``drift_ratio: None`` and the handler skipped the metric datapoint entirely.
    """

    def test_computing_nothing_against_a_real_bill_has_a_ratio(self) -> None:
        assert make("0", "10.00").drift_ratio == Decimal(-1)

    def test_it_is_not_confused_with_an_undefined_ratio(self) -> None:
        assert make("0", "10.00").drift_ratio is not None
        # ...unlike the cases that genuinely have no ratio.
        assert make("10.00", None).drift_ratio is None
        assert make("0.50", "0").drift_ratio is None

    def test_the_worst_case_still_reaches_the_log(self) -> None:
        fields = make("0", "10.00").to_log_fields()
        assert fields["drift_ratio"] == "-1"

    def test_the_legacy_sentinel_is_no_longer_a_return_value(self) -> None:
        """Kept as a renderer's placeholder, never produced by the property."""
        for computed, billed in (("10.00", None), (None, "10.00"), ("0.50", "0")):
            assert make(computed, billed).drift_ratio != UNDEFINED_RATIO

    def test_computing_nothing_is_actionable_under_tagged_scope(self) -> None:
        result = make("0", "10.00", scope=ReconciliationScope.TAGGED)
        assert result.status is ReconciliationStatus.COMPUTED_BELOW_BILLED
        assert result.is_actionable is True


class TestZeroBill:
    def test_both_sides_idle_is_aligned(self) -> None:
        assert make("0", "0").status is ReconciliationStatus.ALIGNED

    def test_spend_against_a_zero_bill_is_an_overrun(self) -> None:
        assert make("0.50", "0").status is ReconciliationStatus.COMPUTED_EXCEEDS_BILLED

    def test_a_zero_bill_never_divides(self) -> None:
        assert make("0.50", "0").drift_ratio is None

    def test_the_absolute_drift_survives_a_zero_bill(self) -> None:
        # The ratio is undefined but the amount is still exactly known.
        assert make("0.50", "0").drift_absolute == Decimal("0.50")

    def test_spend_against_a_zero_bill_is_actionable(self) -> None:
        assert make("0.50", "0").is_actionable is True


class TestScopeAsymmetry:
    def test_account_scope_suppresses_a_shortfall(self) -> None:
        # The account legitimately spent more than us: other workloads share it.
        result = make("8.00", "10.00", scope=ReconciliationScope.ACCOUNT)
        assert result.status is ReconciliationStatus.COMPUTED_BELOW_BILLED
        assert result.is_actionable is False

    def test_account_scope_still_alarms_on_over_computation(self) -> None:
        # We cannot have consumed more than the whole account was billed for.
        result = make("12.00", "10.00", scope=ReconciliationScope.ACCOUNT)
        assert result.is_actionable is True

    def test_tagged_scope_alarms_in_both_directions(self) -> None:
        assert make("8.00", "10.00", scope=ReconciliationScope.TAGGED).is_actionable is True
        assert make("12.00", "10.00", scope=ReconciliationScope.TAGGED).is_actionable is True

    def test_aligned_is_never_actionable_under_either_scope(self) -> None:
        for scope in ReconciliationScope:
            assert make("10.00", "10.00", scope=scope).is_actionable is False

    def test_the_status_is_the_same_regardless_of_scope(self) -> None:
        # Scope changes whether we act, not what is true.
        for scope in ReconciliationScope:
            assert make("8.00", "10.00", scope=scope).status is (
                ReconciliationStatus.COMPUTED_BELOW_BILLED
            )


class TestTolerance:
    def test_a_zero_tolerance_alarms_on_any_difference(self) -> None:
        result = make("10.000000000001", "10.00", tolerance=Decimal(0))
        assert result.status is ReconciliationStatus.COMPUTED_EXCEEDS_BILLED

    def test_a_wide_tolerance_absorbs_a_large_drift(self) -> None:
        assert make("15.00", "10.00", tolerance=Decimal("0.5")).status is (
            ReconciliationStatus.ALIGNED
        )

    def test_a_negative_tolerance_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="tolerance_ratio"):
            make("10.00", "10.00", tolerance=Decimal("-0.1"))

    def test_negative_spend_is_rejected(self) -> None:
        # A credit or refund is not something this comparison can interpret.
        with pytest.raises(ValueError, match="must not be negative"):
            make("-1.00", "10.00")
        with pytest.raises(ValueError, match="must not be negative"):
            make("10.00", "-1.00")


class TestReporting:
    def test_metric_dimensions_carry_service_and_scope(self) -> None:
        assert make("10.00", "10.00").to_metric_dimensions() == {
            "Service": "AmazonBedrock",
            "Scope": "tagged",
        }

    def test_log_fields_render_money_as_strings(self) -> None:
        fields = make("12.34", "10.00").to_log_fields()
        assert fields["computed"] == "12.34"
        assert fields["billed"] == "10.00"
        assert fields["drift_absolute"] == "2.34"
        assert not any(isinstance(value, float) for value in fields.values())

    def test_log_fields_report_the_window_and_verdict(self) -> None:
        fields = make("12.34", "10.00").to_log_fields()
        assert fields["window_start"] == "2026-08-08"
        assert fields["window_end"] == "2026-08-09"
        assert fields["status"] == "computed_exceeds_billed"
        assert fields["actionable"] is True

    def test_log_fields_show_an_undefined_ratio_as_null(self) -> None:
        # Emitting -1 into a dashboard would render as a real -100% drift.
        assert make("10.00", None).to_log_fields()["drift_ratio"] is None

    def test_log_fields_keep_absent_amounts_absent(self) -> None:
        fields = make(None, "10.00").to_log_fields()
        assert fields["computed"] is None
        assert fields["billed"] == "10.00"
