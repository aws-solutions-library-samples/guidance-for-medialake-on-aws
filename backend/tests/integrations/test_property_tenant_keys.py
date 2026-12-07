"""Property-based tests for tenant key construction.

**Tenant Key Construction** — For any tenant ID and integration ID,
DynamoDB PK contains ``TENANT#{tenantId}`` and Secrets Manager path contains
``{tenantId}/integration/{integrationId}``.

"""

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.infra.repositories import IntegrationRepository
from integrations.infra.secrets_gateway import SecretsGateway

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Non-empty strings without '#' or '/' to avoid ambiguity in key parsing
tenant_id_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

integration_id_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

name_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_ "),
).filter(lambda s: len(s.strip()) > 0)


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTenantKeyConstruction:
    """Tenant Key Construction."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, integration_id=integration_id_strategy)
    def test_pk_contains_tenant_segment(self, tenant_id: str, integration_id: str) -> None:
        """For any tenant_id and integration_id, PK contains ``TENANT#{tenantId}``."""
        pk = IntegrationRepository._pk(tenant_id, integration_id)
        assert f"TENANT#{tenant_id}" in pk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, integration_id=integration_id_strategy)
    def test_pk_contains_integration_id(self, tenant_id: str, integration_id: str) -> None:
        """For any tenant_id and integration_id, PK contains the integration_id."""
        pk = IntegrationRepository._pk(tenant_id, integration_id)
        assert integration_id in pk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, name=name_strategy)
    def test_all_gsi_pks_contain_tenant_segment(self, tenant_id: str, name: str) -> None:
        """For any tenant_id, all GSI PKs contain ``TENANT#{tenantId}``."""
        gsi1pk = IntegrationRepository._gsi1pk(tenant_id)
        gsi2pk = IntegrationRepository._gsi2pk(tenant_id, name)
        gsi3pk = IntegrationRepository._gsi3pk(tenant_id)

        assert f"TENANT#{tenant_id}" in gsi1pk
        assert f"TENANT#{tenant_id}" in gsi2pk
        assert f"TENANT#{tenant_id}" in gsi3pk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, integration_id=integration_id_strategy)
    def test_secret_path_contains_tenant_and_integration(
        self, tenant_id: str, integration_id: str
    ) -> None:
        """For any tenant_id and integration_id, Secrets Manager path contains
        ``{tenantId}/integration/{integrationId}``.

        """
        gateway = SecretsGateway.__new__(SecretsGateway)
        gateway._stack_prefix_value = "ml-dev"

        path = gateway._secret_path(tenant_id, integration_id)
        assert f"{tenant_id}/integration/{integration_id}" in path

    @settings(max_examples=100)
    @given(
        tenant_id_a=tenant_id_strategy,
        tenant_id_b=tenant_id_strategy,
        integration_id=integration_id_strategy,
    )
    def test_different_tenants_produce_different_pks(
        self, tenant_id_a: str, tenant_id_b: str, integration_id: str
    ) -> None:
        """For any two different tenant_ids, their PKs are different (isolation)."""
        from hypothesis import assume

        assume(tenant_id_a != tenant_id_b)

        pk_a = IntegrationRepository._pk(tenant_id_a, integration_id)
        pk_b = IntegrationRepository._pk(tenant_id_b, integration_id)
        assert pk_a != pk_b
