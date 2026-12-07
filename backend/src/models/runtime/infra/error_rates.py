"""The deploy worker's error-rate source: CloudWatch reads of the Models Service's
per-Deployment outcomes (rollout abort thresholds)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import boto3

from ..workers.deploy_model.ports import OUTCOME_METRIC, OUTCOME_NAMESPACE, OutcomeCounts

__all__ = ["CloudWatchErrorRates"]


class CloudWatchErrorRates:
    """``GetMetricStatistics`` Sum of ``RuntimeInvocations`` per outcome over the window."""

    def __init__(self, client: Any | None = None, *, region: str | None = None) -> None:
        self._cw = client if client is not None else boto3.client("cloudwatch", region_name=region)

    def counts(self, deployment_id: str, *, start: datetime, end: datetime) -> OutcomeCounts:
        seconds = max(60, int((end - start).total_seconds()) // 60 * 60)

        def total(outcome: str) -> int:
            out = self._cw.get_metric_statistics(
                Namespace=OUTCOME_NAMESPACE,
                MetricName=OUTCOME_METRIC,
                Dimensions=[
                    {"Name": "DeploymentId", "Value": deployment_id},
                    {"Name": "Outcome", "Value": outcome},
                ],
                StartTime=start,
                EndTime=end,
                Period=seconds,
                Statistics=["Sum"],
            )
            return int(sum(p.get("Sum", 0) for p in out.get("Datapoints", [])))

        return OutcomeCounts(succeeded=total("succeeded"), failed=total("failed"))
