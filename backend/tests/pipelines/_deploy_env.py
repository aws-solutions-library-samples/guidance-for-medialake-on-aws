"""Shared moto-backed test fixtures for the Deploy Lambda test suite.

These helpers wire up a self-contained AWS sandbox (DynamoDB tables, S3
buckets seeded with Lambda artifacts, EventBridge bus, IAM permissions
boundary) and return fully-initialised ``repo``, ``execution_repo``,
``provisioner``, and ``sfn_gen`` instances the tests can pass straight
into ``deploy_pipeline`` / ``undeploy_pipeline`` / ``test_pipeline``.

All helpers are cheap enough to call inside every ``mock_aws()`` block.
"""

from __future__ import annotations

import io
import os
import zipfile
from dataclasses import dataclass
from typing import Any

import boto3

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
ARTIFACT_BUCKET = "test-content"
DATA_BUCKET = "test-pipeline-data"
EVENT_BUS_NAME = "test-events"
PERMISSIONS_BOUNDARY_ARN = "arn:aws:iam::123456789012:policy/test-boundary"
REGION = "us-east-1"
ACCOUNT_ID = "123456789012"
RESOURCE_PREFIX = "mlake"
ENVIRONMENT = "test"


def set_deploy_env_vars() -> None:
    """Populate the module-level env vars the handler reads at import time."""
    os.environ["PIPELINES_TABLE"] = PIPELINES_TABLE
    os.environ["EXECUTIONS_TABLE"] = EXECUTIONS_TABLE
    os.environ["CONTENT_BUCKET"] = ARTIFACT_BUCKET
    os.environ["PIPELINE_DATA_BUCKET"] = DATA_BUCKET
    os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
    os.environ["PERMISSIONS_BOUNDARY_ARN"] = PERMISSIONS_BOUNDARY_ARN
    os.environ["AWS_REGION"] = REGION
    os.environ["ACCOUNT_ID"] = ACCOUNT_ID
    os.environ["RESOURCE_PREFIX"] = RESOURCE_PREFIX
    os.environ["ENVIRONMENT"] = ENVIRONMENT


def _zip_handler_bytes() -> bytes:
    """Return an empty-but-valid ZIP with a ``handler.py`` stub."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "handler.py",
            "def handler(event, context):\n    return {}\n",
        )
    return buf.getvalue()


def _create_pipelines_table() -> None:
    ddb = boto3.resource("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_executions_table() -> None:
    ddb = boto3.resource("dynamodb", region_name=REGION)
    gsi_attr_defs: list[dict[str, str]] = []
    gsis: list[dict[str, Any]] = []
    for i in range(1, 4):
        pk_name = f"GSI{i}PK"
        sk_name = f"GSI{i}SK"
        gsi_attr_defs.extend(
            [
                {"AttributeName": pk_name, "AttributeType": "S"},
                {"AttributeName": sk_name, "AttributeType": "S"},
            ]
        )
        gsis.append(
            {
                "IndexName": f"GSI{i}",
                "KeySchema": [
                    {"AttributeName": pk_name, "KeyType": "HASH"},
                    {"AttributeName": sk_name, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )
    ddb.create_table(
        TableName=EXECUTIONS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            *gsi_attr_defs,
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )


def _create_buckets_and_seed_artifacts(node_types: list[str]) -> None:
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=ARTIFACT_BUCKET)
    s3.create_bucket(Bucket=DATA_BUCKET)
    zip_bytes = _zip_handler_bytes()
    for node_type in node_types:
        s3.put_object(
            Bucket=ARTIFACT_BUCKET,
            Key=f"pipeline-nodes/{node_type}/1.0.0/abc123def456/handler.zip",
            Body=zip_bytes,
        )


def _create_event_bus() -> None:
    events = boto3.client("events", region_name=REGION)
    events.create_event_bus(Name=EVENT_BUS_NAME)


def _create_permissions_boundary() -> None:
    iam = boto3.client("iam", region_name=REGION)
    iam.create_policy(
        PolicyName="test-boundary",
        PolicyDocument='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"*","Resource":"*"}]}',
    )


def _patch_iam_attach_managed_policy(iam_client: Any) -> None:
    """No-op ``attach_role_policy`` for AWS-managed policy ARNs.

    The real provisioner attaches ``arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole``
    which moto's IAM backend does not include. We silently drop attachments
    to any ``arn:aws:iam::aws:policy/*`` ARN so the rest of the deploy
    flow can continue. Custom (tenant) policy attachments still call
    through to moto.
    """
    original = iam_client.attach_role_policy

    def _attach(RoleName: str, PolicyArn: str) -> dict[str, Any]:  # noqa: N803
        if PolicyArn.startswith("arn:aws:iam::aws:policy/"):
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}
        return original(RoleName=RoleName, PolicyArn=PolicyArn)

    iam_client.attach_role_policy = _attach


def _patch_sfn_versioning(sfn_client: Any) -> None:
    """Shim the SFN version/alias APIs moto has not implemented.

    moto (as of the pinned version) raises ``NotImplementedError`` for
    ``publish_state_machine_version``, ``create_state_machine_alias``, and
    ``update_state_machine_alias``. The as-ran versioning path
    calls these on every deploy, so we install lightweight in-memory
    fakes that mint realistic version/alias ARNs. Version numbers are
    monotonic per state machine; aliases are stored so update is idempotent.
    """
    versions: dict[str, int] = {}
    aliases: dict[str, list[dict[str, Any]]] = {}

    def _publish(stateMachineArn: str, **_kw: Any) -> dict[str, Any]:  # noqa: N803
        n = versions.get(stateMachineArn, 0) + 1
        versions[stateMachineArn] = n
        return {"stateMachineVersionArn": f"{stateMachineArn}:{n}"}

    def _create_alias(name: str, routingConfiguration: list, **_kw: Any) -> dict[str, Any]:  # noqa: N803
        version_arn = routingConfiguration[0]["stateMachineVersionArn"]
        base_arn = version_arn.rsplit(":", 1)[0]
        alias_arn = f"{base_arn}:{name}"
        if alias_arn in aliases:
            from botocore.exceptions import ClientError

            raise ClientError(
                {"Error": {"Code": "ConflictException", "Message": "exists"}},
                "CreateStateMachineAlias",
            )
        aliases[alias_arn] = routingConfiguration
        return {"stateMachineAliasArn": alias_arn}

    def _update_alias(
        stateMachineAliasArn: str, routingConfiguration: list, **_kw: Any
    ) -> dict[str, Any]:  # noqa: N803
        aliases[stateMachineAliasArn] = routingConfiguration
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def _list_versions(stateMachineArn: str, **_kw: Any) -> dict[str, Any]:  # noqa: N803
        # Newest-first, as the real API returns.
        n = versions.get(stateMachineArn, 0)
        return {
            "stateMachineVersions": [
                {"stateMachineVersionArn": f"{stateMachineArn}:{i}"} for i in range(n, 0, -1)
            ]
        }

    def _delete_version(stateMachineVersionArn: str, **_kw: Any) -> dict[str, Any]:  # noqa: N803
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    sfn_client.publish_state_machine_version = _publish
    sfn_client.create_state_machine_alias = _create_alias
    sfn_client.update_state_machine_alias = _update_alias
    sfn_client.list_state_machine_versions = _list_versions
    sfn_client.delete_state_machine_version = _delete_version


@dataclass
class DeployEnv:
    """Wired-up dependencies passable into the Deploy Lambda entry points."""

    repo: Any
    execution_repo: Any
    provisioner: Any
    sfn_gen: Any
    events_client: Any
    node_definitions: dict[str, dict[str, Any]]


def build_deploy_env(node_types: list[str]) -> DeployEnv:
    """Create all backing AWS resources and return wired-up dependencies.

    Call inside a ``mock_aws()`` context. ``node_types`` is the set of
    node types the tests plan to use — their artifacts are seeded into
    the content bucket and mirrored into the returned
    ``node_definitions`` dict.
    """
    set_deploy_env_vars()

    _create_pipelines_table()
    _create_executions_table()
    _create_buckets_and_seed_artifacts(node_types)
    _create_event_bus()
    _create_permissions_boundary()

    # Import after env vars are set so module-level reads pick them up.
    from infra.provisioner import PipelineProvisioner
    from infra.repositories import ExecutionRepository, PipelineRepository
    from infra.sfn_generator import SfnDefinitionGenerator

    from pipelines.workers.deploy_pipeline.handler import _NodeDefEntry

    repo = PipelineRepository(PIPELINES_TABLE)
    execution_repo = ExecutionRepository(EXECUTIONS_TABLE)
    provisioner = PipelineProvisioner(
        region=REGION,
        account_id=ACCOUNT_ID,
        permissions_boundary_arn=PERMISSIONS_BOUNDARY_ARN,
        resource_prefix=RESOURCE_PREFIX,
        environment=ENVIRONMENT,
    )
    _patch_iam_attach_managed_policy(provisioner._iam)
    _patch_sfn_versioning(provisioner._sfn)
    sfn_gen = SfnDefinitionGenerator()
    events_client = boto3.client("events", region_name=REGION)

    node_definitions = {
        node_type: _NodeDefEntry(
            {
                "artifact_s3_uri": (
                    f"s3://{ARTIFACT_BUCKET}/pipeline-nodes/"
                    f"{node_type}/1.0.0/abc123def456/handler.zip"
                ),
                "code_sha256": "abc123def456abc123def456",
                "runtime": "python3.13",
                "memory_mb": 1024,
                "timeout_s": 300,
                "version": "1.0.0",
            },
            connections=_default_connections(),
        )
        for node_type in node_types
    }

    return DeployEnv(
        repo=repo,
        execution_repo=execution_repo,
        provisioner=provisioner,
        sfn_gen=sfn_gen,
        events_client=events_client,
        node_definitions=node_definitions,
    )


def _default_connections() -> Any:
    """Return a default ``NodeConnections`` with one input and one output.

    Provides the minimal connection metadata so that
    ``validate_connections()`` can perform handle-level validation in
    tests. The handles use ``kinds=['any']`` and match the default
    handle names (``in`` / ``out``) used by ``make_edge()``.
    """
    from nodes.domain.models import NodeConnection, NodeConnections

    return NodeConnections(
        inputs=[
            NodeConnection(name="in", kinds=["any"], required=False, max_connections=-1),
        ],
        outputs=[
            NodeConnection(name="out", kinds=["any"], required=False, max_connections=-1),
        ],
    )


def make_pipeline(
    pipeline_id: str,
    tenant_id: str,
    *,
    status: str,
    version_token: str,
    nodes: list[Any],
    edges: list[Any] | None = None,
    settings: Any = None,
) -> Any:
    """Build a :class:`Pipeline` domain object suitable for moto tests."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )

    return Pipeline(
        pipeline_id=pipeline_id,
        tenant_id=tenant_id,
        name=f"test-pipeline-{pipeline_id}",
        description="",
        active=False,
        status=DeploymentStatus(status),
        configuration=PipelineConfiguration(
            nodes=nodes,
            edges=edges or [],
            settings=settings or PipelineSettings(),
        ),
        version_token=version_token,
    )


def make_action_node(
    instance_id: str,
    alias: str,
    node_type: str = "send-email",
) -> Any:
    """Build a minimal non-trigger :class:`NodeConfig`."""
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig

    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def make_trigger_node(
    instance_id: str,
    alias: str = "trigger",
    node_type: str = "manual-trigger",
) -> Any:
    """Build a minimal trigger-category :class:`NodeConfig` with a pattern."""
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig

    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.TRIGGER,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={
            "trigger_type": "eventbridge",
            "event_pattern": {"source": ["media-lake.test"]},
        },
    )


def make_edge(
    edge_id: str,
    source: str,
    target: str,
    *,
    data_type: str = "any",
) -> Any:
    """Build a minimal :class:`EdgeConfig` between two nodes."""
    from domain.models import EdgeConfig

    return EdgeConfig(
        id=edge_id,
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type=data_type,
    )
