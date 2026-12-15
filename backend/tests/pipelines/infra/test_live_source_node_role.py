"""The live-source node binding of a pipeline role (live-source).

A pipeline whose body holds a node whose manifest declares
``service_identity: live-source-node`` has its role tagged
``ResourceType=live-source-pipeline-role`` (the authorizer then binds it to
``live-source-node`` beside ``pipeline-node``), and its live-source nodes get a secret
grant narrowed by the secret's tags: the tenant, ``integration_type=storage_connector``
and ``integration_provider=tams``. A pipeline that drops those nodes loses both on its
next deploy.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from .._deploy_env import set_deploy_env_vars

# The deploy handler reads its required environment at import; set the suite's
# shared values first, as every deploy-handler test does, so this module being
# collected first does not freeze another environment into the handler.
set_deploy_env_vars()

import pipelines.workers.deploy_pipeline.handler as deploy  # noqa: E402
from pipelines.infra.provisioner import PipelineProvisioner

REGION = "us-east-1"
ACCOUNT = "123456789012"


def _provisioner(iam) -> PipelineProvisioner:
    provisioner = PipelineProvisioner(
        region=REGION,
        account_id=ACCOUNT,
        resource_prefix="mlake",
        environment="dev9",
        sfn_client=object(),
        lambda_client=object(),
        iam_client=iam,
        sqs_client=object(),
        events_client=object(),
        s3_client=object(),
    )
    # The inline/managed policies are not what these tests are about (and moto has
    # no AWS managed policies to attach); the tags are.
    provisioner._apply_pipeline_role_policies = lambda *a, **k: None
    return provisioner


def _tags(iam, role_name: str) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in iam.list_role_tags(RoleName=role_name)["Tags"]}


@mock_aws
def test_a_live_source_pipeline_role_is_tagged_at_birth():
    iam = boto3.client("iam", region_name=REGION)
    provisioner = _provisioner(iam)
    arn = provisioner.create_iam_role("pipe-1", tenant_id="tenant-a", live_source=True, state=None)
    tags = _tags(iam, arn.split("/")[-1])
    assert tags["ResourceType"] == "live-source-pipeline-role"
    assert tags["TenantId"] == "tenant-a" and tags["PipelineId"] == "pipe-1"


@mock_aws
def test_an_ordinary_pipeline_role_carries_no_resource_type():
    iam = boto3.client("iam", region_name=REGION)
    arn = _provisioner(iam).create_iam_role("pipe-2", tenant_id="tenant-a", state=None)
    assert "ResourceType" not in _tags(iam, arn.split("/")[-1])


@mock_aws
def test_the_tag_follows_the_pipeline_on_redeploy():
    iam = boto3.client("iam", region_name=REGION)
    provisioner = _provisioner(iam)
    role = provisioner.create_iam_role("pipe-3", tenant_id="tenant-a", state=None).split("/")[-1]
    assert "ResourceType" not in _tags(iam, role)

    provisioner.create_iam_role("pipe-3", tenant_id="tenant-a", live_source=True, state=None)
    assert _tags(iam, role)["ResourceType"] == "live-source-pipeline-role"

    # The edited pipeline dropped its live-source nodes: the binding goes with them.
    provisioner.create_iam_role("pipe-3", tenant_id="tenant-a", live_source=False, state=None)
    assert "ResourceType" not in _tags(iam, role)


def test_a_role_without_a_tenant_is_never_created():
    """No tenant, no role at all: its S3 access could not be scoped (fail closed)."""
    iam = MagicMock()
    iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::1:role/r"}}
    # Matched by code: this module reaches the provisioner as pipelines.infra.provisioner.
    with pytest.raises(Exception, match="DEPLOY_003"):
        _provisioner(iam).create_iam_role("pipe-4", live_source=True, state=None)
    iam.create_role.assert_not_called()


def test_the_secret_grant_is_narrowed_by_tenant_type_provider_and_function():
    provisioner = _provisioner(MagicMock())
    statement = provisioner.live_source_secrets_statement(
        "pipe-1", tenant_id="tenant-a", node_aliases=["timeline", "write", "timeline"]
    )
    assert statement["Action"] == "secretsmanager:GetSecretValue"
    assert statement["Resource"] == (
        f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:mlake-dev9/tenant-a/integration/*"
    )
    assert statement["Condition"]["StringEquals"] == {
        "secretsmanager:ResourceTag/tenant_id": "tenant-a",
        "secretsmanager:ResourceTag/integration_type": "storage_connector",
        "secretsmanager:ResourceTag/integration_provider": "tams",
    }
    assert statement["Condition"]["ArnEquals"]["lambda:SourceFunctionArn"] == [
        provisioner.node_function_arn("pipe-1", "timeline"),
        provisioner.node_function_arn("pipe-1", "write"),
    ]


def _node(alias: str, node_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        alias=alias, node_type=node_type, instance_id=f"n_{alias}", configuration={}
    )


DEFINITIONS = {
    "live-source-timeline": {"service_identity": "live-source-node"},
    "conditional-branch": {"service_identity": ""},
}


def test_the_deploy_finds_the_live_source_nodes_from_their_definitions():
    nodes = [_node("branch", "conditional-branch"), _node("timeline", "live-source-timeline")]
    assert deploy._live_source_aliases(nodes, DEFINITIONS) == ["timeline"]
    assert deploy._live_source_aliases([_node("b", "conditional-branch")], DEFINITIONS) == []


def test_the_integration_grant_adds_the_live_source_statement_only_for_those_nodes():
    provisioner = _provisioner(MagicMock())
    nodes = [_node("branch", "conditional-branch"), _node("timeline", "live-source-timeline")]
    with patch.object(deploy, "resolve_bindings", return_value=deploy.PipelineBindings()):
        _bindings, policy = deploy._resolve_integration_grants(
            provisioner, "pipe-1", "tenant-a", nodes, DEFINITIONS
        )
    (statement,) = policy["Statement"]
    assert statement["Sid"] == "LiveSourceTamsIntegrationSecrets"
    assert statement["Condition"]["ArnEquals"]["lambda:SourceFunctionArn"] == [
        provisioner.node_function_arn("pipe-1", "timeline")
    ]

    with patch.object(deploy, "resolve_bindings", return_value=deploy.PipelineBindings()):
        _bindings, policy = deploy._resolve_integration_grants(
            provisioner, "pipe-1", "tenant-a", [_node("b", "conditional-branch")], DEFINITIONS
        )
    assert policy is None


@mock_aws
def test_the_service_identity_is_read_from_the_pinned_version_item_only(monkeypatch):
    ddb = boto3.client("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName="nodes",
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
    table = boto3.resource("dynamodb", region_name=REGION).Table("nodes")
    # A summary item that claims the identity is ignored; only the version item counts.
    table.put_item(
        Item={
            "PK": "SYSTEM#NODES",
            "SK": "NODE#rogue",
            "node_id": "rogue",
            "service_identity": "live-source-node",
        }
    )
    table.put_item(Item={"PK": "SYSTEM#NODES", "SK": "NODE#timeline", "node_id": "timeline"})
    table.put_item(
        Item={
            "PK": "SYSTEM#NODES",
            "SK": "NODE#timeline#VERSION#1.0.0",
            "entity_type": "NodeVersion",
            "node_id": "timeline",
            "version": "1.0.0",
            "service_identity": "live-source-node",
        }
    )
    monkeypatch.setenv("NODES_TABLE", "nodes")
    monkeypatch.setenv("AWS_REGION", REGION)
    items = deploy._batch_fetch_node_versions({"rogue", "timeline"}, {"timeline": "1.0.0"})
    assert items["timeline"]["service_identity"] == "live-source-node"
    assert "service_identity" not in items["rogue"]
    assert json.dumps(items, default=str)
