"""Pre-Deployment Validation Construct for AWS CDK.

This construct creates a Step Function and Custom Resource that cleans up
conflicting CloudWatch Log Groups before stack deployment.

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

from constants import CloudWatch, Lambda, PreDeploymentValidation

from .._cdk import Construct
from .custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)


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

        # Create the Step Function state machine
        self._state_machine = self._create_state_machine()

        # Grant Step Function permissions to invoke Lambda
        self._cleanup_lambda.grant_invoke(self._state_machine)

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
            cause="Log group cleanup failed",
            error="CleanupError",
        )

        # Add error handling to cleanup task
        cleanup_task.add_catch(
            handler=fail_state,
            errors=["States.ALL"],
            result_path="$.error",
        )

        # Chain the states
        definition = cleanup_task.next(success_state)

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
            timeout=Duration.minutes(self._props.timeout_minutes),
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
            timeout=Duration.minutes(self._props.timeout_minutes + 1),  # Slightly longer than SFN
            memory_size=Lambda.Memory.API_LIGHT,
            description="Custom Resource provider for pre-deployment validation",
            log_group=handler_log_group,
            environment={
                "STATE_MACHINE_ARN": self._state_machine.state_machine_arn,
            },
        )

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

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sfn = boto3.client("stepfunctions")

def handler(event, context):
    """Handle Custom Resource events.

    Cleanup only runs on the initial CREATE event. On UPDATE we no-op:
    the validation stack itself owns log groups whose names match the
    cleanup pattern (e.g., ``/aws/vendedlogs/states/{prefix}-{env}-validation``,
    ``/aws/lambda/{prefix}-{env}-validation-cleanup``,
    ``/aws/lambda/{prefix}-{env}-validation-handler``), and re-running
    the cleanup during an UPDATE would delete those log groups out from
    under the in-flight deployment, causing a cascading rollback.

    Orphaned log groups only appear after a destroy + re-create cycle,
    which is a CREATE on the new stack — so CREATE-only is the correct
    trigger.
    """
    logger.info(f"Event: {json.dumps(event)}")

    request_type = event["RequestType"]
    props = event["ResourceProperties"]

    # Generate physical resource ID
    physical_id = f"validation-{props.get('Environment')}"

    if request_type in ("Delete", "Update"):
        # Delete: nothing to clean up — the stack is going away.
        # Update: see docstring — running cleanup mid-update would
        # delete the validation stack's own log groups.
        logger.info(f"{request_type} request - skipping cleanup")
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
                raise Exception(f"Step Function failed: {status} - {error}: {cause}")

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
    def cleanup_lambda(self) -> lambda_.Function:
        """Get the cleanup Lambda function."""
        return self._cleanup_lambda

    @property
    def custom_resource(self) -> CustomResource:
        """Get the Custom Resource."""
        return self._custom_resource
