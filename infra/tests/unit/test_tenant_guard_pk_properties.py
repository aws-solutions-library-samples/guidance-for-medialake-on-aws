"""Property-based tests for tenant guard repository-level PK validation.

**Tenant Guard Repository-Level PK Validation** — for any PK and
expected tenant_id, accept iff PK starts with ``TENANT#{expected_tenant_id}#``,
reject otherwise.

"""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.tenant_guard import validate_tenant_pk

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)

user_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTenantGuardPKValidation:
    """Tenant Guard Repository-Level PK Validation."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    def test_matching_pk_accepted(self, tenant_id: str, user_id: str) -> None:
        """For any tenant_id and user_id, a PK constructed as
        ``TENANT#{tenant_id}#USER#{user_id}`` is accepted by
        ``validate_tenant_pk``.

        """
        pk = f"TENANT#{tenant_id}#USER#{user_id}"
        # Should NOT raise
        validate_tenant_pk(pk, tenant_id)

    @settings(max_examples=100)
    @given(
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_mismatched_pk_rejected(self, tenant_a: str, tenant_b: str, user_id: str) -> None:
        """For any two different tenant_ids, a PK built with tenant_a is
        rejected when validated against tenant_b.

        """
        assume(tenant_a != tenant_b)

        pk = f"TENANT#{tenant_a}#USER#{user_id}"

        with pytest.raises(TenantMismatchError) as exc_info:
            validate_tenant_pk(pk, tenant_b)

        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "TENANT_MISMATCH"

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        expected_tenant=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_accept_iff_pk_starts_with_expected_prefix(
        self, tenant_id: str, expected_tenant: str, user_id: str
    ) -> None:
        """The biconditional: accept iff PK starts with
        ``TENANT#{expected_tenant_id}#``, reject otherwise.

        """
        pk = f"TENANT#{tenant_id}#USER#{user_id}"
        expected_prefix = f"TENANT#{expected_tenant}#"

        if pk.startswith(expected_prefix):
            validate_tenant_pk(pk, expected_tenant)
        else:
            with pytest.raises(TenantMismatchError):
                validate_tenant_pk(pk, expected_tenant)
