"""Tests for shared_utilities.tenant_guard module.

Covers the route-level ``enforce_tenant_isolation`` decorator, the
``skip_tenant_validation`` marker, and the allowlist management functions.

"""

from __future__ import annotations

import pytest
from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)
from shared_utilities.tenant_guard import (
    add_to_allowlist,
    enforce_tenant_isolation,
    get_allowlist,
    reset_allowlist,
    skip_tenant_validation,
    validate_tenant_pk,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _set_ctx(tenant_id: str = "t-abc", user_id: str = "u-1") -> None:
    set_request_context(RequestContext(tenant_id=tenant_id, user_id=user_id))


# ---------------------------------------------------------------------------
# Tests: enforce_tenant_isolation decorator
# ---------------------------------------------------------------------------


class TestEnforceTenantIsolation:
    """Test route-level tenant isolation decorator."""

    def setup_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    def teardown_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    def test_matching_tenant_passes(self) -> None:
        """Handler executes when JWT tenant matches resource tenant."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            return "ok"

        assert handler(tenant_id="t-abc") == "ok"

    def test_mismatched_tenant_raises_403(self) -> None:
        """TenantMismatchError raised when tenants don't match."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            return "ok"

        with pytest.raises(TenantMismatchError) as exc_info:
            handler(tenant_id="t-xyz")

        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "TENANT_MISMATCH"

    def test_error_message_contains_tenant_ids(self) -> None:
        """Error message includes both JWT and resource tenant IDs."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            return "ok"

        with pytest.raises(TenantMismatchError, match="t-abc"):
            handler(tenant_id="t-xyz")

    def test_handler_not_called_on_mismatch(self) -> None:
        """Handler body is never executed when tenants mismatch."""
        _set_ctx(tenant_id="t-abc")
        called = False

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            nonlocal called
            called = True
            return "ok"

        with pytest.raises(TenantMismatchError):
            handler(tenant_id="t-xyz")

        assert not called

    def test_preserves_handler_return_value(self) -> None:
        """Decorator passes through the handler's return value."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> dict:
            return {"data": "result", "tenant": tenant_id}

        result = handler(tenant_id="t-abc")
        assert result == {"data": "result", "tenant": "t-abc"}

    def test_getter_receives_kwargs(self) -> None:
        """resource_tenant_getter receives all handler kwargs."""
        _set_ctx(tenant_id="t-abc")

        def getter(**kwargs: str) -> str:
            return kwargs["resource_tenant"]

        @enforce_tenant_isolation(getter)
        def handler(resource_tenant: str, item_id: str) -> str:
            return f"{resource_tenant}/{item_id}"

        result = handler(resource_tenant="t-abc", item_id="item-1")
        assert result == "t-abc/item-1"


# ---------------------------------------------------------------------------
# Tests: allowlist
# ---------------------------------------------------------------------------


class TestAllowlist:
    """Test tenant-agnostic endpoint allowlist."""

    def setup_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    def teardown_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    def test_default_allowlist_contains_switch(self) -> None:
        """Default allowlist includes /me/tenants/switch."""
        allowlist = get_allowlist()
        assert "/me/tenants/switch" in allowlist

    def test_default_allowlist_contains_me_tenants(self) -> None:
        """Default allowlist includes /me/tenants."""
        allowlist = get_allowlist()
        assert "/me/tenants" in allowlist

    def test_allowlisted_path_skips_validation(self) -> None:
        """Allowlisted paths skip tenant validation even on mismatch."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            return "ok"

        # Pass _request_path to simulate the path being available
        result = handler(tenant_id="t-xyz", _request_path="/me/tenants/switch")
        assert result == "ok"

    def test_add_to_allowlist(self) -> None:
        """Custom paths can be added to the allowlist."""
        add_to_allowlist("/custom/path")
        assert "/custom/path" in get_allowlist()

    def test_reset_allowlist(self) -> None:
        """reset_allowlist restores defaults and removes custom paths."""
        add_to_allowlist("/custom/path")
        reset_allowlist()
        assert "/custom/path" not in get_allowlist()
        assert "/me/tenants/switch" in get_allowlist()

    def test_non_allowlisted_path_enforces_validation(self) -> None:
        """Non-allowlisted paths still enforce tenant validation."""
        _set_ctx(tenant_id="t-abc")

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str) -> str:
            return "ok"

        with pytest.raises(TenantMismatchError):
            handler(tenant_id="t-xyz", _request_path="/users/profile")


# ---------------------------------------------------------------------------
# Tests: skip_tenant_validation decorator
# ---------------------------------------------------------------------------


class TestSkipTenantValidation:
    """Test the skip_tenant_validation marker decorator."""

    def test_marks_function(self) -> None:
        """skip_tenant_validation sets _skip_tenant_validation attribute."""

        @skip_tenant_validation
        def handler() -> str:
            return "ok"

        assert hasattr(handler, "_skip_tenant_validation")
        assert handler._skip_tenant_validation is True

    def test_handler_still_executes(self) -> None:
        """Marked handler executes normally."""

        @skip_tenant_validation
        def handler(x: int) -> int:
            return x * 2

        assert handler(5) == 10

    def test_preserves_function_name(self) -> None:
        """Decorator preserves the original function name."""

        @skip_tenant_validation
        def my_handler() -> str:
            return "ok"

        assert my_handler.__name__ == "my_handler"


# ---------------------------------------------------------------------------
# Tests: validate_tenant_pk
# ---------------------------------------------------------------------------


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
