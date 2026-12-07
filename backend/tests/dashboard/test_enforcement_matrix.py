"""F4.9 enforcement matrix — table-driven tests over domain/services.py.

Every combination of enforcement flags × tier presence, asserting BOTH the
resolution result (which tier resolves) and write authorization (whether user
customization is allowed). Plus the retained-inert transitions of F4.7.
"""

from __future__ import annotations

import pytest
from domain.models import (
    DefaultPointer,
    PersonalDashboard,
    PlatformDefault,
    PlatformEnforcement,
    TenantEnforcement,
    TenantStandard,
)
from domain.services import (
    TIER_PLATFORM_DEFAULT,
    TIER_TENANT_STANDARD,
    TIER_USER,
    is_user_customization_allowed,
    resolve_dashboard,
)


def _platform(allow_ts=True, allow_uc=True):
    return PlatformDefault(
        widgets=[],
        enforcement=PlatformEnforcement(
            allow_tenant_standard=allow_ts,
            allow_user_customization=allow_uc,
        ),
        version=1,
    )


def _tenant(allow_uc=True):
    return TenantStandard(
        tenant_id="t-test",
        widgets=[],
        enforcement=TenantEnforcement(allow_user_customization=allow_uc),
        version=1,
    )


def _personal(dashboard_id="d-1"):
    return PersonalDashboard(
        dashboard_id=dashboard_id,
        tenant_id="t-test",
        user_id="u-test",
        name="My Dashboard",
        version=1,
    )


def _pointer(dashboard_id="d-1"):
    return DefaultPointer(dashboard_id=dashboard_id)


# Build the full matrix: all combinations.
MATRIX = [
    {
        "plat_allow_ts": plat_allow_ts,
        "plat_allow_uc": plat_allow_uc,
        "tenant_allow_uc": tenant_allow_uc,
        "tenant_present": tenant_present,
        "personal_present": personal_present,
    }
    for plat_allow_ts in (True, False)
    for plat_allow_uc in (True, False)
    for tenant_allow_uc in (True, False)
    for tenant_present in (True, False)
    for personal_present in (True, False)
]


def _expected_tier(case):
    """Determine the expected resolution tier for a given combination."""
    # User tier resolves when: platform allows UC AND (no tenant standard OR
    # the tenant allows UC) AND a personal default exists.
    user_allowed = case["plat_allow_uc"] and (not case["tenant_present"] or case["tenant_allow_uc"])
    if user_allowed and case["personal_present"]:
        return TIER_USER

    # Tenant tier resolves when: platform allows tenant standards AND one exists.
    if case["plat_allow_ts"] and case["tenant_present"]:
        return TIER_TENANT_STANDARD

    return TIER_PLATFORM_DEFAULT


def _expected_write_allowed(case):
    """Whether user customization (create/update/delete) should be allowed."""
    return case["plat_allow_uc"] and (not case["tenant_present"] or case["tenant_allow_uc"])


_IDS = [
    "ts={plat_allow_ts}_uc={plat_allow_uc}_tuc={tenant_allow_uc}"
    "_tp={tenant_present}_pp={personal_present}".format(**c)
    for c in MATRIX
]


@pytest.mark.parametrize("case", MATRIX, ids=_IDS)
class TestEnforcementMatrix:
    def test_resolution_tier(self, case):
        platform = _platform(allow_ts=case["plat_allow_ts"], allow_uc=case["plat_allow_uc"])
        tenant = _tenant(allow_uc=case["tenant_allow_uc"]) if case["tenant_present"] else None
        personal = _personal() if case["personal_present"] else None
        pointer = _pointer() if case["personal_present"] else None

        result = resolve_dashboard(personal, pointer, tenant, platform)
        expected = _expected_tier(case)
        assert result.source_tier == expected, (
            f"Expected tier={expected}, got {result.source_tier} for case {case}"
        )

    def test_resolved_dashboard_matches_tier(self, case):
        """The resolved record must be the record of the winning tier."""
        platform = _platform(allow_ts=case["plat_allow_ts"], allow_uc=case["plat_allow_uc"])
        tenant = _tenant(allow_uc=case["tenant_allow_uc"]) if case["tenant_present"] else None
        personal = _personal() if case["personal_present"] else None
        pointer = _pointer() if case["personal_present"] else None

        result = resolve_dashboard(personal, pointer, tenant, platform)
        expected = _expected_tier(case)
        if expected == TIER_USER:
            assert result.dashboard is personal
        elif expected == TIER_TENANT_STANDARD:
            assert result.dashboard is tenant
        else:
            assert result.dashboard is platform

    def test_write_authorization(self, case):
        platform = _platform(allow_ts=case["plat_allow_ts"], allow_uc=case["plat_allow_uc"])
        tenant = _tenant(allow_uc=case["tenant_allow_uc"]) if case["tenant_present"] else None

        allowed = is_user_customization_allowed(platform, tenant)
        expected = _expected_write_allowed(case)
        assert allowed == expected, (
            f"Expected write_allowed={expected}, got {allowed} for case {case}"
        )

    def test_resolution_carries_effective_enforcement(self, case):
        """The resolution result's enforcement mirrors write authorization,
        so a single /dashboards/active read tells the frontend whether to
        show edit affordances."""
        platform = _platform(allow_ts=case["plat_allow_ts"], allow_uc=case["plat_allow_uc"])
        tenant = _tenant(allow_uc=case["tenant_allow_uc"]) if case["tenant_present"] else None
        personal = _personal() if case["personal_present"] else None
        pointer = _pointer() if case["personal_present"] else None

        result = resolve_dashboard(personal, pointer, tenant, platform)
        assert result.enforcement.allow_user_customization == _expected_write_allowed(case)


class TestResolutionEdges:
    def test_personal_without_pointer_does_not_resolve_user_tier(self):
        """A personal dashboard with no DEFAULT pointer never wins resolution —
        the pointer is the single source of truth for the personal default."""
        platform = _platform()
        result = resolve_dashboard(_personal(), None, None, platform)
        assert result.source_tier == TIER_PLATFORM_DEFAULT

    def test_pointer_without_personal_falls_through(self):
        """A dangling pointer (record deleted) falls through to governing tiers."""
        platform = _platform()
        tenant = _tenant()
        result = resolve_dashboard(None, _pointer(), tenant, platform)
        assert result.source_tier == TIER_TENANT_STANDARD

    def test_pointer_shadow_mismatch_does_not_resolve_user_tier(self):
        """The personal record (a denormalized shadow read) wins only when it
        matches the pointer — a stale shadow from a racing default switch must
        never be served as the active dashboard."""
        platform = _platform()
        tenant = _tenant()
        result = resolve_dashboard(_personal("d-old"), _pointer("d-new"), tenant, platform)
        assert result.source_tier == TIER_TENANT_STANDARD
        assert result.dashboard is tenant

    def test_pointer_shadow_mismatch_falls_to_platform_without_tenant(self):
        platform = _platform()
        result = resolve_dashboard(_personal("d-old"), _pointer("d-new"), None, platform)
        assert result.source_tier == TIER_PLATFORM_DEFAULT

    def test_pointer_shadow_match_resolves_user_tier(self):
        platform = _platform()
        personal = _personal("d-1")
        result = resolve_dashboard(personal, _pointer("d-1"), _tenant(), platform)
        assert result.source_tier == TIER_USER
        assert result.dashboard is personal

    def test_no_platform_default_still_terminates(self):
        """Resolution always terminates: with nothing present a default
        PlatformDefault is synthesized."""
        result = resolve_dashboard(None, None, None, None)
        assert result.source_tier == TIER_PLATFORM_DEFAULT
        assert isinstance(result.dashboard, PlatformDefault)

    def test_customization_allowed_when_both_tiers_absent(self):
        assert is_user_customization_allowed(None, None) is True


class TestRetainedInert:
    """F4.7: enforcement transitions are non-destructive."""

    def test_disable_customization_resolution_skips_user_tier(self):
        """When UC disabled, resolution skips the user tier even though a
        personal default and pointer exist."""
        platform = _platform(allow_uc=False)
        result = resolve_dashboard(_personal(), _pointer(), None, platform)
        assert result.source_tier == TIER_PLATFORM_DEFAULT

    def test_disable_customization_personal_dashboards_still_exist(self):
        """Personal dashboards are retained (not deleted) when UC is disabled:
        resolution skips them, but the records remain readable."""
        platform = _platform(allow_uc=False)
        personal = _personal()
        result = resolve_dashboard(personal, _pointer(), None, platform)
        assert result.source_tier == TIER_PLATFORM_DEFAULT
        # The record itself is untouched — retained-inert, listable read-only.
        assert personal.dashboard_id == "d-1"
        assert personal.name == "My Dashboard"

    def test_tenant_disable_customization_skips_user_tier(self):
        """Tenant-level flag alone (platform permissive) also gates the user tier."""
        platform = _platform(allow_uc=True)
        tenant = _tenant(allow_uc=False)
        result = resolve_dashboard(_personal(), _pointer(), tenant, platform)
        assert result.source_tier == TIER_TENANT_STANDARD
        assert result.enforcement.allow_user_customization is False

    def test_reenable_customization_restores_behavior(self):
        """Re-enabling UC restores the prior default behavior with the same
        untouched personal records."""
        personal = _personal()
        pointer = _pointer()

        # First: disabled — resolution falls to the platform default.
        platform_off = _platform(allow_uc=False)
        result_off = resolve_dashboard(personal, pointer, None, platform_off)
        assert result_off.source_tier == TIER_PLATFORM_DEFAULT

        # Then: re-enabled — the same personal/pointer resolve to the user tier.
        platform_on = _platform(allow_uc=True)
        result_on = resolve_dashboard(personal, pointer, None, platform_on)
        assert result_on.source_tier == TIER_USER
        assert result_on.dashboard is personal

    def test_tenant_reenable_customization_restores_behavior(self):
        personal = _personal()
        pointer = _pointer()
        platform = _platform()

        result_off = resolve_dashboard(personal, pointer, _tenant(allow_uc=False), platform)
        assert result_off.source_tier == TIER_TENANT_STANDARD

        result_on = resolve_dashboard(personal, pointer, _tenant(allow_uc=True), platform)
        assert result_on.source_tier == TIER_USER

    def test_tenant_standard_retained_when_platform_disallows(self):
        """A tenant standard existing while allow_tenant_standard=false is
        retained but skipped in resolution."""
        platform = _platform(allow_ts=False, allow_uc=True)
        tenant = _tenant(allow_uc=True)

        # Resolution skips the tenant tier when a personal default exists.
        result = resolve_dashboard(_personal(), _pointer(), tenant, platform)
        assert result.source_tier == TIER_USER

        # Without a personal default: falls to platform, not tenant.
        result2 = resolve_dashboard(None, None, tenant, platform)
        assert result2.source_tier == TIER_PLATFORM_DEFAULT

        # The tenant standard record itself is untouched.
        assert tenant.tenant_id == "t-test"

    def test_reallow_tenant_standard_restores_resolution(self):
        tenant = _tenant()
        result_off = resolve_dashboard(None, None, tenant, _platform(allow_ts=False))
        assert result_off.source_tier == TIER_PLATFORM_DEFAULT

        result_on = resolve_dashboard(None, None, tenant, _platform(allow_ts=True))
        assert result_on.source_tier == TIER_TENANT_STANDARD
        assert result_on.dashboard is tenant

    def test_disallowed_tenant_standard_still_gates_customization(self):
        """allow_tenant_standard=false does NOT neutralize the tenant's
        allow_user_customization flag for writes — enforcement flags are
        evaluated independently of resolution eligibility."""
        platform = _platform(allow_ts=False, allow_uc=True)
        tenant = _tenant(allow_uc=False)
        assert is_user_customization_allowed(platform, tenant) is False


class TestDeleteAuthorization:
    """F4.9 matrix coverage for delete authorization — retained-inert personal
    dashboards must not be deletable when customization is disabled."""

    def test_delete_blocked_when_platform_disables_uc(self):
        platform = _platform(allow_uc=False)
        assert is_user_customization_allowed(platform, None) is False

    def test_delete_blocked_when_tenant_disables_uc(self):
        platform = _platform(allow_uc=True)
        tenant = _tenant(allow_uc=False)
        assert is_user_customization_allowed(platform, tenant) is False

    def test_delete_allowed_when_both_tiers_permit(self):
        platform = _platform(allow_uc=True)
        tenant = _tenant(allow_uc=True)
        assert is_user_customization_allowed(platform, tenant) is True

    def test_delete_allowed_when_no_governing_tiers(self):
        assert is_user_customization_allowed(None, None) is True

    def test_set_default_blocked_mirrors_delete_authorization(self):
        """set-default is a personal-dashboard write — same gate as delete."""
        platform = _platform(allow_uc=False)
        assert is_user_customization_allowed(platform, None) is False

        platform_on = _platform(allow_uc=True)
        tenant_off = _tenant(allow_uc=False)
        assert is_user_customization_allowed(platform_on, tenant_off) is False
