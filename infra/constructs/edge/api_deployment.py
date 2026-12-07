"""Shared API Gateway deployment construct with retry and jitter.

Replaces the per-stack AwsCustomResource ``createDeployment`` pattern with a
single reusable construct that handles API Gateway rate limits via exponential
backoff with jitter.

Usage in any service stack::

    from constructs.edge.api_deployment import ApiDeploymentTrigger

    ApiDeploymentTrigger(self, "ApiDeployment",
        resource_prefix=props.resource_prefix,
        environment=props.environment,
        stack_label="PermissionsServiceStack",
    )
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import jsii
from aws_cdk import Aspects, CustomResource, Duration, IAspect, RemovalPolicy, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import CloudWatch, Lambda, SSMPaths

from .._cdk import Construct
from ..compute.custom_resource_provider import provider_framework_role_handle


@dataclass
class ApiDeploymentTriggerProps:
    """Properties for ApiDeploymentTrigger.

    Attributes:
        resource_prefix: Resource prefix (e.g., "ml2").
        environment: Deployment environment (dev, staging, prod).
        stack_label: Human-readable label for the deployment description.
    """

    resource_prefix: str
    environment: str
    stack_label: str


# Inline Python handler — keeps everything in one file, no external asset needed.
_HANDLER_CODE = '''
"""API Gateway createDeployment with exponential backoff + jitter.

Retries on:
- TooManyRequestsException (API Gateway rate limit)
- BadRequestException with "No integration defined for method" (parallel
  stack deployment race — another stack is still creating methods on the
  shared REST API)
- ConflictException "Another Deployment is in progress" (two stacks deploying
  the shared REST API at the same moment; found on a test deployment with --concurrency 3)
"""
import json, os, random, time, urllib.request

import boto3

apigw = boto3.client("apigateway")
MAX_RETRIES = int(os.environ.get("MAX_RETRIES", "8"))
BASE_DELAY = float(os.environ.get("BASE_DELAY", "3.0"))

# Error substrings that indicate a transient race condition worth retrying
_RETRYABLE_MESSAGES = (
    "TooManyRequests",
    "Too Many Requests",
    "Throttl",
    "No integration defined for method",
    "No method defined for method",
    "Another Deployment is in progress",
)


def handler(event, context):
    """CDK Provider framework entry — delegates to on_event."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})

    if request_type == "Delete":
        return {"PhysicalResourceId": event.get("PhysicalResourceId", "api-deploy-deleted")}

    rest_api_id = props["RestApiId"]
    stage_name = props.get("StageName", "v1")
    description = props.get("Description", "deployment")

    deployment_id = _create_deployment_with_retry(rest_api_id, stage_name, description)
    return {"PhysicalResourceId": deployment_id}


def _is_retryable(exc):
    """Check if an exception is a transient error worth retrying."""
    msg = str(exc)
    return any(token in msg for token in _RETRYABLE_MESSAGES)


def _create_deployment_with_retry(rest_api_id, stage_name, description):
    last_err = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = apigw.create_deployment(
                restApiId=rest_api_id,
                stageName=stage_name,
                description=description,
            )
            return resp["id"]
        except apigw.exceptions.TooManyRequestsException as exc:
            last_err = exc
            delay = BASE_DELAY * (2 ** attempt) + random.uniform(0, BASE_DELAY)
            print(f"Rate limited (attempt {attempt + 1}/{MAX_RETRIES}), retrying in {delay:.1f}s")
            time.sleep(delay)
        except Exception as exc:
            last_err = exc
            if _is_retryable(exc):
                delay = BASE_DELAY * (2 ** attempt) + random.uniform(0, BASE_DELAY)
                print(f"Retryable error (attempt {attempt + 1}/{MAX_RETRIES}): {exc}")
                print(f"Retrying in {delay:.1f}s")
                time.sleep(delay)
            else:
                raise
    raise last_err
'''


@jsii.implements(IAspect)
class _AfterEveryMethod:
    """Make a deployment trigger wait for every API Gateway method in its stack.

    ``createDeployment`` snapshots the methods that exist at that moment. Service
    stacks add their methods to the IMPORTED shared RestApi, so the method
    constructs live under that import (``SharedApi/me/GET``), not under the Lambda
    construct passed as ``depends_on``. The trigger therefore had no edge to them
    and CloudFormation ran it in parallel: on a fresh test deployment install the
    UsersServiceStack trigger started at 22:11:51 and snapshotted the stage at
    22:11:56, before ``/me`` GET and ``/me/{proxy+}`` POST/PATCH finished
    (22:11:57), so ``/v1/me/*`` returned API Gateway's "Invalid key=value pair"
    403 until an unrelated later deploy published a fresh snapshot. Existing
    environments hid it, because every later deploy re-snapshots the stage.

    Collected by an aspect rather than at construction time because methods are
    commonly added after the trigger is created.
    """

    def __init__(self, trigger: CustomResource) -> None:
        self._trigger = trigger
        self._stack = Stack.of(trigger)

    def visit(self, node) -> None:
        if isinstance(node, apigateway.CfnMethod) and Stack.of(node) is self._stack:
            self._trigger.node.add_dependency(node)


class ApiDeploymentProvider(Construct):
    """The one ``createDeployment`` Lambda + Provider for the whole platform.

    Lives in ApiStack, which owns the REST API and which every service stack
    already deploys after. Its service token is published to SSM; each service
    stack's :class:`ApiDeploymentTrigger` is then just a ``CustomResource`` pointing
    at it.

    Before this, 27 stacks each built an identical DeployFn, Provider and framework
    Lambda — two IAM roles per stack for the same ``apigateway:POST`` call.

    The provider is deliberately stable: a consumer's ``ServiceToken`` cannot change
    in place, so replacing this framework Lambda (changing its construct id, or
    giving it an explicit name) would fail the next update of every service stack.
    """

    #: Construct id at the ApiStack root. Load-bearing — see the class docstring.
    CONSTRUCT_ID = "ApiDeploymentProvider"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        resource_prefix: str,
        environment: str,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        fn = lambda_.Function(
            self,
            "DeployFn",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="index.handler",
            code=lambda_.Code.from_inline(_HANDLER_CODE),
            timeout=Duration.minutes(2),
            memory_size=Lambda.Memory.MINIMUM,
            description="API Gateway deployment trigger for every service stack",
            environment={
                "MAX_RETRIES": "8",
                "BASE_DELAY": "3.0",
            },
        )
        # Explicit log group with retention + DESTROY
        logs.LogGroup(
            self,
            "DeployFnLogGroup",
            log_group_name=f"/aws/lambda/{fn.function_name}",
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["apigateway:POST"],
                resources=[f"arn:aws:apigateway:{stack.region}::/restapis/*/deployments"],
            )
        )

        # ``log_group`` rather than the deprecated ``log_retention``, which adds a
        # Custom::LogRetention Lambda and role. Unnamed: naming it after the framework
        # function would make the group and the function reference each other.
        provider = cr.Provider(
            self,
            "Provider",
            on_event_handler=fn,
            log_group=logs.LogGroup(
                self,
                "ProviderLogGroup",
                retention=log_retention,
                removal_policy=RemovalPolicy.DESTROY,
            ),
            role=provider_framework_role_handle(self, "ProviderFrameworkRole"),
        )
        self.service_token = provider.service_token

        ssm.StringParameter(
            self,
            "ServiceTokenParam",
            parameter_name=SSMPaths.api_gateway_deployment_service_token(
                resource_prefix, environment
            ),
            string_value=self.service_token,
            description="ServiceToken of the shared API Gateway deployment custom resource",
        )


class ApiDeploymentTrigger(Construct):
    """Triggers an API Gateway ``createDeployment`` with retry + jitter.

    Drop-in replacement for the per-stack ``AwsCustomResource`` pattern. The
    retrying Lambda is :class:`ApiDeploymentProvider`, shared platform-wide: in the
    stack that owns it (ApiStack) the trigger uses it directly, everywhere else it
    reads the service token from SSM.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        resource_prefix: str,
        environment: str,
        stack_label: str,
        depends_on: list[Construct] | None = None,
        rest_api_id: str | None = None,
    ) -> None:
        """``rest_api_id`` is for the stack that OWNS the API (ApiStack), which cannot
        read it back from the SSM parameter it is itself creating; every other stack
        omits it and reads SSM."""
        super().__init__(scope, construct_id)

        stack = Stack.of(self)
        if rest_api_id is None:
            rest_api_id = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.api_gateway_rest_api_id(resource_prefix, environment),
            )

        local = stack.node.try_find_child(ApiDeploymentProvider.CONSTRUCT_ID)
        if isinstance(local, ApiDeploymentProvider):
            service_token = local.service_token
        else:
            service_token = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.api_gateway_deployment_service_token(resource_prefix, environment),
            )

        deploy_ts = str(int(time.time()))

        # Construct id "Deploy" (formerly "Trigger"): the ServiceToken changed, which
        # CloudFormation only allows on a new logical id. The new resource deploys the
        # API (as every deploy already did); the old one is deleted through its old
        # stack-local provider, whose Delete is a no-op.
        trigger = CustomResource(
            self,
            "Deploy",
            service_token=service_token,
            properties={
                "RestApiId": rest_api_id,
                "StageName": "v1",
                "Description": f"{stack_label} deployment {deploy_ts}",
            },
        )

        # Ensure the deployment trigger runs after all API integrations are created
        if depends_on:
            for dep in depends_on:
                trigger.node.add_dependency(dep)
        # ...and after every method in this stack, wherever in the tree it lives.
        Aspects.of(stack).add(_AfterEveryMethod(trigger))
        self._trigger = trigger

    @property
    def trigger(self) -> CustomResource:
        """The custom resource that calls createDeployment."""
        return self._trigger
