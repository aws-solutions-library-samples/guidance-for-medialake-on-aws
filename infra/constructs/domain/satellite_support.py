"""Satellite Support domain construct.

Creates primary-side infrastructure for satellite region/account management:
- SatelliteRegionManagerRole IAM role with cross-account AssumeRole permissions
- Satellite Region Manager Step Functions state machine
- Provisioning Worker Lambda (satellite_manager)
- Layer Sync Worker Lambda (satellite_layer_sync)
- Artifact Sync Worker Lambda (satellite_artifact_sync)
- CF Template Generator Lambda (cf_template_generator)
- Default-bus rule: shared-utilities layer build SUCCEEDED → Layer Sync Worker
- SSM parameters for role ARN and state machine ARN

"""

import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import Duration
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks

from constants import (
    IAM,
    ArtifactsBucket,
    ConfigService,
    EventsV2,
    LambdaLayers,
    ResourceNames,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.layer_build_config import LayerBuildConfig
from constructs.core.boundary_template import render_boundary_document
from constructs.data.app_bus import AppBusTarget, aws_service_rule

#: The model foundation deployer documents. Pure, stdlib only: the same
#: module the onboarding template generator uses, loaded by path so infra and the template stay
#: in step.
_MODEL_FOUNDATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "backend/src/config/workers/cf_template_generator/model_foundation.py"
)


def _model_foundation():
    spec = importlib.util.spec_from_file_location("_model_foundation", _MODEL_FOUNDATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@dataclass
class SatelliteSupportProps:
    """Properties for SatelliteSupport construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        resource_prefix: Resource prefix for naming (e.g., "mlake").
        event_bus_name: EventBridge bus name for event publishing.
        config_table: Config DynamoDB table for satellite records.
        config_domain_layer: Per-domain Lambda layer (domain-config).
        vpc: VPC for Lambda functions (optional, workers don't need VPC).
        lambda_sg: Lambda security group (optional).
        log_retention: CloudWatch log retention for Lambda functions.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    config_table: dynamodb.ITable
    config_domain_layer: lambda_.ILayerVersion
    vpc: ec2.IVpc | None = None
    lambda_sg: ec2.ISecurityGroup | None = None
    log_retention: logs.RetentionDays | None = None


class SatelliteSupport(Construct):
    """Satellite Support — IAM role, Step Functions, worker Lambdas, EventBridge rules.

    Creates primary-side infrastructure for managing satellite regions and accounts.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SatelliteSupportProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._stack = cdk.Stack.of(self)

        # Create LambdaFactory for worker Lambda creation
        self._create_lambda_factory()

        # Create SatelliteRegionManagerRole IAM role (Req 6.1)
        self._create_manager_role()
        self._create_model_foundation_access()

        # Create worker Lambdas (Req 6.3, 6.4)
        self._create_worker_lambdas()

        # Create Step Functions state machine (Req 6.2)
        self._create_state_machine()

        # Create EventBridge rules (Req 6.3)
        self._create_eventbridge_rules()

        # Grant IAM permissions
        self._grant_iam_permissions()

        # Publish SSM parameters
        self._create_ssm_parameters()

    # ------------------------------------------------------------------
    # LambdaFactory
    # ------------------------------------------------------------------

    def _create_lambda_factory(self) -> None:
        """Create LambdaFactory for satellite worker Lambdas."""
        props = self._props
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=props.vpc,
                lambda_sg=props.lambda_sg,
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            ),
        )

    # ------------------------------------------------------------------
    # IAM Role (Req 6.1)
    # ------------------------------------------------------------------

    def _create_model_foundation_access(self) -> None:
        """Same-account runtime-model locations.

        A cross-account location gets its foundation deployer from the onboarding template
        (``models`` service). One in this account, in another region, uses this one: the same
        policy, plus a Deny on this region so it can never change home's own resources. The
        manager role may run only the foundation stack, as that role.
        """
        props = self._props
        mf = _model_foundation()
        account, region = cdk.Aws.ACCOUNT_ID, cdk.Aws.REGION
        prefix, env = props.resource_prefix, props.environment
        self._model_foundation_deployer = iam.CfnRole(
            self,
            "ModelFoundationDeployer",
            role_name=mf.deployer_role_name(prefix, env),
            assume_role_policy_document=mf.deployer_trust_policy(account),
            policies=[
                iam.CfnRole.PolicyProperty(
                    policy_name="model-foundation",
                    policy_document=mf.deployer_policy(prefix, env, account, home_region=region),
                )
            ],
            description="CloudFormation deploys same-account model foundations as this role",
        )
        for statement in mf.provisioner_statements(prefix, env, account):
            self._manager_role.add_to_policy(iam.PolicyStatement.from_json(statement))

    def _primary_artifact_bucket_name(self) -> str:
        """The primary artifacts bucket the workers copy layers and artifacts from."""
        return ArtifactsBucket.bucket_name_for(
            self._props.environment,
            self._props.resource_prefix,
            account_id=self._stack.account,
            region=self._stack.region,
        )

    def _create_manager_role(self) -> None:
        """Create SatelliteRegionManagerRole with cross-account AssumeRole permissions.

        This role is assumed by the Satellite Region Manager Step Functions
        and worker Lambdas to provision/decommission satellite resources
        across accounts and regions.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        # Permissions boundary for the roles the manager creates in this account
        # (today only the redrive role). The document lives beside the code that
        # creates the role, so backend tests check the redrive policy against it.
        self._role_boundary = iam.ManagedPolicy(
            self,
            "SatelliteRuntimeRoleBoundary",
            managed_policy_name=ConfigService.satellite_role_boundary_name(
                props.resource_prefix, props.environment
            ),
            description=(
                "Permissions boundary for IAM roles the satellite region manager creates "
                "in this account: caps them at the redrive Lambda's DLQ reads, primary-bus "
                "publish and its own logs, whatever their inline policy says."
            ),
            document=render_boundary_document(
                ConfigService.SATELLITE_ROLE_BOUNDARY_TEMPLATE,
                {
                    "Account": self._stack.account,
                    "Stem": prefix,
                    "PrimaryRegion": self._stack.region,
                    "EventBusName": props.event_bus_name,
                },
            ),
        )

        self._manager_role = iam.Role(
            self,
            "SatelliteRegionManagerRole",
            role_name=f"{prefix}-satellite-region-manager",
            assumed_by=iam.CompositePrincipal(
                iam.ServicePrincipal("lambda.amazonaws.com"),
                iam.ServicePrincipal("states.amazonaws.com"),
            ),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
            ],
        )

        account = self._stack.account
        primary_bus_arn = (
            f"arn:aws:events:{self._stack.region}:{account}:event-bus/{props.event_bus_name}"
        )

        # The primary bus by its EventsV2 name too, as every other app-bus publish
        # grant carries (EventsV2PublishGrantMirror only sees iam.Policy and
        # iam.ManagedPolicy, not the inline policy below).
        forward_resources = [primary_bus_arn]
        if EventsV2.supported(self._stack.region):
            forward_resources.append(
                EventsV2.bus_arn_pattern(
                    partition=self._stack.partition,
                    region=self._stack.region,
                    account=account,
                    bus_name=props.event_bus_name,
                )
            )

        # The role same-account satellite forwarding rules hand to EventBridge.
        # EventBridge cannot assume the manager role (Lambda/States trust only).
        self._forwarding_role = iam.Role(
            self,
            "SatelliteEventForwardingRole",
            role_name=ConfigService.satellite_forwarding_role_name(
                props.resource_prefix, props.environment
            ),
            # Only satellite forwarding rules (provision._satellite_name names the
            # bus and the rule) may hand this role to EventBridge.
            assumed_by=iam.ServicePrincipal(
                "events.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:events:*:{account}:rule/"
                            f"{prefix}-satellite-bus-{account}-*/"
                            f"{prefix}-satellite-fwd-{account}-*"
                        )
                    },
                },
            ),
            description="EventBridge forwards same-account satellite bus events to the primary bus",
            inline_policies={
                "forward-to-primary-bus": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            sid="ForwardToPrimaryBus",
                            actions=["events:PutEvents"],
                            resources=forward_resources,
                        )
                    ]
                )
            },
        )

        # Cross-account AssumeRole into satellite accounts
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="AssumeRoleInSatelliteAccounts",
                actions=["sts:AssumeRole"],
                resources=[
                    "arn:aws:iam::*:role/MediaLakeTrustRole",
                    # The name the onboarding template creates (cf_template_generator).
                    f"arn:aws:iam::*:role/{prefix}-MediaLakeTrustRole",
                ],
            )
        )

        # S3 operations for satellite provisioning (buckets, layer ZIPs, artifacts).
        # Same-account satellite buckets only: their names carry the FULL 12-digit
        # account (provision._satellite_name), which keeps these patterns off CDK
        # buckets (ResourceNames.bucket_name uses a 7-character account fragment).
        # Cross-account buckets are reached with the satellite's own credentials.
        satellite_buckets = [
            f"arn:aws:s3:::{prefix}-artifacts-{account}-*",
            f"arn:aws:s3:::{prefix}-pipeline-io-{account}-*",
        ]
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="S3SatelliteProvisioning",
                actions=[
                    "s3:CreateBucket",
                    "s3:PutBucketPolicy",
                    "s3:PutBucketEncryption",
                    "s3:PutBucketVersioning",
                    "s3:PutBucketPublicAccessBlock",
                    "s3:PutBucketLifecycleConfiguration",
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:ListBucket",
                    "s3:DeleteObject",
                    "s3:DeleteBucket",
                    "s3:GetBucketLocation",
                ],
                resources=[*satellite_buckets, *(f"{arn}/*" for arn in satellite_buckets)],
            )
        )
        # Layer ZIPs, model location code (under layers/) and connector artifacts are
        # copied FROM the primary artifact bucket (PRIMARY_ARTIFACT_BUCKET in the
        # workers' environment): the layers/ and connectors/ prefixes only.
        primary_artifact_bucket = self._primary_artifact_bucket_name()
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="S3PrimaryArtifactRead",
                actions=["s3:GetObject", "s3:ListBucket"],
                resources=[
                    f"arn:aws:s3:::{primary_artifact_bucket}",
                    *(
                        f"arn:aws:s3:::{primary_artifact_bucket}/{p}*"
                        for p in (ArtifactsBucket.LAYERS_PREFIX, ArtifactsBucket.CONNECTORS_PREFIX)
                    ),
                ],
            )
        )

        # Lambda operations for layer publishing and satellite Lambda management.
        # Functions and layers are named from the deployment stem
        # (provision._satellite_name); the primary region is denied below.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaSatelliteManagement",
                actions=[
                    "lambda:CreateFunction",
                    "lambda:DeleteFunction",
                    "lambda:UpdateFunctionCode",
                    "lambda:UpdateFunctionConfiguration",
                    "lambda:GetFunction",
                    # The redrive Lambda's DLQ URL is set after the queue exists
                    # (provision.update_redrive_dlq_url reads, then updates, its env).
                    "lambda:GetFunctionConfiguration",
                    "lambda:InvokeFunction",
                    "lambda:AddPermission",
                    "lambda:RemovePermission",
                ],
                resources=[f"arn:aws:lambda:*:{account}:function:{prefix}-*"],
            )
        )
        # Layer sync and decommission list functions; ListFunctions has no resource type.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaListFunctions",
                actions=["lambda:ListFunctions"],
                resources=["*"],
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaSatelliteLayers",
                actions=[
                    "lambda:PublishLayerVersion",
                    "lambda:DeleteLayerVersion",
                    "lambda:ListLayerVersions",
                ],
                resources=[
                    f"arn:aws:lambda:*:{account}:layer:{prefix}-*",
                    f"arn:aws:lambda:*:{account}:layer:{prefix}-*:*",
                ],
            )
        )
        # The layer sync rewrites a satellite function's whole layer list, and
        # Lambda checks GetLayerVersion on EVERY layer in it, including AWS-owned
        # ones such as Powertools — so this one read stays account-wide.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaReadAnyLayerVersion",
                actions=["lambda:GetLayerVersion"],
                resources=["arn:aws:lambda:*:*:layer:*:*"],
            )
        )
        # Event source mappings only on satellite-named functions. CreateEventSourceMapping
        # has no resource type, so the function ARN condition is its only scope.
        satellite_function_condition = {
            "ArnLike": {"lambda:FunctionArn": f"arn:aws:lambda:*:{account}:function:{prefix}-*"}
        }
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaCreateSatelliteEventSourceMappings",
                actions=["lambda:CreateEventSourceMapping"],
                resources=["*"],
                conditions=satellite_function_condition,
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaManageSatelliteEventSourceMappings",
                # No GetEventSourceMapping: its request context has no
                # lambda:FunctionArn, so the condition below could never match it.
                actions=[
                    "lambda:UpdateEventSourceMapping",
                    "lambda:DeleteEventSourceMapping",
                ],
                resources=[f"arn:aws:lambda:*:{account}:event-source-mapping:*"],
                conditions=satellite_function_condition,
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="DenyPrimaryRegionEventSourceMappingChanges",
                effect=iam.Effect.DENY,
                actions=[
                    "lambda:CreateEventSourceMapping",
                    "lambda:UpdateEventSourceMapping",
                    "lambda:DeleteEventSourceMapping",
                ],
                resources=["*"],
                conditions={
                    "ArnLike": {
                        "lambda:FunctionArn": (
                            f"arn:aws:lambda:{self._stack.region}:{account}:function:*"
                        )
                    }
                },
            )
        )
        # The primary region is never a satellite (decommission._would_sweep_primary
        # enforces the same rule), so the manager has no reason to change a function
        # there. Without this deny it could replace the code of any platform Lambda
        # and run as that Lambda's role. The reads are denied too: GetFunction
        # returns a code download URL and GetFunctionConfiguration the
        # environment variables of every platform Lambda.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="DenyPrimaryRegionFunctionChanges",
                effect=iam.Effect.DENY,
                actions=[
                    "lambda:GetFunction",
                    "lambda:GetFunctionConfiguration",
                    "lambda:CreateFunction",
                    "lambda:UpdateFunctionCode",
                    "lambda:UpdateFunctionConfiguration",
                    "lambda:DeleteFunction",
                    "lambda:InvokeFunction",
                    "lambda:AddPermission",
                    "lambda:RemovePermission",
                ],
                resources=[f"arn:aws:lambda:{self._stack.region}:{account}:function:*"],
            )
        )

        # EventBridge: satellite buses and their forwarding rules (named by
        # provision._satellite_name), plus the primary bus.
        satellite_bus = f"{prefix}-satellite-bus-{account}-*"
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgeSatelliteBuses",
                actions=[
                    "events:CreateEventBus",
                    "events:DeleteEventBus",
                    "events:DescribeEventBus",
                ],
                resources=[f"arn:aws:events:*:{account}:event-bus/{satellite_bus}"],
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgeDescribePrimaryBus",
                actions=["events:DescribeEventBus"],
                resources=[primary_bus_arn],
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgeSatelliteRules",
                actions=[
                    "events:PutRule",
                    "events:DeleteRule",
                    "events:PutTargets",
                    "events:RemoveTargets",
                    "events:DescribeRule",
                ],
                resources=[
                    f"arn:aws:events:*:{account}:rule/{satellite_bus}"
                    f"/{prefix}-satellite-fwd-{account}-*"
                ],
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgePublishToPrimaryBus",
                actions=["events:PutEvents"],
                resources=[primary_bus_arn],
            )
        )
        # Cross-account satellites edit the primary bus policy; these actions
        # have no resource type.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgePrimaryBusPolicy",
                actions=["events:PutPermission", "events:RemovePermission"],
                resources=["*"],
            )
        )

        # SQS: the same-account forwarding DLQs.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="SQSSatelliteForwardingDlq",
                actions=[
                    "sqs:CreateQueue",
                    "sqs:DeleteQueue",
                    # Decommission finds the forwarding DLQ by name. Without this SQS answers
                    # "non-existent queue", so the queue was silently left behind.
                    "sqs:GetQueueUrl",
                    "sqs:GetQueueAttributes",
                    "sqs:SetQueueAttributes",
                    "sqs:SendMessage",
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueUrl",
                ],
                resources=[f"arn:aws:sqs:*:{account}:{prefix}-satellite-fwd-dlq-{account}-*"],
            )
        )

        # STS for cross-account operations. Cross-account trust-role names are user
        # input, so AssumeRole stays on * for OTHER accounts; the deny below keeps
        # it out of this account (same-account satellites never assume a role, and
        # without the deny the CDK bootstrap deploy role would be reachable).
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="STSOperations",
                actions=["sts:AssumeRole", "sts:GetCallerIdentity"],
                resources=["*"],
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="DenySameAccountAssumeRole",
                effect=iam.Effect.DENY,
                actions=["sts:AssumeRole"],
                resources=[f"arn:aws:iam::{account}:role/*"],
            )
        )

        # CloudWatch: satellite alarms (observability.py names them) and satellite
        # worker logs. The managed basic-execution policy covers the workers' own logs.
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="CloudWatchSatelliteAlarms",
                actions=[
                    "cloudwatch:PutMetricAlarm",
                    "cloudwatch:DeleteAlarms",
                    "cloudwatch:DescribeAlarms",
                ],
                resources=[f"arn:aws:cloudwatch:*:{account}:alarm:{prefix}-alarm-{account}-*"],
            )
        )
        satellite_logs = f"arn:aws:logs:*:{account}:log-group:/aws/lambda/{prefix}-satellite-*"
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="SatelliteWorkerLogs",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[satellite_logs, f"{satellite_logs}:*"],
            )
        )

        # IAM PassRole: the forwarding role to EventBridge (the same-account
        # forwarding rule's target role), and the redrive role to Lambda.
        redrive_role_arn = (
            f"arn:aws:iam::{account}:role/"
            f"{ConfigService.satellite_redrive_role_name(props.resource_prefix, props.environment)}"
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMPassForwardingRoleToEvents",
                actions=["iam:PassRole"],
                resources=[self._forwarding_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "events.amazonaws.com"}},
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMPassRedriveRole",
                actions=["iam:PassRole"],
                resources=[redrive_role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}},
            )
        )

        # The redrive role is the ONLY same-account role the manager creates. It
        # may create it, or add permissions to it, only under the stack-owned
        # boundary; for PutRolePolicy/AttachRolePolicy IAM checks the boundary the
        # role already carries, so a role made before the boundary cannot be
        # widened until it is set. No iam:DeleteRolePermissionsBoundary.
        boundary_condition = {
            "StringEquals": {"iam:PermissionsBoundary": self._role_boundary.managed_policy_arn}
        }
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMCreateBoundedRedriveRole",
                actions=[
                    "iam:CreateRole",
                    "iam:PutRolePermissionsBoundary",
                    "iam:PutRolePolicy",
                ],
                resources=[redrive_role_arn],
                conditions=boundary_condition,
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMAttachBasicExecutionToRedriveRole",
                actions=["iam:AttachRolePolicy"],
                resources=[redrive_role_arn],
                conditions={
                    **boundary_condition,
                    "ArnEquals": {"iam:PolicyARN": IAM.LAMBDA_BASIC_EXECUTION_POLICY_ARN},
                },
            )
        )
        self._manager_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMReadAndRemoveRedriveRole",
                actions=[
                    "iam:GetRole",
                    "iam:TagRole",
                    "iam:ListRolePolicies",
                    "iam:DeleteRolePolicy",
                    "iam:DetachRolePolicy",
                    "iam:DeleteRole",
                ],
                resources=[redrive_role_arn],
            )
        )

        # Separate role for Step Functions to avoid circular dependency
        # (SFN needs lambda:InvokeFunction on the worker Lambda, but the
        # worker Lambda depends on the manager role's policy)
        self._sfn_role = iam.Role(
            self,
            "SatelliteManagerSfnRole",
            role_name=f"{prefix}-satellite-manager-sfn",
            assumed_by=iam.ServicePrincipal("states.amazonaws.com"),
        )

    # ------------------------------------------------------------------
    # Worker Lambdas (Req 6.3, 6.4)
    # ------------------------------------------------------------------

    def _create_worker_lambdas(self) -> None:
        """Create satellite worker Lambda functions.

        - Provisioning Worker: orchestrates satellite provisioning/decommission
        - Layer Sync Worker: syncs Lambda layers to satellites on build events
        - Artifact Sync Worker: syncs connector artifacts to satellites
        - CF Template Generator: generates CloudFormation templates for cross-account
        """
        props = self._props
        common_env = {
            "CONFIG_TABLE_NAME": props.config_table.table_name,
            # The runtime-model location guard: decommission is refused
            # while a LOCATION# item is attached to the satellite. Name by convention: the
            # runtime stack is deployed after this one.
            "MODELS_RUNTIME_TABLE_NAME": _runtime_table_name(props),
            "ENVIRONMENT": props.environment,
            "RESOURCE_PREFIX": props.resource_prefix,
            "PRIMARY_ACCOUNT_ID": self._stack.account,
            "MEDIA_LAKE_ACCOUNT_ID": self._stack.account,
            "PRIMARY_REGION": self._stack.region,
            # MUST match the real artifacts bucket CoreStack creates via
            # ResourceNames.bucket_name — the previous inline template merged the
            # token-fallback "s3-" shape with the account/region suffix and could
            # never match.
            "PRIMARY_ARTIFACT_BUCKET": self._primary_artifact_bucket_name(),
            # Every same-account role the manager creates must carry this boundary
            # (satellite_manager/satellite_roles.py); IAM refuses it otherwise.
            ConfigService.SATELLITE_ROLE_BOUNDARY_ENV: self._role_boundary.managed_policy_arn,
            # Target role of same-account forwarding rules (provision.create_forwarding_rule).
            ConfigService.SATELLITE_FORWARDING_ROLE_ENV: self._forwarding_role.role_arn,
        }

        for statement in _attachment_index_read(self._stack, props):
            self._manager_role.add_to_policy(statement)

        # Provisioning Worker (satellite_manager)
        self._provisioning_worker = self._factory.worker_function(
            "SatelliteManager",
            entry="backend/src/config/workers/satellite_manager",
            handler="handler.handler",
            function_name="satellite-manager",
            execution_role=self._manager_role,
            profile=LambdaProfiles.HEAVY,
            description="Satellite Region Manager — provisions and decommissions satellite infrastructure",
            domain_layer=self._props.config_domain_layer,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables=common_env,
        )

        # Layer Sync Worker. The CodeBuild event names only the project, so the
        # worker maps project name → layer name.
        self._satellite_layer_projects = {
            LayerBuildConfig(
                layer_name=name,
                python_version=LambdaLayers.SATELLITE_LAYER_VARIANT[0],
                architecture=LambdaLayers.SATELLITE_LAYER_VARIANT[1],
                environment=props.environment,
                resource_prefix=props.resource_prefix,
            ).project_name: name
            for name in LambdaLayers.SATELLITE_SYNCED_LAYERS
        }
        self._layer_sync_worker = self._factory.worker_function(
            "SatelliteLayerSync",
            entry="backend/src/config/workers/satellite_layer_sync",
            function_name="satellite-layer-sync",
            execution_role=self._manager_role,
            profile=LambdaProfiles.BACKGROUND,
            description="Satellite Layer Sync — copies Lambda layers to active satellites",
            domain_layer=self._props.config_domain_layer,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables={
                **common_env,
                "SATELLITE_LAYER_BUILD_PROJECTS": json.dumps(self._satellite_layer_projects),
            },
        )

        # Artifact Sync Worker
        self._artifact_sync_worker = self._factory.worker_function(
            "SatelliteArtifactSync",
            entry="backend/src/config/workers/satellite_artifact_sync",
            function_name="satellite-artifact-sync",
            execution_role=self._manager_role,
            profile=LambdaProfiles.BACKGROUND,
            description="Satellite Artifact Sync — syncs connector artifacts to satellites",
            domain_layer=self._props.config_domain_layer,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables=common_env,
        )

        # CF Template Generator
        self._cf_template_generator = self._factory.worker_function(
            "CfTemplateGenerator",
            entry="backend/src/config/workers/cf_template_generator",
            function_name="cf-template-generator",
            profile=LambdaProfiles.BACKGROUND,
            description="CloudFormation Template Generator — generates cross-account onboarding templates",
            environment_variables=common_env,
        )

    # ------------------------------------------------------------------
    # Step Functions State Machine (Req 6.2)
    # ------------------------------------------------------------------

    def _create_state_machine(self) -> None:
        """Create Satellite Region Manager Step Functions state machine.

        Simple state machine that routes to the provisioning worker Lambda
        based on the action type (PROVISION, DECOMMISSION, SYNC).
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        # Invoke the provisioning worker Lambda
        invoke_worker = tasks.LambdaInvoke(
            self,
            "InvokeProvisioningWorker",
            lambda_function=self._provisioning_worker.function,
            output_path="$.Payload",
            retry_on_service_exceptions=True,
        )

        # Add retry with backoff for transient failures
        invoke_worker.add_retry(
            errors=["States.TaskFailed"],
            interval=Duration.seconds(30),
            max_attempts=2,
            backoff_rate=2.0,
        )

        # Add catch for unrecoverable failures
        fail_state = sfn.Fail(
            self,
            "ProvisioningFailed",
            cause="Satellite provisioning/decommission failed after retries",
            error="SatelliteOperationFailed",
        )
        invoke_worker.add_catch(fail_state, errors=["States.ALL"])

        # Build the state machine
        self._state_machine = sfn.StateMachine(
            self,
            "SatelliteRegionManager",
            state_machine_name=f"{prefix}-satellite-region-manager",
            definition_body=sfn.DefinitionBody.from_chainable(invoke_worker),
            timeout=Duration.hours(1),
            tracing_enabled=True,
            logs=sfn.LogOptions(
                destination=logs.LogGroup(
                    self,
                    "SatelliteManagerLogs",
                    retention=logs.RetentionDays.TWO_WEEKS,
                ),
                # Log ALL events (cdk-nag AwsSolutions-SF1): full event logging
                # aids operators troubleshooting and audit.
                level=sfn.LogLevel.ALL,
            ),
            role=self._sfn_role,
        )

    # ------------------------------------------------------------------
    # EventBridge Rules (Req 6.3)
    # ------------------------------------------------------------------

    def _create_eventbridge_rules(self) -> None:
        """Create EventBridge rules for satellite sync triggers.

        - A satellite-synced layer's CodeBuild build SUCCEEDED → Layer Sync Worker

        The trigger is CodeBuild's own state-change event on the default bus. The
        layer builds run in LayerBuildStack, which deploys before the app bus
        exists, so a build cannot publish to the app bus; CodeBuild emits this
        event for every build. The build writes ``layers/<name>/latest.zip``
        before it ends, so a SUCCEEDED build always has a ZIP to sync.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        self._layer_sync_rule = aws_service_rule(
            self,
            "LayerBuildCompletedRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{prefix}-satellite-layer-sync-trigger",
            event_pattern=events.EventPattern(
                source=["aws.codebuild"],
                detail_type=["CodeBuild Build State Change"],
                detail={
                    "build-status": ["SUCCEEDED"],
                    "project-name": sorted(self._satellite_layer_projects),
                },
            ),
            description="Triggers satellite layer sync when a satellite layer build succeeds",
            targets=[
                AppBusTarget.function(
                    self._layer_sync_worker.function,
                    retry_attempts=2,
                )
            ],
        )

    # ------------------------------------------------------------------
    # IAM Permissions
    # ------------------------------------------------------------------

    def _grant_iam_permissions(self) -> None:
        """Grant IAM permissions for satellite support resources."""
        props = self._props

        # Config table read/write for all workers
        props.config_table.grant_read_write_data(self._manager_role)

        # CF Template Generator needs DynamoDB for registration records
        props.config_table.grant_read_write_data(self._cf_template_generator.function)

        # EventBridge PutEvents for all workers
        event_bus_arn = (
            f"arn:aws:events:{self._stack.region}:{self._stack.account}"
            f":event-bus/{props.event_bus_name}"
        )
        eventbridge_policy = iam.PolicyStatement(
            actions=["events:PutEvents"],
            resources=[event_bus_arn],
        )
        self._cf_template_generator.function.add_to_role_policy(eventbridge_policy)

        # State machine start execution for the Config API Lambda
        # (the Config API will need to start executions — granted externally)

    # ------------------------------------------------------------------
    # SSM Parameters
    # ------------------------------------------------------------------

    def _create_ssm_parameters(self) -> None:
        """Publish SSM parameters for cross-stack references."""
        props = self._props

        ssm.StringParameter(
            self,
            "ManagerRoleArnParam",
            parameter_name=SSMPaths.satellite_manager_role_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._manager_role.role_arn,
            description="Satellite Region Manager IAM role ARN",
        )

        ssm.StringParameter(
            self,
            "StateMachineArnParam",
            parameter_name=SSMPaths.satellite_manager_state_machine_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._state_machine.state_machine_arn,
            description="Satellite Region Manager Step Functions state machine ARN",
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def manager_role(self) -> iam.IRole:
        """The SatelliteRegionManagerRole IAM role."""
        return self._manager_role

    @property
    def state_machine(self) -> sfn.IStateMachine:
        """The Satellite Region Manager Step Functions state machine."""
        return self._state_machine

    @property
    def provisioning_worker(self):
        """The Provisioning Worker Lambda construct (PythonLambdaConstruct)."""
        return self._provisioning_worker

    @property
    def layer_sync_worker(self):
        """The Layer Sync Worker Lambda construct (PythonLambdaConstruct)."""
        return self._layer_sync_worker

    @property
    def artifact_sync_worker(self):
        """The Artifact Sync Worker Lambda construct (PythonLambdaConstruct)."""
        return self._artifact_sync_worker

    @property
    def cf_template_generator(self):
        """The CF Template Generator Lambda construct (PythonLambdaConstruct)."""
        return self._cf_template_generator


def _runtime_table_name(props: object) -> str:
    """``{prefix}-{env}-models-runtime`` (ModelRuntime.TABLE_NAME)."""
    return ResourceNames.table_name(
        "models-runtime",
        props.environment,  # type: ignore[attr-defined]
        props.resource_prefix,  # type: ignore[attr-defined]
    )


def _attachment_index_read(stack: cdk.Stack, props: object) -> list[iam.PolicyStatement]:
    """Query only the runtime table's ``satellite-attachment-index`` (the decommission guard).

    The table is encrypted with the core KMS key, so the read also needs ``kms:Decrypt`` on it,
    only through DynamoDB. Without it the guard could never read the table and refused every
    satellite decommission (found in a fresh-destroy test).
    """
    name = _runtime_table_name(props)
    core_key = ssm.StringParameter.value_for_string_parameter(
        stack,
        SSMPaths.core_kms_key_arn(
            props.resource_prefix,  # type: ignore[attr-defined]
            props.environment,  # type: ignore[attr-defined]
        ),
    )
    return [
        iam.PolicyStatement(
            sid="ModelLocationAttachmentRead",
            actions=["dynamodb:Query"],
            resources=[
                f"arn:{stack.partition}:dynamodb:{stack.region}:{stack.account}:table/{name}"
                "/index/satellite-attachment-index"
            ],
        ),
        iam.PolicyStatement(
            sid="ModelLocationAttachmentKey",
            actions=["kms:Decrypt"],
            resources=[core_key],
            conditions={
                "StringEquals": {"kms:ViaService": f"dynamodb.{stack.region}.amazonaws.com"}
            },
        ),
    ]
