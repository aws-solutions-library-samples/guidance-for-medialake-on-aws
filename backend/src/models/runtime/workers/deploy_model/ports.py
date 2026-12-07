"""The worker's outbound ports: audit, metrics and the artifact store.

The dispatcher reaches AWS only through the runtime table, the driver and these ports,
so each has an injectable interface and one production adapter:

* :class:`AuditSink` → :class:`EventBridgeAuditSink`: the existing audit indexer path,
  shared with ``modelctl-api`` and defined in :mod:`...audit` (re-exported here). Every
  worker event carries tenant ``PLATFORM`` and a ``system`` actor.
* :class:`MetricsSink` → :class:`PowertoolsMetricsSink`: CloudWatch metrics through
  Powertools (EMF) in :data:`METRICS_NAMESPACE`, which ``ModelRuntimeStack`` alarms on.
* :class:`ArtifactStore` → :class:`NoopArtifactStore`: deleting an ArtifactSet's staged
  prefix belongs to the build/staging finalizer. Until it lands, the worker
  calls this port and the default implementation only logs.

No module here imports an AWS SDK directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from aws_lambda_powertools import Logger

from ...audit import AuditSink, EventBridgeAuditSink

__all__ = [
    "ACTOR_DEPLOY",
    "ACTOR_RECONCILE",
    "METRICS_NAMESPACE",
    "METRICS_SERVICE",
    "ArtifactStore",
    "AuditSink",
    "EventBridgeAuditSink",
    "Metric",
    "MetricsSink",
    "NoopArtifactStore",
    "PowertoolsMetricsSink",
]

logger = Logger(child=True)

#: CloudWatch namespace of every runtime-model metric (``ModelRuntime.METRICS_NAMESPACE``
#: in infra; the worker's ``cloudwatch:PutMetricData`` grant is conditioned on it).
METRICS_NAMESPACE = "MediaLake/ModelRuntime"
#: Powertools' ``service`` dimension on every metric (the alarms match on it).
METRICS_SERVICE = "models-runtime"

#: System actors recorded in audit events.
ACTOR_DEPLOY = "models.deploy_model"
ACTOR_RECONCILE = "models.reconcile"


class Metric:
    """Metric names (``ModelRuntime.METRIC_*`` in infra)."""

    DEPLOYMENTS = "Deployments"  # dimension ``status``
    ROLLBACK_FAILED = "RollbackFailed"
    CLEANUP_PENDING = "CleanupPending"
    RESOURCE_MISSING = "ResourceMissing"
    ORPHANS_FOUND = "OrphansFound"
    # Lifecycle events, dimensions ``driverId`` and ``locationId``.
    INSTALLS = "ModelInstalls"
    INSTALL_FAILURES = "ModelInstallFailures"  # plus ``code``
    CAPACITY_WAITS = "ModelCapacityWaits"
    PROVISION_SECONDS = "ModelProvisionSeconds"
    # Reconcile gauges (alarmed on).
    FAILED_STALE = "FailedOverOneHour"
    CAPACITY_STALE = "CapacityWaitOverSixHours"
    PAST_DEADLINE = "PastDeadline"
    RECONCILE_RUNS = "ReconcileRuns"


class MetricsSink(Protocol):
    def put(
        self, name: str, value: float, *, dimensions: Mapping[str, str] | None = None
    ) -> None: ...

    def flush(self) -> None: ...


class ArtifactStore(Protocol):
    def delete_prefix(self, prefix: str) -> None: ...


class PowertoolsMetricsSink:
    """EMF metrics in :data:`METRICS_NAMESPACE`, flushed once per invocation."""

    def __init__(self) -> None:
        from aws_lambda_powertools import Metrics  # noqa: PLC0415

        self._metrics = Metrics(namespace=METRICS_NAMESPACE, service=METRICS_SERVICE)

    def put(self, name: str, value: float, *, dimensions: Mapping[str, str] | None = None) -> None:
        from aws_lambda_powertools.metrics import MetricUnit, single_metric  # noqa: PLC0415

        unit = MetricUnit.Seconds if name.endswith("Seconds") else MetricUnit.Count
        if not dimensions:
            self._metrics.add_metric(name=name, unit=unit, value=value)
            return
        with single_metric(
            name=name, unit=unit, value=value, namespace=METRICS_NAMESPACE
        ) as metric:
            metric.add_dimension(name="service", value=METRICS_SERVICE)
            for key, dim in dimensions.items():
                metric.add_dimension(name=key, value=dim)

    def flush(self) -> None:
        self._metrics.flush_metrics()


class NoopArtifactStore:
    """The finalizer owns staged-prefix deletion; this records the request only."""

    def delete_prefix(self, prefix: str) -> None:
        logger.info(
            "artifact prefix deletion deferred to the staging finalizer",
            extra={"prefix": prefix},
        )


# ---------------------------------------------------------------------------
# Per-Deployment invocation outcomes (rollout abort thresholds)
# ---------------------------------------------------------------------------

#: The Models Service worker's namespace and metric (``deployment-outcome.ts``).
OUTCOME_NAMESPACE = "MediaLake/Models"
OUTCOME_METRIC = "RuntimeInvocations"


@dataclass(frozen=True)
class OutcomeCounts:
    succeeded: int
    failed: int

    @property
    def total(self) -> int:
        return self.succeeded + self.failed

    def error_rate_pct(self) -> float | None:
        """``None`` with no invocations: no traffic is no evidence either way."""
        return None if self.total == 0 else 100.0 * self.failed / self.total


class ErrorRateSource(Protocol):
    def counts(self, deployment_id: str, *, start: datetime, end: datetime) -> OutcomeCounts: ...


class NoErrorRates:
    """No metrics wired (tests, or a deployment without the Models Service): no traffic."""

    def counts(  # noqa: D102
        self,
        deployment_id: str,  # noqa: ARG002
        *,
        start: datetime,  # noqa: ARG002
        end: datetime,  # noqa: ARG002
    ) -> OutcomeCounts:
        return OutcomeCounts(0, 0)


class TransferRates(Protocol):
    """USD per GB between two regions (0 within one; None when unpriced)."""

    def transfer_rate(self, from_region: str, to_region: str) -> float | None: ...
