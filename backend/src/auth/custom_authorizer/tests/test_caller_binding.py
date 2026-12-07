"""Role tags → what a verified role may act as (signed service identity)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from caller_binding import (
    CallerBindingResolver,
    UnboundRoleError,
    binding_from_tags,
)
from identity_proof import VerifiedCaller
from models import InvalidSignatureError

DEPLOYMENT = {"media_lake_resource_prefix": "ml2", "media_lake_env": "dev"}


def _bind(tags: dict[str, str]):
    return binding_from_tags("role-x", tags, resource_prefix="ml2", environment="dev")


class TestBindingFromTags:
    def test_a_service_role_is_bound_to_its_tagged_ids(self):
        binding = _bind({**DEPLOYMENT, "medialake:service-ids": "asset-service assets-service"})
        assert binding.service_ids == ("asset-service", "assets-service")
        assert binding.tenant_scoped is False

    def test_a_role_of_another_deployment_acts_as_nothing(self):
        with pytest.raises(UnboundRoleError, match="deployment"):
            _bind(
                {
                    "media_lake_resource_prefix": "nl10",
                    "media_lake_env": "dev",
                    "medialake:service-ids": "reviews-service",
                }
            )

    def test_a_role_without_deployment_tags_acts_as_nothing(self):
        with pytest.raises(UnboundRoleError, match="deployment"):
            _bind({"medialake:service-ids": "reviews-service"})

    def test_a_role_with_no_service_ids_acts_as_nothing(self):
        with pytest.raises(UnboundRoleError, match="no service identity"):
            _bind(dict(DEPLOYMENT))

    def test_a_pipeline_role_is_its_tenants_pipeline_node(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "PipelineProvisioner",
                "PipelineId": "pipe-1",
                "TenantId": "tenant-7",
            }
        )
        assert binding.service_ids == ("pipeline-node",)
        assert binding.tenant_id == "tenant-7"
        assert binding.pipeline_id == "pipe-1"

    def test_a_pipeline_role_cannot_be_lifted_by_a_service_ids_tag(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "PipelineProvisioner",
                "PipelineId": "pipe-1",
                "TenantId": "tenant-7",
                "medialake:service-ids": "pipelines-api",
            }
        )
        assert binding.service_ids == ("pipeline-node",)

    def test_a_pipeline_role_without_a_tenant_acts_as_nothing(self):
        with pytest.raises(UnboundRoleError, match="tenant"):
            _bind({**DEPLOYMENT, "ManagedBy": "PipelineProvisioner", "PipelineId": "pipe-1"})

    @pytest.mark.parametrize("resource_type", ["tenant-trigger-role", "trigger-role"])
    def test_a_trigger_role_is_its_tenants_pipeline_trigger(self, resource_type):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "PipelineProvisioner",
                "TenantId": "t",
                "ResourceType": resource_type,
            }
        )
        assert binding.service_ids == ("pipeline-trigger",)
        assert binding.tenant_id == "t"
        assert binding.pipeline_id is None

    def test_a_trigger_role_without_a_tenant_binds_to_nothing(self):
        with pytest.raises(UnboundRoleError, match="trigger"):
            _bind(
                {
                    **DEPLOYMENT,
                    "ManagedBy": "PipelineProvisioner",
                    "ResourceType": "tenant-trigger-role",
                }
            )

    def test_a_live_source_pipeline_role_is_also_its_tenants_live_source_node(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "PipelineProvisioner",
                "PipelineId": "pipe-1",
                "TenantId": "tenant-7",
                "ResourceType": "live-source-pipeline-role",
                "medialake:service-ids": "pipelines-api",
            }
        )
        assert binding.service_ids == ("pipeline-node", "live-source-node")
        assert binding.default_service_id == "pipeline-node"
        assert (binding.tenant_id, binding.pipeline_id) == ("tenant-7", "pipe-1")

    def test_a_live_source_role_without_its_pipeline_binds_to_nothing(self):
        with pytest.raises(UnboundRoleError, match="tenant or pipeline"):
            _bind(
                {
                    **DEPLOYMENT,
                    "ManagedBy": "PipelineProvisioner",
                    "TenantId": "tenant-7",
                    "ResourceType": "live-source-pipeline-role",
                }
            )

    def test_the_live_source_tag_on_a_role_nobody_provisioned_acts_as_nothing(self):
        with pytest.raises(UnboundRoleError):
            _bind({**DEPLOYMENT, "ResourceType": "live-source-pipeline-role", "TenantId": "t"})

    def test_a_trigger_role_never_becomes_a_pipeline_node(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "PipelineProvisioner",
                "PipelineId": "p",
                "TenantId": "t",
                "ResourceType": "trigger-role",
            }
        )
        assert binding.service_ids == ("pipeline-trigger",)

    def test_a_connector_role_is_its_tenants_connector_worker(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "medialake-connector-service",
                "TenantId": "tenant-7",
                "ConnectorId": "conn-1",
            }
        )
        assert binding.service_ids == ("connector-worker",)
        assert binding.tenant_id == "tenant-7"
        assert binding.connector_id == "conn-1"
        assert binding.connector_type is None

    def test_a_connector_role_carries_its_connector_type(self):
        binding = _bind(
            {
                **DEPLOYMENT,
                "ManagedBy": "medialake-connector-service",
                "TenantId": "tenant-7",
                "ConnectorId": "conn-1",
                "ConnectorType": "tams",
            }
        )
        assert binding.connector_type == "tams"


def _caller(role: str = "ml2-dev-ReviewsStack-ApiRole") -> VerifiedCaller:
    return VerifiedCaller(
        "123456789012", f"arn:aws:sts::123456789012:assumed-role/{role}/s", role, "s"
    )


def _iam(tags: dict[str, str] | None = None, error: str | None = None) -> MagicMock:
    iam = MagicMock()
    paginator = MagicMock()
    if error:
        paginator.paginate.side_effect = ClientError({"Error": {"Code": error}}, "ListRoleTags")
    else:
        paginator.paginate.return_value = [
            {"Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()]}
        ]
    iam.get_paginator.return_value = paginator
    return iam


class TestResolver:
    def test_reads_iam_once_then_serves_from_memory(self):
        iam = _iam({**DEPLOYMENT, "medialake:service-ids": "reviews-service"})
        resolver = CallerBindingResolver(iam_client=iam, resource_prefix="ml2", environment="dev")
        assert resolver.resolve(_caller()).service_ids == ("reviews-service",)
        assert resolver.resolve(_caller()).service_ids == ("reviews-service",)
        assert iam.get_paginator.return_value.paginate.call_count == 1

    def test_the_shared_table_cache_avoids_iam(self):
        table = MagicMock()
        table.get_item.return_value = {
            "Item": {
                "tags": {**DEPLOYMENT, "medialake:service-ids": "reviews-service"},
                "expiresAt": 9_999_999_999,
            }
        }
        iam = _iam()
        resolver = CallerBindingResolver(
            iam_client=iam, auth_table=table, resource_prefix="ml2", environment="dev"
        )
        assert resolver.resolve(_caller()).service_ids == ("reviews-service",)
        iam.get_paginator.assert_not_called()

    def test_an_iam_read_is_written_to_the_shared_cache(self):
        table = MagicMock()
        table.get_item.return_value = {}
        iam = _iam({**DEPLOYMENT, "medialake:service-ids": "reviews-service"})
        CallerBindingResolver(
            iam_client=iam, auth_table=table, resource_prefix="ml2", environment="dev"
        ).resolve(_caller())
        item = table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == "ROLEBINDING#ml2-dev-ReviewsStack-ApiRole"
        assert item["tags"]["medialake:service-ids"] == "reviews-service"

    def test_a_role_that_does_not_exist_is_refused(self):
        resolver = CallerBindingResolver(
            iam_client=_iam(error="NoSuchEntity"), resource_prefix="ml2", environment="dev"
        )
        with pytest.raises(UnboundRoleError):
            resolver.resolve(_caller())

    def test_an_iam_fault_fails_closed(self):
        resolver = CallerBindingResolver(
            iam_client=_iam(error="Throttling"), resource_prefix="ml2", environment="dev"
        )
        with pytest.raises(InvalidSignatureError):
            resolver.resolve(_caller())


def _satellite_caller(role: str = "ml2-dev-connector-abc123-role", account: str = "222222222222"):
    return VerifiedCaller(
        account_id=account,
        arn=f"arn:aws:sts::{account}:assumed-role/{role}/worker",
        role_name=role,
        session_name="worker",
    )


def _satellites(*items, error: str | None = None):
    table = MagicMock()
    if error:
        table.query.side_effect = ClientError({"Error": {"Code": error}}, "Query")
    else:
        table.query.return_value = {"Items": list(items)}
    return table


def _satellite_resolver(table):
    return CallerBindingResolver(
        resource_prefix="ml2",
        environment="dev",
        config_table=table,
        config_table_name="ml2-dev-config",
    )


class TestSatelliteResolver:
    def test_a_connector_role_in_an_active_satellite_is_that_tenants_worker(self):
        table = _satellites({"status": "active", "account_id": "222222222222"})
        binding = _satellite_resolver(table).resolve_satellite(
            _satellite_caller(), tenant_id="tenant-7"
        )
        assert binding.service_ids == ("connector-worker",)
        assert binding.tenant_id == "tenant-7"
        query = table.query.call_args.kwargs
        assert query["ExpressionAttributeValues"] == {":pk": "TENANT#tenant-7", ":sk": "SATELLITE#"}

    def test_a_satellite_of_another_tenant_is_refused(self):
        # The claimed tenant's satellites do not include the caller's account.
        table = _satellites({"status": "active", "account_id": "333333333333"})
        with pytest.raises(UnboundRoleError, match="not an active satellite"):
            _satellite_resolver(table).resolve_satellite(_satellite_caller(), tenant_id="tenant-7")

    def test_an_inactive_satellite_is_refused(self):
        table = _satellites({"status": "offboarded", "account_id": "222222222222"})
        with pytest.raises(UnboundRoleError, match="not an active satellite"):
            _satellite_resolver(table).resolve_satellite(_satellite_caller(), tenant_id="tenant-7")

    @pytest.mark.parametrize(
        "role",
        ["ml2-dev-PipelinesStack-ApiRole", "nl10-dev-connector-abc-role", "ml2-dev-connector-abc"],
    )
    def test_only_this_deployments_connector_role_name_qualifies(self, role):
        table = _satellites({"status": "active", "account_id": "222222222222"})
        with pytest.raises(UnboundRoleError, match="not a connector role"):
            _satellite_resolver(table).resolve_satellite(
                _satellite_caller(role=role), tenant_id="tenant-7"
            )
        table.query.assert_not_called()

    def test_a_caller_from_another_account_must_name_its_tenant(self):
        with pytest.raises(UnboundRoleError, match="name its tenant"):
            _satellite_resolver(_satellites()).resolve_satellite(_satellite_caller(), tenant_id="")

    def test_the_answer_is_cached(self):
        table = _satellites({"status": "active", "account_id": "222222222222"})
        resolver = _satellite_resolver(table)
        resolver.resolve_satellite(_satellite_caller(), tenant_id="tenant-7")
        resolver.resolve_satellite(_satellite_caller(), tenant_id="tenant-7")
        assert table.query.call_count == 1

    def test_a_config_read_fault_fails_closed(self):
        with pytest.raises(InvalidSignatureError):
            _satellite_resolver(
                _satellites(error="ProvisionedThroughputExceededException")
            ).resolve_satellite(_satellite_caller(), tenant_id="tenant-7")

    def test_without_a_config_table_nothing_is_a_satellite(self):
        resolver = CallerBindingResolver(
            resource_prefix="ml2", environment="dev", config_table_name=""
        )
        with pytest.raises(UnboundRoleError, match="not an active satellite"):
            resolver.resolve_satellite(_satellite_caller(), tenant_id="tenant-7")
