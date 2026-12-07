"""``CloudWatchErrorRates`` reads the Models Service's per-Deployment outcomes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from models.runtime.infra.error_rates import CloudWatchErrorRates
from models.runtime.workers.deploy_model.ports import (
    OUTCOME_METRIC,
    OUTCOME_NAMESPACE,
    OutcomeCounts,
)

END = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)


class _CloudWatch:
    def __init__(self, sums: dict[str, list[float]]) -> None:
        self.sums = sums
        self.calls: list[dict[str, Any]] = []

    def get_metric_statistics(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        outcome = next(d["Value"] for d in kw["Dimensions"] if d["Name"] == "Outcome")
        return {"Datapoints": [{"Sum": v} for v in self.sums.get(outcome, [])]}


def test_it_sums_each_outcome_over_the_window() -> None:
    cw = _CloudWatch({"succeeded": [40, 50], "failed": [10]})
    counts = CloudWatchErrorRates(cw).counts("dep-1", start=END - timedelta(minutes=15), end=END)
    assert counts == OutcomeCounts(succeeded=90, failed=10)
    assert counts.error_rate_pct() == 10.0
    call = cw.calls[0]
    assert call["Namespace"] == OUTCOME_NAMESPACE and call["MetricName"] == OUTCOME_METRIC
    assert {"Name": "DeploymentId", "Value": "dep-1"} in call["Dimensions"]
    assert call["Period"] == 900 and call["Statistics"] == ["Sum"]


def test_no_traffic_is_no_rate() -> None:
    counts = CloudWatchErrorRates(_CloudWatch({})).counts("dep-1", start=END, end=END)
    assert counts.total == 0 and counts.error_rate_pct() is None


def test_a_location_descriptor_carries_the_transfer_rate_from_home(world) -> None:  # noqa: ANN001
    """The broker prices its copies with the rate stamped here."""
    from models.runtime.drivers.base import ImageKey, TargetDescriptor

    from .. import state_builders as b

    class Rates:
        def transfer_rate(self, from_region: str, to_region: str) -> float | None:
            return {("eu-west-1", "eu-central-1"): 0.02}.get((from_region, to_region))

    world.dispatcher._transfer_rates = Rates()  # type: ignore[attr-defined]
    m = b.model()
    descriptor = TargetDescriptor(
        deployment_id="d",
        location_id="loc-a",
        driver_id="sagemaker-async",
        driver_version="1.0.0",
        profile="package",
        version="1.0.0",
        mode="async",
        image_key=ImageKey(contract="sagemaker-serving-v1", architecture="amd64"),
        endpoint_name="ml-dev-model-x",
        function_alias_arn=None,
        gateway=None,
        io=None,
        invocation_timeout_seconds=900,
        billing={"basis": "instance_hour", "region": "eu-central-1"},
    )
    away = b.deployment(m, location_id="loc-a")
    home = b.deployment(m)
    stamped = world.dispatcher._with_transfer_rate(away, descriptor)  # type: ignore[attr-defined]
    assert stamped.billing["transferPerGbUsd"] == "0.020000"
    assert world.dispatcher._with_transfer_rate(home, descriptor) is descriptor  # type: ignore[attr-defined]
    unpriced = descriptor.model_copy(update={"billing": {"region": "ap-south-1"}})
    assert world.dispatcher._with_transfer_rate(away, unpriced) is unpriced  # type: ignore[attr-defined]
