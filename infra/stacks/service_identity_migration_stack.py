"""Service identity migration stack — ends the authorizer's migration window.

Deploys after every other stack (``infra/app.py`` adds the dependencies) and runs
``infra/custom_resources/service_identity_migration``: tags the runtime pipeline and
connector roles, redeploys every deployed pipeline, upgrades S3 connector Workers to
the version that sends the signed identity proof, and then switches the custom
authorizer to ENFORCING (one-way). See that handler for the full contract.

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

from constants import ConnectorService, PipelinesService, ResourceNames, ServiceIdentity
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)

_SOURCE = Path(__file__).resolve().parents[1] / "custom_resources" / "service_identity_migration"

S3_TARGET_VERSION = ServiceIdentity.MIGRATION_S3_TARGET_VERSION
MIGRATION_REVISION = ServiceIdentity.MIGRATION_REVISION


@dataclass
class ServiceIdentityMigrationStackProps:
    environment: str
    resource_prefix: str
    log_retention: logs.RetentionDays | None = None


class ServiceIdentityMigrationStack(Stack):
    """Runs the one-way service identity migration at the end of every deploy."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ServiceIdentityMigrationStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        prefix, environment = props.resource_prefix, props.environment
        auth_table = ResourceNames.table_name("auth", environment, prefix)
        connectors_table = ResourceNames.table_name("connectors", environment, prefix)
        fleet_arn = ssm.StringParameter.value_for_string_parameter(
            self, PipelinesService.SSMPaths.fleet_redeploy_arn(prefix, environment)
        )
        provisioning_arn = ssm.StringParameter.value_for_string_parameter(
            self, ConnectorService.SSMPaths.provisioning_worker_arn(prefix, environment)
        )

        role = iam.Role(
            self,
            "MigrationRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Service identity migration (tags runtime roles, drives redeploys)",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        # ListRoles cannot be resource-scoped; tag reads and writes are confined to
        # this deployment's runtime role names.
        role.add_to_policy(iam.PolicyStatement(actions=["iam:ListRoles"], resources=["*"]))
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["iam:ListRoleTags", "iam:TagRole"],
                resources=[
                    f"arn:aws:iam::{self.account}:role/{prefix}-{environment}-pipe-role-*",
                    f"arn:aws:iam::{self.account}:role/{prefix}-{environment}-connector-*",
                ],
            )
        )
        # The auth domain's own table (the migration's progress), granted through the
        # table construct.
        dynamodb.Table.from_table_name(self, "AuthTable", auth_table).grant(
            role, "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Scan"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{connectors_table}"
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"], resources=[fleet_arn, provisioning_arn]
            )
        )

        environment_variables = {
            "RESOURCE_PREFIX": prefix,
            "ENVIRONMENT": environment,
            "AUTH_TABLE_NAME": auth_table,
            "CONNECTORS_TABLE_NAME": connectors_table,
            "FLEET_REDEPLOY_FN_ARN": fleet_arn,
            "CONNECTOR_PROVISIONING_FN_ARN": provisioning_arn,
            "S3_TARGET_VERSION": S3_TARGET_VERSION,
        }
        functions = {}
        for hook, handler in (
            ("OnEvent", "handler.on_event"),
            ("IsComplete", "handler.is_complete"),
        ):
            functions[hook] = lambda_.Function(
                self,
                f"Migration{hook}Fn",
                function_name=f"{prefix}-{environment}-service-identity-migration-{hook.lower()}",
                runtime=lambda_.Runtime.PYTHON_3_13,
                architecture=lambda_.Architecture.ARM_64,
                handler=handler,
                code=lambda_.Code.from_asset(str(_SOURCE)),
                role=role,
                # A poll upgrades up to eight connectors, each a synchronous worker
                # invoke; the start step scans and fans out the whole fleet.
                timeout=Duration.minutes(14),
                memory_size=512,
                environment=environment_variables,
                log_group=logs.LogGroup(
                    self,
                    f"Migration{hook}LogGroup",
                    log_group_name=(
                        f"/aws/lambda/{prefix}-{environment}-service-identity-migration-"
                        f"{hook.lower()}"
                    ),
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
                # The fleet's redeploys run in parallel; two hours covers a large one.
                total_timeout=2 * 60 * 60,
            ),
        )
        CustomResource(
            self,
            "Migration",
            service_token=provider.service_token,
            properties={"Revision": MIGRATION_REVISION, "S3TargetVersion": S3_TARGET_VERSION},
        )
