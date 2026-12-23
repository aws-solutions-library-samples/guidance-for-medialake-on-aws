"""Tests for shared_utilities.tenant_guard: the repository-level PK check."""

import pytest
from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.tenant_guard import validate_tenant_pk


class TestValidateTenantPk:
    def test_valid_pk(self):
        validate_tenant_pk("TENANT#t-1#TEAM#team-1", "t-1")  # should not raise

    def test_invalid_pk_wrong_tenant(self):
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("TENANT#t-2#TEAM#team-1", "t-1")

    def test_invalid_pk_no_prefix(self):
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("USER#u-1", "t-1")

    def test_empty_pk(self):
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("", "t-1")

    def test_pk_with_hash_separator(self):
        """PK must start with TENANT#{expected}# (trailing hash matters)."""
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("TENANT#t-10#TEAM#x", "t-1")


def test_the_route_level_guard_is_gone():
    """enforce_tenant_isolation had no production caller and was deleted."""
    import shared_utilities.tenant_guard as tg

    for name in ("enforce_tenant_isolation", "skip_tenant_validation", "add_to_allowlist"):
        assert not hasattr(tg, name), name
