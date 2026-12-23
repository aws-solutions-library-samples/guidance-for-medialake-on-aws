"""Unit tests for shared_utilities.tenant_guard.

Covers the repository-level ``validate_tenant_pk`` function, the module's one
export. The route-level decorator it used to carry had no production caller and
was deleted.
"""

from __future__ import annotations

import pytest
from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.tenant_guard import validate_tenant_pk


class TestValidateTenantPk:
    """Test repository-level PK validation function."""

    def test_valid_pk_passes(self) -> None:
        """No exception when PK starts with the expected tenant prefix."""
        validate_tenant_pk("TENANT#t-abc#USER#u-1", "t-abc")

    def test_mismatched_tenant_raises(self) -> None:
        """TenantMismatchError raised when PK belongs to a different tenant."""
        with pytest.raises(TenantMismatchError) as exc_info:
            validate_tenant_pk("TENANT#t-abc#USER#u-1", "t-xyz")

        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "TENANT_MISMATCH"

    def test_missing_tenant_prefix_raises(self) -> None:
        """TenantMismatchError raised when PK has no TENANT# prefix."""
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("USER#u-1", "t-abc")

    def test_empty_pk_raises(self) -> None:
        """TenantMismatchError raised for empty PK string."""
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("", "t-abc")

    def test_partial_tenant_id_no_match(self) -> None:
        """PK with a prefix substring of the expected tenant does not match."""
        # "TENANT#t-ab#" is a prefix of the PK but expected is "t-abc"
        with pytest.raises(TenantMismatchError):
            validate_tenant_pk("TENANT#t-ab#USER#u-1", "t-abc")

    def test_error_message_contains_pk_and_tenant(self) -> None:
        """Error message includes the PK and expected tenant for debugging."""
        with pytest.raises(TenantMismatchError, match="t-xyz"):
            validate_tenant_pk("TENANT#t-abc#USER#u-1", "t-xyz")

    def test_valid_pk_with_complex_tenant_id(self) -> None:
        """Validation passes for tenant IDs with special characters."""
        validate_tenant_pk(
            "TENANT#tenant-with-dashes-123#USER#u-1",
            "tenant-with-dashes-123",
        )

    def test_returns_none_on_success(self) -> None:
        """Function returns None (no return value) on success."""
        result = validate_tenant_pk("TENANT#t-abc#USER#u-1", "t-abc")
        assert result is None
