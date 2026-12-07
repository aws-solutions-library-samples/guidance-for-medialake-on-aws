"""Unit tests for cost pricing and reports.

Pricing is pure domain logic over run usage records: each usage entry becomes a
cost fact priced with the rate of the ``provider_model_id`` it reports, whatever
the profile's status now; with no rate it is stored unpriced.
Reports sum facts per agent/model/tenant, count unpriced and price-unavailable
facts, and never blend currencies — a second currency is counted, named in
``currencyConflicts`` and left out of every figure.

Rates and the clock are injected; there is no boto3.

"""

from __future__ import annotations

from decimal import Decimal

from domain.cost import (
    CostReport,
    PriceStatus,
    price_usage,
    summarize_cost_facts,
)


class _FixedClock:
    def __init__(self, iso: str = "2026-10-25T12:00:00Z") -> None:
        self._iso = iso

    def now_iso(self) -> str:
        return self._iso


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self, prefix: str = "id") -> str:
        self._n += 1
        return f"{prefix}-{self._n}"


# A usage record as a run ingest batch carries it (one entry per model call).
def _usage(provider_model_id: str, *, input_tokens: int = 1000, output_tokens: int = 500):
    return {
        "provider_model_id": provider_model_id,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


# A rate table as the models-service read returns it: amount per 1000 tokens.
_RATES = {
    "anthropic.claude-sonnet": {
        "input_per_1k": Decimal("0.003"),
        "output_per_1k": Decimal("0.015"),
        "currency": "USD",
    },
    "anthropic.claude-haiku": {
        "input_per_1k": Decimal("0.0008"),
        "output_per_1k": Decimal("0.004"),
        "currency": "USD",
    },
}


class TestPricingFromRunRecords:
    def test_pricing_from_run_records_BR22_5(self) -> None:
        clock = _FixedClock()
        ids = _SeqIds()
        facts = price_usage(
            usage=[_usage("anthropic.claude-sonnet", input_tokens=2000, output_tokens=1000)],
            rates=_RATES,
            tenant_id="t-1",
            agent_id="a-1",
            run_id="run-1",
            model_profile_id="mp-sonnet",
            clock=clock,
            ids=ids,
        )
        assert len(facts) == 1
        fact = facts[0]
        # 2000/1000 * 0.003 + 1000/1000 * 0.015 = 0.006 + 0.015 = 0.021
        assert fact.price_status == PriceStatus.PRICED
        assert fact.cost == Decimal("0.021")
        assert fact.currency == "USD"
        assert fact.provider_model_id == "anthropic.claude-sonnet"
        assert fact.run_id == "run-1"
        assert fact.tenant_id == "t-1"
        assert fact.agent_id == "a-1"
        assert fact.priced_at == "2026-10-25T12:00:00Z"
        assert fact.occurred_at == "2026-10-25T12:00:00Z"

    def test_a_model_with_no_rate_is_stored_unpriced(self) -> None:
        # A usage entry with no rate becomes an unpriced fact, never free.
        facts = price_usage(
            usage=[_usage("provider.unknown-model")],
            rates=_RATES,
            tenant_id="t-1",
            agent_id="a-1",
            run_id="run-1",
            model_profile_id="mp-x",
            clock=_FixedClock(),
            ids=_SeqIds(),
        )
        assert len(facts) == 1
        assert facts[0].price_status == PriceStatus.UNPRICED
        assert facts[0].cost is None
        assert facts[0].currency is None

    def test_an_empty_rate_table_prices_nothing(self) -> None:
        # "IF the rates cannot be read... the fact is stored unpriced."
        facts = price_usage(
            usage=[_usage("anthropic.claude-sonnet")],
            rates={},
            tenant_id="t-1",
            agent_id="a-1",
            run_id="run-1",
            model_profile_id="mp-sonnet",
            clock=_FixedClock(),
            ids=_SeqIds(),
        )
        assert facts[0].price_status == PriceStatus.UNPRICED

    def test_the_reporting_model_is_priced_regardless_of_profile_status(self) -> None:
        # Priced by the providerModelId it reports, whatever the profile's
        # status now. price_usage never consults profile status — it prices the
        # reported model if a rate exists.
        facts = price_usage(
            usage=[_usage("anthropic.claude-haiku")],
            rates=_RATES,
            tenant_id="t-1",
            agent_id="a-1",
            run_id="run-1",
            model_profile_id="mp-retired",
            clock=_FixedClock(),
            ids=_SeqIds(),
        )
        assert facts[0].price_status == PriceStatus.PRICED
        assert facts[0].provider_model_id == "anthropic.claude-haiku"

    def test_one_fact_per_usage_entry(self) -> None:
        facts = price_usage(
            usage=[_usage("anthropic.claude-sonnet"), _usage("anthropic.claude-haiku")],
            rates=_RATES,
            tenant_id="t-1",
            agent_id="a-1",
            run_id="run-1",
            model_profile_id="mp-1",
            clock=_FixedClock(),
            ids=_SeqIds(),
        )
        assert len(facts) == 2
        assert {f.provider_model_id for f in facts} == {
            "anthropic.claude-sonnet",
            "anthropic.claude-haiku",
        }


def _fact(amount, *, currency="USD", status=PriceStatus.PRICED, agent="a-1", model="mp-1"):
    return {
        "agent_id": agent,
        "model_profile_id": model,
        "cost": None if amount is None else Decimal(amount),
        "currency": None if amount is None else currency,
        "price_status": status.value if isinstance(status, PriceStatus) else status,
    }


class TestReportsAndCurrencies:
    def test_reports_and_currencies_C11(self) -> None:
        report = summarize_cost_facts(
            [
                _fact("0.021", agent="a-1", model="mp-sonnet"),
                _fact("0.004", agent="a-1", model="mp-haiku"),
                _fact("0.010", agent="a-2", model="mp-sonnet"),
            ]
        )
        assert isinstance(report, CostReport)
        assert report.total == Decimal("0.035")
        assert report.currency == "USD"
        assert report.currency_conflicts == []
        assert report.unpriced_facts == 0
        assert report.price_unavailable_facts == 0
        # Per agent and per model figures.
        assert report.by_agent["a-1"] == Decimal("0.025")
        assert report.by_agent["a-2"] == Decimal("0.010")
        assert report.by_model["mp-sonnet"] == Decimal("0.031")
        assert report.by_model["mp-haiku"] == Decimal("0.004")

    def test_a_second_currency_is_named_not_blended(self) -> None:
        report = summarize_cost_facts(
            [
                _fact("3.00", currency="USD"),
                _fact("2.00", currency="EUR"),
            ]
        )
        # 3 USD, NOT 5 of anything.
        assert report.total == Decimal("3.00")
        assert report.currency == "USD"
        assert report.currency_conflicts == ["EUR"]
        # The conflicting fact counts as unpriced, not missing.
        assert report.unpriced_facts == 1
        assert report.fact_count == 2

    def test_several_conflicts_are_sorted_and_deduplicated(self) -> None:
        report = summarize_cost_facts(
            [
                _fact("1.00", currency="USD"),
                _fact("1.00", currency="JPY"),
                _fact("1.00", currency="EUR"),
                _fact("1.00", currency="EUR"),
            ]
        )
        assert report.currency_conflicts == ["EUR", "JPY"]
        assert report.total == Decimal("1.00")

    def test_price_unavailable_and_unpriced_are_counted_separately(self) -> None:
        report = summarize_cost_facts(
            [
                _fact("1.00"),
                _fact(None, status=PriceStatus.UNPRICED),
                _fact(None, status=PriceStatus.PRICE_UNAVAILABLE),
            ]
        )
        assert report.total == Decimal("1.00")
        assert report.unpriced_facts == 1
        assert report.price_unavailable_facts == 1

    def test_an_empty_report_still_names_a_currency(self) -> None:
        report = summarize_cost_facts([])
        assert report.currency == "USD"
        assert report.total == Decimal(0)
        assert report.currency_conflicts == []

    def test_the_first_priced_fact_sets_the_currency(self) -> None:
        report = summarize_cost_facts([_fact("1.00", currency="GBP")])
        assert report.currency == "GBP"
