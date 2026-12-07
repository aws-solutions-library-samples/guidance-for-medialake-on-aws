"""Property-based tests for tenant isolation enforcement.

**Tenant Isolation Enforcement**

For any authorization entity (group, permission set, user data, API key),
the partition key SHALL always include the tenant ID in the format
TENANT#{tenantId}#ENTITY#{entityId}, and any query SHALL include the
tenant ID in key conditions.

**Cross-Tenant Access Prevention**

For any request where the JWT tenant ID differs from the resource tenant ID,
the system SHALL return a 403 Forbidden error with code TENANT_MISMATCH.
"""

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from shared.exceptions import TenantMismatchError, ValidationError
from shared.tenant import (
    TenantKeyBuilder,
    extract_tenant_from_jwt,
    extract_tenant_from_pk,
    extract_user_from_jwt,
    validate_tenant_access,
)

# Strategies for generating test data
tenant_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_"
)
entity_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789_"
)
user_id_strategy = st.uuids().map(str)


class TestTenantKeyFormat:
    """Property tests for tenant key format compliance."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, group_id=entity_id_strategy)
    def test_group_pk_includes_tenant_id(self, tenant_id: str, group_id: str) -> None:
        """Property: Group partition key includes tenant ID in correct format.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.group_pk(group_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert f"GROUP#{group_id}" in pk
        assert pk == f"TENANT#{tenant_id}#GROUP#{group_id}"

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, ps_id=entity_id_strategy)
    def test_permission_set_pk_includes_tenant_id(self, tenant_id: str, ps_id: str) -> None:
        """Property: Permission set partition key includes tenant ID.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.permission_set_pk(ps_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert f"PS#{ps_id}" in pk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    def test_user_pk_includes_tenant_id(self, tenant_id: str, user_id: str) -> None:
        """Property: User partition key includes tenant ID.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.user_pk(user_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert f"USER#{user_id}" in pk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, key_id=entity_id_strategy)
    def test_api_key_pk_includes_tenant_id(self, tenant_id: str, key_id: str) -> None:
        """Property: API key partition key includes tenant ID.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.api_key_pk(key_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert f"APIKEY#{key_id}" in pk


class TestTenantKeyExtraction:
    """Property tests for tenant ID extraction from keys."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, group_id=entity_id_strategy)
    def test_extract_tenant_from_group_pk(self, tenant_id: str, group_id: str) -> None:
        """Property: Can extract tenant ID from group partition key.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.group_pk(group_id)

        extracted = extract_tenant_from_pk(pk)

        assert extracted == tenant_id

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    def test_extract_tenant_from_user_pk(self, tenant_id: str, user_id: str) -> None:
        """Property: Can extract tenant ID from user partition key."""
        builder = TenantKeyBuilder(tenant_id)
        pk = builder.user_pk(user_id)

        extracted = extract_tenant_from_pk(pk)

        assert extracted == tenant_id


class TestCrossTenantAccessPrevention:
    """Property tests for cross-tenant access prevention."""

    @settings(max_examples=100)
    @given(tenant1=tenant_id_strategy, tenant2=tenant_id_strategy)
    def test_different_tenants_raise_error(self, tenant1: str, tenant2: str) -> None:
        """Property: Different tenant IDs raise TenantMismatchError.

        **Cross-Tenant Access Prevention**
        """
        assume(tenant1 != tenant2)

        with pytest.raises(TenantMismatchError) as exc_info:
            validate_tenant_access(tenant1, tenant2)

        assert exc_info.value.error_code == "TENANT_MISMATCH"

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy)
    def test_same_tenant_passes_validation(self, tenant_id: str) -> None:
        """Property: Same tenant ID passes validation.

        **Cross-Tenant Access Prevention**
        """
        # Should not raise
        validate_tenant_access(tenant_id, tenant_id)


class TestJWTExtraction:
    """Property tests for JWT claim extraction."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy)
    def test_extract_tenant_from_jwt_claims(self, tenant_id: str) -> None:
        """Property: Can extract tenant ID from JWT claims."""
        claims = {"custom:tenant_id": tenant_id, "sub": "user-123"}

        extracted = extract_tenant_from_jwt(claims)

        assert extracted == tenant_id

    @settings(max_examples=100)
    @given(user_id=user_id_strategy)
    def test_extract_user_from_jwt_claims(self, user_id: str) -> None:
        """Property: Can extract user ID from JWT claims."""
        claims = {"custom:tenant_id": "tenant-123", "sub": user_id}

        extracted = extract_user_from_jwt(claims)

        assert extracted == user_id

    def test_missing_tenant_raises_error(self) -> None:
        """Property: Missing tenant ID raises ValidationError."""
        claims = {"sub": "user-123"}

        with pytest.raises(ValidationError) as exc_info:
            extract_tenant_from_jwt(claims)

        assert exc_info.value.field == "custom:tenant_id"

    def test_missing_user_raises_error(self) -> None:
        """Property: Missing user ID raises ValidationError."""
        claims = {"custom:tenant_id": "tenant-123"}

        with pytest.raises(ValidationError) as exc_info:
            extract_user_from_jwt(claims)

        assert exc_info.value.field == "sub"


class TestGSIKeyFormat:
    """Property tests for GSI key format."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, group_id=entity_id_strategy)
    def test_group_gsi1_keys_include_tenant(self, tenant_id: str, group_id: str) -> None:
        """Property: GSI1 keys for groups include tenant ID.

        **Tenant Isolation Enforcement**
        """
        builder = TenantKeyBuilder(tenant_id)
        gsi1pk, gsi1sk = builder.group_gsi1_keys(group_id)

        assert f"TENANT#{tenant_id}" in gsi1pk
        assert "GROUPS" in gsi1pk
        assert f"GROUP#{group_id}" == gsi1sk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, ps_id=entity_id_strategy)
    def test_permission_set_gsi1_keys_include_tenant(self, tenant_id: str, ps_id: str) -> None:
        """Property: GSI1 keys for permission sets include tenant ID."""
        builder = TenantKeyBuilder(tenant_id)
        gsi1pk, gsi1sk = builder.permission_set_gsi1_keys(ps_id)

        assert f"TENANT#{tenant_id}" in gsi1pk
        assert "PERMISSION_SETS" in gsi1pk
        assert f"PS#{ps_id}" == gsi1sk


class TestKeyUniqueness:
    """Property tests for key uniqueness across tenants."""

    @settings(max_examples=100)
    @given(
        tenant1=tenant_id_strategy,
        tenant2=tenant_id_strategy,
        entity_id=entity_id_strategy,
    )
    def test_same_entity_different_tenants_different_keys(
        self, tenant1: str, tenant2: str, entity_id: str
    ) -> None:
        """Property: Same entity ID in different tenants produces different keys."""
        assume(tenant1 != tenant2)

        builder1 = TenantKeyBuilder(tenant1)
        builder2 = TenantKeyBuilder(tenant2)

        pk1 = builder1.group_pk(entity_id)
        pk2 = builder2.group_pk(entity_id)

        assert pk1 != pk2


class TestKeyBuilderValidation:
    """Property tests for key builder validation."""

    def test_empty_tenant_id_raises_error(self) -> None:
        """Property: Empty tenant ID raises ValidationError."""
        with pytest.raises(ValidationError) as exc_info:
            TenantKeyBuilder("")

        assert exc_info.value.field == "tenantId"

    def test_none_tenant_id_raises_error(self) -> None:
        """Property: None tenant ID raises ValidationError."""
        with pytest.raises(ValidationError) as exc_info:
            TenantKeyBuilder(None)  # type: ignore

        assert exc_info.value.field == "tenantId"


class TestMemberAndSettingKeys:
    """Property tests for member and setting key formats."""

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        group_id=entity_id_strategy,
        user_id=user_id_strategy,
    )
    def test_member_keys_include_tenant(self, tenant_id: str, group_id: str, user_id: str) -> None:
        """Property: Member keys include tenant ID in partition key."""
        builder = TenantKeyBuilder(tenant_id)
        pk, sk = builder.group_member_keys(group_id, user_id)

        assert f"TENANT#{tenant_id}" in pk
        assert f"GROUP#{group_id}" in pk
        assert f"MEMBER#{user_id}" == sk

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
        namespace=st.text(min_size=1, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz"),
        key=st.text(min_size=1, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz"),
    )
    def test_setting_keys_include_tenant(
        self, tenant_id: str, user_id: str, namespace: str, key: str
    ) -> None:
        """Property: Setting keys include tenant ID in partition key."""
        builder = TenantKeyBuilder(tenant_id)
        pk, sk = builder.user_setting_keys(user_id, namespace, key)

        assert f"TENANT#{tenant_id}" in pk
        assert f"USER#{user_id}" in pk
        assert f"SETTING#{namespace}#{key}" == sk
