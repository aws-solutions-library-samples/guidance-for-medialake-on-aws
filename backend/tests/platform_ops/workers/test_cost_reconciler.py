"""Tests for the scheduled cost reconciler.

Two behaviours carry the operational weight and both are about what CloudWatch can
tell apart:

* the heartbeat and the drift metric are separate, so "no drift" and "the
  reconciler stopped running" are not the same graph;
* an unavailable input publishes NO drift datapoint, because any value invented
  there would be indistinguishable from a measurement.

The rest assert that a bad input never fails the invocation — a retry would spend
another billed Cost Explorer request on the same non-answer.
"""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from domain.cost_reconciliation import ReconciliationScope, SpendWindow
from infra.billed_spend import BilledSpend
from infra.computed_spend import ComputedSpend


@dataclass
class Recorded:
    metrics: dict[str, float]
    dimensions: dict[str, str]
    logs: list[tuple[str, dict[str, Any]]]
    scoped_dimensions: dict[str, dict[str, str]]
    namespaces: dict[str, str]


@pytest.fixture
def reconciler(monkeypatch):
    """Import the handler with both sources and the metrics/logger captured."""
    module = importlib.import_module("workers.cost_reconciler.handler")
    module = importlib.reload(module)

    recorded = Recorded(metrics={}, dimensions={}, logs=[], scoped_dimensions={}, namespaces={})

    class FakeMetrics:
        def add_metric(self, *, name, unit, value):
            recorded.metrics[name] = value

        def add_dimension(self, *, name, value):
            recorded.dimensions[name] = value

    class FakeSingleMetric:
        """Stands in for the ``single_metric`` context manager.

        Records the metric AND the dimensions separately from the default set, so a
        test can assert that Service/Scope never reach the alarm inputs.
        """

        def __init__(self, name, value):
            self.name = name
            self.value = value

        def add_dimension(self, *, name, value):
            recorded.scoped_dimensions.setdefault(self.name, {})[name] = value

    @contextmanager
    def fake_single_metric(*, name, unit, value, namespace):
        recorded.metrics[name] = value
        recorded.namespaces[name] = namespace
        yield FakeSingleMetric(name, value)

    class FakeLogger:
        def _record(self, level):
            def log(message, extra=None, **_kwargs):
                recorded.logs.append((level, extra or {}))

            return log

        def __getattr__(self, level):
            return self._record(level)

    monkeypatch.setattr(module, "metrics", FakeMetrics())
    monkeypatch.setattr(module, "logger", FakeLogger())
    monkeypatch.setattr(module, "single_metric", fake_single_metric)

    def configure(
        *,
        computed: ComputedSpend,
        billed: BilledSpend,
        tolerance: str = "0.05",
    ) -> tuple[_Source, _Source]:
        monkeypatch.setattr(module, "_TOLERANCE_RATIO", Decimal(tolerance))
        monkeypatch.setattr(module, "_SETTLEMENT_DAYS", 2)
        monkeypatch.setattr(module, "_WINDOW_DAYS", 1)
        monkeypatch.setattr(module, "_SERVICE", "Amazon Bedrock")
        # Built once and handed back, so a test can inspect exactly what the
        # handler asked each side for.
        computed_source, billed_source = _Source(computed), _Source(billed)
        monkeypatch.setattr(module, "computed_spend_source_from_env", lambda: computed_source)
        monkeypatch.setattr(module, "billed_spend_source_from_env", lambda: billed_source)
        return computed_source, billed_source

    module.configure = configure  # type: ignore[attr-defined]
    module.recorded = recorded  # type: ignore[attr-defined]
    return module


class _Source:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.windows: list[SpendWindow] = []

    def fetch(self, window: SpendWindow, **_kwargs) -> Any:
        self.windows.append(window)
        return self.result


def priced(amount: str, *, unpriced: int = 0) -> ComputedSpend:
    return ComputedSpend(Decimal(amount), priced_facts=5, unpriced_facts=unpriced)


def billed(
    amount: str | None, *, scope: ReconciliationScope = ReconciliationScope.TAGGED, reason: str = ""
) -> BilledSpend:
    return BilledSpend(None if amount is None else Decimal(amount), "USD", scope, reason=reason)


EVENT = {"as_of": "2026-08-10T03:00:00+00:00"}


class FakeLambdaContext:
    """Powertools' context injection reads these four attributes off the context."""

    function_name = "ml2-dev-cost-reconciler"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-cost-reconciler"
    aws_request_id = "req-1"


class TestTheHeartbeat:
    def test_a_run_is_counted_before_anything_can_fail(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["ReconciliationRuns"] == 1

    def test_a_run_is_counted_even_when_inputs_are_missing(self, reconciler) -> None:
        # This is what makes a missing drift datapoint diagnosable: heartbeat
        # present + drift absent means the inputs were unavailable.
        reconciler.configure(computed=priced("10.00"), billed=billed(None))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["ReconciliationRuns"] == 1

    def test_drift_is_published_even_when_there_is_none(self, reconciler) -> None:
        # A metric only written on failure cannot be alarmed on: CloudWatch cannot
        # tell "healthy" from "not running".
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["CostDriftRatio"] == 0.0


class TestTheWindow:
    def test_it_reconciles_the_settled_day(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert (result["window_start"], result["window_end"]) == ("2026-08-08", "2026-08-09")

    def test_both_sides_are_asked_for_the_same_window(self, reconciler) -> None:
        # Comparing two different windows would be a silent, permanent drift that
        # no amount of pricing correctness could fix.
        computed_source, billed_source = reconciler.configure(
            computed=priced("10.00"), billed=billed("10.00")
        )
        reconciler.handler(EVENT, FakeLambdaContext())
        assert computed_source.windows == billed_source.windows
        assert computed_source.windows == [SpendWindow(date(2026, 8, 8), date(2026, 8, 9))]

    def test_an_operator_can_reconcile_a_historical_day(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        result = reconciler.handler({"as_of": "2026-07-04T00:00:00+00:00"}, FakeLambdaContext())
        assert result["window_start"] == "2026-07-02"

    def test_a_naive_override_is_read_as_utc(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        result = reconciler.handler({"as_of": "2026-08-10T03:00:00"}, FakeLambdaContext())
        assert result["window_start"] == "2026-08-08"

    def test_a_scheduled_event_with_no_override_still_runs(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        result = reconciler.handler({"source": "aws.events"}, FakeLambdaContext())
        assert result["status"] == "aligned"


class TestVerdicts:
    def test_aligned_spend_is_not_actionable(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["status"] == "aligned"
        assert reconciler.recorded.metrics["ActionableDrift"] == 0

    def test_over_computation_is_actionable(self, reconciler) -> None:
        reconciler.configure(computed=priced("12.00"), billed=billed("10.00"))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["status"] == "computed_exceeds_billed"
        assert reconciler.recorded.metrics["ActionableDrift"] == 1

    def test_the_drift_ratio_reaches_cloudwatch(self, reconciler) -> None:
        reconciler.configure(computed=priced("12.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["CostDriftRatio"] == pytest.approx(0.2)

    def test_the_absolute_drift_reaches_cloudwatch(self, reconciler) -> None:
        reconciler.configure(computed=priced("12.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["CostDriftAbsolute"] == pytest.approx(2.0)

    def test_an_account_scoped_shortfall_is_not_actionable(self, reconciler) -> None:
        reconciler.configure(
            computed=priced("8.00"), billed=billed("10.00", scope=ReconciliationScope.ACCOUNT)
        )
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["ActionableDrift"] == 0

    def test_a_tagged_shortfall_is_actionable(self, reconciler) -> None:
        reconciler.configure(computed=priced("8.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["ActionableDrift"] == 1

    def test_actionable_drift_is_logged_at_error(self, reconciler) -> None:
        reconciler.configure(computed=priced("12.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert any(level == "error" for level, _ in reconciler.recorded.logs)

    def test_scope_never_dimensions_the_alarm_inputs(self, reconciler) -> None:
        # The bug this guards: a CloudWatch alarm matches an exact dimension set,
        # so Service/Scope on the heartbeat would move it to a new metric stream
        # the moment a cost allocation tag is activated — reporting "the reconciler
        # is dead" on the day someone improved the setup.
        reconciler.configure(
            computed=priced("10.00"), billed=billed("10.00", scope=ReconciliationScope.ACCOUNT)
        )
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.dimensions == {}

    def test_scope_dimensions_the_graphing_metrics(self, reconciler) -> None:
        # The same numeric drift means different things per scope, so the graph
        # does need the label — just not on the alarm inputs.
        reconciler.configure(
            computed=priced("12.00"), billed=billed("10.00", scope=ReconciliationScope.ACCOUNT)
        )
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.scoped_dimensions["CostDriftRatio"] == {
            "Service": "Amazon Bedrock",
            "Scope": "account",
        }

    def test_the_graphing_metrics_name_the_alarm_namespace(self, reconciler) -> None:
        # single_metric opens its own EMF blob and does not inherit the configured
        # namespace, so an unnamed one lands in the default namespace while the
        # alarms watch this one.
        reconciler.configure(computed=priced("12.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.namespaces["CostDriftRatio"] == reconciler._NAMESPACE


class TestUnavailableInputs:
    def test_a_missing_bill_publishes_no_drift(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed(None))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert "CostDriftRatio" not in reconciler.recorded.metrics
        assert "CostDriftAbsolute" not in reconciler.recorded.metrics

    def test_a_missing_bill_is_flagged_unavailable(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed(None))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["DataUnavailable"] == 1

    def test_availability_is_published_as_zero_on_a_good_run(self, reconciler) -> None:
        # Emitted every run so the alarm never sits in INSUFFICIENT_DATA while
        # healthy, which is how a silent failure hides.
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert reconciler.recorded.metrics["DataUnavailable"] == 0

    def test_missing_computed_facts_publish_no_drift(self, reconciler) -> None:
        reconciler.configure(computed=ComputedSpend(None), billed=billed("10.00"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert "CostDriftRatio" not in reconciler.recorded.metrics

    def test_unavailable_inputs_do_not_page_anyone(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed(None))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert "ActionableDrift" not in reconciler.recorded.metrics

    def test_unavailable_inputs_are_logged_with_the_reason(self, reconciler) -> None:
        reconciler.configure(
            computed=priced("10.00"), billed=billed(None, reason="window not finalised by AWS")
        )
        reconciler.handler(EVENT, FakeLambdaContext())
        warnings = [fields for level, fields in reconciler.recorded.logs if level == "warning"]
        assert warnings
        assert warnings[0]["billed_reason"] == "window not finalised by AWS"

    def test_an_unavailable_run_returns_normally(self, reconciler) -> None:
        # Raising would re-run on the schedule's retry and bill another Cost
        # Explorer request for the same non-answer.
        reconciler.configure(computed=priced("10.00"), billed=billed(None))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["status"] == "billed_data_missing"

    def test_a_zero_bill_publishes_no_ratio_but_still_alarms(self, reconciler) -> None:
        reconciler.configure(computed=priced("0.50"), billed=billed("0"))
        reconciler.handler(EVENT, FakeLambdaContext())
        assert "CostDriftRatio" not in reconciler.recorded.metrics
        assert reconciler.recorded.metrics["CostDriftAbsolute"] == pytest.approx(0.5)
        assert reconciler.recorded.metrics["ActionableDrift"] == 1


class TestDiagnosis:
    def test_unpriced_facts_are_reported_alongside_the_verdict(self, reconciler) -> None:
        # This is what turns "we are under the bill" into a named cause.
        reconciler.configure(computed=priced("7.00", unpriced=900), billed=billed("10.00"))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["unpriced_facts"] == 900
        assert result["priced_facts"] == 5

    def test_money_is_reported_as_strings(self, reconciler) -> None:
        reconciler.configure(computed=priced("12.34"), billed=billed("10.00"))
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["computed"] == "12.34"
        assert result["billed"] == "10.00"
        assert result["drift_absolute"] == "2.34"

    def test_the_tolerance_in_force_is_reported(self, reconciler) -> None:
        reconciler.configure(computed=priced("10.00"), billed=billed("10.00"), tolerance="0.10")
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["tolerance_ratio"] == "0.10"

    def test_a_wider_tolerance_absorbs_the_drift(self, reconciler) -> None:
        reconciler.configure(computed=priced("11.00"), billed=billed("10.00"), tolerance="0.20")
        result = reconciler.handler(EVENT, FakeLambdaContext())
        assert result["status"] == "aligned"
