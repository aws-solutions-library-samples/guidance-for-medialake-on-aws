"""Latency, cost and budget rules."""

from __future__ import annotations

from datetime import timedelta

import pytest

from models.runtime.state.entities import MemberEvaluation, PlacementPreview
from models.runtime.state.enums import PreviewOperation, PreviewStatus
from models.runtime.state.estimates import (
    BUDGET_SOFT_BREACH,
    COST_UNPRICED,
    Budget,
    EstimateInputs,
    apply_estimate_rules,
    member_latency,
)
from models.runtime.state.identity import new_id
from models.runtime.state.placement import PlacementConstraints

from . import state_builders as b

EVIDENCE = {"metrics": {"p50_seconds": 1.2, "p95_seconds": 2.5, "cold_start_seconds": 90}}
REGIONS = {"home": "eu-west-1", "loc-same": "eu-west-1", "loc-far": "eu-central-1"}


def _preview(*locs: str, rate: float | None = 1.0) -> PlacementPreview:
    members = [b.home_member(location_id=loc) for loc in locs]
    estimates = {"runtime_per_hour_usd": rate} if rate is not None else {}
    return PlacementPreview(
        preview_id=new_id(at=b.NOW),
        operation=PreviewOperation.INSTALL,
        resolved_members=members,
        member_results=[
            MemberEvaluation(member=m, accepted=True, estimates=dict(estimates)) for m in members
        ],
        status=PreviewStatus.APPLICABLE,
        created_at=b.NOW,
        expires_at=b.NOW + timedelta(hours=1),
        ttl=int((b.NOW + timedelta(hours=1, days=7)).timestamp()),
    )


def _policy(**constraints):  # noqa: ANN003, ANN202
    return b.single_home_policy(constraints=PlacementConstraints(**constraints))


def _inputs(evidence=EVIDENCE, **kw) -> EstimateInputs:  # noqa: ANN001, ANN003
    return EstimateInputs(trust_evidence=evidence, home_region="eu-west-1", regions=REGIONS, **kw)


def test_latency_comes_from_measured_evidence_and_is_unknown_across_regions() -> None:
    same = member_latency(EVIDENCE, member_region="eu-west-1", home_region="eu-west-1")
    assert same == {
        "warm_p50_ms": 1200,
        "warm_p95_ms": 2500,
        "cold_start_p50_ms": 90000,
        "cold_start_p95_ms": 90000,
        "transfer_p50_ms": 0,
        "transfer_p95_ms": 0,
    }
    assert member_latency(EVIDENCE, member_region="eu-central-1", home_region="eu-west-1") is None
    assert member_latency({}, member_region="eu-west-1", home_region="eu-west-1") is None


def test_estimates_and_totals_are_added() -> None:
    out = apply_estimate_rules(_preview("home", "loc-same"), _policy(), _inputs())
    assert out.status == PreviewStatus.APPLICABLE
    first = out.member_results[0].estimates
    assert first["added_latency_ms"] == 0 and first["projected_per_month_usd"] == 730.0
    assert out.totals == {
        "projected_per_month_usd": 1460.0,
        "storage_per_month_usd": "unpriced",
        "transfer_ceiling_per_month_usd": 0.0,
        "total_per_month_usd": 1460.0,
        "members": 2,
    }
    assert out.warnings == []


@pytest.mark.parametrize(
    ("locs", "evidence", "limit", "refused"),
    [
        (("home", "loc-same"), EVIDENCE, 0, False),  # same region: 0 ms added
        (("home", "loc-far"), EVIDENCE, 500, True),  # cross-region transfer unknown
        (("home",), {}, 500, True),  # no measurement: unknown
    ],
)
def test_max_added_latency_refuses_over_or_unknown(locs, evidence, limit, refused) -> None:  # noqa: ANN001
    out = apply_estimate_rules(
        _preview(*locs), _policy(max_added_latency_ms=limit), _inputs(evidence)
    )
    assert (out.status == PreviewStatus.REFUSED) is refused
    if refused:
        assert out.refusal_code == "LATENCY_CONSTRAINT_VIOLATED"


def test_max_monthly_cost_and_unpriced_members() -> None:
    over = apply_estimate_rules(_preview("home"), _policy(max_monthly_cost_usd=100), _inputs())
    assert over.refusal_code == "COST_CONSTRAINT_VIOLATED"
    under = apply_estimate_rules(_preview("home"), _policy(max_monthly_cost_usd=1000), _inputs())
    assert under.status == PreviewStatus.APPLICABLE
    unpriced = apply_estimate_rules(_preview("home", rate=None), _policy(), _inputs())
    assert unpriced.status == PreviewStatus.APPLICABLE and unpriced.warnings == [COST_UNPRICED]
    capped = apply_estimate_rules(
        _preview("home", rate=None), _policy(max_monthly_cost_usd=1000), _inputs()
    )
    assert capped.refusal_code == "COST_CONSTRAINT_VIOLATED"


def test_budget_soft_breach_warns_and_hard_limit_refuses() -> None:
    soft = apply_estimate_rules(
        _preview("home"), _policy(), _inputs(budget=Budget(soft_usd=1000), other_spend_usd=500)
    )
    assert soft.status == PreviewStatus.APPLICABLE and soft.warnings == [BUDGET_SOFT_BREACH]
    hard = apply_estimate_rules(
        _preview("home"),
        _policy(),
        _inputs(budget=Budget(soft_usd=1000, hard_usd=1200), other_spend_usd=500),
    )
    assert hard.refusal_code == "BUDGET_EXCEEDED"
    fine = apply_estimate_rules(
        _preview("home"), _policy(), _inputs(budget=Budget(soft_usd=5000), other_spend_usd=500)
    )
    assert fine.warnings == []
    # Spend that cannot be priced cannot be checked against a hard limit.
    unknown = apply_estimate_rules(
        _preview("home"), _policy(), _inputs(budget=Budget(hard_usd=5000), other_spend_usd=None)
    )
    assert unknown.refusal_code == "BUDGET_EXCEEDED"


# ---------------------------------------------------------------------------
# Storage and transfer
# ---------------------------------------------------------------------------

STORED = {
    "runtime_per_hour_usd": 1.0,
    "storage_bundle_gb": 30.0,
    "storage_image_gb": 10.0,
    "storage_bundle_per_gb_month_usd": 0.0245,
    "storage_image_per_gb_month_usd": 0.10,
}


def _stored_preview(*locs: str, transfer: float = 0.02) -> PlacementPreview:
    p = _preview(*locs)
    results = [
        r.model_copy(
            update={
                "estimates": {
                    **STORED,
                    "transfer_per_gb_usd": 0.0
                    if REGIONS[r.member.location_id] == "eu-west-1"
                    else transfer,
                }
            }
        )
        for r in p.member_results
    ]
    return p.model_copy(update={"member_results": results})


def test_storage_is_priced_and_the_bundle_counts_once_per_location() -> None:
    # Two members in home (a dual-runtime model) share one bundle; each has its own image.
    out = apply_estimate_rules(_stored_preview("home", "home", "loc-far"), _policy(), _inputs())
    first, second, far = (r.estimates for r in out.member_results)
    assert first["storage_per_month_usd"] == round(30 * 0.0245 + 10 * 0.10, 4)  # 1.735
    assert second["storage_per_month_usd"] == 1.0  # image only
    assert far["storage_per_month_usd"] == 1.735
    assert out.totals["storage_per_month_usd"] == round(1.735 + 1.0 + 1.735, 4)


def test_an_unknown_size_leaves_storage_unpriced_without_a_warning() -> None:
    p = _stored_preview("home")
    r = p.member_results[0]
    est = {k: v for k, v in r.estimates.items() if k != "storage_image_gb"}
    p = p.model_copy(update={"member_results": [r.model_copy(update={"estimates": est})]})
    out = apply_estimate_rules(p, _policy(), _inputs())
    assert out.totals["storage_per_month_usd"] == "unpriced"
    assert out.totals["total_per_month_usd"] == 730.0  # runtime only
    assert out.warnings == []


def test_the_transfer_ceiling_needs_a_daily_cap() -> None:
    uncapped = apply_estimate_rules(_stored_preview("home", "loc-far"), _policy(), _inputs())
    assert uncapped.totals["transfer_ceiling_per_month_usd"] == "unbounded"
    capped = apply_estimate_rules(
        _stored_preview("home", "loc-far"),
        _policy(max_cross_region_transfer_gb_per_day=10),
        _inputs(),
    )
    assert capped.totals["transfer_ceiling_per_month_usd"] == 6.0  # 10 GB x 30 x 0.02
    expected = round(1460.0 + 2 * 1.735 + 6.0, 2)
    assert capped.totals["total_per_month_usd"] == expected
    same = apply_estimate_rules(_stored_preview("home", "loc-same"), _policy(), _inputs())
    assert same.totals["transfer_ceiling_per_month_usd"] == 0.0


def test_the_cost_constraint_counts_storage_and_transfer() -> None:
    policy = _policy(max_monthly_cost_usd=1465, max_cross_region_transfer_gb_per_day=10)
    out = apply_estimate_rules(_stored_preview("home", "loc-far"), policy, _inputs())
    # The runtime alone (1460) fits; with storage and the transfer ceiling it does not.
    assert out.status == PreviewStatus.REFUSED
    assert out.refusal_code == "COST_CONSTRAINT_VIOLATED"
    assert "1469.47 USD" in (out.refusal_message or "")
