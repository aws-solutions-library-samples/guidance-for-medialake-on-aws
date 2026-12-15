"""The LangGraph specialist's runtime.

A second framework on AgentCore Runtime, IAM inbound: task, child and external-agent
runs only. It holds its own image repository and CodeBuild image build
(``extensions/agents/langgraph-specialist``), the runtime and its ``live`` endpoint.

Nested because the agents stack sits near CloudFormation's 500-resource limit;
``PlatformObservability.STACK_DOMAINS`` names it agents.

The role gets what the Strands IAM-inbound role has for a task run, and nothing
wider: the run store's ``agent-runs/*``, Bedrock model calls, the agent
metric namespace, and the machine client's secret. No gateway: the specialist calls
no tools, like the Strands task path.
"""

from __future__ import annotations

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import RemovalPolicy
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam

from constants import AgentsServiceConstants

from .._cdk import Construct
from ..edge.codebuild_trigger import (
    ASYNC_WAIT_MAX_MINUTES,
    CodeBuildTriggerConstruct,
    CodeBuildTriggerProps,
)
from .agent_image_build import AgentImageBuild, AgentImageBuildProps

AGENT_ID = "langgraph-specialist"


class AgentsLangGraphRuntimeStack(cdk.NestedStack):
    """The LangGraph runtime's resources, nested under the agents stack."""


@dataclass
class LangGraphRuntimeProps:
    environment: str
    resource_prefix: str
    #: ``https://{api}.execute-api.{region}.amazonaws.com/v1``.
    api_endpoint: str
    runtime_name: str
    agents_runtime_client_id: str = ""
    agents_runtime_client_secret_arn: str = ""
    cognito_domain: str = ""
    run_store_bucket_name: str = ""
    run_store_bucket_arn: str = ""
    kms_key_arn: str = ""
    record_run_content: bool = True
    enable_runtime_tracing: bool = False
    vpc: ec2.IVpc | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class LangGraphRuntime(Construct):
    """Repository, image build, runtime and ``live`` endpoint for the specialist."""

    def __init__(self, scope: Construct, construct_id: str, props: LangGraphRuntimeProps) -> None:
        super().__init__(scope, construct_id)
        p = props
        name = f"{p.resource_prefix}-{p.environment}-{AGENT_ID}"

        self.repository = ecr.Repository(
            self,
            "ImageRepo",
            repository_name=name,
            image_scan_on_push=True,
            removal_policy=p.removal_policy,
            empty_on_delete=p.removal_policy == RemovalPolicy.DESTROY,
        )
        build = AgentImageBuild(
            self,
            "ImageBuild",
            props=AgentImageBuildProps(
                environment=p.environment,
                resource_prefix=p.resource_prefix,
                repository=self.repository,
                agent_id=AGENT_ID,
            ),
        )
        trigger = CodeBuildTriggerConstruct(
            self,
            "ImageBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=build.project_name,
                environment=p.environment,
                resource_prefix=p.resource_prefix,
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                source_hash=build.build_hash,
            ),
        )

        if p.vpc is not None:
            network = agentcore.RuntimeNetworkConfiguration.using_vpc(
                self,
                vpc=p.vpc,
                vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            )
        else:
            network = agentcore.RuntimeNetworkConfiguration.using_public_network()

        self.runtime = agentcore.Runtime(
            self,
            "Runtime",
            runtime_name=p.runtime_name,
            agent_runtime_artifact=agentcore.AgentRuntimeArtifact.from_ecr_repository(
                self.repository, build.image_tag
            ),
            description="Media Lake LangGraph specialist: task and child runs (IAM auth)",
            network_configuration=network,
            # IAM/SigV4: only platform services invoke it.
            authorizer_configuration=agentcore.RuntimeAuthorizerConfiguration.using_iam(),
            tracing_enabled=p.enable_runtime_tracing,
            environment_variables={
                "ENVIRONMENT": p.environment,
                "API_ENDPOINT": p.api_endpoint,
                "RUN_STORE_BUCKET": p.run_store_bucket_name,
                "RECORD_RUN_CONTENT": "true" if p.record_run_content else "false",
                "AGENTS_RUNTIME_CLIENT_ID": p.agents_runtime_client_id,
                "AGENTS_RUNTIME_CLIENT_SECRET_ARN": p.agents_runtime_client_secret_arn,
                "AGENTS_TOKEN_URL": f"https://{p.cognito_domain}/oauth2/token",
                "AGENTS_RUNTIME_TOKEN_SCOPE": f"{p.resource_prefix}-{p.environment}-agents/runtime",
            },
        )
        self.runtime.node.add_dependency(trigger)
        self.endpoint = self.runtime.add_endpoint(
            AgentsServiceConstants.RUNTIME_ENDPOINT_NAME,
            version=self.runtime.agent_runtime_version,
            description="The LangGraph runtime's live endpoint (current version)",
        )
        self._grant(p)

    def _grant(self, p: LangGraphRuntimeProps) -> None:
        stack = cdk.Stack.of(self)
        add = self.runtime.add_to_role_policy
        # The runtime's calls need no execute-api grant: /agents/{proxy+} is a CUSTOM
        # method and the custom authorizer's IAM strategy authorizes the runtime
        # as the agents-run-contract service.
        add(
            iam.PolicyStatement(
                sid="BedrockInvokeModel",
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "bedrock:Converse",
                    "bedrock:ConverseStream",
                ],
                resources=[
                    f"arn:{stack.partition}:bedrock:*::foundation-model/*",
                    f"arn:{stack.partition}:bedrock:*:{stack.account}:inference-profile/*",
                ],
            )
        )
        add(
            iam.PolicyStatement(
                sid="PublishAgentMetrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {
                        "cloudwatch:namespace": AgentsServiceConstants.METRIC_NAMESPACE
                    }
                },
            )
        )
        if p.run_store_bucket_arn:
            add(
                iam.PolicyStatement(
                    sid="RunStoreWrite",
                    actions=["s3:PutObject"],
                    resources=[f"{p.run_store_bucket_arn}/agent-runs/*"],
                )
            )
        if p.kms_key_arn:
            add(
                iam.PolicyStatement(
                    sid="RunStoreKey",
                    actions=["kms:GenerateDataKey", "kms:Decrypt"],
                    resources=[p.kms_key_arn],
                    conditions={
                        "StringEquals": {"kms:ViaService": f"s3.{stack.region}.amazonaws.com"}
                    },
                )
            )
        if p.agents_runtime_client_secret_arn:
            add(
                iam.PolicyStatement(
                    sid="ReadMachineClientSecret",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[p.agents_runtime_client_secret_arn],
                )
            )


__all__ = ["AGENT_ID", "AgentsLangGraphRuntimeStack", "LangGraphRuntime", "LangGraphRuntimeProps"]
