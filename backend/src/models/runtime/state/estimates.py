"""Per-member latency and cost, constraint checks and the ML-007 budget.

* **Latency.** From the served version's measured trust evidence (``p50_seconds``,
  ``p95_seconds``, ``cold_start_seconds``). The transfer between the input's location (home) and
  the member is 0 within the home region; across regions no measurement exists yet, so it is
  unknown. Added latency is ``p95 + transfer_p95 - home_p95``; any missing component makes it
  ``unknown``. ``maxAddedLatencyMs`` refuses a member over the limit or ``unknown``.
* **Cost.** ``projected_per_month_usd`` is one instance running the whole month at the
  on-demand rate (730 h), a ceiling for a scale-to-zero endpoint. A member without a rate is
  ``unpriced`` and adds the ``COST_UNPRICED`` warning. ``maxMonthlyCostUsd`` refuses a total
  over the limit; an unpriced member cannot be checked and is refused too.
* **Storage.** The bundle's and the member's image's GB-month at the member's region rates
  (S3 Standard and ECR private). A location holds one bundle copy whatever its members, so the
  bundle is counted once per location. An unknown size or rate leaves storage ``unpriced`` in
  the totals (no warning: a Version not built yet never has an image size).
* **Transfer.** Each member shows the rate from home to its region per GB (0 within a region).
  With ``maxCrossRegionTransferGBPerDay`` set, the monthly ceiling is that cap over 30 days at
  the dearest cross-region rate; without a cap the volume is unknown and only the rate is shown.
* **Totals and constraints.** ``projected_per_month_usd`` stays the runtime ceiling.
  ``total_per_month_usd`` adds storage and the transfer ceiling when they are priced.
  ``maxMonthlyCostUsd`` checks the runtime total plus every part that is priced.
* **Budget.** When a budget is configured, the projected platform spend (the other
  installations' members plus this proposal) over the soft limit is a ``BUDGET_SOFT_BREACH``
  warning the mutating call must acknowledge; over the hard limit the preview is refused.

Pure: the caller supplies the evidence, the rates and the budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..errors import ErrorCode
from .entities import MemberEvaluation, PlacementPreview
from .enums import PreviewStatus
from .placement import PlacementPolicy

__all__ = [
    "BUDGET_SOFT_BREACH",
    "COST_UNPRICED",
    "POOL_TYPE_DROPPED",
    "HOURS_PER_MONTH",
    "Budget",
    "EstimateInputs",
    "apply_estimate_rules",
    "member_latency",
]

HOURS_PER_MONTH = 730
DAYS_PER_MONTH = 30
BUDGET_SOFT_BREACH = "BUDGET_SOFT_BREACH"
COST_UNPRICED = "COST_UNPRICED"
POOL_TYPE_DROPPED = "POOL_TYPE_DROPPED"


@dataclass(frozen=True)
class Budget:
    """The ML-007 monthly budget for runtime models (USD); either limit may be absent."""

    soft_usd: float | None = None
    hard_usd: float | None = None

    @property
    def configured(self) -> bool:
        return self.soft_usd is not None or self.hard_usd is not None


@dataclass(frozen=True)
class EstimateInputs:
    #: The served (or installed) version's trust evidence; empty when untested.
    trust_evidence: Mapping[str, Any]
    home_region: str
    #: Location ID → its region (home included).
    regions: Mapping[str, str]
    budget: Budget = Budget()
    #: The other installations' projected monthly spend; None when it could not be priced.
    other_spend_usd: float | None = 0.0


def _ms(seconds: Any) -> int | None:
    try:
        return int(round(float(seconds) * 1000))
    except (TypeError, ValueError):
        return None


def member_latency(
    evidence: Mapping[str, Any], *, member_region: str | None, home_region: str
) -> dict[str, int] | None:
    """The latency components for one member, or None when any is missing."""
    metrics = evidence.get("metrics") if isinstance(evidence, Mapping) else None
    if not isinstance(metrics, Mapping):
        return None
    p50, p95, cold = (
        _ms(metrics.get("p50_seconds")),
        _ms(metrics.get("p95_seconds")),
        _ms(metrics.get("cold_start_seconds")),
    )
    transfer = 0 if member_region and member_region == home_region else None
    values = {
        "warm_p50_ms": p50,
        "warm_p95_ms": p95,
        "cold_start_p50_ms": cold,
        "cold_start_p95_ms": cold,
        "transfer_p50_ms": transfer,
        "transfer_p95_ms": transfer,
    }
    if any(v is None for v in values.values()):
        return None
    return {k: int(v) for k, v in values.items() if v is not None}


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _storage_month(estimates: Mapping[str, Any], *, with_bundle: bool) -> float | None:
    """The member's storage per month, or None when a size or rate it needs is unknown."""
    parts = [("storage_image_gb", "storage_image_per_gb_month_usd")]
    if with_bundle:
        parts.append(("storage_bundle_gb", "storage_bundle_per_gb_month_usd"))
    total = 0.0
    for size_key, rate_key in parts:
        size, rate = _num(estimates.get(size_key)), _num(estimates.get(rate_key))
        if size is None or rate is None:
            return None
        total += size * rate
    return round(total, 4)


def _refuse(preview: PlacementPreview, code: str, message: str) -> PlacementPreview:
    return preview.model_copy(
        update={
            "status": PreviewStatus.REFUSED,
            "refusal_code": code,
            "refusal_message": message,
        }
    )


def apply_estimate_rules(
    preview: PlacementPreview, policy: PlacementPolicy | None, inputs: EstimateInputs
) -> PlacementPreview:
    """Add latency to each member's estimates, then check constraints and the budget.

    A preview refused already keeps its refusal; the estimates are still shown.
    """
    home_lat = member_latency(
        inputs.trust_evidence, member_region=inputs.home_region, home_region=inputs.home_region
    )
    results: list[MemberEvaluation] = []
    added: dict[str, int | None] = {}
    projected: dict[str, float | None] = {}
    storage: list[float | None] = []
    transfer_rates: list[float | None] = []
    bundled: set[str] = set()
    for r in preview.member_results:
        region = inputs.regions.get(r.member.location_id)
        lat = member_latency(
            inputs.trust_evidence, member_region=region, home_region=inputs.home_region
        )
        add = (
            lat["warm_p95_ms"] + lat["transfer_p95_ms"] - home_lat["warm_p95_ms"]
            if lat is not None and home_lat is not None
            else None
        )
        rate = r.estimates.get("runtime_per_hour_usd")
        month = round(float(rate) * HOURS_PER_MONTH, 2) if isinstance(rate, int | float) else None
        first_here = r.member.location_id not in bundled
        bundled.add(r.member.location_id)
        stored = _storage_month(r.estimates, with_bundle=first_here)
        storage.append(stored)
        if region is not None and region != inputs.home_region:
            transfer_rates.append(_num(r.estimates.get("transfer_per_gb_usd")))
        estimates = {
            **r.estimates,
            "latency": lat if lat is not None else "unknown",
            "added_latency_ms": add if add is not None else "unknown",
            "projected_per_month_usd": month if month is not None else "unpriced",
            "storage_per_month_usd": stored if stored is not None else "unpriced",
        }
        results.append(r.model_copy(update={"estimates": estimates}))
        added[r.member.location_id] = add
        projected[r.member.location_id] = month
    warnings = list(preview.warnings)
    for r in preview.member_results:
        warnings += [w for w in r.warnings if w not in warnings]
    total = (
        None if any(v is None for v in projected.values()) else round(sum(projected.values()), 2)
    )  # type: ignore[arg-type]
    if total is None and COST_UNPRICED not in warnings and projected:
        warnings.append(COST_UNPRICED)
    storage_total = (
        None if not storage or any(v is None for v in storage) else round(sum(storage), 4)  # type: ignore[arg-type]
    )
    cap_gb = policy.constraints.max_cross_region_transfer_gb_per_day if policy else None
    transfer_ceiling: float | None | str
    if not transfer_rates:
        transfer_ceiling = 0.0
    elif cap_gb is None:
        transfer_ceiling = "unbounded"
    elif any(r is None for r in transfer_rates):
        transfer_ceiling = None
    else:
        transfer_ceiling = round(cap_gb * DAYS_PER_MONTH * max(transfer_rates), 2)  # type: ignore[type-var]
    priced_extras = [v for v in (storage_total, transfer_ceiling) if isinstance(v, int | float)]
    grand = round(total + sum(priced_extras), 2) if total is not None else None
    out = preview.model_copy(
        update={
            "member_results": results,
            "warnings": warnings,
            "totals": {
                "projected_per_month_usd": total if total is not None else "unpriced",
                "storage_per_month_usd": storage_total if storage_total is not None else "unpriced",
                "transfer_ceiling_per_month_usd": (
                    transfer_ceiling if transfer_ceiling is not None else "unpriced"
                ),
                "total_per_month_usd": grand if grand is not None else "unpriced",
                "members": len(results),
            },
        }
    )
    if out.status != PreviewStatus.APPLICABLE or policy is None:
        return out
    constraints = policy.constraints
    limit = constraints.max_added_latency_ms
    if limit is not None:
        for loc, value in sorted(added.items()):
            if value is None or value > limit:
                shown = "unknown" if value is None else f"{value} ms"
                return _refuse(
                    out,
                    ErrorCode.LATENCY_CONSTRAINT_VIOLATED.value,
                    f"{loc}: added latency {shown} exceeds maxAddedLatencyMs {limit}",
                )
    cap = constraints.max_monthly_cost_usd
    if cap is not None and (grand is None or grand > cap):
        shown = "unpriced" if grand is None else f"{grand} USD"
        return _refuse(
            out,
            ErrorCode.COST_CONSTRAINT_VIOLATED.value,
            f"projected monthly cost {shown} exceeds maxMonthlyCostUsd {cap}",
        )
    budget = inputs.budget
    if budget.configured:
        spend = (
            None
            if grand is None or inputs.other_spend_usd is None
            else grand + inputs.other_spend_usd
        )
        if budget.hard_usd is not None and (spend is None or spend > budget.hard_usd):
            shown = "unpriced" if spend is None else f"{round(spend, 2)} USD"
            return _refuse(
                out,
                ErrorCode.BUDGET_EXCEEDED.value,
                f"projected monthly spend {shown} exceeds the hard budget {budget.hard_usd} USD",
            )
        if budget.soft_usd is not None and (spend is None or spend > budget.soft_usd):
            out = out.model_copy(update={"warnings": [*out.warnings, BUDGET_SOFT_BREACH]})
    return out
