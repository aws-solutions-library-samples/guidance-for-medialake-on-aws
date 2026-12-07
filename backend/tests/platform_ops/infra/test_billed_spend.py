"""Tests for the Cost Explorer billed-spend adapter.

The cases that matter are the ones where Cost Explorer answers something other
than a clean number: no periods, no metric, an unfinalised period, or an error.
Each has to come back as explicit absence rather than a zero that would read as
"the account spent nothing".
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from domain.cost_reconciliation import ReconciliationScope, SpendWindow
from infra.billed_spend import CostExplorerBilledSpend

WINDOW = SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9))


class FakeCostExplorer:
    def __init__(self, response: dict | None = None, error: Exception | None = None) -> None:
        self.response = response or {}
        self.error = error
        self.calls: list[dict] = []

    def get_cost_and_usage(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def periods(*amounts: str, estimated: bool = False, unit: str = "USD") -> dict:
    return {
        "ResultsByTime": [
            {
                "TimePeriod": {"Start": "2026-08-08", "End": "2026-08-09"},
                "Total": {"UnblendedCost": {"Amount": amount, "Unit": unit}},
                "Estimated": estimated,
            }
            for amount in amounts
        ]
    }


class TestTheQuery:
    def test_the_window_is_passed_as_a_half_open_range(self) -> None:
        client = FakeCostExplorer(periods("1.00"))
        CostExplorerBilledSpend(client=client).fetch(WINDOW, service="Amazon Bedrock")
        assert client.calls[0]["TimePeriod"] == {"Start": "2026-08-08", "End": "2026-08-09"}

    def test_it_asks_for_unblended_cost(self) -> None:
        # Amortized would spread commitments across the period, which answers a
        # different question than "was our per-unit arithmetic right".
        client = FakeCostExplorer(periods("1.00"))
        CostExplorerBilledSpend(client=client).fetch(WINDOW, service="Amazon Bedrock")
        assert client.calls[0]["Metrics"] == ["UnblendedCost"]

    def test_untagged_queries_filter_on_service_alone(self) -> None:
        client = FakeCostExplorer(periods("1.00"))
        CostExplorerBilledSpend(client=client).fetch(WINDOW, service="Amazon Bedrock")
        assert client.calls[0]["Filter"] == {
            "Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"]}
        }

    def test_a_tag_is_anded_with_the_service_filter(self) -> None:
        client = FakeCostExplorer(periods("1.00"))
        CostExplorerBilledSpend(cost_allocation_tag="app=medialake", client=client).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert client.calls[0]["Filter"] == {
            "And": [
                {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"]}},
                {"Tags": {"Key": "app", "Values": ["medialake"]}},
            ]
        }


class TestScope:
    def test_no_tag_means_account_scope(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("1.00"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.scope is ReconciliationScope.ACCOUNT

    def test_a_tag_means_tagged_scope(self) -> None:
        result = CostExplorerBilledSpend(
            cost_allocation_tag="app=medialake", client=FakeCostExplorer(periods("1.00"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.scope is ReconciliationScope.TAGGED

    def test_an_empty_tag_string_is_treated_as_no_tag(self) -> None:
        result = CostExplorerBilledSpend(
            cost_allocation_tag="", client=FakeCostExplorer(periods("1.00"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.scope is ReconciliationScope.ACCOUNT

    def test_scope_is_reported_even_when_the_query_fails(self) -> None:
        # The reconciler needs the scope to decide actionability regardless.
        result = CostExplorerBilledSpend(
            cost_allocation_tag="app=medialake",
            client=FakeCostExplorer(error=RuntimeError("denied")),
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.scope is ReconciliationScope.TAGGED


class TestTotalling:
    def test_a_single_period_is_returned_exactly(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("12.34"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount == Decimal("12.34")

    def test_daily_periods_are_summed(self) -> None:
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(periods("1.10", "2.20", "3.30"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.amount == Decimal("6.60")

    def test_amounts_never_pass_through_float(self) -> None:
        # 0.1 + 0.2 as floats is 0.30000000000000004.
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("0.1", "0.2"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount == Decimal("0.3")

    def test_a_genuine_zero_is_zero_not_absent(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("0"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount == Decimal(0)

    def test_the_currency_is_taken_from_the_response(self) -> None:
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(periods("1.00", unit="EUR"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.currency == "EUR"

    def test_an_unparseable_amount_is_skipped_not_fatal(self) -> None:
        response = periods("1.00", "not-a-number")
        result = CostExplorerBilledSpend(client=FakeCostExplorer(response)).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount == Decimal("1.00")

    def test_all_amounts_unparseable_is_absence(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("nope"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount is None


class TestAbsence:
    def test_no_periods_is_absence_not_zero(self) -> None:
        # An unactivated tag or a mismatched service name lands here.
        result = CostExplorerBilledSpend(client=FakeCostExplorer({"ResultsByTime": []})).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount is None
        assert "no periods" in result.reason

    def test_a_missing_results_key_is_absence(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer({})).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount is None

    def test_a_period_with_no_metric_is_absence(self) -> None:
        response = {"ResultsByTime": [{"TimePeriod": {}, "Total": {}, "Estimated": False}]}
        result = CostExplorerBilledSpend(client=FakeCostExplorer(response)).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount is None
        assert "no cost metric" in result.reason

    def test_an_estimated_period_is_still_compared(self) -> None:
        # The flag tracks month-level INVOICE finalisation, not per-day usage
        # completeness: verified against a real account, every day of the current
        # month is estimated while every day of a closed month is not. Treating it
        # as absent would suppress the drift figure for the whole current month.
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(periods("12.34", estimated=True))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.amount == Decimal("12.34")
        assert result.estimated is True

    def test_an_estimated_period_says_why_it_is_provisional(self) -> None:
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(periods("12.34", estimated=True))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert "pre-invoice" in result.reason

    def test_a_finalised_period_is_not_flagged(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("12.34"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.estimated is False
        assert result.reason == ""

    def test_one_estimated_period_marks_the_whole_window(self) -> None:
        response = periods("1.00")
        response["ResultsByTime"].append(
            {
                "TimePeriod": {},
                "Total": {"UnblendedCost": {"Amount": "2.00", "Unit": "USD"}},
                "Estimated": True,
            }
        )
        result = CostExplorerBilledSpend(client=FakeCostExplorer(response)).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.estimated is True
        assert result.amount == Decimal("3.00")

    def test_an_api_error_is_absence_with_the_reason(self) -> None:
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(error=RuntimeError("AccessDeniedException"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.amount is None
        assert "AccessDeniedException" in result.reason

    def test_an_api_error_does_not_propagate(self) -> None:
        # A throttled billing API is operational, not a pricing defect, and must
        # not fail the invocation.
        source = CostExplorerBilledSpend(
            client=FakeCostExplorer(error=RuntimeError("ThrottlingException"))
        )
        source.fetch(WINDOW, service="Amazon Bedrock")  # must not raise


class TestClientConstruction:
    def test_the_client_is_pinned_to_the_global_endpoint(self, monkeypatch) -> None:
        # Cost Explorer has one endpoint; a client built for the Lambda's region
        # fails outright anywhere but us-east-1.
        captured: dict = {}

        class FakeBoto3:
            @staticmethod
            def client(name, region_name=None):
                captured["name"] = name
                captured["region"] = region_name
                return FakeCostExplorer(periods("1.00"))

        monkeypatch.setitem(__import__("sys").modules, "boto3", FakeBoto3)
        CostExplorerBilledSpend().fetch(WINDOW, service="Amazon Bedrock")
        assert captured == {"name": "ce", "region": "us-east-1"}


class TestEnvConstruction:
    def test_the_tag_comes_from_configuration(self, monkeypatch) -> None:
        from infra import billed_spend

        monkeypatch.setenv("COST_ALLOCATION_TAG", "app=medialake")
        source = billed_spend.billed_spend_source_from_env()
        assert source._tag == "app=medialake"

    def test_no_configured_tag_leaves_account_scope(self, monkeypatch) -> None:
        from infra import billed_spend

        monkeypatch.delenv("COST_ALLOCATION_TAG", raising=False)
        assert billed_spend.billed_spend_source_from_env()._tag is None


@pytest.mark.parametrize("bad", ["", None])
def test_a_blank_tag_never_produces_a_tag_filter(bad) -> None:
    client = FakeCostExplorer(periods("1.00"))
    CostExplorerBilledSpend(cost_allocation_tag=bad, client=client).fetch(
        WINDOW, service="Amazon Bedrock"
    )
    assert "And" not in client.calls[0]["Filter"]


class TestTheTagShapeIsValidated:
    """A key with no value is the misconfiguration that alarms in both directions.

    ``COST_ALLOCATION_TAG=Project`` partitions to an empty value, so the filter
    went out as ``{"Tags": {"Key": "Project", "Values": []}}`` — matching no
    resources — while the result was still reported as TAGGED scope. Under TAGGED,
    ``Reconciliation.is_actionable`` treats under-computation as actionable too, so
    a query that never had a chance pages someone in either direction.
    """

    @pytest.mark.parametrize("bad", ["Project", "Project=", "=medialake", "="])
    def test_a_tag_without_both_halves_is_rejected(self, bad: str) -> None:
        with pytest.raises(ValueError, match="must be 'Key=Value'"):
            CostExplorerBilledSpend(cost_allocation_tag=bad)

    def test_the_error_names_the_offending_value(self) -> None:
        with pytest.raises(ValueError, match="Project"):
            CostExplorerBilledSpend(cost_allocation_tag="Project")

    def test_a_well_formed_tag_still_builds_its_filter(self) -> None:
        client = FakeCostExplorer(periods("1.00"))
        CostExplorerBilledSpend(cost_allocation_tag="app=medialake", client=client).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        tag_filter = next(part for part in client.calls[0]["Filter"]["And"] if "Tags" in part)
        assert tag_filter["Tags"] == {"Key": "app", "Values": ["medialake"]}

    def test_a_value_containing_an_equals_sign_survives(self) -> None:
        # partition() splits on the FIRST separator, so the value keeps the rest.
        source = CostExplorerBilledSpend(cost_allocation_tag="app=media=lake")
        assert source._tag == "app=media=lake"


class TestMixedCurrenciesAreRefusedNotBlended:
    """The loop used to overwrite ``currency`` per period, so every amount was
    summed into one total labelled with whichever period came last — a window that
    straddled a billing-currency change reported a figure in neither currency. The
    reconciler compares that figure against computed spend, so a wrong label is a
    wrong verdict rather than a cosmetic flaw."""

    @staticmethod
    def _mixed() -> dict:
        return {
            "ResultsByTime": [
                {
                    "TimePeriod": {"Start": "2026-08-08", "End": "2026-08-09"},
                    "Total": {"UnblendedCost": {"Amount": "1.00", "Unit": "USD"}},
                    "Estimated": False,
                },
                {
                    "TimePeriod": {"Start": "2026-08-09", "End": "2026-08-10"},
                    "Total": {"UnblendedCost": {"Amount": "2.00", "Unit": "EUR"}},
                    "Estimated": False,
                },
            ]
        }

    def test_no_amount_is_returned(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(self._mixed())).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount is None

    def test_it_does_not_report_the_blended_sum(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(self._mixed())).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        # 3.00 is what blending produced, labelled EUR.
        assert result.amount != Decimal("3.00")

    def test_the_reason_names_both_currencies(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(self._mixed())).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert "USD" in result.reason and "EUR" in result.reason

    def test_a_single_currency_still_sums(self) -> None:
        result = CostExplorerBilledSpend(client=FakeCostExplorer(periods("1.00", "2.00"))).fetch(
            WINDOW, service="Amazon Bedrock"
        )
        assert result.amount == Decimal("3.00")
        assert result.currency == "USD"

    def test_a_non_usd_window_is_reported_in_its_own_currency(self) -> None:
        # Cost Explorer answers in the account's billing currency, which is not
        # guaranteed to be USD — the old code defaulted to "USD" and only
        # overwrote it if a Unit happened to be present.
        result = CostExplorerBilledSpend(
            client=FakeCostExplorer(periods("1.00", "2.00", unit="EUR"))
        ).fetch(WINDOW, service="Amazon Bedrock")
        assert result.amount == Decimal("3.00")
        assert result.currency == "EUR"
