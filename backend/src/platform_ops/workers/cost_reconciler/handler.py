"""Scheduled reconciliation of computed spend against the AWS bill.

Runs daily, reconciles one closed window, emits the drift as a metric, and logs a
verdict that names its own cause. It writes nothing: no table, no export, no
domain store. The output is a metric and a log line, which is the whole surface a
drift alarm needs and the smallest thing that cannot corrupt anyone's data.

WHY THE METRIC IS ALWAYS EMITTED
--------------------------------
``CostDriftRatio`` is published on every run, including runs that find no drift.
A metric that is only written when something is wrong cannot be alarmed on
correctly: CloudWatch cannot distinguish "no drift" from "the reconciler stopped
running", so the alarm goes to INSUFFICIENT_DATA in both cases and the silent
failure looks like health. Emitting every run means a missing datapoint means a
broken reconciler, and that is separately alarmable.

For the same reason ``ReconciliationRuns`` is emitted before anything can fail.
It is the heartbeat: if the drift metric is absent but the heartbeat is present,
the inputs were unavailable; if both are absent, the schedule or the function is
broken. Two different problems with two different fixes, distinguishable from the
metrics alone.

WHY A FAILED RUN DOES NOT RAISE
-------------------------------
An unavailable billing API or an unqueryable namespace is reported and the handler
returns normally. Raising would mark the Lambda invocation failed and, on a
schedule with a retry, would re-run against the same unavailable input and bill
another Cost Explorer request for the same non-answer. The condition is visible in
``DataUnavailable`` and in the log; the correct response is to look, not to retry.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from domain.cost_reconciliation import (
    Reconciliation,
    ReconciliationStatus,
    closed_window_ending,
)
from infra.billed_spend import billed_spend_source_from_env
from infra.computed_spend import computed_spend_source_from_env

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Which AWS service the computed facts are expected to correspond to. Config, not
#: a literal: the service backing model inference is a deployment fact, and a
#: hardcoded one would silently reconcile against the wrong bill if it changed.
_SERVICE = os.environ.get("BILLED_SERVICE", "Amazon Bedrock")


#: Days of settlement lag before a window is considered final, and the fraction of
#: the bill we tolerate being off by. Both are policy, so both are configuration —
#: an account's settlement behaviour and an operator's appetite for noise are not
#: properties of this code.
def _int_env(name: str, default: str) -> int:
    """Parse an integer setting, naming the variable when it is wrong.

    A bare ``int(os.environ[...])`` at import time fails the Lambda in INIT with
    ``ValueError: invalid literal for int() with base 10: 'two'`` and a traceback
    that names neither the variable nor the expected form. The function is
    invisible in the logs, so the operator who set it cannot tell which of three
    settings is at fault.
    """
    raw = os.environ.get(name, default)
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _decimal_env(name: str, default: str) -> Decimal:
    """Parse a decimal setting, naming the variable when it is wrong.

    Fails fast rather than substituting the default: this one is the drift
    tolerance, and quietly falling back would change what the alarm fires on
    without anyone being told.
    """
    raw = os.environ.get(name, default)
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a decimal, got {raw!r}") from exc


_SETTLEMENT_DAYS = _int_env("COST_SETTLEMENT_DAYS", "2")
_TOLERANCE_RATIO = _decimal_env("COST_DRIFT_TOLERANCE", "0.05")
_WINDOW_DAYS = _int_env("COST_WINDOW_DAYS", "1")

#: ``single_metric`` opens its own EMF blob and does not inherit the namespace the
#: Metrics instance was configured with, so it has to be named explicitly or the
#: drift metrics land in the default namespace while the alarms watch this one.
_NAMESPACE = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Reconcile one closed window. Triggered by an EventBridge schedule."""
    metrics.add_metric(name="ReconciliationRuns", unit=MetricUnit.Count, value=1)

    window = closed_window_ending(
        _now(event), settlement_days=_SETTLEMENT_DAYS, window_days=_WINDOW_DAYS
    )
    computed = computed_spend_source_from_env().fetch(window)
    billed = billed_spend_source_from_env().fetch(window, service=_SERVICE)

    result = Reconciliation(
        window=window,
        scope=billed.scope,
        service=_SERVICE,
        computed=computed.amount,
        billed=billed.amount,
        tolerance_ratio=_TOLERANCE_RATIO,
        # Carried through rather than assumed equal. Both sources report their own
        # currency and neither is guaranteed USD — Cost Explorer answers in the
        # account's billing currency.
        computed_currency=computed.currency,
        billed_currency=billed.currency,
    )
    return _report(result, computed, billed)


def _report(result: Reconciliation, computed: Any, billed: Any) -> dict[str, Any]:
    """Emit metrics and log the verdict, with the reasons both sides gave.

    DIMENSIONS ARE SPLIT ON PURPOSE, and getting this wrong disables every alarm
    silently. A CloudWatch alarm matches an exact dimension set: an alarm declared
    without dimensions does NOT match a metric published with them. So the three
    metrics that alarms watch — ``ReconciliationRuns``, ``DataUnavailable`` and
    ``ActionableDrift`` — are emitted on the default dimension set only, and the
    two graphing metrics carry ``Service``/``Scope`` in their own EMF blob so those
    labels never leak onto the alarm inputs.

    ``Scope`` in particular must not dimension the heartbeat. It changes when a
    cost allocation tag is activated, which would move the heartbeat to a new
    metric stream and leave the staleness alarm watching one that has stopped —
    reporting "the reconciler is dead" on the day someone improved the setup.
    """
    fields: dict[str, Any] = {
        **result.to_log_fields(),
        "priced_facts": computed.priced_facts,
        "unpriced_facts": computed.unpriced_facts,
        "billed_estimated": billed.estimated,
    }
    if computed.reason:
        fields["computed_reason"] = computed.reason
    if billed.reason:
        fields["billed_reason"] = billed.reason

    unavailable = result.status in (
        ReconciliationStatus.BILLED_DATA_MISSING,
        ReconciliationStatus.COMPUTED_DATA_MISSING,
        # A currency mismatch is an unusable INPUT, not a small drift. Routed to
        # the existing "inputs unavailable" alarm so it pages the people who can
        # fix the configuration, and so no drift datapoint is published for a
        # comparison that never happened.
        ReconciliationStatus.CURRENCY_MISMATCH,
    )
    # Emitted as 0/1 on every run so the alarm can distinguish "inputs missing"
    # from "reconciler not running" without inspecting logs.
    metrics.add_metric(name="DataUnavailable", unit=MetricUnit.Count, value=1 if unavailable else 0)

    if unavailable:
        # No drift datapoint: publishing one here would require inventing a
        # number, and any value chosen would be indistinguishable from a real
        # measurement on the graph.
        logger.warning("Cost reconciliation skipped: input unavailable", extra=fields)
        return {"status": result.status.value, **fields}

    dimensions = result.to_metric_dimensions()
    ratio = result.drift_ratio
    if ratio is not None:
        # float() only at the CloudWatch boundary, which takes no other type. The
        # exact Decimal is what went into the log line above.
        _dimensioned_metric("CostDriftRatio", float(ratio), dimensions)
    drift = result.drift_absolute
    if drift is not None:
        _dimensioned_metric("CostDriftAbsolute", float(drift), dimensions)
    metrics.add_metric(
        name="ActionableDrift", unit=MetricUnit.Count, value=1 if result.is_actionable else 0
    )

    if result.is_actionable:
        logger.error("Cost drift beyond tolerance", extra=fields)
    else:
        logger.info("Cost reconciliation complete", extra=fields)
    return {"status": result.status.value, **fields}


def _dimensioned_metric(name: str, value: float, dimensions: dict[str, str]) -> None:
    """Publish one metric in its own EMF blob so its dimensions stay local.

    ``metrics.add_dimension`` would apply the dimension to every metric in the
    flush, including the alarm inputs — see :func:`_report`.
    """
    with single_metric(
        name=name, unit=MetricUnit.NoUnit, value=value, namespace=_NAMESPACE
    ) as metric:
        for dimension, dimension_value in dimensions.items():
            metric.add_dimension(name=dimension, value=dimension_value)


def _now(event: dict[str, Any]) -> datetime:
    """Reconciliation time, overridable by the event for a manual backfill.

    An operator re-running a specific historical day is the difference between a
    reconciler you can investigate with and one you can only watch.
    """
    override = event.get("as_of") if isinstance(event, dict) else None
    if not override:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(str(override))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
