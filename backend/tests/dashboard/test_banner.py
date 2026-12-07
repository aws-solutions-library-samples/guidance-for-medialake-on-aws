"""Banner computation tests for governing-update drift detection.

Pure-Python tests over ``compute_governing_update``: a personal dashboard
copied from a governing tier surfaces a banner when that tier's version has
advanced past the stamped ``source.version`` (and past any dismissal).
"""

from __future__ import annotations

from domain.models import (
    DashboardSource,
    PersonalDashboard,
    PlatformDefault,
    PlatformEnforcement,
    TenantEnforcement,
    TenantStandard,
)
from domain.services import compute_governing_update


def _dashboard(**kwargs) -> PersonalDashboard:
    defaults = {
        "dashboard_id": "d-1",
        "tenant_id": "t-1",
        "user_id": "u-1",
        "version": 1,
    }
    defaults.update(kwargs)
    return PersonalDashboard(**defaults)


def _tenant(version: int) -> TenantStandard:
    return TenantStandard(tenant_id="t-1", version=version, enforcement=TenantEnforcement())


class TestGoverningUpdate:
    def test_newer_version_produces_update(self):
        """Source tier version > copied version → governingUpdate."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=3),
        )
        result = compute_governing_update(dashboard, _tenant(5), None)
        assert result is not None
        assert result.tier == "tenant-standard"
        assert result.current_version == 5
        assert result.copied_version == 3

    def test_dismissed_suppresses_until_advances(self):
        """Dismissed at version 5 → suppressed. Version advances to 6 → shows again."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=3),
            dismissed_governing_version=5,
        )
        assert compute_governing_update(dashboard, _tenant(5), None) is None

        result = compute_governing_update(dashboard, _tenant(6), None)
        assert result is not None
        assert result.current_version == 6
        assert result.copied_version == 3

    def test_dismissal_below_current_does_not_suppress(self):
        """A dismissal recorded at an older version than the current governing
        version does not hide the banner."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=3),
            dismissed_governing_version=4,
        )
        result = compute_governing_update(dashboard, _tenant(5), None)
        assert result is not None
        assert result.current_version == 5

    def test_source_type_copy_never_shows_banner(self):
        """source.type == 'copy' (copied from another personal dashboard) →
        no banner ever, regardless of governing-tier versions."""
        dashboard = _dashboard(
            source=DashboardSource(type="copy", id="d-other", version=1),
        )
        assert compute_governing_update(dashboard, _tenant(10), None) is None

    def test_no_source_never_shows_banner(self):
        """Blank dashboard (no governing source) → no banner."""
        dashboard = _dashboard()
        assert compute_governing_update(dashboard, _tenant(10), None) is None

    def test_source_tier_deleted_never_shows_banner(self):
        """Source tier record deleted (e.g. tenant standard removed) → no banner."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=3),
        )
        assert compute_governing_update(dashboard, None, None) is None

    def test_platform_source_deleted_never_shows_banner(self):
        dashboard = _dashboard(
            source=DashboardSource(type="platform-default", id="platform-default", version=2),
        )
        assert compute_governing_update(dashboard, _tenant(10), None) is None

    def test_platform_default_source_produces_update(self):
        """Platform-default source with a newer version → governingUpdate."""
        dashboard = _dashboard(
            source=DashboardSource(type="platform-default", id="platform-default", version=2),
        )
        platform = PlatformDefault(version=5, enforcement=PlatformEnforcement())
        result = compute_governing_update(dashboard, None, platform)
        assert result is not None
        assert result.tier == "platform-default"
        assert result.current_version == 5
        assert result.copied_version == 2

    def test_current_version_no_banner(self):
        """Copied version == current version → no banner."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=5),
        )
        assert compute_governing_update(dashboard, _tenant(5), None) is None

    def test_older_governing_version_no_banner(self):
        """Governing version behind the stamped version (e.g. restored history)
        → no banner."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=5),
        )
        assert compute_governing_update(dashboard, _tenant(4), None) is None

    def test_tier_is_copied_from_tier_not_currently_governing(self):
        """The banner compares against the tier the dashboard was copied FROM.
        A tenant-standard-sourced dashboard ignores platform-default drift."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=5),
        )
        platform = PlatformDefault(version=99, enforcement=PlatformEnforcement())
        assert compute_governing_update(dashboard, _tenant(5), platform) is None

    def test_adopt_restamps_and_clears_banner(self):
        """Adopt (reset) re-stamps source.version to the current governing
        version, which clears the banner."""
        dashboard = _dashboard(
            source=DashboardSource(type="tenant-standard", id="TENANT#t-1", version=3),
        )
        tenant = _tenant(5)
        assert compute_governing_update(dashboard, tenant, None) is not None

        adopted = dashboard.model_copy(deep=True)
        adopted.source.version = tenant.version
        assert compute_governing_update(adopted, tenant, None) is None
