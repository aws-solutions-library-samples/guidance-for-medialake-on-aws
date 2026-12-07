"""Tests for shared_utilities.tenant_guard — P1 security-critical module.

Covers: enforce_tenant_isolation decorator, validate_tenant_pk, allowlist
management, and skip_tenant_validation decorator.
"""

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


@pytest.fixture(autouse=True)
def _clean_context():
    """Ensure request context and allowlist are reset between tests."""
    clear_request_context()
    reset_allowlist()
    yield
    clear_request_context()
    reset_allowlist()


# ---------------------------------------------------------------------------
# enforce_tenant_isolation decorator
# ---------------------------------------------------------------------------


class TestEnforceTenantIsolation:
    def test_matching_tenant_allowed(self):
        set_request_context(RequestContext(tenant_id="t-1"))

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        assert handler(tenant_id="t-1") == "ok"

    def test_mismatched_tenant_blocked(self):
        set_request_context(RequestContext(tenant_id="t-1"))

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        with pytest.raises(TenantMismatchError):
            handler(tenant_id="t-2")

    def test_allowlisted_path_skips_validation(self):
        set_request_context(RequestContext(tenant_id="t-1"))

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        # Pass _request_path which is in the default allowlist
        result = handler(tenant_id="t-OTHER", _request_path="/me/tenants")
        assert result == "ok"

    def test_custom_allowlist_path(self):
        add_to_allowlist("/health")
        set_request_context(RequestContext(tenant_id="t-1"))

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        result = handler(tenant_id="t-OTHER", _request_path="/health")
        assert result == "ok"

    def test_request_path_popped_from_kwargs(self):
        """_request_path should not be forwarded to the handler."""
        set_request_context(RequestContext(tenant_id="t-1"))

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        # Non-allowlisted path, matching tenant — _request_path is consumed
        result = handler(tenant_id="t-1", _request_path="/items")
        assert result == "ok"

    def test_empty_context_tenant(self):
        """Empty context tenant vs non-empty resource tenant → mismatch."""
        set_request_context(RequestContext())  # tenant_id=""

        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def handler(tenant_id: str):
            return "ok"

        with pytest.raises(TenantMismatchError):
            handler(tenant_id="t-1")


# ---------------------------------------------------------------------------
# validate_tenant_pk
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Allowlist management
# ---------------------------------------------------------------------------


class TestAllowlist:
    def test_default_allowlist(self):
        al = get_allowlist()
        assert "/me/tenants/switch" in al
        assert "/me/tenants" in al

    def test_add_and_reset(self):
        add_to_allowlist("/custom")
        assert "/custom" in get_allowlist()
        reset_allowlist()
        assert "/custom" not in get_allowlist()


# ---------------------------------------------------------------------------
# skip_tenant_validation decorator
# ---------------------------------------------------------------------------


class TestSkipTenantValidation:
    def test_marks_function(self):
        @skip_tenant_validation
        def handler():
            return "ok"

        assert handler._skip_tenant_validation is True

    def test_function_still_callable(self):
        @skip_tenant_validation
        def handler():
            return "ok"

        assert handler() == "ok"
