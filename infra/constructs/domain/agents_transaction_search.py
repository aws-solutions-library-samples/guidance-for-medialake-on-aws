"""CloudWatch Transaction Search, ensured before the agent runtimes' trace deliveries.

``aws_bedrockagentcore.Runtime(tracing_enabled=True)`` creates an
``AWS::Logs::Delivery`` to an X-Ray delivery destination, and that delivery fails
unless the account's X-Ray trace segment destination is ``CloudWatchLogs``
("X-Ray Delivery Destination is supported with CloudWatch Logs as a Trace Segment
Destination"). ``Custom::AgentsTransactionSearch`` makes that true before any
delivery is created, so a deploy no longer needs a by-hand step.

Why a custom resource and not ``AWS::XRay::TransactionSearchConfig`` plus
``AWS::Logs::ResourcePolicy``: the native config is an account-and-Region singleton
keyed by the account ID
(https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-xray-transactionsearchconfig.html).
AWS's CloudFormation guide says Transaction Search must be off before you enable
it that way and that deleting the stack turns it off
(https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search-Cloudformation.html),
and a create in an account where it is already on fails with ``AlreadyExists``
(https://aws.github.io/modern-data-architecture-accelerator/packages/apps/ai/bedrock-agentcore-runtime-app/TROUBLESHOOTING.html).
That is the normal case for a second environment in the account. The handler
instead adopts what exists, writes only what is missing, treats a lost race as
success and never changes the indexing percentage. CloudWatch Logs allows 10
account-level resource policies per Region, not adjustable
(https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/cloudwatch_limits_cwl.html);
at the limit the handler fails with the way out rather than evicting anything.

The resource is RETAIN and its Delete is a no-op, like ``Custom::ColdTierGlueCatalog``:
other environments and workloads share the setting, so destroying one environment
must leave it on. The policy is not registered with ``RuntimeResourceRegistry`` for
the same reason: CloudFormation drives it through this custom resource (the
guardrail's first exemption), and the deprovision sweeper deleting it is what must
not happen.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_iam as iam

from constants import AgentsServiceConstants

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)

C = AgentsServiceConstants.TransactionSearch

#: The children ``configureTracingDelivery`` adds to a traced runtime
#: (aws-cdk-lib aws-bedrockagentcore/lib/runtime/observability.js).
_TRACE_DELIVERY_CHILDREN = ("TracesDeliveryDest", "TracesDelivery")


class AgentsTransactionSearchStack(cdk.NestedStack):
    """The Transaction Search resource and its handler, nested under the agents stack.

    Nested because the agents stack sits near CloudFormation's 500-resource limit:
    this adds one resource to the parent instead of about nine.
    ``PlatformObservability.STACK_DOMAINS`` names it agents.
    """


@dataclass
class TransactionSearchProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    #: For the handler's log groups only; the custom resource is always RETAIN.
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class TransactionSearch(Construct):
    """``Custom::AgentsTransactionSearch``: adopt or enable Transaction Search."""

    def __init__(self, scope: Construct, construct_id: str, *, props: TransactionSearchProps):
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )
        fn = factory.custom_function(
            "Handler",
            entry=str(
                Path(__file__).resolve().parents[2] / "custom_resources" / "transaction_search"
            ),
            function_name=C.HANDLER_FUNCTION_NAME,
            memory_size_mb=C.HANDLER_MEMORY_MB,
            timeout=Duration.minutes(C.HANDLER_TIMEOUT_MINUTES),
            include_shared_utilities_layer=False,
            snap_start=False,
            description="Ensures CloudWatch Transaction Search for agent runtime tracing",
        )
        # The isComplete poller: same module, its own least-privilege role. It
        # waits for ACTIVE across framework polls, so no single invocation's
        # timeout bounds the wait.
        wait_fn = factory.custom_function(
            "WaitHandler",
            entry=str(
                Path(__file__).resolve().parents[2] / "custom_resources" / "transaction_search"
            ),
            handler="handler.is_complete",
            function_name=C.WAIT_FUNCTION_NAME,
            memory_size_mb=C.HANDLER_MEMORY_MB,
            timeout=Duration.seconds(C.WAIT_FUNCTION_TIMEOUT_SECONDS),
            include_shared_utilities_layer=False,
            snap_start=False,
            environment_variables={"ACTIVE_WAIT_SECONDS": str(C.ACTIVE_WAIT_MINUTES * 60)},
            description="Waits for the Transaction Search destination to become ACTIVE",
        )
        wait_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadTraceSegmentDestination",
                actions=["xray:GetTraceSegmentDestination"],
                resources=["*"],
            )
        )
        # Neither the trace segment destination nor an account-level CloudWatch
        # Logs resource policy has a resource ARN, so these two take "*".
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadAndSetTraceSegmentDestination",
                actions=[
                    "xray:GetTraceSegmentDestination",
                    "xray:UpdateTraceSegmentDestination",
                ],
                resources=["*"],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadAndPutAccountLogsResourcePolicy",
                actions=["logs:DescribeResourcePolicies", "logs:PutResourcePolicy"],
                resources=["*"],
            )
        )

        # X-Ray creates the two log groups as the caller that switches the
        # destination (the documented enabling permissions), scoped here to this
        # account and Region.
        def log_group_arn(name: str) -> str:
            return f"arn:{stack.partition}:logs:{stack.region}:{stack.account}:log-group:{name}:*"

        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TransactionSearchLogGroups",
                actions=[
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutRetentionPolicy",
                ],
                resources=[
                    log_group_arn(C.SPANS_LOG_GROUP),
                    log_group_arn(C.APPLICATION_SIGNALS_LOG_GROUP),
                ],
            )
        )

        # UpdateTraceSegmentDestination also calls application-signals:StartDiscovery
        # as the caller, and StartDiscovery creates the Application Signals
        # service-linked role and CloudTrail channel when the account lacks them
        # (the documented Transaction Search prerequisites). StartDiscovery has no
        # resource ARN.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ApplicationSignalsStartDiscovery",
                actions=["application-signals:StartDiscovery"],
                resources=["*"],
            )
        )
        slr_arn = (
            f"arn:{stack.partition}:iam::{stack.account}:role/aws-service-role/"
            f"{C.APPLICATION_SIGNALS_SERVICE}/{C.APPLICATION_SIGNALS_SLR_NAME}"
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ApplicationSignalsCreateServiceLinkedRole",
                actions=["iam:CreateServiceLinkedRole"],
                resources=[slr_arn],
                conditions={"StringEquals": {"iam:AWSServiceName": C.APPLICATION_SIGNALS_SERVICE}},
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ApplicationSignalsGetServiceLinkedRole",
                actions=["iam:GetRole"],
                resources=[slr_arn],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ApplicationSignalsCloudTrailChannel",
                actions=["cloudtrail:CreateServiceLinkedChannel"],
                resources=[
                    f"arn:{stack.partition}:cloudtrail:{stack.region}:{stack.account}"
                    f":channel/{C.APPLICATION_SIGNALS_CHANNEL_PREFIX}*"
                ],
            )
        )

        provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=fn.function,
                removal_policy=props.removal_policy,
                is_complete_handler=wait_fn.function,
                query_interval=C.QUERY_INTERVAL_SECONDS,
                total_timeout=C.TOTAL_TIMEOUT_MINUTES * 60,
            ),
        )
        self.resource = CustomResource(
            self,
            "TransactionSearch",
            service_token=provider.service_token,
            resource_type=C.RESOURCE_TYPE,
            # Account-wide and shared: destroying an environment leaves it on.
            removal_policy=RemovalPolicy.RETAIN,
            properties={
                "Account": stack.account,
                "Region": stack.region,
                "Partition": stack.partition,
                "PolicyName": C.POLICY_NAME,
                "SpansLogGroup": C.SPANS_LOG_GROUP,
                "ApplicationSignalsLogGroup": C.APPLICATION_SIGNALS_LOG_GROUP,
                "Revision": C.REVISION,
            },
        )

    def ensure_before(self, runtime: agentcore.Runtime) -> None:
        """Make ``runtime``'s trace delivery wait for Transaction Search.

        Raises ``ValueError`` when the runtime has no trace delivery children, so a
        construct-id change in aws-cdk-lib fails synth instead of silently dropping
        the ordering.
        """
        for child_id in _TRACE_DELIVERY_CHILDREN:
            child = runtime.node.try_find_child(child_id)
            if child is None:
                raise ValueError(
                    f"{runtime.node.path} has no {child_id}: is tracing_enabled on, "
                    "and did aws-cdk-lib rename its trace delivery constructs?"
                )
            child.node.add_dependency(self.resource)
