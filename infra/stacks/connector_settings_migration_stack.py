"""Connector settings migration stack — moves S3 connectors onto declared settings.

Deploys after every other stack of the environment except the service identity
migration (which depends on it) and the deprovision stack (``infra/app.py`` adds
the dependencies), and runs ``infra/custom_resources/connector_settings_migration``:
every S3 connector record written before declared settings gets its ``config``, and
its Worker is upgraded to the first S3 version that declares them. See that handler
for the full contract.

"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import ConnectorService, ResourceNames
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)

_SOURCE = Path(__file__).resolve().parents[1] / "custom_resources" / "connector_settings_migration"

S3_TARGET_VERSION = ConnectorService.SETTINGS_MIGRATION_S3_VERSION
MIGRATION_REVISION = ConnectorService.SETTINGS_MIGRATION_REVISION


@dataclass
class ConnectorSettingsMigrationStackProps:
    environment: str
    resource_prefix: str
    connectors_table: dynamodb.ITable
    log_retention: logs.RetentionDays | None = None


class ConnectorSettingsMigrationStack(Stack):
    """Runs the one-time connector settings migration near the end of a deploy."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorSettingsMigrationStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        prefix, environment = props.resource_prefix, props.environment
        connectors_table = ResourceNames.table_name("connectors", environment, prefix)
        provisioning_arn = ssm.StringParameter.value_for_string_parameter(
            self, ConnectorService.SSMPaths.provisioning_worker_arn(prefix, environment)
        )

        role = iam.Role(
            self,
            "MigrationRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Connector settings migration (scans connectors, drives the worker)",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        # The scan finds the records; the progress item is the only one it writes.
        # The connector records themselves are written by the provisioning worker.
        props.connectors_table.grant(
            role,
            "dynamodb:Scan",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
        )
        role.add_to_policy(
            iam.PolicyStatement(actions=["lambda:InvokeFunction"], resources=[provisioning_arn])
        )

        environment_variables = {
            "CONNECTORS_TABLE_NAME": connectors_table,
            "CONNECTOR_PROVISIONING_FN_ARN": provisioning_arn,
            "S3_TARGET_VERSION": S3_TARGET_VERSION,
        }
        functions = {}
        for hook, handler in (
            ("OnEvent", "handler.on_event"),
            ("IsComplete", "handler.is_complete"),
        ):
            name = f"{prefix}-{environment}-connector-settings-migration-{hook.lower()}"
            functions[hook] = lambda_.Function(
                self,
                f"Migration{hook}Fn",
                function_name=name,
                runtime=lambda_.Runtime.PYTHON_3_13,
                architecture=lambda_.Architecture.ARM_64,
                handler=handler,
                code=lambda_.Code.from_asset(str(_SOURCE)),
                role=role,
                # A poll migrates up to eight connectors, each a synchronous worker
                # invoke that may upgrade the Worker.
                timeout=Duration.minutes(14),
                memory_size=512,
                environment=environment_variables,
                log_group=logs.LogGroup(
                    self,
                    f"Migration{hook}LogGroup",
                    log_group_name=f"/aws/lambda/{name}",
                    retention=props.log_retention or logs.RetentionDays.ONE_MONTH,
                    removal_policy=RemovalPolicy.DESTROY,
                ),
            )

        provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=functions["OnEvent"],
                is_complete_handler=functions["IsComplete"],
                query_interval=30,
                total_timeout=2 * 60 * 60,
            ),
        )
        CustomResource(
            self,
            "Migration",
            service_token=provider.service_token,
            properties={"Revision": MIGRATION_REVISION, "S3TargetVersion": S3_TARGET_VERSION},
        )
