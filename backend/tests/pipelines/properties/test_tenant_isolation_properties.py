"""Property-based tests for tenant isolation.

All DynamoDB PK starts with ``TENANT#{tenantId}``; all OpenSearch queries
include mandatory ``tenant_id``; cross-tenant deployment raises ``DEPLOY_001``.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import PipelineConfiguration, PipelineSettings
from infra.provisioner import (
    DEPLOY_001,
    CrossTenantDeploymentError,
    PipelineProvisioner,
)
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.search_client import PipelineSearchClient

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Tenant IDs: realistic tenant identifiers
tenant_id_strategy = st.from_regex(r"tenant-[a-z0-9]{4,12}", fullmatch=True)

# Pipeline / execution IDs
pipeline_id_strategy = st.from_regex(r"pipe-[a-z0-9]{8,16}", fullmatch=True)
execution_id_strategy = st.from_regex(r"exec-[a-z0-9]{8,16}", fullmatch=True)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTenantIsolation:
    """Tenant Isolation."""

    # ------------------------------------------------------------------
    # PipelineRepository PK always starts with TENANT#{tenantId}
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(tenant_id=tenant_id_strategy)
    def test_pipeline_repository_pk_starts_with_tenant_prefix(self, tenant_id):
        """

        For any tenant_id, PipelineRepository._pk() returns a string
        that starts with 'TENANT#{tenantId}'.
        """
        pk = PipelineRepository._pk(tenant_id)

        assert pk == f"TENANT#{tenant_id}", (
            f"PipelineRepository PK does not match expected format: "
            f"got={pk!r}, expected='TENANT#{tenant_id}'"
        )
        assert pk.startswith("TENANT#"), (
            f"PipelineRepository PK does not start with 'TENANT#': got={pk!r}"
        )

    # ------------------------------------------------------------------
    # ExecutionRepository PK always starts with TENANT#{tenantId}
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(tenant_id=tenant_id_strategy)
    def test_execution_repository_pk_starts_with_tenant_prefix(self, tenant_id):
        """

        For any tenant_id, ExecutionRepository._pk() returns a string
        that starts with 'TENANT#{tenantId}'.
        """
        pk = ExecutionRepository._pk(tenant_id)

        assert pk == f"TENANT#{tenant_id}", (
            f"ExecutionRepository PK does not match expected format: "
            f"got={pk!r}, expected='TENANT#{tenant_id}'"
        )
        assert pk.startswith("TENANT#"), (
            f"ExecutionRepository PK does not start with 'TENANT#': got={pk!r}"
        )

    # ------------------------------------------------------------------
    # PipelineSearchClient requires non-empty tenant_id
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(tenant_id=tenant_id_strategy)
    def test_search_client_accepts_valid_tenant_id(self, tenant_id):
        """

        For any non-empty tenant_id, PipelineSearchClient construction
        succeeds and stores the tenant_id for query isolation.
        """
        # Use a dummy os_client to avoid real OpenSearch connection
        dummy_client = object()
        client = PipelineSearchClient(tenant_id=tenant_id, os_client=dummy_client)

        assert client._tenant_id == tenant_id, (
            f"PipelineSearchClient did not store tenant_id: "
            f"expected={tenant_id!r}, got={client._tenant_id!r}"
        )

    @settings(max_examples=10, deadline=None)
    @given(empty_value=st.sampled_from(["", None]))
    def test_search_client_rejects_empty_tenant_id(self, empty_value):
        """

        PipelineSearchClient construction with empty or None tenant_id
        raises ValueError, enforcing mandatory tenant isolation.
        """
        dummy_client = object()

        with pytest.raises((ValueError, TypeError)):
            PipelineSearchClient(tenant_id=empty_value, os_client=dummy_client)

    # ------------------------------------------------------------------
    # Cross-tenant deployment raises DEPLOY_001
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        caller_tenant=tenant_id_strategy,
        pipeline_tenant=tenant_id_strategy,
        pipeline_id=pipeline_id_strategy,
    )
    def test_cross_tenant_deployment_raises_deploy_001(
        self, caller_tenant, pipeline_tenant, pipeline_id
    ):
        """

        For any two different tenant IDs, PipelineProvisioner.provision_pipeline()
        raises CrossTenantDeploymentError with code DEPLOY_001.
        When tenant IDs match, no CrossTenantDeploymentError is raised
        (other errors may occur due to missing AWS resources, which is expected).
        """
        if caller_tenant == pipeline_tenant:
            # Same tenant — should NOT raise CrossTenantDeploymentError
            # (it may raise other errors due to missing boto3 mocks, that's fine)
            try:
                provisioner = PipelineProvisioner(
                    region="us-east-1",
                    account_id="123456789012",
                    resource_prefix="mlake",
                    environment="test",
                    sfn_client=MagicMock(),
                    lambda_client=MagicMock(),
                    iam_client=MagicMock(),
                    sqs_client=MagicMock(),
                    events_client=MagicMock(),
                    s3_client=MagicMock(),
                )
                config = PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings())
                provisioner.provision_pipeline(
                    pipeline_id=pipeline_id,
                    tenant_id=pipeline_tenant,
                    caller_tenant_id=caller_tenant,
                    configuration=config,
                    event_bus_name="test-bus",
                    node_packages={},
                )
            except CrossTenantDeploymentError:
                pytest.fail(
                    f"CrossTenantDeploymentError raised for same tenant: "
                    f"caller={caller_tenant!r}, pipeline={pipeline_tenant!r}"
                )
            except Exception:
                # Other errors (e.g., boto3 client errors) are expected
                # since we're not mocking AWS — the key assertion is that
                # CrossTenantDeploymentError is NOT raised for same tenant
                pass
        else:
            # Different tenants — MUST raise CrossTenantDeploymentError
            provisioner = PipelineProvisioner(
                region="us-east-1",
                account_id="123456789012",
                resource_prefix="mlake",
                environment="test",
                sfn_client=MagicMock(),
                lambda_client=MagicMock(),
                iam_client=MagicMock(),
                sqs_client=MagicMock(),
                events_client=MagicMock(),
                s3_client=MagicMock(),
            )
            config = PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings())

            with pytest.raises(CrossTenantDeploymentError) as exc_info:
                provisioner.provision_pipeline(
                    pipeline_id=pipeline_id,
                    tenant_id=pipeline_tenant,
                    caller_tenant_id=caller_tenant,
                    configuration=config,
                    event_bus_name="test-bus",
                    node_packages={},
                )

            assert exc_info.value.code == DEPLOY_001, (
                f"Expected error code {DEPLOY_001}, got {exc_info.value.code}"
            )
