"""Pre-Deployment Validation Construct for AWS CDK.

This construct creates a Step Function and Custom Resource that cleans up
conflicting CloudWatch Log Groups, and leftovers of an earlier deployment of the
same prefix and environment, before stack deployment (CloudFormation Create), and
sweeps what the teardown left behind after every other stack is gone (Delete).

"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks

from constants import (
    CloudWatch,
    ColdTier,
    Edge,
    EventsV2,
    Lambda,
    PlatformBuckets,
    PreDeploymentValidation,
    ResourceNames,
)
from constants._core import naming_account

from .._cdk import Construct
from .custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from .residue_layer import create_residue_layer


@dataclass
class PreDeploymentValidationProps:
    """Properties for PreDeploymentValidationConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        timeout_minutes: Maximum time for cleanup operation (default: 5)
        removal_policy: Removal policy for resources (default: DESTROY)

    """

    environment: str
    resource_prefix: str
    timeout_minutes: int = PreDeploymentValidation.CLEANUP_TIMEOUT_MINUTES
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    log_retention: logs.RetentionDays | None = None


# Minutes added to ``timeout_minutes`` for the state machine (cleanup 5 + residue)
# and, one more, for the provider. 5 + 7 = 12 and 13 with the defaults.
_RESIDUE_EXTRA_MINUTES = 7


class PreDeploymentValidationConstruct(Construct):
    """CDK construct for pre-deployment validation.

    Creates a Step Function state machine that invokes a cleanup Lambda
    to remove conflicting CloudWatch Log Groups before deployment.

    The construct includes:
    - Cleanup Lambda function for log group deletion
    - Step Function state machine for orchestration
    - Custom Resource to trigger validation during deployment
    - SSM parameters for cross-stack reference

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PreDeploymentValidationProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create the cleanup Lambda function
        self._cleanup_lambda = self._create_cleanup_lambda(stack)

        # Create the residue sweep Lambda (deploy_start in the state machine,
        # teardown_end from the provider's Delete)
        self._residue_lambda = self._create_residue_lambda(stack)

        # Create the Step Function state machine
        self._state_machine = self._create_state_machine()

        # Grant Step Function permissions to invoke Lambda
        self._cleanup_lambda.grant_invoke(self._state_machine)
        self._residue_lambda.grant_invoke(self._state_machine)

        # Create the Custom Resource provider and resource
        self._create_custom_resource(stack)

        # Create SSM parameters for cross-stack reference
        self._create_ssm_parameters()

    def _create_cleanup_lambda(self, stack: Stack) -> lambda_.Function:
        """Create the cleanup Lambda function."""
        # Get the Lambda code path
        lambda_path = (
            Path(__file__).parent.parent.parent.parent
            / "backend"
            / "src"
            / "validation"
            / "cleanup"
        )

        # Create log group for the Lambda
        log_group = logs.LogGroup(
            self,
            "CleanupLambdaLogGroup",
            log_group_name=f"/aws/lambda/{self._props.resource_prefix}-{self._props.environment}-validation-cleanup",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        # Create the Lambda function
        cleanup_lambda = lambda_.Function(
            self,
            "CleanupLambda",
            function_name=f"{self._props.resource_prefix}-{self._props.environment}-validation-cleanup",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(lambda_path)),
            timeout=Duration.minutes(self._props.timeout_minutes),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Cleans up CloudWatch Log Groups before deployment",
            environment={
                "RESOURCE_PREFIX": self._props.resource_prefix,
                "ENVIRONMENT": self._props.environment,
                "POWERTOOLS_SERVICE_NAME": "pre-deployment-validation",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Grant permissions to list and delete log groups
        # logs:DescribeLogGroups requires resource: * (AWS limitation)
        cleanup_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeLogGroups",
                actions=["logs:DescribeLogGroups"],
                resources=["*"],
            )
        )

        # logs:DeleteLogGroup scoped to the pattern
        log_group_pattern = f"arn:aws:logs:{stack.region}:{stack.account}:log-group:*{self._props.resource_prefix}-{self._props.environment}*"
        cleanup_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteLogGroups",
                actions=["logs:DeleteLogGroup"],
                resources=[log_group_pattern],
            )
        )

        return cleanup_lambda

    def _create_residue_lambda(self, stack: Stack) -> lambda_.Function:
        """Create the residue sweep Lambda and its layer.

        The layer is built at synth time from ``backend/src/deployment_residue``.
        It must not use the CodeBuild-built shared layer: ``LayerBuildStack``
        depends on this stack, so that layer does not exist yet when this runs.
        """
        prefix = self._props.resource_prefix
        env = self._props.environment
        backend_src = Path(__file__).parent.parent.parent.parent / "backend" / "src"

        layer = create_residue_layer(self, "ResidueLayer")

        log_group = logs.LogGroup(
            self,
            "ResidueLambdaLogGroup",
            log_group_name=f"/aws/lambda/{prefix}-{env}-validation-residue",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        residue_lambda = lambda_.Function(
            self,
            "ResidueLambda",
            function_name=f"{prefix}-{env}-validation-residue",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(backend_src / "validation" / "residue")),
            layers=[layer],
            timeout=Duration.minutes(PreDeploymentValidation.RESIDUE_TIMEOUT_MINUTES),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Removes leftovers of an earlier deployment of this environment",
            environment={
                "RESOURCE_PREFIX": prefix,
                "ENVIRONMENT": env,
                "HOME_REGION": stack.region,
                "EDGE_REGION": Edge.REGION,
                # Segments only: the bucket names need the account and region, which
                # the Lambda reads from its own ARN and HOME_REGION.
                "PLATFORM_BUCKET_NAMES": ",".join(PlatformBuckets.NAMES),
                "TABLE_BUCKET_NAME": ColdTier.table_bucket_name(prefix, env),
                "VECTOR_BUCKET_NAME": ResourceNames.vector_bucket_name(env, prefix),
                "BUS_NAME": EventsV2.bus_name(prefix, env),
                "OWN_STACK_NAME": stack.stack_name,
                "POWERTOOLS_SERVICE_NAME": "pre-deployment-validation-residue",
            },
            log_group=log_group,
        )
        self._grant_residue_permissions(residue_lambda, stack)
        return residue_lambda

    def _grant_residue_permissions(self, fn: lambda_.Function, stack: Stack) -> None:
        """Least-privilege grants for the residue sweep.

        Everything is scoped to this prefix and environment. A ``*`` resource
        appears only on List/Describe actions the service cannot scope, each
        commented. Reads that cannot be scoped are not deletes.
        """
        prefix = self._props.resource_prefix
        env = self._props.environment
        account = stack.account
        partition = stack.partition
        home = stack.region
        edge = Edge.REGION
        regions = [home] if home == edge else [home, edge]
        name_glob = f"{prefix}-{env}-*"

        def add(sid: str, actions: list[str], resources: list[str], **kwargs) -> None:
            fn.add_to_role_policy(
                iam.PolicyStatement(sid=sid, actions=actions, resources=resources, **kwargs)
            )

        # CloudFormation: ListStacks has no resource-level support.
        add("CfnListStacks", ["cloudformation:ListStacks"], ["*"])
        add(
            "CfnStacks",
            [
                "cloudformation:DescribeStacks",
                "cloudformation:DescribeStackResources",
                "cloudformation:ListStackResources",
                "cloudformation:GetTemplate",
                "cloudformation:DeleteStack",
            ],
            [f"arn:{partition}:cloudformation:{r}:{account}:stack/{name_glob}/*" for r in regions],
        )

        # WAF: the List calls have no resource-level support.
        add(
            "WafList",
            ["wafv2:ListWebACLs", "wafv2:ListIPSets", "wafv2:ListRegexPatternSets"],
            ["*"],
        )
        waf_arns = []
        for scope_name, region in (("regional", home), ("global", edge)):
            for kind in ("webacl", "ipset", "regexpatternset"):
                waf_arns.append(
                    f"arn:{partition}:wafv2:{region}:{account}:{scope_name}/{kind}/{name_glob}"
                )
        add(
            "WafManage",
            [
                "wafv2:GetWebACL",
                "wafv2:DeleteWebACL",
                "wafv2:GetIPSet",
                "wafv2:DeleteIPSet",
                "wafv2:GetRegexPatternSet",
                "wafv2:DeleteRegexPatternSet",
                "wafv2:GetLoggingConfiguration",
                "wafv2:DeleteLoggingConfiguration",
                "wafv2:ListResourcesForWebACL",
                "wafv2:DisassociateWebACL",
            ],
            waf_arns,
        )

        # CloudFront: the List calls have no resource-level support. Policies and
        # origin access controls are named by generated ids, so the delete is scoped
        # to the account; the sweep deletes only those named for this environment
        # and not in use.
        add(
            "CloudFrontList",
            [
                "cloudfront:ListDistributions",
                "cloudfront:ListCachePolicies",
                "cloudfront:ListResponseHeadersPolicies",
                "cloudfront:ListOriginAccessControls",
            ],
            ["*"],
        )
        add(
            "CloudFrontManage",
            [
                "cloudfront:GetCachePolicy",
                "cloudfront:DeleteCachePolicy",
                "cloudfront:GetResponseHeadersPolicy",
                "cloudfront:DeleteResponseHeadersPolicy",
                "cloudfront:GetOriginAccessControl",
                "cloudfront:DeleteOriginAccessControl",
            ],
            [
                f"arn:{partition}:cloudfront::{account}:{kind}/*"
                for kind in ("cache-policy", "response-headers-policy", "origin-access-control")
            ],
        )

        # Logs: DescribeLogGroups has no resource-level support.
        add("LogsDescribe", ["logs:DescribeLogGroups"], ["*"])
        add(
            "WafLogGroups",
            ["logs:DeleteLogGroup"],
            [
                f"arn:{partition}:logs:{r}:{account}:log-group:aws-waf-logs-{name_glob}"
                for r in regions
            ],
        )

        # ACM: ListCertificates has no resource-level support, and a certificate
        # name cannot be scoped, so the delete requires the prefix tag.
        add("AcmList", ["acm:ListCertificates"], ["*"])
        add(
            "AcmRead",
            ["acm:DescribeCertificate", "acm:ListTagsForCertificate"],
            [f"arn:{partition}:acm:{r}:{account}:certificate/*" for r in regions],
        )
        add(
            "AcmDelete",
            ["acm:DeleteCertificate"],
            [f"arn:{partition}:acm:{r}:{account}:certificate/*" for r in regions],
            conditions={"StringEquals": {"aws:ResourceTag/media_lake_resource_prefix": prefix}},
        )

        # SSM: the edge parameters live in the edge region.
        add(
            "EdgeParameters",
            ["ssm:GetParametersByPath", "ssm:DeleteParameters"],
            [
                f"arn:{partition}:ssm:{edge}:{account}:parameter/{prefix}/{env}/edge",
                f"arn:{partition}:ssm:{edge}:{account}:parameter/{prefix}/{env}/edge/*",
            ],
        )

        # KMS: ListAliases has no resource-level support. The alias is deleted
        # first, so once it is gone the key can no longer be matched by alias:
        # scheduling the key deletion is gated on the prefix tag CloudFormation
        # puts on the key instead.
        add("KmsListAliases", ["kms:ListAliases"], ["*"])
        add(
            "KmsAlias",
            ["kms:DeleteAlias"],
            [f"arn:{partition}:kms:{home}:{account}:alias/{name_glob}"],
        )
        add(
            "KmsAliasTargetKey",
            ["kms:DeleteAlias"],
            [f"arn:{partition}:kms:{home}:{account}:key/*"],
            conditions={"ForAnyValue:StringLike": {"kms:ResourceAliases": f"alias/{name_glob}"}},
        )
        add(
            "KmsScheduleDeletion",
            ["kms:DescribeKey", "kms:ScheduleKeyDeletion"],
            [f"arn:{partition}:kms:{home}:{account}:key/*"],
            conditions={"StringEquals": {"aws:ResourceTag/media_lake_resource_prefix": prefix}},
        )

        # EventsV2: ListEventBuses has no resource-level support.
        add("EventsList", ["events:ListEventBuses"], ["*"])
        add(
            "EventsBus",
            ["events:DescribeEventBus", "events:DeleteEventBus"],
            [
                EventsV2.bus_arn_pattern(
                    partition=partition,
                    region=home,
                    account=account,
                    bus_name=EventsV2.bus_name(prefix, env),
                )
            ],
        )

        # S3 Tables and S3 Vectors: exact bucket names. The List calls have no
        # resource-level support.
        table_bucket = ColdTier.table_bucket_name(prefix, env)
        vector_bucket = ResourceNames.vector_bucket_name(env, prefix)
        add("S3TablesList", ["s3tables:ListTableBuckets"], ["*"])
        add(
            "S3TablesManage",
            [
                "s3tables:GetTableBucket",
                "s3tables:ListNamespaces",
                "s3tables:ListTables",
                "s3tables:DeleteTable",
                "s3tables:DeleteNamespace",
                "s3tables:DeleteTableBucket",
            ],
            [
                f"arn:{partition}:s3tables:{home}:{account}:bucket/{table_bucket}",
                f"arn:{partition}:s3tables:{home}:{account}:bucket/{table_bucket}/table/*",
            ],
        )
        add("S3VectorsList", ["s3vectors:ListVectorBuckets"], ["*"])
        add(
            "S3VectorsManage",
            [
                "s3vectors:ListIndexes",
                "s3vectors:DeleteIndex",
                "s3vectors:DeleteVectorBucket",
            ],
            [
                f"arn:{partition}:s3vectors:{home}:{account}:bucket/{vector_bucket}",
                f"arn:{partition}:s3vectors:{home}:{account}:bucket/{vector_bucket}/index/*",
            ],
        )

        # S3: ListAllMyBuckets has no resource-level support. Platform buckets by name,
        # with the account when this synth knows it (a token has no usable prefix).
        acct7 = (naming_account(account) or "")[:7] or "*"
        bucket_arns = [
            f"arn:{partition}:s3:::{prefix}-{env}-{n}-{acct7}-{home}" for n in PlatformBuckets.NAMES
        ]
        add("S3ListBuckets", ["s3:ListAllMyBuckets"], ["*"])
        add(
            "S3PlatformBuckets",
            [
                "s3:ListBucket",
                "s3:ListBucketVersions",
                "s3:DeleteBucket",
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
            ],
            bucket_arns + [f"{arn}/*" for arn in bucket_arns],
        )

        # Detect-only inventory for the data classes. None of these resources can
        # be scoped by name for a List, and the sweep never deletes them.
        add(
            "InventoryLists",
            ["dynamodb:ListTables", "iam:ListRoles", "iam:ListPolicies", "tag:GetResources"],
            ["*"],
        )

    def _create_state_machine(self) -> sfn.StateMachine:
        """Create the Step Function state machine."""
        # Create the cleanup task
        cleanup_task = tasks.LambdaInvoke(
            self,
            "CleanupLogGroups",
            lambda_function=self._cleanup_lambda,
            result_path="$.cleanup_result",
            result_selector={
                "status.$": "$.Payload.status",
                "deleted_count.$": "$.Payload.deleted_count",
                "failed_count.$": "$.Payload.failed_count",
            },
        )

        # Residue check: removes what an earlier attempt left behind, fails with the
        # blocked resources and their remedy when it cannot.
        residue_task = tasks.LambdaInvoke(
            self,
            "ResidueCheck",
            lambda_function=self._residue_lambda,
            payload=sfn.TaskInput.from_object({"phase": "deploy_start"}),
            result_path="$.residue_result",
            result_selector={
                "status.$": "$.Payload.status",
                "removed_count.$": "$.Payload.removed_count",
                "skipped_count.$": "$.Payload.skipped_count",
            },
        )

        # Create success state
        success_state = sfn.Succeed(
            self,
            "ValidationComplete",
            comment="Pre-deployment validation completed successfully",
        )

        # Create fail state for error handling
        fail_state = sfn.Fail(
            self,
            "ValidationFailed",
            # The cause names the failing step and, for the residue check, the
            # resources to deal with and how.
            cause_path="$.error.Cause",
            error_path="$.error.Error",
        )

        # Add error handling to cleanup task
        cleanup_task.add_catch(
            handler=fail_state,
            errors=["States.ALL"],
            result_path="$.error",
        )

        residue_task.add_catch(
            handler=fail_state,
            errors=["States.ALL"],
            result_path="$.error",
        )

        # Chain the states
        definition = cleanup_task.next(residue_task).next(success_state)

        # Create log group for Step Function
        # Name is intentionally CloudFormation-generated to avoid physical-name
        # collisions with orphaned/auto-created Step Functions log groups.
        sfn_log_group = logs.LogGroup(
            self,
            "StateMachineLogGroup",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        # Create the state machine
        # Note: We pass the log group directly, but CloudFormation will construct
        # the ARN reference. The explicit dependency ensures creation order.
        state_machine = sfn.StateMachine(
            self,
            "ValidationStateMachine",
            state_machine_name=f"{self._props.resource_prefix}-{self._props.environment}-validation",
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            timeout=Duration.minutes(self._props.timeout_minutes + _RESIDUE_EXTRA_MINUTES),
            logs=sfn.LogOptions(
                destination=sfn_log_group,
                level=sfn.LogLevel.ALL,
            ),
            tracing_enabled=True,
        )

        return state_machine

    def _create_custom_resource(self, stack: Stack) -> None:
        """Create the Custom Resource provider and resource."""
        # Create log group for the handler Lambda
        handler_log_group = logs.LogGroup(
            self,
            "ProviderHandlerLogGroup",
            log_group_name=f"/aws/lambda/{self._props.resource_prefix}-{self._props.environment}-validation-handler",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        # Create the provider Lambda function
        provider_handler = lambda_.Function(
            self,
            "ProviderHandler",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline(self._get_provider_handler_code()),
            # Slightly longer than the state machine.
            timeout=Duration.minutes(self._props.timeout_minutes + _RESIDUE_EXTRA_MINUTES + 1),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Custom Resource provider for pre-deployment validation",
            log_group=handler_log_group,
            environment={
                "STATE_MACHINE_ARN": self._state_machine.state_machine_arn,
                "RESIDUE_FUNCTION_NAME": self._residue_lambda.function_name,
            },
        )
        # Delete invokes the residue Lambda directly (teardown_end).
        self._residue_lambda.grant_invoke(provider_handler)

        # Grant permissions to start and describe Step Function executions
        # Note: Execution ARN format is different from state machine ARN
        # State machine: arn:aws:states:region:account:stateMachine:name
        # Execution: arn:aws:states:region:account:execution:name:execution-id
        state_machine_name = f"{self._props.resource_prefix}-{self._props.environment}-validation"
        execution_arn_pattern = (
            f"arn:aws:states:{stack.region}:{stack.account}:execution:{state_machine_name}:*"
        )

        provider_handler.add_to_role_policy(
            iam.PolicyStatement(
                sid="StartStepFunction",
                actions=["states:StartExecution"],
                resources=[self._state_machine.state_machine_arn],
            )
        )
        provider_handler.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeStepFunctionExecution",
                actions=["states:DescribeExecution"],
                resources=[execution_arn_pattern],
            )
        )

        # Create the provider with proper log group management
        provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=provider_handler,
                removal_policy=self._props.removal_policy,
            ),
        )

        # Create the Custom Resource.
        # The provider's inline handler treats Update events as no-ops so
        # the cleanup only runs on the initial stack CREATE. The validation
        # stack itself owns log groups whose names match the cleanup pattern
        # (the cleanup Lambda's log group, the provider Lambda's log group,
        # and the state machine log group), and re-running cleanup on an
        # UPDATE would delete those log groups out from under the in-flight
        # deployment, causing a cascading UPDATE_FAILED rollback. See the
        # provider handler's docstring for the full rationale.
        self._custom_resource = CustomResource(
            self,
            "ValidationResource",
            service_token=provider.service_token,
            removal_policy=self._props.removal_policy,
            properties={
                "Environment": self._props.environment,
                "ResourcePrefix": self._props.resource_prefix,
            },
        )

    def _get_provider_handler_code(self) -> str:
        """Return the inline provider Lambda handler code."""
        return '''
import json
import os
import time
import boto3
import logging
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sfn = boto3.client("stepfunctions")

# Shorter than the provider Lambda timeout, so a hung sweep cannot keep the
# provider from answering CloudFormation. No retries: a retried sweep would
# start a second one while the first is still running.
READ_TIMEOUT_SECONDS = 600
MAX_DATA_CHARS = 900


def _failure_message(error, cause):
    """The Step Function cause, reduced to the Lambda's error message when it is one."""
    try:
        message = json.loads(cause).get("errorMessage")
        if message:
            return str(message)
    except Exception:
        pass
    return f"{error}: {cause}"


def _teardown_end(props):
    """Sweep what the teardown left behind. Never raises."""
    try:
        client = boto3.client(
            "lambda",
            config=Config(read_timeout=READ_TIMEOUT_SECONDS, retries={"max_attempts": 0}),
        )
        response = client.invoke(
            FunctionName=os.environ["RESIDUE_FUNCTION_NAME"],
            InvocationType="RequestResponse",
            Payload=json.dumps({"phase": "teardown_end"}).encode(),
        )
        body = json.loads(response["Payload"].read() or "{}")
        if response.get("FunctionError"):
            summary = {"status": "error", "error": str(body.get("errorMessage", body))}
        else:
            summary = body
    except Exception as e:
        logger.warning(f"Teardown residue sweep failed: {type(e).__name__}: {e}")
        summary = {"status": "error", "error": f"{type(e).__name__}: {e}"}
    return {"ResidueSummary": json.dumps(summary, default=str)[:MAX_DATA_CHARS]}


def handler(event, context):
    """Handle Custom Resource events.

    CREATE starts the Step Function (log group cleanup, then the residue check).

    DELETE runs the residue sweep for the teardown (``teardown_end``). Every other
    stack depends on this one, so by now they are gone. It is best effort: it
    always answers SUCCESS, because failing here would only strand this stack
    after everything it guards is already deleted.

    UPDATE is a no-op: the validation stack itself owns log groups whose names
    match the cleanup pattern (e.g., ``/aws/vendedlogs/states/{prefix}-{env}-validation``,
    ``/aws/lambda/{prefix}-{env}-validation-cleanup``,
    ``/aws/lambda/{prefix}-{env}-validation-handler``), and re-running
    the cleanup during an UPDATE would delete those log groups out from
    under the in-flight deployment, causing a cascading rollback.

    Orphaned log groups only appear after a destroy + re-create cycle,
    which is a CREATE on the new stack — so CREATE-only is the correct
    trigger for the cleanup.
    """
    logger.info(f"Request type: {event.get('RequestType')}")

    request_type = event["RequestType"]
    props = event["ResourceProperties"]

    # Generate physical resource ID
    physical_id = f"validation-{props.get('Environment')}"

    if request_type == "Delete":
        return {"PhysicalResourceId": physical_id, "Data": _teardown_end(props)}

    if request_type == "Update":
        logger.info("Update request - skipping cleanup")
        return {"PhysicalResourceId": physical_id}

    # Create only — trigger the Step Function to clean up orphaned log groups.
    state_machine_arn = os.environ["STATE_MACHINE_ARN"]
    logger.info(f"Starting Step Function: {state_machine_arn}")

    try:
        # Start the execution
        response = sfn.start_execution(
            stateMachineArn=state_machine_arn,
            input=json.dumps({
                "resource_prefix": props.get("ResourcePrefix"),
                "environment": props.get("Environment"),
            }),
        )
        execution_arn = response["executionArn"]
        logger.info(f"Started execution: {execution_arn}")

        # Poll for completion
        while True:
            execution = sfn.describe_execution(executionArn=execution_arn)
            status = execution["status"]
            logger.info(f"Execution status: {status}")

            if status == "SUCCEEDED":
                output = json.loads(execution.get("output", "{}"))
                logger.info(f"Execution completed successfully: {output}")
                return {
                    "PhysicalResourceId": physical_id,
                    "Data": {
                        "ExecutionArn": execution_arn,
                        "Status": status,
                        "Output": output,
                    },
                }
            elif status in ["FAILED", "TIMED_OUT", "ABORTED"]:
                error = execution.get("error", "Unknown error")
                cause = execution.get("cause", "Unknown cause")
                raise Exception(
                    f"Step Function failed: {status} - {_failure_message(error, cause)}"
                )

            # Still running, wait and poll again
            time.sleep(5)

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        raise
'''

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack reference."""
        # Store state machine ARN in SSM
        ssm.StringParameter(
            self,
            "StateMachineArnParam",
            parameter_name=PreDeploymentValidation.SSMPaths.state_machine_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._state_machine.state_machine_arn,
            description=f"Pre-deployment validation state machine ARN ({self._props.environment})",
        )

        # Store cleanup Lambda ARN in SSM
        ssm.StringParameter(
            self,
            "CleanupLambdaArnParam",
            parameter_name=PreDeploymentValidation.SSMPaths.cleanup_lambda_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._cleanup_lambda.function_arn,
            description=f"Pre-deployment validation cleanup Lambda ARN ({self._props.environment})",
        )

    @property
    def state_machine(self) -> sfn.StateMachine:
        """Get the Step Function state machine."""
        return self._state_machine

    @property
    def residue_lambda(self) -> lambda_.Function:
        """Get the residue sweep Lambda function."""
        return self._residue_lambda

    @property
    def cleanup_lambda(self) -> lambda_.Function:
        """Get the cleanup Lambda function."""
        return self._cleanup_lambda

    @property
    def custom_resource(self) -> CustomResource:
        """Get the Custom Resource."""
        return self._custom_resource
