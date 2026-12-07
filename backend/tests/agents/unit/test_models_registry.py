"""ModelRegistry domain service (tests first).

Model profiles are operator-curated: a retired profile is
never offered or accepted again, and its providerModelId is not checked against
the models catalogue. List summaries and the operator-only
restrictedTenantCount.

Tests first per the custom Testing Contract.

"""

from __future__ import annotations

import sys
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
from domain import models_registry as mr  # noqa: E402

FIXED_NOW = "2026-10-25T00:00:00+00:00"


def _clock() -> str:
    return FIXED_NOW


class FakeModelRepo:
    def __init__(self) -> None:
        self.profiles: dict[str, m.ModelProfile] = {}
        # platform counts: tenants with an allowed list, and per
        # profile how many of those lists name it.
        self.tenants_with_allowed_list = 0
        self.profile_in_list_counts: dict[str, int] = {}

    def get_profile(self, model_profile_id: str) -> m.ModelProfile | None:
        return self.profiles.get(model_profile_id)

    def put_profile(self, profile: m.ModelProfile) -> None:
        self.profiles[profile.model_profile_id] = profile

    def list_profiles(self) -> list[m.ModelProfile]:
        return list(self.profiles.values())

    def restricted_counts(self) -> tuple[int, dict[str, int]]:
        return self.tenants_with_allowed_list, dict(self.profile_in_list_counts)


def _service(repo: FakeModelRepo) -> mr.ModelRegistryService:
    return mr.ModelRegistryService(repo, clock=_clock)


# ---------------------------------------------------------------------------
# test_model_profiles_BR4_12 — operator-curated profiles
# ---------------------------------------------------------------------------


def test_model_profiles_BR4_12() -> None:
    repo = FakeModelRepo()
    svc = _service(repo)

    # Only an operator (platform.agents:manage) may create a profile.
    with pytest.raises(mr.ModelOwnerCheckFailed):
        svc.create_profile(
            display_name="Claude",
            provider_model_id="anthropic.claude",
            permissions={"agents:manage"},
        )
    profile = svc.create_profile(
        display_name="Claude",
        provider_model_id="anthropic.claude",
        permissions={"platform.agents:manage"},
    )
    assert profile.status is m.ModelStatus.ACTIVE
    assert profile.chat is True
    # providerModelId is the operator's and is not validated against a catalogue.
    assert profile.provider_model_id == "anthropic.claude"

    # Retiring a profile keeps it stored but marks it retired.
    retired = svc.retire_profile(profile.model_profile_id, permissions={"platform.agents:manage"})
    assert retired.status is m.ModelStatus.RETIRED

    # A retired profile is not offered in chat options: offered() lists
    # only active chat profiles.
    svc.create_profile(
        display_name="Active one",
        provider_model_id="prov.active",
        permissions={"platform.agents:manage"},
    )
    offered_ids = {p.model_profile_id for p in svc.offered_profiles()}
    assert profile.model_profile_id not in offered_ids


# ---------------------------------------------------------------------------
# test_list_summaries_FR3_2 — list summaries and operator-only restrictedTenantCount
# ---------------------------------------------------------------------------


def test_list_summaries_FR3_2() -> None:
    repo = FakeModelRepo()
    svc = _service(repo)

    a = svc.create_profile(
        display_name="A", provider_model_id="p.a", permissions={"platform.agents:manage"}
    )
    b = svc.create_profile(
        display_name="B", provider_model_id="p.b", permissions={"platform.agents:manage"}
    )

    # Two tenants have an allowed list; one names A, both name B.
    repo.tenants_with_allowed_list = 2
    repo.profile_in_list_counts = {a.model_profile_id: 1, b.model_profile_id: 2}

    # An operator read carries restrictedTenantCount = tenants_with_list - in_list.
    op_items = svc.list_summaries(permissions={"platform.agents:manage"})
    by_id = {it["model_profile_id"]: it for it in op_items}
    assert by_id[a.model_profile_id]["restricted_tenant_count"] == 1  # 2 - 1
    assert by_id[b.model_profile_id]["restricted_tenant_count"] == 0  # 2 - 2

    # A non-operator read never gets the field.
    tenant_items = svc.list_summaries(permissions={"agents:read"})
    for it in tenant_items:
        assert "restricted_tenant_count" not in it
