"""Mixed currencies must not be blended into one total.

The earlier implementation took the currency of whichever priced fact came last
and summed every amount under it, so 3 USD + 2 EUR reported "5 EUR" — wrong in a
way no reader could detect. Adding across currencies needs an exchange rate on a
date, which this domain does not have and must not invent.
"""

from __future__ import annotations

from decimal import Decimal

from infra.cost_facts_repository import summarize


def fact(dimension: str, amount: str | None, currency: str = "USD", status: str = "PRICED"):
    cost: dict = {"status": status, "currency": currency}
    if amount is not None:
        cost["amount"] = Decimal(amount)
    return {"dimension": dimension, "cost": cost}


class TestSingleCurrency:
    def test_amounts_sum_exactly(self) -> None:
        summary = summarize([fact("model_tokens", "1.5"), fact("model_tokens", "2.25")])
        assert summary["total"] == Decimal("3.75")
        assert summary["currency"] == "USD"
        assert summary["currencyConflicts"] == []

    def test_the_first_priced_fact_sets_the_currency(self) -> None:
        summary = summarize([fact("model_tokens", "1.00", currency="GBP")])
        assert summary["currency"] == "GBP"

    def test_an_empty_list_still_reports_a_currency(self) -> None:
        # A caller formatting the total needs one even when there is nothing to
        # format; "" would render as a bare number with no unit.
        summary = summarize([])
        assert summary["currency"] == "USD"
        assert summary["total"] == Decimal(0)


class TestMixedCurrency:
    def test_a_second_currency_is_not_added_to_the_total(self) -> None:
        summary = summarize(
            [fact("model_tokens", "3.00", currency="USD"), fact("model_tokens", "2.00", "EUR")]
        )
        # 3 USD, NOT 5 of anything.
        assert summary["total"] == Decimal("3.00")
        assert summary["currency"] == "USD"

    def test_the_conflicting_currency_is_named(self) -> None:
        summary = summarize(
            [fact("model_tokens", "3.00", currency="USD"), fact("model_tokens", "2.00", "EUR")]
        )
        assert summary["currencyConflicts"] == ["EUR"]

    def test_a_conflicting_fact_counts_as_unpriced_not_missing(self) -> None:
        # It must not vanish: the consumption happened, it just cannot be added
        # to this total. Counting it keeps factCount honest.
        summary = summarize(
            [fact("model_tokens", "3.00", currency="USD"), fact("model_tokens", "2.00", "EUR")]
        )
        assert summary["factCount"] == 2
        assert summary["unpricedCount"] == 1
        assert summary["byDimension"]["model_tokens"]["count"] == 2
        assert summary["byDimension"]["model_tokens"]["unpriced"] == 1

    def test_several_conflicting_currencies_are_all_reported_sorted(self) -> None:
        summary = summarize(
            [
                fact("model_tokens", "1.00", currency="USD"),
                fact("model_tokens", "1.00", currency="JPY"),
                fact("model_tokens", "1.00", currency="EUR"),
                fact("model_tokens", "1.00", currency="EUR"),
            ]
        )
        assert summary["currencyConflicts"] == ["EUR", "JPY"]
        assert summary["total"] == Decimal("1.00")
        assert summary["unpricedCount"] == 3

    def test_conflicts_are_tracked_across_dimensions(self) -> None:
        summary = summarize(
            [
                fact("model_tokens", "1.00", currency="USD"),
                fact("agentcore_runtime", "5.00", currency="EUR"),
            ]
        )
        assert summary["total"] == Decimal("1.00")
        assert summary["byDimension"]["agentcore_runtime"]["amount"] == Decimal(0)
        assert summary["byDimension"]["agentcore_runtime"]["unpriced"] == 1


class TestUnpricedStillSeparate:
    def test_an_unpriced_fact_is_not_folded_into_the_total(self) -> None:
        summary = summarize(
            [fact("model_tokens", "1.00"), fact("model_tokens", None, status="PRICING_UNAVAILABLE")]
        )
        assert summary["total"] == Decimal("1.00")
        assert summary["unpricedCount"] == 1

    def test_an_unpriced_fact_does_not_set_the_currency(self) -> None:
        # Otherwise an unpriced EUR fact arriving first would lock the total to
        # EUR and then reject every real USD amount as a conflict.
        summary = summarize(
            [
                fact("model_tokens", None, currency="EUR", status="PRICING_UNAVAILABLE"),
                fact("model_tokens", "2.00", currency="USD"),
            ]
        )
        assert summary["currency"] == "USD"
        assert summary["total"] == Decimal("2.00")
        assert summary["currencyConflicts"] == []
