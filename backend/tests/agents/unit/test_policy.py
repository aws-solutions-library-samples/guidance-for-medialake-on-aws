"""PolicyService domain service (tests first).

Tenant agent policy defaults: a tenant with no saved policy uses fixed
defaults, and the four owner switches are off on a new tenant. Only a
tenant admin saves, and every save is versioned with an If-Match guard.
Allowed models (ref): null means every active chat model profile.

Tests first per the custom Testing Contract.

"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import policy as pol  # noqa: E402

FIXED_NOW = "2026-10-25T00:00:00+00:00"


def _clock() -> str:
    return FIXED_NOW


class FakePolicyRepo:
    def __init__(self) -> None:
        self.policies: dict[str, m.TenantAgentPolicy] = {}

    def get_policy(self, tenant_id: str) -> m.TenantAgentPolicy | None:
        return self.policies.get(tenant_id)

    def put_policy(self, policy: m.TenantAgentPolicy) -> None:
        self.policies[policy.tenant_id] = policy


class FakeModelLookup:
    """Active chat profiles, for the allowed-models resolution."""

    def __init__(self, active_chat_ids: list[str]) -> None:
        self._active = active_chat_ids

    def active_chat_profile_ids(self) -> list[str]:
        return list(self._active)


def _service(repo: FakePolicyRepo, models: FakeModelLookup | None = None) -> pol.PolicyService:
    return pol.PolicyService(
        repo,
        clock=_clock,
        models=models or FakeModelLookup(["mp-a", "mp-b", "mp-c"]),
    )


# ---------------------------------------------------------------------------
# test_policy_defaults_BR3_1 — fixed defaults before the first save
# ---------------------------------------------------------------------------


def test_policy_defaults_BR3_1() -> None:
    repo = FakePolicyRepo()
    svc = _service(repo)

    # Before any save, a read returns the fixed defaults.
    eff = svc.get_effective_policy("t-new")
    assert eff.policy_version == 0
    assert eff.user_servers_allowed is False
    assert eff.team_servers_allowed is False
    assert eff.user_skills_allowed is False
    assert eff.team_skills_allowed is False
    assert eff.allowed_model_profile_ids is None
    assert eff.memory_enabled is True
    assert eff.pause_on_unattended is True
    assert eff.high_cost_run_threshold == Decimal("5.00")
    assert eff.approval_required_actions == list(m.DEFAULT_APPROVAL_REQUIRED)
    assert eff.server_approval_defaults["user"] is m.ApproverDefault.TENANT_ADMIN
    assert eff.server_approval_defaults["tenant"] is m.ApproverDefault.NONE

    # Only a tenant admin (agents:manage) may save.
    with pytest.raises(pol.PolicyOwnerCheckFailed):
        svc.save_policy(
            "t-new",
            {"user_skills_allowed": True},
            if_match=0,
            permissions={"agents:read"},
            updated_by="u-1",
        )

    # A first save with If-Match 0 succeeds and bumps policyVersion to 1.
    saved = svc.save_policy(
        "t-new",
        {"user_skills_allowed": True, "team_servers_allowed": True},
        if_match=0,
        permissions={"agents:manage"},
        updated_by="u-1",
    )
    assert saved.policy_version == 1
    assert saved.user_skills_allowed is True
    assert saved.team_servers_allowed is True

    # A stale If-Match is refused with POLICY_CONFLICT carrying the current policy.
    with pytest.raises(pol.PolicyConflict) as ei:
        svc.save_policy(
            "t-new",
            {"user_skills_allowed": False},
            if_match=0,
            permissions={"agents:manage"},
            updated_by="u-1",
        )
    assert ei.value.current.policy_version == 1


# ---------------------------------------------------------------------------
# test_allowed_models_BR3_12 — allowed-models resolution
# ---------------------------------------------------------------------------


def test_allowed_models_BR3_12() -> None:
    repo = FakePolicyRepo()
    models = FakeModelLookup(["mp-a", "mp-b", "mp-c"])
    svc = _service(repo, models)

    # null allowed list -> every active chat profile is allowed.
    assert svc.allowed_model_profile_ids("t-1") == ["mp-a", "mp-b", "mp-c"]
    assert svc.model_allowed("t-1", "mp-a") is True

    # A saved explicit list restricts to the listed active profiles.
    svc.save_policy(
        "t-1",
        {"allowed_model_profile_ids": ["mp-a", "mp-c"]},
        if_match=0,
        permissions={"agents:manage"},
        updated_by="u-1",
    )
    assert svc.allowed_model_profile_ids("t-1") == ["mp-a", "mp-c"]
    assert svc.model_allowed("t-1", "mp-a") is True
    assert svc.model_allowed("t-1", "mp-b") is False

    # Turning the owner switches on is reflected in the entitlement helpers.
    assert svc.owner_kind_allowed("t-1", "user", "skills") is False
    svc.save_policy(
        "t-1",
        {"user_skills_allowed": True},
        if_match=1,
        permissions={"agents:manage"},
        updated_by="u-1",
    )
    assert svc.owner_kind_allowed("t-1", "user", "skills") is True
