"""Tests for runtime_registry — registry round-trip and schema.

Uses moto for DynamoDB mocking.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.runtime_registry import (
    DELETION_ORDER,
    RESOURCE_SK_PREFIX,
    ResourceType,
    RuntimeResource,
    RuntimeResourceRegistry,
    build_resource_sk,
    build_tenant_pk,
    deletion_order_for,
    split_event_rule_arn,
)


def _create_table(table_name: str = "svc-table"):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class TestKeyBuilders:
    def test_tenant_pk(self):
        assert build_tenant_pk("t-123") == "TENANT#t-123"

    def test_resource_sk_with_enum(self):
        sk = build_resource_sk("pipelines", ResourceType.IAM_ROLE, "mlake-dev-pipe-role-abc")
        assert sk == f"{RESOURCE_SK_PREFIX}#pipelines#iam_role#mlake-dev-pipe-role-abc"

    def test_resource_sk_with_string(self):
        sk = build_resource_sk("connectors", "lambda", "fn-1")
        assert sk == "RESOURCE#connectors#lambda#fn-1"


class TestSplitEventRuleArn:
    """A rule ARN carries its bus only on a CUSTOM bus.

    Getting this wrong is what left every runtime pipeline trigger rule alive
    through teardown: ``arn.split("rule/")[-1]`` on the custom-bus form yields
    ``{bus}/{rule}``, which is not a legal rule name on any bus.
    """

    def test_default_bus_arn(self):
        assert split_event_rule_arn("arn:aws:events:us-east-1:123:rule/my-rule") == (
            "default",
            "my-rule",
        )

    def test_custom_bus_arn(self):
        assert split_event_rule_arn(
            "arn:aws:events:us-east-1:123:rule/ml2-dev-events/ml2-dev-pipe-abc-0"
        ) == ("ml2-dev-events", "ml2-dev-pipe-abc-0")

    def test_bare_rule_name_passes_through_on_default(self):
        assert split_event_rule_arn("ml2-dev-pipe-abc-0") == ("default", "ml2-dev-pipe-abc-0")

    def test_rule_name_never_retains_the_bus_segment(self):
        _, name = split_event_rule_arn(
            "arn:aws:events:us-east-1:123:rule/ml2-dev-events/ml2-dev-pipe-abc-0"
        )
        assert "/" not in name


class TestDeletionOrder:
    def test_all_resource_types_have_order(self):
        for rt in ResourceType:
            assert rt in DELETION_ORDER

    def test_iam_policy_deleted_last(self):
        """A managed policy goes after everything, including the roles.

        ``iam:DeletePolicy`` fails with ``DeleteConflict`` while any entity still
        attaches the policy or uses it as a permissions boundary, so the policy
        cannot precede the roles that reference it. This assertion replaced one
        that required IAM_ROLE to be last, which was true only while no policy
        type existed.
        """
        assert DELETION_ORDER[ResourceType.IAM_POLICY] == max(DELETION_ORDER.values())

    def test_iam_role_deleted_after_every_non_policy_resource(self):
        role_order = DELETION_ORDER[ResourceType.IAM_ROLE]
        others = {
            rt: order
            for rt, order in DELETION_ORDER.items()
            if rt not in (ResourceType.IAM_ROLE, ResourceType.IAM_POLICY)
        }
        assert all(order < role_order for order in others.values())

    def test_policy_strictly_after_role(self):
        assert DELETION_ORDER[ResourceType.IAM_ROLE] < DELETION_ORDER[ResourceType.IAM_POLICY]

    def test_unknown_type_sorts_before_iam_teardown(self):
        """An unrecognised type must not sort after the role/policy teardown."""
        unknown = deletion_order_for("something_nobody_declared")
        assert unknown < DELETION_ORDER[ResourceType.IAM_ROLE]
        assert unknown < DELETION_ORDER[ResourceType.IAM_POLICY]

    def test_esm_deleted_first(self):
        assert DELETION_ORDER[ResourceType.EVENT_SOURCE_MAPPING] == min(DELETION_ORDER.values())

    def test_lambda_before_sqs_before_role(self):
        assert (
            DELETION_ORDER[ResourceType.LAMBDA]
            < DELETION_ORDER[ResourceType.SQS_QUEUE]
            < DELETION_ORDER[ResourceType.IAM_ROLE]
        )

    def test_unknown_string_sorts_before_iam_role(self):
        assert deletion_order_for("totally_unknown") < DELETION_ORDER[ResourceType.IAM_ROLE]

    def test_enum_value_resolves(self):
        assert deletion_order_for(ResourceType.LAMBDA) == DELETION_ORDER[ResourceType.LAMBDA]


def test_log_group_type_and_deletion_order():
    from shared_utilities.runtime_registry import (
        DELETION_ORDER,
        ResourceType,
        deletion_order_for,
    )

    # New enum member exists with the stable string value.
    assert ResourceType.LOG_GROUP.value == "log_group"
    # Ranked after EVENT_SOURCE_MAPPING (10) and before LAMBDA (20).
    assert deletion_order_for(ResourceType.LOG_GROUP) == 15
    assert (
        DELETION_ORDER[ResourceType.EVENT_SOURCE_MAPPING]
        < DELETION_ORDER[ResourceType.LOG_GROUP]
        < DELETION_ORDER[ResourceType.LAMBDA]
    )


class TestRuntimeResourceToItem:
    def test_required_fields(self):
        item = RuntimeResource(
            service="pipelines",
            resource_type=ResourceType.IAM_ROLE,
            physical_id="mlake-dev-pipe-role-abc",
        ).to_item("t-1")
        assert item["PK"] == "TENANT#t-1"
        assert item["SK"] == "RESOURCE#pipelines#iam_role#mlake-dev-pipe-role-abc"
        assert item["entity_type"] == "RUNTIME_RESOURCE"
        assert item["service"] == "pipelines"
        assert item["resource_type"] == "iam_role"
        assert item["deletion_order"] == DELETION_ORDER[ResourceType.IAM_ROLE]
        assert "created_at" in item

    def test_optional_fields_included_when_set(self):
        item = RuntimeResource(
            service="pipelines",
            resource_type=ResourceType.IAM_ROLE,
            physical_id="role-1",
            arn="arn:aws:iam::123:role/role-1",
            permissions_boundary_arn="arn:aws:iam::123:policy/boundary",
            parent_entity_id="pipeline-1",
            created_by="user-9",
            extra={"queue_url": "https://x"},
        ).to_item("t-1")
        assert item["arn"].endswith("role-1")
        assert item["permissions_boundary_arn"].endswith("boundary")
        assert item["parent_entity_id"] == "pipeline-1"
        assert item["created_by"] == "user-9"
        assert item["extra"] == {"queue_url": "https://x"}

    def test_optional_fields_omitted_when_empty(self):
        item = RuntimeResource(
            service="s", resource_type=ResourceType.LAMBDA, physical_id="fn"
        ).to_item("t-1")
        assert "permissions_boundary_arn" not in item
        assert "parent_entity_id" not in item
        assert "extra" not in item


@mock_aws
class TestRegistryRoundTrip:
    def test_register_then_read(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="pipelines",
            resource_type=ResourceType.IAM_ROLE,
            physical_id="mlake-dev-pipe-role-abc",
            arn="arn:aws:iam::123:role/mlake-dev-pipe-role-abc",
            permissions_boundary_arn="arn:aws:iam::123:policy/boundary",
            parent_entity_id="pipeline-abc",
            created_by="user-1",
        )
        resp = table.get_item(
            Key={
                "PK": "TENANT#t-1",
                "SK": "RESOURCE#pipelines#iam_role#mlake-dev-pipe-role-abc",
            }
        )
        item = resp["Item"]
        assert item["resource_type"] == "iam_role"
        assert item["permissions_boundary_arn"].endswith("boundary")

    def test_register_accepts_string_resource_type(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="connectors",
            resource_type="sqs_queue",
            physical_id="q-1",
            extra={"queue_url": "https://sqs/q-1"},
        )
        resp = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESOURCE#connectors#sqs_queue#q-1"})
        assert resp["Item"]["resource_type"] == "sqs_queue"

    def test_deregister_removes_item(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="pipelines",
            resource_type=ResourceType.LAMBDA,
            physical_id="fn-1",
        )
        registry.deregister(
            tenant_id="t-1",
            service="pipelines",
            resource_type=ResourceType.LAMBDA,
            physical_id="fn-1",
        )
        resp = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESOURCE#pipelines#lambda#fn-1"})
        assert "Item" not in resp

    def test_deregister_missing_is_noop(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        # Should not raise.
        registry.deregister(
            tenant_id="t-1",
            service="pipelines",
            resource_type=ResourceType.LAMBDA,
            physical_id="does-not-exist",
        )


class TestRegistryConfig:
    def test_missing_table_name_raises(self):
        registry = RuntimeResourceRegistry(table_name=None)
        with pytest.raises(ValueError, match="table_name"):
            _ = registry.table


# ===========================================================================
# Agent Fabric gateway target and credential provider types
# Delete order: target, then
# provider, then secret.
# ===========================================================================


class TestGatewayTargetType:
    def test_gateway_target_requires_gateway_id(self):
        # The new type exists with its stable string value.
        assert ResourceType.GATEWAY_TARGET.value == "gateway_target"

        # extra.gateway_id is required: a target cannot be deleted from its id
        # alone. Registering it builds the item with the extra present.
        item = RuntimeResource(
            service="agents",
            resource_type=ResourceType.GATEWAY_TARGET,
            physical_id="s-abc23xyz",
            extra={"gateway_id": "gw-1"},
        ).to_item("t-1")
        assert item["extra"]["gateway_id"] == "gw-1"


class TestCredentialProviderType:
    def test_credential_provider_requires_provider_kind(self):
        assert ResourceType.CREDENTIAL_PROVIDER.value == "credential_provider"

        item = RuntimeResource(
            service="agents",
            resource_type=ResourceType.CREDENTIAL_PROVIDER,
            physical_id="mlake-dev-cp-abc",
            extra={"provider_kind": "oauth2"},
        ).to_item("t-1")
        assert item["extra"]["provider_kind"] == "oauth2"


class TestAgentFabricDeletionOrder:
    def test_sweeper_deletes_each_type(self):
        # Both new types participate in the deletion-order table.
        assert ResourceType.GATEWAY_TARGET in DELETION_ORDER
        assert ResourceType.CREDENTIAL_PROVIDER in DELETION_ORDER

    def test_delete_order_target_provider_secret(self):
        # Retire and the sweeper delete the gateway target first, then the
        # credential provider, then its secret.
        assert (
            DELETION_ORDER[ResourceType.GATEWAY_TARGET]
            < DELETION_ORDER[ResourceType.CREDENTIAL_PROVIDER]
            < DELETION_ORDER[ResourceType.SECRET]
        )
