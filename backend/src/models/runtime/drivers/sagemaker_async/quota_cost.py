"""The ``sagemaker-async`` quota and cost estimator.

* **Quota.** One check per instance type the plan requests: the Service Quotas quota
  ``<instance type> for endpoint usage`` in the location's account and region. Usage
  comes from the quota's own ``UsageMetric`` (``AWS/Usage``); a quota that cannot be read,
  or has no usage metric, is reported with ``available=None, ok=None`` — unknown, never
  guessed.
* **Cost.** The on-demand hosting price of the first instance type from the AWS Price
  List for the region: ``runtime_per_hour`` is that rate (the active rate) and
  ``fixed_per_month`` is the rate × the minimum capacity, which is 0 for a
  scale-to-zero endpoint. A price that cannot be found makes the estimate ``unpriced``.
* **Latency.** ``unknown`` unless the profile's measured trust evidence supplies every
  component (any missing component makes the estimate unknown).

Read-only: no mutation of any kind.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from ..base import (
    CostEstimate,
    LatencyEstimate,
    Location,
    Plan,
    Preflight,
    QuotaCheck,
    QuotaCostAdapter,
    QuotaRequest,
)
from .clients import SageMakerClients

__all__ = [
    "QUOTA_SERVICE",
    "SageMakerQuotaCost",
    "endpoint_quota_name",
    "hourly_price",
]

QUOTA_SERVICE = "sagemaker"
_PRICE_SERVICE = "AmazonSageMaker"
_HOURS_PER_MONTH = 730
# ListServiceQuotas returns 20 per page by default and allows at most 100. SageMaker has
# ~2400 quotas, so the default takes ~126 calls and 100 takes ~26.
_QUOTAS_PAGE_SIZE = 100


def endpoint_quota_name(instance_type: str) -> str:
    return f"{instance_type} for endpoint usage"


def _all_pages(call: Callable[..., dict[str, Any]], key: str, **kwargs: Any) -> list[Any]:
    out: list[Any] = []
    token: str | None = None
    while True:
        resp = call(**kwargs, **({"NextToken": token} if token else {}))
        out += resp.get(key, [])
        token = resp.get("NextToken")
        if not token:
            return out


def hourly_price(price_list: Iterable[str | dict[str, Any]]) -> float | None:
    """The on-demand USD hourly hosting rate in a ``GetProducts`` ``PriceList``, if any.

    SageMaker products for real-time and async hosting carry ``usagetype``
    ``<REGION>-Host:<instance>`` (``component`` ``Hosting`` in newer lists); training,
    notebooks and batch transform are excluded.
    """
    for raw in price_list:
        product = json.loads(raw) if isinstance(raw, str) else raw
        attrs = product.get("product", {}).get("attributes", {})
        usage = str(attrs.get("usagetype", ""))
        if "Host:" not in usage and str(attrs.get("component", "")).lower() != "hosting":
            continue
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dim in term.get("priceDimensions", {}).values():
                usd = dim.get("pricePerUnit", {}).get("USD")
                try:
                    price = float(usd)
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    return price
    return None


class SageMakerQuotaCost(QuotaCostAdapter):
    def __init__(
        self,
        clients: SageMakerClients,
        *,
        measured_latency: LatencyEstimate | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._clients = clients
        self._latency = measured_latency
        self._now = now

    def preflight(self, location: Location, plan: Plan) -> Preflight:
        del location  # the clients are already bound to the location's account and region
        requests = [q for q in plan.quota_requests if q.service == QUOTA_SERVICE]
        return Preflight(
            quota_checks=self._quota_checks(requests),
            cost=self._cost(plan),
            latency=self._latency_estimate(),
        )

    # -- quota -----------------------------------------------------------------------

    def _quota_checks(self, requests: list[QuotaRequest]) -> list[QuotaCheck]:
        if not requests:
            return []
        try:
            quotas = {
                q.get("QuotaName"): q
                for q in _all_pages(
                    self._clients.service_quotas.list_service_quotas,
                    "Quotas",
                    ServiceCode=QUOTA_SERVICE,
                    MaxResults=_QUOTAS_PAGE_SIZE,
                )
            }
        except Exception:  # noqa: BLE001 — unreadable quota is reported unknown, never guessed
            quotas = {}
        return [self._check(req, quotas.get(req.quota)) for req in requests]

    def _check(self, req: QuotaRequest, quota: dict[str, Any] | None) -> QuotaCheck:
        unknown = QuotaCheck(
            service=req.service, quota=req.quota, required=req.amount, available=None, ok=None
        )
        if quota is None or quota.get("Value") is None:
            return unknown
        usage = self._usage(quota.get("UsageMetric"))
        if usage is None:
            return unknown
        available = max(int(float(quota["Value"]) - usage), 0)
        return QuotaCheck(
            service=req.service,
            quota=req.quota,
            required=req.amount,
            available=available,
            ok=req.amount <= available,
        )

    def _usage(self, metric: dict[str, Any] | None) -> float | None:
        if not metric or not metric.get("MetricName"):
            return None
        stat = metric.get("MetricStatisticRecommendation") or "Maximum"
        end = self._now()
        try:
            resp = self._clients.cloudwatch.get_metric_statistics(
                Namespace=metric.get("MetricNamespace", "AWS/Usage"),
                MetricName=metric["MetricName"],
                Dimensions=[
                    {"Name": k, "Value": v}
                    for k, v in (metric.get("MetricDimensions") or {}).items()
                ],
                StartTime=end - timedelta(minutes=15),
                EndTime=end,
                Period=300,
                Statistics=[stat],
            )
        except Exception:  # noqa: BLE001 — unreadable usage is unknown
            return None
        points = [p.get(stat) for p in resp.get("Datapoints", []) if p.get(stat) is not None]
        # No datapoint in the window: nothing of this type is running.
        return max(points) if points else 0.0

    def endpoint_quota_report(self, instance_types: list[str], amount: int = 1) -> list[dict]:
        """Per instance type: whether the region offers it for endpoints and how many are free.

        ``offered`` is False when Service Quotas lists no ``<type> for endpoint usage`` quota
        (the region does not host it), None when the list could not be read. ``available`` is
        None when the usage is unknown. Read by a satellite's agent for previews.
        """
        try:
            names = {
                q.get("QuotaName"): q
                for q in _all_pages(
                    self._clients.service_quotas.list_service_quotas,
                    "Quotas",
                    ServiceCode=QUOTA_SERVICE,
                    MaxResults=_QUOTAS_PAGE_SIZE,
                )
            }
            readable = True
        except Exception:  # noqa: BLE001 - unknown, never guessed
            names, readable = {}, False
        out = []
        for t in instance_types:
            req = QuotaRequest(service=QUOTA_SERVICE, quota=endpoint_quota_name(t), amount=amount)
            quota = names.get(req.quota)
            check = self._check(req, quota)
            out.append(
                {
                    "instanceType": t,
                    "offered": (quota is not None) if readable else None,
                    "limit": float(quota["Value"])
                    if quota and quota.get("Value") is not None
                    else None,
                    "available": check.available,
                    "ok": check.ok,
                }
            )
        return out

    # -- cost ------------------------------------------------------------------------

    def _cost(self, plan: Plan) -> CostEstimate | Literal["unpriced"]:
        region = next((s.params.get("region") for s in plan.steps if s.params.get("region")), None)
        types = next(
            (s.params.get("instance_types") for s in plan.steps if s.params.get("instance_types")),
            None,
        )
        if not region or not types:
            return "unpriced"
        try:
            products = _all_pages(
                self._clients.pricing.get_products,
                "PriceList",
                ServiceCode=_PRICE_SERVICE,
                FormatVersion="aws_v1",
                Filters=[
                    {"Type": "TERM_MATCH", "Field": "regionCode", "Value": region},
                    {"Type": "TERM_MATCH", "Field": "instanceName", "Value": types[0]},
                ],
            )
        except Exception:  # noqa: BLE001 — a missing price is shown as unpriced
            return "unpriced"
        rate = hourly_price(products)
        if rate is None:
            return "unpriced"
        min_capacity = 0  # scale to zero
        return CostEstimate(
            fixed_per_month=round(rate * min_capacity * _HOURS_PER_MONTH, 4),
            runtime_per_hour=rate,
        )

    # -- latency ---------------------------------------------------------------------

    def _latency_estimate(self) -> LatencyEstimate | Literal["unknown"]:
        m = self._latency
        if m is None or any(v is None for v in m.model_dump().values()):
            return "unknown"
        return m
