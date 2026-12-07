"""Reusable Custom Resource Provider construct for AWS CDK.

This module provides a standardized way to create Custom Resource Providers
with proper log group management to prevent orphaned CloudWatch Log Groups.

**Best Practices Implemented:**
- Explicit log group creation (prevents orphaned log groups on stack deletion)
- Configurable log retention (never infinite)
- Proper removal policy handling
- Support for both Provider framework and AwsCustomResource patterns

Usage:
    ```python
    from .custom_resource_provider import (
        CustomResourceProvider,
        CustomResourceProviderProps,
        AwsCustomResourceWithLogGroup,
        AwsCustomResourceWithLogGroupProps,
    )

    # For complex logic with custom Lambda
    provider = CustomResourceProvider(
        self,
        "MyProvider",
        props=CustomResourceProviderProps(
            handler=my_lambda_function,
            log_group_name="/aws/lambda/my-custom-resource",
        ),
    )

    CustomResource(
        self,
        "MyResource",
        service_token=provider.service_token,
        properties={"Key": "Value"},
    )

    # For simple AWS SDK calls
    sdk_resource = AwsCustomResourceWithLogGroup(
        self,
        "MySdkResource",
        props=AwsCustomResourceWithLogGroupProps(
            on_create=cr.AwsSdkCall(...),
            policy=cr.AwsCustomResourcePolicy.from_statements([...]),
        ),
    )
    ```
"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import custom_resources as cr

from constants import CloudWatch

from .._cdk import Construct

#: Construct id of the per-stack shared provider-framework role. Stable on purpose:
#: renaming it replaces the role (harmless) but churns every framework Lambda.
SHARED_PROVIDER_FRAMEWORK_ROLE_ID = "SharedCrProviderFrameworkRole"


def shared_provider_framework_role(scope: Construct) -> iam.IRole:
    """The one IAM role every ``cr.Provider`` framework Lambda in this stack assumes.

    Without it each ``cr.Provider`` mints its own ``framework-onEvent`` role (plus
    ``isComplete``/``onTimeout`` roles in async mode), and every one of them holds
    the same thing: basic Lambda logging plus ``lambda:InvokeFunction`` /
    ``lambda:GetFunction`` on its own user handler. That was 115 roles across the
    app.

    Only the framework role is shared. Each provider's *user handler* keeps its own
    least-privilege role, because that is where the real permissions live.

    Do not pass this role to ``cr.Provider`` directly — use
    :func:`provider_framework_role_handle`, which keeps each provider's grants in
    a policy of its own (see there for why).

    Created lazily at the stack root so any construct anywhere in the tree gets the
    same instance.
    """
    stack = Stack.of(scope)
    existing = stack.node.try_find_child(SHARED_PROVIDER_FRAMEWORK_ROLE_ID)
    if existing is not None:
        return existing  # type: ignore[return-value]
    return iam.Role(
        stack,
        SHARED_PROVIDER_FRAMEWORK_ROLE_ID,
        assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        description="Shared role for this stack's custom-resource provider framework Lambdas",
        # The Provider framework does not add a logging policy when given a role.
        managed_policies=[
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        ],
    )


def provider_framework_role_handle(scope: Construct, construct_id: str) -> iam.IRole:
    """A per-provider handle on the stack's shared framework role.

    The handle is the SAME IAM role, imported as mutable, so any grant made through
    it lands in an ``AWS::IAM::Policy`` that is a child of the handle — i.e. one
    policy per provider, attached to the shared role.

    Granting straight onto the shared role instead puts every provider's handler
    ARNs into one ``DefaultPolicy`` that every framework Lambda depends on. That
    couples unrelated custom resources and produces circular dependencies whenever
    one provider's handler depends (transitively) on another provider's resource.
    It also loops inside a single async provider: waiter state machine → onTimeout
    → policy → ``states:StartExecution`` on the waiter. Async providers therefore
    take two handles: one for onEvent, one for isComplete/onTimeout.
    """
    return iam.Role.from_role_arn(
        scope,
        construct_id,
        shared_provider_framework_role(scope).role_arn,
        mutable=True,
    )


@dataclass
class CustomResourceProviderProps:
    """Properties for CustomResourceProvider construct.

    Attributes:
        handler: Lambda function to handle custom resource events
        log_group_name: Optional explicit log group name. If not provided,
            a unique name will be generated.
        log_retention: Log retention period (default: ONE_WEEK)
        removal_policy: Removal policy for the log group (default: DESTROY)
        is_complete_handler: Optional Lambda for async operations (long-running)
        query_interval: Interval for polling is_complete_handler (default: None)
        total_timeout: Total timeout for async operations (default: None)
    """

    handler: lambda_.IFunction
    log_group_name: str | None = None
    log_retention: logs.RetentionDays | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    is_complete_handler: lambda_.IFunction | None = None
    query_interval: int | None = None  # Duration in seconds
    total_timeout: int | None = None  # Duration in seconds


class CustomResourceProvider(Construct):
    """CDK construct for creating Custom Resource Providers with proper log management.

    This construct wraps the CDK Provider framework and ensures:
    - Log groups are explicitly created (not auto-created by Lambda)
    - Log groups have proper retention configured
    - Log groups are cleaned up when the stack is deleted

    This prevents orphaned CloudWatch Log Groups that can cause deployment
    failures on subsequent deploys.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CustomResourceProviderProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props

        # Resolve log retention from config or use default
        retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create explicit log group for the provider's internal framework Lambda
        self._log_group = logs.LogGroup(
            self,
            "LogGroup",
            log_group_name=props.log_group_name,
            retention=retention,
            removal_policy=props.removal_policy,
        )

        # Build provider kwargs
        provider_kwargs: dict = {
            "on_event_handler": props.handler,
            "log_group": self._log_group,
        }

        # Add async handler support for long-running operations
        if props.is_complete_handler:
            provider_kwargs["is_complete_handler"] = props.is_complete_handler
            provider_kwargs["framework_on_event_role"] = provider_framework_role_handle(
                self, "FrameworkOnEventRole"
            )
            provider_kwargs["framework_complete_and_timeout_role"] = provider_framework_role_handle(
                self, "FrameworkCompleteRole"
            )
        else:
            provider_kwargs["role"] = provider_framework_role_handle(self, "FrameworkRole")

        if props.query_interval:
            from aws_cdk import Duration

            provider_kwargs["query_interval"] = Duration.seconds(props.query_interval)

        if props.total_timeout:
            from aws_cdk import Duration

            provider_kwargs["total_timeout"] = Duration.seconds(props.total_timeout)

        # Create the provider with explicit log group
        self._provider = cr.Provider(self, "Provider", **provider_kwargs)

    @property
    def service_token(self) -> str:
        """Get the service token for use with CustomResource."""
        return self._provider.service_token

    @property
    def log_group(self) -> logs.LogGroup:
        """Get the log group."""
        return self._log_group

    @property
    def provider(self) -> cr.Provider:
        """Get the underlying Provider construct."""
        return self._provider


@dataclass
class AwsCustomResourceWithLogGroupProps:
    """Properties for AwsCustomResourceWithLogGroup construct.

    Attributes:
        policy: IAM policy for the custom resource
        on_create: SDK call to execute on Create
        on_update: SDK call to execute on Update (optional)
        on_delete: SDK call to execute on Delete (optional)
        log_group_name: Optional explicit log group name
        log_retention: Log retention period (default: ONE_WEEK)
        removal_policy: Removal policy for the log group (default: DESTROY)
        install_latest_aws_sdk: Whether to install latest AWS SDK (default: False)
        function_name: Optional function name for the backing Lambda
        resource_type: Custom resource type name (default: Custom::AWS)
    """

    policy: cr.AwsCustomResourcePolicy
    on_create: cr.AwsSdkCall | None = None
    on_update: cr.AwsSdkCall | None = None
    on_delete: cr.AwsSdkCall | None = None
    log_group_name: str | None = None
    log_retention: logs.RetentionDays | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    install_latest_aws_sdk: bool = False
    function_name: str | None = None
    resource_type: str = "Custom::AWS"


class AwsCustomResourceWithLogGroup(Construct):
    """CDK construct for AwsCustomResource with proper log group management.

    This construct wraps AwsCustomResource and ensures:
    - Log groups are explicitly created (not auto-created)
    - Log groups have proper retention configured
    - Log groups are cleaned up when the stack is deleted

    Use this for simple AWS SDK calls that don't require custom Lambda logic.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AwsCustomResourceWithLogGroupProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props

        # Resolve log retention from config or use default
        retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create explicit log group
        self._log_group = logs.LogGroup(
            self,
            "LogGroup",
            log_group_name=props.log_group_name,
            retention=retention,
            removal_policy=props.removal_policy,
        )

        # Build AwsCustomResource kwargs
        resource_kwargs: dict = {
            "policy": props.policy,
            "log_group": self._log_group,
            "install_latest_aws_sdk": props.install_latest_aws_sdk,
            "resource_type": props.resource_type,
        }

        if props.on_create:
            resource_kwargs["on_create"] = props.on_create

        if props.on_update:
            resource_kwargs["on_update"] = props.on_update

        if props.on_delete:
            resource_kwargs["on_delete"] = props.on_delete

        if props.function_name:
            resource_kwargs["function_name"] = props.function_name

        # Create the AwsCustomResource with explicit log group
        self._resource = cr.AwsCustomResource(self, "Resource", **resource_kwargs)

    @property
    def resource(self) -> cr.AwsCustomResource:
        """Get the underlying AwsCustomResource."""
        return self._resource

    @property
    def log_group(self) -> logs.LogGroup:
        """Get the log group."""
        return self._log_group

    def get_response_field(self, data_path: str) -> str:
        """Get a field from the custom resource response.

        Args:
            data_path: JSONPath to the field in the response

        Returns:
            The field value as a string token
        """
        return self._resource.get_response_field(data_path)

    def get_response_field_reference(self, data_path: str):
        """Get a reference to a field from the custom resource response.

        Args:
            data_path: JSONPath to the field in the response

        Returns:
            Reference to the field value
        """
        return self._resource.get_response_field_reference(data_path)
