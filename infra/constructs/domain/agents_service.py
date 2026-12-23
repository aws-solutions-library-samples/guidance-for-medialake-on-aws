"""Agents Service domain construct.

Creates the full Agents Service control plane via L2 AgentCore constructs:

- Agents API Lambda (/agents — CRUD, actions, tools, invoke)
- Two worker Lambdas: sync_to_agentcore (EventBridge) and index_agents (DDB stream)
- The **interface agent** that the UI/Chat Service talks to, defined declaratively
  as an AgentCore ``Runtime`` with a stable production ``RuntimeEndpoint``
- AgentCore ``Memory`` for the interface agent with all four long-term strategies
  (Semantic, User Preference, Summary, Episodic)
- ECR repository for the interface agent container image
- IAM permissions for DynamoDB, EventBridge, OpenSearch (FGAC), and AgentCore

All resource wiring for the Agents domain lives in this construct, per the
per-domain service-construct convention (see ``teams_service.py`` /
``SchemaService``). The owning ``AgentsServiceStack`` is a thin shell that just
instantiates this construct.

"""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3_deploy
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from constants import (
    AgentsServiceConstants,
    BedrockModels,
    EnvVars,
    OpenSearch,
    SSMPaths,
)
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.data.app_bus import AppBusTarget, app_bus_rule

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct
from ..compute.lambda_profiles import LambdaProfiles
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    import_observability,
)
from ..data.cold_tier_table import ColdTierTable
from ..edge.codebuild_trigger import (
    ASYNC_WAIT_MAX_MINUTES,
    CodeBuildTriggerConstruct,
    CodeBuildTriggerProps,
)
from .agent_image_build import AgentImageBuild, AgentImageBuildProps
from .agents_fabric_monitoring import AgentsFabricMonitoring, AgentsFabricMonitoringProps
from .agents_fabric_workers import AgentsFabricWorkers, AgentsFabricWorkersProps

# AgentCore EventBridge contract (see agents-service-technical-specs.md).
_EVENT_SOURCE = "media-lake.agents"
_SYNC_DETAIL_TYPES = ["AgentCreated", "AgentUpdated", "AgentDeleted"]
_TASK_COMPLETION_DETAIL_TYPES = ["AgentTaskCompleted"]

# Default short-term memory retention for the interface agent (days).
_DEFAULT_MEMORY_EXPIRATION_DAYS = 90

# Health metric published by the interface-agent container itself.
#
# These MUST match tools.METRIC_NAMESPACE / tools.METRIC_NAME in
# extensions/agents/interface-agent/<version>/src/tools.py. They are duplicated
# rather than imported because the container source is not on the infra Python
# path (it is a Docker build context, not a module), so the coupling is asserted
# instead: infra/tests/stacks/test_agents_gateway_tools_alarm.py reads the
# container source and fails if the strings drift. Without that, a rename in the
# container would leave this alarm watching a metric nothing publishes — an alarm
# that never fires and a failure that is invisible again.
_AGENT_METRIC_NAMESPACE = "MediaLake"
_AGENT_TOOLS_UNAVAILABLE_METRIC = "InterfaceAgentGatewayToolsUnavailable"

#: The Gateway target's name. The Gateway prefixes every tool with ``<target>___``.
_GATEWAY_TARGET_NAME = "medialake-api"


def external_spec_text(spec_text: str) -> str:
    """The external gateway's spec. delegate_to_capability becomes
    start_agent_run, get_delegation_result becomes get_agent_run, and
    POST /agents/runs/{runId}/input is added as respond_to_agent_run."""
    import json

    doc = json.loads(spec_text)
    renames = {
        "delegate_to_capability": "start_agent_run",
        "get_delegation_result": "get_agent_run",
    }
    for ops in doc.get("paths", {}).values():
        for op in ops.values():
            if isinstance(op, dict) and op.get("operationId") in renames:
                op["operationId"] = renames[op["operationId"]]
    doc["paths"]["/agents/runs/{runId}/input"] = {
        "post": {
            "operationId": "respond_to_agent_run",
            "summary": "Answer an agent run's question",
            "description": (
                "Answer the open input interrupt that get_agent_run showed for a run you started. "
                "Only input interrupts are answered here; an approval or sign-in is done at the "
                "interrupt's url."
            ),
            "parameters": [
                {"name": "runId", "in": "path", "required": True, "schema": {"type": "string"}}
            ],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["kind", "parts"],
                            "properties": {
                                "kind": {"type": "string", "enum": ["message"]},
                                "interruptId": {"type": "string"},
                                "parts": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "required": ["type", "text"],
                                        "properties": {
                                            "type": {"type": "string", "enum": ["text"]},
                                            "text": {"type": "string"},
                                        },
                                    },
                                },
                            },
                        }
                    }
                },
            },
            "responses": {"200": {"description": "The answer was accepted"}},
        }
    }
    return json.dumps(doc, indent=2)


@dataclass
class AgentsServiceProps:
    """Properties for the AgentsService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Short resource prefix for physical names.
        event_bus_name: EventBridge bus name for domain events.
        rest_api: Imported API Gateway REST API.
        authorizer_id: API Gateway authorizer ID from SSM.
        agents_table: Agents DynamoDB table (owned by DataPlaneStack).
        agents_table_name: Agents table name string.
        opensearch_endpoint: OpenSearch (SearchPlatform) endpoint for indexing/search.
        opensearch_fgac_role: FGAC-scoped IAM role, used as the execution role for
            BOTH the index worker and the API Lambda. OpenSearch authorizes on the
            backend role in its ``rolesmapping``, and only this role is mapped, so
            anything that queries the domain must run as it or get a 403.
        cognito_user_pool_id: Cognito User Pool ID for runtime JWT authorization.
        agents_domain_layer: Per-domain Lambda layer (domain-agents).
        agent_results_bucket_name: Infrastructure bucket where the interface
            agent stores processed results (required — the runtime has no
            fallback bucket name).
        interface_agent_image_tag: ECR image tag for the interface agent container.
        memory_expiration_days: Short-term memory retention (7–365 days).
        vpc: Optional VPC for running the interface agent RUNTIMES privately.
            Leaving this unset keeps the AgentCore runtimes on public networking.
        lambda_vpc: Optional VPC for the domain's LAMBDAS. Deliberately separate
            from ``vpc``: the API Lambda must be VPC-attached to reach the
            VPC-only OpenSearch endpoint, and that is not a reason to also move
            the AgentCore runtimes off public networking. Conflating them made a
            one-line search fix into a change of the agent's entire egress path,
            so the two are independent knobs.
        lambda_sg: Optional security group for VPC-attached compute.
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    agents_table: dynamodb.ITable
    agents_table_name: str
    opensearch_endpoint: str
    opensearch_fgac_role: iam.IRole
    cognito_user_pool_id: str
    agents_domain_layer: lambda_.ILayerVersion
    agent_results_bucket_name: str
    #: Hot-tier lifetime for cost facts (from the cost_retention config).
    cost_fact_ttl_days: int = 7
    #: This domain's cold tier — its own Iceberg namespace, table and Athena
    #: workgroup, created by the domain's stack. ``None`` leaves the archiver
    #: without a cold target, in which case archival fails loudly and the stream
    #: redelivers into the DLQ rather than silently letting an expired fact
    #: vanish. That is the correct behaviour for an environment without the
    #: analytics tier, but it is a gap, not a working state.
    cost_cold_tier: ColdTierTable | None = None
    #: Cold export for invocation history. Separate table from the cost export above
    #: because the two are archived on different triggers: cost facts at TTL expiry
    #: (the hot row is the last copy), invocations CONTINUOUSLY from the same stream
    #: (the cold row exists long before the hot one expires). When absent the
    #: invocation archival path is not created at all.
    invocations_cold_tier: ColdTierTable | None = None
    #: Partition granularity for the invocations export.
    cold_partition_granularity: str = "day"
    auth_table_name: str = ""
    cognito_user_pool_client_id: str = ""
    #: Comma-separated Cognito app client ids of the MCP client families (McpAccessStack),
    #: admitted to the Gateway next to the web client. Empty when MCP access is off.
    mcp_client_ids_csv: str = ""
    #: JSON {family: Cognito app client id} for the same families (interceptor config).
    mcp_client_ids_json: str = ""
    interface_agent_image_tag: str = "latest"
    #: A bare id is resolved for the stack Region (BedrockModels.inference_id); a
    #: prefixed id or an ARN is a pin.
    interface_agent_model_id: str = AgentsServiceConstants.DEFAULT_INTERFACE_AGENT_MODEL_ID
    #: ``agents.bedrock_geography``: unset = derived from the stack Region.
    bedrock_geography: str | None = None
    #: ``agents.default_claude_model``: the seeded agents' default model profile.
    default_claude_model: str = BedrockModels.DEFAULT_CLAUDE_MODEL
    enable_runtime_tracing: bool = False
    #: ``agents.record_run_content``: RECORD_RUN_CONTENT on both runtimes.
    record_run_content: bool = True
    #: The agents runtime machine client (AuthStack, Q7 A): its Cognito client
    #: id, its platform secret's ARN, and the pool's OAuth domain host.
    agents_runtime_client_id: str = ""
    agents_runtime_client_secret_arn: str = ""
    #: The internal gateway's Cognito client and its platform secret:
    #: the Media Lake target's outbound OAuth credential.
    agents_gateway_client_id: str = ""
    agents_gateway_client_secret_arn: str = ""
    #: The external gateway's machine client and the external public client.
    agents_external_gateway_client_id: str = ""
    agents_external_gateway_client_secret_arn: str = ""
    external_mcp_client_id: str = ""
    cognito_domain: str = ""
    #: The run store (DataPlaneStack) and the platform key.
    run_store_bucket_name: str = ""
    run_store_bucket_arn: str = ""
    kms_key_arn: str = ""
    memory_expiration_days: int = _DEFAULT_MEMORY_EXPIRATION_DAYS
    vpc: ec2.IVpc | None = None
    lambda_vpc: ec2.IVpc | None = None
    lambda_sg: ec2.ISecurityGroup | None = None
    #: ``network.private_deployment``: how the gateway targets reach the REST API. A private
    #: API answers only through its execute-api endpoint, so the targets egress into
    #: the VPC through VPC Lattice with that endpoint as the routing domain. None
    #: (public API) leaves the targets on AgentCore's own network, as before.
    gateway_private_endpoint: agentcore.CfnGatewayTarget.PrivateEndpointProperty | None = None
    #: ``network.private_deployment``: the origin (``https://<site domain>``) the browser opens
    #: runtime streams on. None = the public AgentCore data plane.
    runtime_stream_origin: str | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    _exclude: list[str] = field(
        default_factory=lambda: [
            "**/__pycache__",
            "**/*.pyc",
            "**/tests/**",
            "domain/**",
            "infra/**",
        ]
    )


class AgentsInvocationTiersStack(cdk.NestedStack):
    """Main's invocation projector, archiver and archive reader, fed by Fabric runs
    . Nested to keep the agents stack under CloudFormation's
        500-resource limit; ``PlatformObservability.STACK_DOMAINS`` names it agents."""


#: Geo scope prefix on a Bedrock cross-region inference profile id → the AWS
#: region prefixes that scope can actually serve.
#:
#: Only geos whose region set is unambiguous are listed. Three cases are
#: deliberately NOT policed, because a false synth failure is worse than a missed
#: check: ``global.`` routes worldwide, a bare model id (``anthropic.…``) is an
#: on-demand foundation model with no geo scope, and an unrecognised prefix is
#: left alone rather than guessed at.
_INFERENCE_PROFILE_GEO_REGIONS: dict[str, tuple[str, ...]] = {
    "us": ("us-",),
    "eu": ("eu-",),
    "apac": ("ap-",),
    # Australia is Sydney + Melbourne, not all of ap-.
    "au": ("ap-southeast-2", "ap-southeast-4"),
    "ca": ("ca-",),
}


def interface_agent_model_region_error(model_id: str, region: str) -> str | None:
    """Why ``model_id`` cannot be invoked from ``region``, or None if it can.

    A geo-scoped inference profile only exists in its own geo. Invoking
    ``us.anthropic.claude-sonnet-4-6`` from ``eu-west-1`` does not fall back or
    route — Bedrock rejects the id outright with
    ``ValidationException: The provided model identifier is invalid``.

    This is worth failing the build over because the runtime failure is close to
    invisible. The agent resolves identity, opens its Memory session and loads
    its Gateway tools — all of which succeed — and only then dies on the model
    call, mid-stream. The turn is torn down through the streaming generator, so
    what reaches the log is a pair of OpenTelemetry ``Failed to detach context``
    /``GeneratorExit`` tracebacks that name neither the model nor the region. The
    one honest signal is ``No measurable cost for this turn``: zero tokens,
    because no model ever ran.

    Returning a message rather than raising keeps the rule pure and testable; the
    construct raises. None covers every case we do not police — see
    :data:`_INFERENCE_PROFILE_GEO_REGIONS`.

    A model and geo that ``BedrockModels.PROFILES`` lists are checked against that
    table's source Regions, so the guard accepts exactly what the resolver
    produces (``us.`` is sourced from ca-central-1 for a model with no ``ca.``
    profile). The prefix map covers the models the table does not know.
    """
    if not model_id or not region:
        return None

    geo, _, bare = model_id.partition(".")
    servable = _INFERENCE_PROFILE_GEO_REGIONS.get(geo)
    if servable is None:
        return None
    known = BedrockModels.PROFILES.get(bare)
    if known is not None and geo in known:
        if region in known[geo]:
            return None
        servable = tuple(sorted(known[geo]))
        alternatives = sorted(f"{g}.{bare}" for g, srcs in known.items() if region in srcs)
    else:
        if region.startswith(servable):
            return None
        alternatives = sorted(
            f"{other_geo}.{bare}"
            for other_geo, prefixes in _INFERENCE_PROFILE_GEO_REGIONS.items()
            if region.startswith(prefixes)
        )
    suggestion = " or ".join(f"'{alt}'" for alt in alternatives) or "a profile for this geo"
    return (
        f"interface agent model '{model_id}' is scoped to the '{geo}' geo, which serves "
        f"{list(servable)} — it does not exist in {region} and Bedrock will reject it with "
        f"ValidationException 'The provided model identifier is invalid' on every turn. "
        f"Set agents.interface_agent_model_id in the environment config to {suggestion}, "
        f"or to a 'global.' profile to route worldwide."
    )


class AgentsService(Construct):
    """Agents Service — API + workers + interface agent runtime + memory."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AgentsServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # Fail here, not in production. A geo-scoped inference profile that cannot
        # serve the deployment region kills every agent turn, and does it almost
        # silently (see interface_agent_model_region_error). Skipped when the
        # region is still an unresolved token — an env-agnostic stack has no
        # region to check against, and guessing would break its synth.
        #
        # A bare id is first resolved to the in-Region id or the geographic profile
        # that serves this Region. No profile in the geography raises (synth fails
        # closed) rather than falling back to global. on the deployer's behalf.
        region = cdk.Stack.of(self).region
        self._interface_agent_model_id = props.interface_agent_model_id
        if not cdk.Token.is_unresolved(region):
            self._interface_agent_model_id = BedrockModels.inference_id(
                props.interface_agent_model_id, region, props.bedrock_geography
            )
            model_region_error = interface_agent_model_region_error(
                self._interface_agent_model_id, region
            )
            if model_region_error:
                raise ValueError(model_region_error)

        # --- AgentCore resources (declarative IaC) ---
        self._memory = self._create_interface_agent_memory()
        self._agent_image_repo = self._create_agent_image_repository()

        # --- Compute (LambdaFactory — rule I2, never raw constructs) ---
        #
        # vpc/lambda_sg are forwarded so a function can opt in with `vpc=True`.
        # The API function needs it: OPENSEARCH_ENDPOINT is a VPC-only domain
        # endpoint (`vpc-…es.amazonaws.com`), which resolves only from inside the
        # VPC. Without this the factory had no VPC to attach to, so every
        # `/agents` search spent its 10-second connect timeout failing to reach a
        # host it could not resolve. Measured in a deployed environment:
        # "POST https://vpc-…/agents/_search [status:N/A request:10.045s]".
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=props.lambda_vpc,
                lambda_sg=props.lambda_sg,
            ),
        )
        # AgentCore Gateway — MCP tool surface over the REST API (Deploy C).
        # Created before the runtime so the runtime env can reference its URL.
        self._create_agent_gateway(factory)

        # The interface agent Runtime requires its container image to exist in
        # ECR at create time. Build + push the image during deployment and make
        # the Runtime depend on that build so it is present beforehand.
        self._image_build = self._create_agent_image_build()
        self._image_build_trigger = self._create_agent_image_build_trigger()
        self._interface_agent = self._create_interface_agent_runtime()
        # Ensure the image is built & pushed before the runtime is created.
        self._interface_agent.node.add_dependency(self._image_build_trigger)
        self._interface_agent_endpoint = self._create_interface_agent_endpoint()

        # Workflow Runtime (IAM auth, memory-less)
        self._workflow_runtime = self._create_workflow_runtime()
        self._workflow_runtime_endpoint = self._create_workflow_runtime_endpoint()

        # The LangGraph specialist's IAM-inbound runtime, nested.
        self._langgraph = self._create_langgraph_runtime()

        self._api_fn = self._create_api_lambda(factory)
        # ReadPromptVersions (below) signs against this API.
        api_arn = (
            f"arn:{cdk.Stack.of(self).partition}:execute-api:{cdk.Stack.of(self).region}:"
            f"{cdk.Stack.of(self).account}:{props.rest_api.rest_api_id}/v1"
        )
        # Team-admin authority (team skills, team MCP servers) is asked of the
        # Teams service, GET /teams/{id}/admin-check, never read from its table.
        # /teams/{proxy+} is a CUSTOM method, so no execute-api grant applies: the
        # authority is ``teams:read`` in the ``agents-api`` ceiling (api_stack.py),
        # and the Teams guard scopes it to the service routes.
        # The copy made at publish reads the referenced prompt version.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadPromptVersions",
                actions=["execute-api:Invoke"],
                resources=[f"{api_arn}/GET/prompts/*/versions/*"],
            )
        )
        self._sync_worker = self._create_sync_worker(factory)
        self._index_worker = self._create_index_worker(factory)
        self._task_callback_worker = self._create_task_callback_worker(factory)
        self._cost_archiver = self._create_cost_fact_archiver(factory)

        # --- Event wiring ---
        self._wire_stream_source()
        self._wire_eventbridge_rule()

        # --- Agent Fabric workers: the dispatcher, its queues and consumers ---
        self._fabric_workers = self._create_fabric_workers(factory)
        self._create_invocations_archival(factory)

        # --- IAM ---
        self._grant_permissions()
        self._grant_tool_registry()
        self._create_oauth_identity()
        self._create_external_gateway()

        # --- Health alarms ---
        self._create_gateway_tools_alarm()

        # --- Agent Fabric alarms ---
        fabric_observability = import_observability(
            self,
            "FabricMonitoringObservability",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._fabric_monitoring = AgentsFabricMonitoring(
            self,
            "FabricMonitoring",
            props=AgentsFabricMonitoringProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                alarm_topic=fabric_observability.alarm_topic,
                interceptor=self._gateway_interceptor_fn,
            ),
        )

        # --- Deploy-time seed: catalog + skills + published interface agent ---
        self._create_platform_seeder(factory)

    # ------------------------------------------------------------------
    # AgentCore — interface agent memory (all four LTM strategies)
    # ------------------------------------------------------------------

    def _create_interface_agent_memory(self) -> agentcore.Memory:
        """Create the interface agent's AgentCore Memory.

        Configures all four long-term memory strategies (Semantic, User
        Preference, Summary, Episodic) plus short-term retention.
        """
        return agentcore.Memory(
            self,
            "InterfaceAgentMemory",
            memory_name=self._agentcore_name("interface_agent"),
            description="Memory for the Media Lake interface agent (STM + 4 LTM strategies)",
            expiration_duration=Duration.days(self._props.memory_expiration_days),
            memory_strategies=[
                agentcore.MemoryStrategy.using_built_in_semantic(),
                agentcore.MemoryStrategy.using_built_in_user_preference(),
                agentcore.MemoryStrategy.using_built_in_summarization(),
                agentcore.MemoryStrategy.using_built_in_episodic(),
            ],
        )

    # ------------------------------------------------------------------
    # AgentCore — interface agent runtime + endpoint
    # ------------------------------------------------------------------

    def _create_agent_image_repository(self) -> ecr.Repository:
        """ECR repository holding the interface agent container image."""
        return ecr.Repository(
            self,
            "InterfaceAgentImageRepo",
            repository_name=f"{self._props.resource_prefix}-{self._props.environment}-interface-agent",
            image_scan_on_push=True,
            removal_policy=self._props.removal_policy,
            empty_on_delete=self._props.removal_policy == RemovalPolicy.DESTROY,
        )

    def _create_agent_image_build(self) -> AgentImageBuild:
        """Create the CodeBuild project that builds + pushes the agent image.

        The image tag is derived from the source content hash (image_tag=None)
        so any change to the agent source updates the Runtime's image reference.
        """
        return AgentImageBuild(
            self,
            "InterfaceAgentImageBuild",
            props=AgentImageBuildProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                repository=self._agent_image_repo,
                image_tag=None,
            ),
        )

    def _create_agent_image_build_trigger(self) -> CodeBuildTriggerConstruct:
        """Trigger the agent image build during deployment (before the Runtime).

        Waits ASYNCHRONOUSLY via the Provider framework. This is a ``docker
        build`` (privileged CodeBuild), so a synchronous trigger would cap it at
        Lambda's 900s — the same failure mode the pipeline-node image and ZIP
        triggers hit on a cold account. The waiter is bounded by the framework's
        state machine (ASYNC_WAIT_MAX_MINUTES = 60), set above the build
        project's own 50-minute timeout.
        """
        return CodeBuildTriggerConstruct(
            self,
            "InterfaceAgentImageBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._image_build.project_name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                source_hash=self._image_build.build_hash,
            ),
        )

    def _runtime_network(self) -> agentcore.RuntimeNetworkConfiguration:
        """Public networking, or the VPC's private subnets when ``vpc`` is set.

        Both runtimes in this construct share one security group, named here: left to
        ``using_vpc``, each would create a ``SecurityGroup`` child of the same scope,
        and the second fails synth. Outbound only; nothing calls into a runtime's
        network interfaces (AgentCore invokes it).
        """
        if self._props.vpc is None:
            return agentcore.RuntimeNetworkConfiguration.using_public_network()
        group = getattr(self, "_runtime_sg", None)
        if group is None:
            group = ec2.SecurityGroup(
                self,
                "RuntimeSg",
                vpc=self._props.vpc,
                allow_all_outbound=True,
                description="Media Lake agent runtimes - outbound only",
            )
            self._runtime_sg = group
        return agentcore.RuntimeNetworkConfiguration.using_vpc(
            self,
            vpc=self._props.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[group],
        )

    def _create_interface_agent_runtime(self) -> agentcore.Runtime:
        """Define the interface agent the UI/Chat Service talks to.

        Uses Cognito JWT inbound authorization and injects the agent's memory id
        and the agents table so the runtime can rehydrate memory and load config.
        """
        artifact = agentcore.AgentRuntimeArtifact.from_ecr_repository(
            self._agent_image_repo,
            self._image_build.image_tag,
        )

        network = self._runtime_network()

        # Inbound JWT authorization: AgentCore validates the caller's Cognito
        # token (against the user pool's OIDC discovery document + allowed app
        # client ids) BEFORE the request reaches the container. This is what
        # lets the frontend call the runtime data plane directly with an
        # `Authorization: Bearer <Cognito JWT>` header (no SigV4, no proxy).
        region = cdk.Stack.of(self).region
        discovery_url = (
            f"https://cognito-idp.{region}.amazonaws.com/"
            f"{self._props.cognito_user_pool_id}/.well-known/openid-configuration"
        )
        allowed_clients = (
            [self._props.cognito_user_pool_client_id]
            if self._props.cognito_user_pool_client_id
            else None
        )
        authorizer = agentcore.RuntimeAuthorizerConfiguration.using_jwt(
            discovery_url=discovery_url,
            allowed_clients=allowed_clients,
        )

        runtime = agentcore.Runtime(
            self,
            "InterfaceAgentRuntime",
            runtime_name=self._agentcore_name("interface_agent"),
            agent_runtime_artifact=artifact,
            description="Media Lake interface agent (arbiter) runtime",
            network_configuration=network,
            authorizer_configuration=authorizer,
            # The container speaks the AG-UI event protocol on /invocations (SSE),
            # so declare it. AG-UI shares HTTP's port and path — the runtime tells
            # them apart by THIS flag — and in AG-UI mode AgentCore serializes
            # connection-level failures (401/403/409/429/quota) into the stream as
            # typed RUN_ERROR events instead of leaving the client to interpret raw
            # HTTP. On the HTTP default a retryable session conflict arrived as a
            # bare 409 the client had to recognise on its own.
            protocol_configuration=agentcore.ProtocolType.AGUI,
            # X-Ray trace delivery to CloudWatch Logs requires an account-level
            # Trace Segment Destination of CloudWatchLogs. When tracing is on,
            # AgentsServiceStack's Custom::AgentsTransactionSearch ensures it
            # before this runtime's AWS::Logs::Delivery is created.
            tracing_enabled=self._props.enable_runtime_tracing,
            environment_variables={
                **self._runtime_environment(),
                "MEMORY_ID": self._memory.memory_id,
                "INTERFACE_AGENT_MEMORY_ID": self._memory.memory_id,
                # REQUIRED by the interface agent (no fallback): destination
                # for processed results (infrastructure bucket, agents/* keys).
                "AGENT_RESULTS_BUCKET": self._props.agent_results_bucket_name,
            },
        )
        # The interface agent calls Amazon Bedrock (Converse) at runtime, so its
        # execution role needs model-invocation permissions. The default model
        # is a US cross-region inference profile (``us.anthropic...``) which
        # routes InvokeModel to the underlying foundation model in ANY of the US
        # regions (us-east-1/us-east-2/us-west-2), so the foundation-model and
        # inference-profile resources must not be pinned to a single region.
        runtime.add_to_role_policy(
            iam.PolicyStatement(
                sid="BedrockInvokeModel",
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "bedrock:Converse",
                    "bedrock:ConverseStream",
                ],
                resources=[
                    f"arn:{cdk.Stack.of(self).partition}:bedrock:*::foundation-model/*",
                    f"arn:{cdk.Stack.of(self).partition}:bedrock:*:"
                    f"{cdk.Stack.of(self).account}:inference-profile/*",
                ],
            )
        )
        return runtime

    def _create_interface_agent_endpoint(self) -> agentcore.RuntimeEndpoint:
        """``live``, at the runtime's current version on every deploy (Q2 A)."""
        return self._interface_agent.add_endpoint(
            AgentsServiceConstants.RUNTIME_ENDPOINT_NAME,
            version=self._interface_agent.agent_runtime_version,
            description="The interface agent's live endpoint (current version)",
        )

    # ------------------------------------------------------------------
    # AgentCore — Workflow Runtime (IAM auth, memory-less)
    # ------------------------------------------------------------------

    def _create_workflow_runtime(self) -> agentcore.Runtime:
        """Create the shared Workflow Runtime for server-to-server task invocations.

        Uses IAM/SigV4 inbound auth (no JWT — callers are platform services).
        Memory-less: task invocations bind no session memory.
        Hot-loads any published agent by revision ID from the task registration.
        """
        # Reuse the same container image as the interface agent — the runtime
        # harness differentiates behavior based on the invocation type (task vs
        # interactive) and the registration record.
        artifact = agentcore.AgentRuntimeArtifact.from_ecr_repository(
            self._agent_image_repo,
            self._image_build.image_tag,
        )

        network = self._runtime_network()

        # IAM/SigV4 authorization — only platform services can invoke.
        authorizer = agentcore.RuntimeAuthorizerConfiguration.using_iam()

        runtime = agentcore.Runtime(
            self,
            "WorkflowRuntime",
            runtime_name=self._agentcore_name("workflow_agent"),
            agent_runtime_artifact=artifact,
            description="Media Lake workflow runtime — s2s task invocations (memory-less, IAM auth)",
            network_configuration=network,
            authorizer_configuration=authorizer,
            tracing_enabled=self._props.enable_runtime_tracing,
            environment_variables={
                **self._runtime_environment(),
                "RUNTIME_CLASS": "workflow",
                "MEMORY_ENABLED": "false",
                # The machine client: its id, its secret's ARN (never
                # the secret), the token endpoint and the scope.
                "AGENTS_RUNTIME_CLIENT_ID": self._props.agents_runtime_client_id,
                "AGENTS_RUNTIME_CLIENT_SECRET_ARN": self._props.agents_runtime_client_secret_arn,
                "AGENTS_TOKEN_URL": f"https://{self._props.cognito_domain}/oauth2/token",
                "AGENTS_RUNTIME_TOKEN_SCOPE": (
                    f"{self._props.resource_prefix}-{self._props.environment}-agents/runtime"
                ),
            },
        )

        # Bedrock model invocation permissions (same as interface agent)
        runtime.add_to_role_policy(
            iam.PolicyStatement(
                sid="BedrockInvokeModel",
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "bedrock:Converse",
                    "bedrock:ConverseStream",
                ],
                resources=[
                    f"arn:{cdk.Stack.of(self).partition}:bedrock:*::foundation-model/*",
                    f"arn:{cdk.Stack.of(self).partition}:bedrock:*:"
                    f"{cdk.Stack.of(self).account}:inference-profile/*",
                ],
            )
        )

        # Dependency: image must be built before runtime
        runtime.node.add_dependency(self._image_build_trigger)

        return runtime

    def _create_langgraph_runtime(self):
        """The LangGraph specialist's runtime in a nested stack."""
        from .agents_langgraph_runtime import (
            AgentsLangGraphRuntimeStack,
            LangGraphRuntime,
            LangGraphRuntimeProps,
        )

        stack = cdk.Stack.of(self)
        rest_api_id = self._props.rest_api.rest_api_id
        nested = AgentsLangGraphRuntimeStack(self, "LangGraphRuntime")
        return LangGraphRuntime(
            nested,
            "Specialist",
            LangGraphRuntimeProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                api_endpoint=f"https://{rest_api_id}.execute-api.{stack.region}.amazonaws.com/v1",
                runtime_name=self._agentcore_name("langgraph_specialist"),
                agents_runtime_client_id=self._props.agents_runtime_client_id,
                agents_runtime_client_secret_arn=self._props.agents_runtime_client_secret_arn,
                cognito_domain=self._props.cognito_domain,
                run_store_bucket_name=self._props.run_store_bucket_name,
                run_store_bucket_arn=self._props.run_store_bucket_arn,
                kms_key_arn=self._props.kms_key_arn,
                record_run_content=self._props.record_run_content,
                enable_runtime_tracing=self._props.enable_runtime_tracing,
                vpc=self._props.vpc,
                removal_policy=self._props.removal_policy,
            ),
        )

    def _create_workflow_runtime_endpoint(self) -> agentcore.RuntimeEndpoint:
        """``live``, at the runtime's current version on every deploy (Q2 A)."""
        return self._workflow_runtime.add_endpoint(
            AgentsServiceConstants.RUNTIME_ENDPOINT_NAME,
            version=self._workflow_runtime.agent_runtime_version,
            description="The IAM-inbound runtime's live endpoint (current version)",
        )

    def _runtime_environment(self) -> dict[str, str]:
        """What both runtimes read."""
        region = cdk.Stack.of(self).region
        return {
            "ENVIRONMENT": self._props.environment,
            # Only the seeded interface agent's default; a run calls its pinned model.
            "BEDROCK_MODEL_ID": self._interface_agent_model_id,
            "API_ENDPOINT": (
                f"https://{self._props.rest_api.rest_api_id}.execute-api.{region}.amazonaws.com/v1"
            ),
            # The internal gateway. Chat runs present the user's token;
            # IAM-inbound runs present the machine token.
            "GATEWAY_MCP_URL": self._gateway.attr_gateway_url,
            "RUN_STORE_BUCKET": self._props.run_store_bucket_name,
            "RECORD_RUN_CONTENT": "true" if self._props.record_run_content else "false",
            "AGENT_OBSERVABILITY_ENABLED": "true",
            "POWERTOOLS_METRICS_NAMESPACE": AgentsServiceConstants.METRIC_NAMESPACE,
        }

    # ------------------------------------------------------------------
    # AgentCore Gateway (MCP tool surface over the REST API)
    # ------------------------------------------------------------------

    def _create_agent_gateway(self, factory: LambdaFactory) -> None:
        """Create the AgentCore Gateway that fronts the MediaLake REST API.

        Built with L1 (CfnGateway/CfnGatewayTarget) because header propagation
        (``metadataConfiguration.allowedRequestHeaders``) — the mechanism that
        carries the interceptor-injected identity headers to the API — is only
        exposed on the L1 target.

        Flow: browser/runtime → Gateway (CUSTOM_JWT validates the Cognito token)
        → REQUEST interceptor Lambda derives X-Tenant-ID / X-User-ID /
        X-User-Groups / X-Source-Service from the validated JWT → OpenAPI target
        calls the REST API (SigV4 via the gateway role) with those headers
        propagated → the API's custom authorizer scopes to the real user.
        """
        stack = cdk.Stack.of(self)
        region = stack.region

        # --- Interceptor Lambda ---
        # The agents worker on the agents domain layer, with no reserved
        # concurrency (decided at the gate). It reads the run, its pinned tools
        # and the live tool and server rows; DynamoDB calls time out at 2 s
        # with one retry, and a fault refuses the call.
        interceptor = factory.worker_function(
            "GatewayInterceptorFn",
            entry="backend/src/agents/workers/gateway_interceptor",
            handler="handler.handler",
            # The factory prefixes it: {prefix}-{env}-agents-gateway-interceptor.
            function_name="agents-gateway-interceptor",
            # Publishes nothing, and its tool-annotation map keeps its environment
            # near Lambda's 4 KB limit; the bus variables would push it past the headroom.
            publishes_events=False,
            description="AgentCore Gateway interceptor: run binding, per-call authorization, headers",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            profile=LambdaProfiles.API,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                "AGENTS_RUNTIME_CLIENT_ID": self._props.agents_runtime_client_id,
                # The external gateway's callers: the interceptor's external profile.
                "AGENTS_EXTERNAL_CLIENT_ID": self._props.external_mcp_client_id,
                # {family: Cognito client id} of the MCP client families (McpAccessStack),
                # also external callers (merge 5).
                "MCP_CLIENT_FAMILIES_JSON": self._props.mcp_client_ids_json or "{}",
                # The media domain: the inline player's CSP admits exactly this origin.
                "MEDIA_DOMAIN_SSM_PARAM": SSMPaths.cloudfront_domain(
                    self._props.resource_prefix, self._props.environment
                ),
                # Interim: the runtime asks for approval before a call until
                # the action flow lands.
                "INTERCEPTOR_ENFORCE_APPROVALS": "false",
            },
        )
        interceptor_fn = interceptor.function
        # What the gateways invoke: the ``live`` alias when provisioned concurrency is
        # set (``infrastructure.lambda.provisioned_concurrency.functions
        # ["agents-gateway-interceptor"]``, one warm environment by default), else the
        # function. A cold interceptor took about 3 s, and Claude's first fetch of the
        # inline player then ran past what it waits for.
        interceptor_target = interceptor.invocable
        self._props.agents_table.grant_read_data(interceptor_fn)
        # The player reads the media domain at cold start (merge 5).
        interceptor_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadMediaDomain",
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:{cdk.Stack.of(self).partition}:ssm:{cdk.Stack.of(self).region}:"
                    f"{cdk.Stack.of(self).account}:parameter"
                    + SSMPaths.cloudfront_domain(
                        self._props.resource_prefix, self._props.environment
                    )
                ],
            )
        )
        # The external profile opens and updates external runs and their
        # current-run pointer: writes, no deletes.
        interceptor_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteExternalRuns",
                actions=["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:BatchWriteItem"],
                resources=[self._props.agents_table.table_arn],
            )
        )
        # The run index (GSI3) binds a machine call's run with no tenant.
        interceptor_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="QueryRunIndex",
                actions=["dynamodb:Query"],
                resources=[f"{self._props.agents_table.table_arn}/index/*"],
            )
        )

        interceptor_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{region}:{cdk.Aws.ACCOUNT_ID}:parameter"
                    + SSMPaths.cloudfront_domain(
                        self._props.resource_prefix, self._props.environment
                    )
                ],
            )
        )

        # --- Gateway execution role (inbound invoke of interceptor + outbound SigV4 to the API) ---
        gateway_role = iam.Role(
            self,
            "AgentGatewayRole",
            assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com"),
            description="Execution role for the interface-agent AgentCore Gateway",
        )
        interceptor_target.grant_invoke(gateway_role)
        self._gateway_role = gateway_role
        # The Media Lake target authenticates with the gateway's OAuth token
        # so the role no longer signs SigV4 calls to the API.

        # --- OpenAPI spec (servers[].url rendered at DEPLOY time) ---
        # The spec's servers[].url must be a CONCRETE hostname inside the stored
        # object: the Gateway parses a STATIC S3 file, so an unresolved CFN token
        # would be uploaded verbatim.
        #
        # A synth-time SSM context lookup (``value_from_lookup``) also yields a
        # concrete value, but it requires /{prefix}/{env}/api-gateway/rest-api-id
        # to ALREADY exist — which broke every fresh deploy. ApiStack writes that
        # parameter and this stack deploys after it, so on a new account/prefix
        # synth failed ("SSM parameter not available in account ...") before
        # anything could be created.
        #
        # ``BucketDeployment`` + ``Source.data`` resolves the deploy-time token
        # instead: the marker in the uploaded content is substituted with the
        # real API id when the object is written. That keeps the stored spec
        # concrete while removing the synth-time dependency, so a first deploy
        # synths cleanly.
        spec_path = Path("extensions/agents/interface-agent/gateway/medialake-openapi.json")
        api_base_url = (
            f"https://{self._props.rest_api.rest_api_id}.execute-api.{region}.amazonaws.com/v1"
        )
        spec_text = spec_path.read_text(encoding="utf-8").replace("__API_BASE_URL__", api_base_url)

        # Tool annotations (MCP hints and titles) ship as tool_annotations.json beside the
        # interceptor's code, generated from this spec by scripts/gen-tool-annotations.py
        # (a test fails when it is stale). They used to ride in an environment variable,
        # and Lambda's 4 KB cap on all variables together failed the deploy at 52 tools.

        # AgentCore parses the OpenAPI document ONCE, when the target is created or
        # updated, and generates the agent's tool list from it. The target's own
        # CloudFormation properties name the spec only by S3 URI — which does not change
        # when the spec's CONTENT does — so editing the spec and redeploying updated the
        # S3 object and left the gateway serving tools generated from the previous
        # revision. Silently: the stack reports UPDATE_COMPLETE and the agent keeps
        # calling the old shape.
        #
        # Found while fixing `search_assets` (declared GET /search against a route that
        # has been POST since ff8ef4d62). The corrected spec reached S3 and the gateway
        # went on advertising the GET tool.
        #
        # So the content hash rides on the target's `description`: a spec edit changes the
        # description, CloudFormation sees a real diff, and AgentCore re-parses. The value
        # is also the answer to "which revision is this gateway actually serving", which
        # was previously unanswerable without diffing S3 against git.
        spec_fingerprint = hashlib.sha256(spec_text.encode("utf-8")).hexdigest()

        spec_bucket = s3.Bucket.from_bucket_name(
            self,
            "GatewaySpecBucket",
            self._props.agent_results_bucket_name,
        )
        spec_prefix = "agents/interface-agent/gateway/"
        spec_key = f"{spec_prefix}medialake-openapi.json"
        spec_deployment = s3_deploy.BucketDeployment(
            self,
            "GatewayOpenApiSpecDeployment",
            sources=[
                # json_escape: the substituted API id lands inside a JSON string
                # literal, so it is escaped to keep the document parseable.
                s3_deploy.Source.data("medialake-openapi.json", spec_text, json_escape=True)
            ],
            destination_bucket=spec_bucket,
            # The spec's own prefix: on stack delete the handler removes the destination
            # (``aws s3 rm --recursive``), and without a prefix that is the whole shared
            # infrastructure bucket (found in a fresh destroy: it timed out on 1,000+
            # unrelated objects). Pruning is off for the same reason.
            destination_key_prefix=spec_prefix,
            prune=False,
            # Retain on delete for the same reason. With retain_on_delete=False and no
            # destination_key_prefix, CDK's handler runs `aws s3 rm s3://<bucket>/
            # --recursive` on stack delete AND on rollback: every failed first deploy
            # of this stack emptied the shared bucket (audio-model weights, ONNX
            # artifacts, pipeline packages) in a dev account. The spec is a few KB.
            retain_on_delete=True,
        )
        spec_bucket.grant_read(gateway_role, spec_key)
        spec_uri = f"s3://{self._props.agent_results_bucket_name}/{spec_key}"
        self._spec_text = spec_text
        self._spec = (
            spec_bucket,
            spec_key,
            spec_uri,
            spec_deployment,
            spec_fingerprint,
            (
                f"https://cognito-idp.{region}.amazonaws.com/"
                f"{self._props.cognito_user_pool_id}/.well-known/openid-configuration"
            ),
        )

        # --- Gateway (L1) with CUSTOM_JWT inbound + interceptor ---
        discovery_url = (
            f"https://cognito-idp.{region}.amazonaws.com/"
            f"{self._props.cognito_user_pool_id}/.well-known/openid-configuration"
        )
        # The browser app client (chat runs) and the agents runtime machine
        # client (task, child and external-agent runs) (inbound_authorizer).
        allowed_clients = [
            c
            for c in (
                self._props.cognito_user_pool_client_id,
                self._props.agents_runtime_client_id,
            )
            if c
        ] or None
        jwt_authorizer = agentcore.CfnGateway.CustomJWTAuthorizerConfigurationProperty(
            discovery_url=discovery_url,
            allowed_clients=allowed_clients,
        )

        gateway = agentcore.CfnGateway(
            self,
            "InterfaceAgentGateway",
            # Gateway names allow only alphanumerics + hyphens (no underscores,
            # unlike Runtime/Memory names). Pattern: ^([0-9a-zA-Z][-]?){1,100}$
            name=f"{self._props.resource_prefix}-{self._props.environment}-interface-agent-gw",
            role_arn=gateway_role.role_arn,
            protocol_type="MCP",
            authorizer_type="CUSTOM_JWT",
            authorizer_configuration=agentcore.CfnGateway.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=jwt_authorizer
            ),
            description="MCP gateway exposing the MediaLake REST API to the interface agent",
            # DEBUG puts the target's HTTP status and error body into a failed tool result
            # (the default collapses every failure to "An internal error occurred"). The
            # RESPONSE interceptor rewrites that into a short, actionable message and drops
            # the raw echo, so a Viewer's refused write reads as FORBIDDEN, not as an outage.
            exception_level="DEBUG",
            protocol_configuration=agentcore.CfnGateway.GatewayProtocolConfigurationProperty(
                mcp=agentcore.CfnGateway.MCPGatewayConfigurationProperty(
                    search_type="SEMANTIC",
                    # protocol_versions. 2025-03-26 stays
                    # first: a request with no MCP-Protocol-Version defaults to it.
                    supported_versions=list(AgentsServiceConstants.GATEWAY_MCP_VERSIONS),
                )
            ),
            interceptor_configurations=[
                agentcore.CfnGateway.GatewayInterceptorConfigurationProperty(
                    interception_points=["REQUEST", "RESPONSE"],
                    interceptor=agentcore.CfnGateway.InterceptorConfigurationProperty(
                        lambda_=agentcore.CfnGateway.LambdaInterceptorConfigurationProperty(
                            arn=interceptor_target.function_arn
                        )
                    ),
                    input_configuration=agentcore.CfnGateway.InterceptorInputConfigurationProperty(
                        pass_request_headers=True
                    ),
                )
            ],
        )

        # --- The target's outbound credential ---
        # An AgentCore Identity OAuth2 provider for the gateway's own Cognito
        # client: client_credentials with the gateway scope. Its secret is the
        # client's platform secret, read by jsonKey (EXTERNAL); the custom
        # authorizer's GatewayClientStrategy then binds each call to its run.
        gateway_provider = agentcore.CfnOAuth2CredentialProvider(
            self,
            "GatewayCredentialProvider",
            name=f"{self._props.resource_prefix}-{self._props.environment}-agents-gateway",
            credential_provider_vendor="CustomOauth2",
            oauth2_provider_config_input=agentcore.CfnOAuth2CredentialProvider.Oauth2ProviderConfigInputProperty(
                custom_oauth2_provider_config=agentcore.CfnOAuth2CredentialProvider.CustomOauth2ProviderConfigInputProperty(
                    oauth_discovery=agentcore.CfnOAuth2CredentialProvider.Oauth2DiscoveryProperty(
                        discovery_url=discovery_url
                    ),
                    client_id=self._props.agents_gateway_client_id,
                    client_secret_source="EXTERNAL",
                    client_secret_config=agentcore.CfnOAuth2CredentialProvider.SecretReferenceProperty(
                        secret_id=self._props.agents_gateway_client_secret_arn,
                        json_key="clientSecret",
                    ),
                )
            ),
        )
        self._gateway_provider = gateway_provider
        gateway_scope = f"{self._props.resource_prefix}-{self._props.environment}-agents/gateway"

        # --- OpenAPI target (S3 spec, OAuth outbound, reference-header allowlist) ---
        target = agentcore.CfnGatewayTarget(
            self,
            "InterfaceAgentGatewayTarget",
            gateway_identifier=gateway.attr_gateway_identifier,
            name=_GATEWAY_TARGET_NAME,
            private_endpoint=self._props.gateway_private_endpoint,
            # Carries the spec fingerprint so a content-only change is a real
            # CloudFormation diff — see where `spec_fingerprint` is computed.
            description=f"MediaLake REST API tools (openapi sha256:{spec_fingerprint[:16]})",
            target_configuration=agentcore.CfnGatewayTarget.TargetConfigurationProperty(
                mcp=agentcore.CfnGatewayTarget.McpTargetConfigurationProperty(
                    open_api_schema=agentcore.CfnGatewayTarget.ApiSchemaConfigurationProperty(
                        s3=agentcore.CfnGatewayTarget.S3ConfigurationProperty(
                            uri=spec_uri,
                            bucket_owner_account_id=cdk.Aws.ACCOUNT_ID,
                        )
                    )
                )
            ),
            credential_provider_configurations=[
                agentcore.CfnGatewayTarget.CredentialProviderConfigurationProperty(
                    credential_provider_type="OAUTH",
                    credential_provider=agentcore.CfnGatewayTarget.CredentialProviderProperty(
                        oauth_credential_provider=agentcore.CfnGatewayTarget.OAuthCredentialProviderProperty(
                            provider_arn=gateway_provider.attr_credential_provider_arn,
                            scopes=[gateway_scope],
                            grant_type="CLIENT_CREDENTIALS",
                        )
                    ),
                )
            ],
            metadata_configuration=agentcore.CfnGatewayTarget.MetadataConfigurationProperty(
                # Exactly the interceptor's three reference headers;
                # no identity header is stamped or read.
                allowed_request_headers=[
                    "X-ML-Run-Id",
                    "X-ML-Action-Id",
                    "Idempotency-Key",
                ],
            ),
        )
        target.add_dependency(gateway)
        # The spec object must exist in S3 before the target is created —
        # AgentCore validates and parses it during target creation.
        target.node.add_dependency(spec_deployment)

        self._gateway = gateway
        self._gateway_interceptor = interceptor_target
        # Alarms watch the function, every version and alias included.
        self._gateway_interceptor_fn = interceptor_fn

    def _create_external_gateway(self) -> None:
        """The CDK-owned gateway for MCP clients on users'
        devices and at claude.ai. CUSTOM_JWT with the external public client
        only (a browser token is refused), the same interceptor in its
        external profile, its own role, and only the Media Lake target, which
        authenticates with the external-gateway machine client (no MCP server
        targets). Semantic search off [assumption]. URL in SSM.
        """
        if not self._props.external_mcp_client_id:
            return
        stack = cdk.Stack.of(self)
        prefix, env = self._props.resource_prefix, self._props.environment
        arn = f"arn:{stack.partition}:bedrock-agentcore:{stack.region}:{stack.account}"
        spec_bucket, _, _, _, _, discovery_url = self._spec
        name = f"{prefix}-{env}-external-agents"
        # External-gateway tools: the Media Lake spec with the delegation routes named as the
        # three agent-run tools, plus the input route (respond_to_agent_run).
        ext_text = external_spec_text(self._spec_text)
        fingerprint = hashlib.sha256(ext_text.encode("utf-8")).hexdigest()
        spec_key = "agents/external-agents/gateway/medialake-openapi.json"
        spec_deployment = s3_deploy.BucketDeployment(
            self,
            "ExternalGatewayOpenApiSpecDeployment",
            sources=[s3_deploy.Source.data(spec_key, ext_text, json_escape=True)],
            destination_bucket=spec_bucket,
            prune=False,
            # Never delete on stack delete/rollback: see GatewayOpenApiSpecDeployment.
            retain_on_delete=True,
        )
        spec_uri = f"s3://{self._props.agent_results_bucket_name}/{spec_key}"

        role = iam.Role(
            self,
            "ExternalGatewayRole",
            assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com"),
            description="Execution role for the external-agents AgentCore Gateway",
        )
        self._gateway_interceptor.grant_invoke(role)
        spec_bucket.grant_read(role, spec_key)

        gateway = agentcore.CfnGateway(
            self,
            "ExternalAgentsGateway",
            name=name,
            role_arn=role.role_arn,
            protocol_type="MCP",
            authorizer_type="CUSTOM_JWT",
            authorizer_configuration=agentcore.CfnGateway.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=agentcore.CfnGateway.CustomJWTAuthorizerConfigurationProperty(
                    discovery_url=discovery_url,
                    # The external public client and, with MCP access on, the OAuth
                    # front's family clients (merge 5). The ids are a deploy-time SSM
                    # token, so the list is one Fn::Split of a joined string.
                    allowed_clients=(
                        cdk.Fn.split(
                            ",",
                            cdk.Fn.join(
                                ",",
                                [
                                    self._props.external_mcp_client_id,
                                    self._props.mcp_client_ids_csv,
                                ],
                            ),
                        )
                        if self._props.mcp_client_ids_csv
                        else [self._props.external_mcp_client_id]
                    ),
                )
            ),
            description="MCP gateway for external MCP clients (Claude, Kiro and others)",
            protocol_configuration=agentcore.CfnGateway.GatewayProtocolConfigurationProperty(
                mcp=agentcore.CfnGateway.MCPGatewayConfigurationProperty(
                    supported_versions=list(AgentsServiceConstants.GATEWAY_MCP_VERSIONS),
                )
            ),
            interceptor_configurations=[
                agentcore.CfnGateway.GatewayInterceptorConfigurationProperty(
                    interception_points=["REQUEST", "RESPONSE"],
                    interceptor=agentcore.CfnGateway.InterceptorConfigurationProperty(
                        lambda_=agentcore.CfnGateway.LambdaInterceptorConfigurationProperty(
                            arn=self._gateway_interceptor.function_arn
                        )
                    ),
                    input_configuration=agentcore.CfnGateway.InterceptorInputConfigurationProperty(
                        pass_request_headers=True
                    ),
                )
            ],
        )

        provider = agentcore.CfnOAuth2CredentialProvider(
            self,
            "ExternalGatewayCredentialProvider",
            name=f"{prefix}-{env}-agents-external-gateway",
            credential_provider_vendor="CustomOauth2",
            oauth2_provider_config_input=agentcore.CfnOAuth2CredentialProvider.Oauth2ProviderConfigInputProperty(
                custom_oauth2_provider_config=agentcore.CfnOAuth2CredentialProvider.CustomOauth2ProviderConfigInputProperty(
                    oauth_discovery=agentcore.CfnOAuth2CredentialProvider.Oauth2DiscoveryProperty(
                        discovery_url=discovery_url
                    ),
                    client_id=self._props.agents_external_gateway_client_id,
                    client_secret_source="EXTERNAL",
                    client_secret_config=agentcore.CfnOAuth2CredentialProvider.SecretReferenceProperty(
                        secret_id=self._props.agents_external_gateway_client_secret_arn,
                        json_key="clientSecret",
                    ),
                )
            ),
        )
        target = agentcore.CfnGatewayTarget(
            self,
            "ExternalAgentsGatewayTarget",
            gateway_identifier=gateway.attr_gateway_identifier,
            name="medialake-api",
            private_endpoint=self._props.gateway_private_endpoint,
            description=f"MediaLake REST API tools (openapi sha256:{fingerprint[:16]})",
            target_configuration=agentcore.CfnGatewayTarget.TargetConfigurationProperty(
                mcp=agentcore.CfnGatewayTarget.McpTargetConfigurationProperty(
                    open_api_schema=agentcore.CfnGatewayTarget.ApiSchemaConfigurationProperty(
                        s3=agentcore.CfnGatewayTarget.S3ConfigurationProperty(
                            uri=spec_uri, bucket_owner_account_id=cdk.Aws.ACCOUNT_ID
                        )
                    )
                )
            ),
            credential_provider_configurations=[
                agentcore.CfnGatewayTarget.CredentialProviderConfigurationProperty(
                    credential_provider_type="OAUTH",
                    credential_provider=agentcore.CfnGatewayTarget.CredentialProviderProperty(
                        oauth_credential_provider=agentcore.CfnGatewayTarget.OAuthCredentialProviderProperty(
                            provider_arn=provider.attr_credential_provider_arn,
                            scopes=[f"{prefix}-{env}-agents/external-gateway"],
                            grant_type="CLIENT_CREDENTIALS",
                        )
                    ),
                )
            ],
            metadata_configuration=agentcore.CfnGatewayTarget.MetadataConfigurationProperty(
                # Plus X-MCP-Client, the caller's client family, which the interceptor
                # always writes; the API issues the player's embed only to MCP clients
                # (merge 5). Not an X-ML-* reference header.
                allowed_request_headers=[
                    "X-ML-Run-Id",
                    "X-ML-Action-Id",
                    "Idempotency-Key",
                    "X-MCP-Client",
                ],
            ),
        )
        target.add_dependency(gateway)
        target.node.add_dependency(spec_deployment)

        role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundWorkloadToken",
                actions=["bedrock-agentcore:GetWorkloadAccessToken"],
                resources=[
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/{name}-*",
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundGatewayToken",
                actions=["bedrock-agentcore:GetResourceOauth2Token"],
                resources=[
                    f"{arn}:token-vault/default",
                    provider.attr_credential_provider_arn,
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/{name}-*",
                ],
            )
        )
        if self._props.agents_external_gateway_client_secret_arn:
            role.add_to_policy(
                iam.PolicyStatement(
                    sid="OutboundGatewaySecret",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[self._props.agents_external_gateway_client_secret_arn],
                    conditions={"Bool": {"aws:ViaAWSService": "true"}},
                )
            )
            secretsmanager.CfnResourcePolicy(
                self,
                "ExternalGatewayClientSecretPolicy",
                secret_id=self._props.agents_external_gateway_client_secret_arn,
                block_public_policy=True,
                resource_policy={
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Sid": "ReadOnlyThroughAgentCore",
                            "Effect": "Deny",
                            "Principal": "*",
                            "Action": "secretsmanager:GetSecretValue",
                            "Resource": "*",
                            "Condition": {"Bool": {"aws:ViaAWSService": "false"}},
                        }
                    ],
                },
            )
        ssm.StringParameter(
            self,
            "ExternalGatewayUrlParam",
            parameter_name=SSMPaths.agents_external_gateway_url(prefix, env),
            string_value=gateway.attr_gateway_url,
            description="MCP URL of the external-agents gateway",
        )
        self._external_gateway = gateway

    # ------------------------------------------------------------------
    # Lambda creation (LambdaFactory)
    # ------------------------------------------------------------------

    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        """API Lambda (256 MB, 35s — API profile). Registers /agents routes.

        VPC-attached, because ``OPENSEARCH_ENDPOINT`` points at a VPC-only
        OpenSearch domain. A non-VPC Lambda cannot resolve a ``vpc-…`` endpoint at
        all, so agent search did not fail fast — it burned the full 10-second
        connect timeout on every request and then returned empty results, which
        reads as "no agents matched" rather than as an outage.

        ``vpc=True`` is only honoured when the factory was given a VPC, so this
        also depends on the stack passing one down (see the factory construction
        above and AgentsServiceStack).

        ``execution_role`` is the FGAC category role, NOT a factory-minted role.
        Reaching the domain over the network is only half of the access: the
        domain runs with fine-grained access control, and OpenSearch authorizes
        on the *backend role* in its own ``rolesmapping``. Only the category role
        is mapped there (``OpenSearchPlatform.register_category``), so a
        factory-minted role resolves to no FGAC role and every query comes back
        ``403 AuthorizationException`` — while indexing kept working, because the
        index worker below already runs as this role.

        That asymmetry is why it survived: ``search_agents`` swallows the 403 and
        returns ``[]``, and ``AgentsService.list_agents`` then falls back to a
        DynamoDB scan, so the list still populated and only lost OpenSearch
        ranking, ``search_after`` pagination and text relevance. It reads as
        "search is a bit poor", not as "search is denied".

        ``pipelines-api`` and ``search-api`` are the reference consumers — both
        run as their own category role for exactly this reason.
        """
        return factory.api_function(
            "AgentsApiFn",
            entry="backend/src/agents/api",
            handler="handler.handler",
            resource_path="agents",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Agents Service API — CRUD, actions, tools, invoke",
            domain_layer=self._props.agents_domain_layer,
            execution_role=self._props.opensearch_fgac_role,
            exclude=self._props._exclude,
            vpc=self._props.lambda_vpc is not None,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
                "COGNITO_USER_POOL_ID": self._props.cognito_user_pool_id,
                "INTERFACE_AGENT_RUNTIME_ARN": self._interface_agent.agent_runtime_arn,
                "INTERFACE_AGENT_MEMORY_ID": self._memory.memory_id,
                "WORKFLOW_RUNTIME_ARN": self._workflow_runtime.agent_runtime_arn,
                # The API compiles revision artifacts (put_artifact) into the same
                # infrastructure bucket under agents/* keys; the runtime reads them.
                "AGENTS_ARTIFACTS_BUCKET": self._props.agent_results_bucket_name,
                # Cost facts: hot-tier lifetime, and the shared API origin the
                # rates client signs against. Rates come from the Models domain
                # over its API — this domain owns no prices.
                "COST_FACT_TTL_DAYS": str(self._props.cost_fact_ttl_days),
                # Invocation records expire too, but on a longer clock than cost
                # facts. This TTL used to BE their whole retention, because they had
                # no cold tier; now they have one, written continuously from the same
                # stream, so expiry is not deletion — it only ends the HOT window, and
                # the export still holds the history. Without any TTL the table only
                # grew, and a run that never reported completion stayed `in_progress`
                # forever.
                "INVOCATION_TTL_DAYS": str(AgentsServiceConstants.INVOCATION_TTL_DAYS),
                "MEDIALAKE_API_ENDPOINT": (
                    f"https://{self._props.rest_api.rest_api_id}.execute-api."
                    f"{cdk.Stack.of(self).region}.amazonaws.com/v1"
                ),
                # The teams lookups' base URL (TeamsClient), served by
                # /teams/{proxy+} through the custom authorizer's IAM strategy.
                "PLATFORM_API_BASE_URL": (
                    f"https://{self._props.rest_api.rest_api_id}.execute-api."
                    f"{cdk.Stack.of(self).region}.amazonaws.com/v1"
                ),
                # Registered caller identity, sent as X-Source-Service; the custom
                # authorizer's IAM strategy applies the agents-api ceiling to it.
                "SERVICE_ID": "agents-api",
            },
        )

    def _create_sync_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """sync_to_agentcore worker (1024 MB, 5 min — BACKGROUND profile)."""
        return factory.worker_function(
            "AgentsSyncToAgentcoreFn",
            entry="backend/src/agents/workers/sync_to_agentcore",
            handler="handler.handler",
            function_name="agents-sync-to-agentcore",
            description="Syncs agent definitions and memory strategies to AgentCore",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                "INTERFACE_AGENT_MEMORY_ID": self._memory.memory_id,
            },
        )

    def _create_index_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """index_agents worker (1024 MB, 5 min — BACKGROUND, FGAC role)."""
        return factory.worker_function(
            "AgentsIndexFn",
            entry="backend/src/agents/workers/index_agents",
            handler="handler.handler",
            function_name="agents-index",
            description="Projects agent META records into OpenSearch",
            domain_layer=self._props.agents_domain_layer,
            execution_role=self._props.opensearch_fgac_role,
            exclude=self._props._exclude,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
            },
        )

    def _create_cost_fact_archiver(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """cost_fact_archiver — moves an expired cost fact to the cold tier.

        Owned by this domain, not shared: the ORDERING of a tier transition is
        generic and lives in ``shared_utilities.archival``, but the natural key,
        the cold namespace and the schema are domain knowledge. Every domain that
        tiers cost gets its own thin worker like this one.
        """
        return factory.worker_function(
            "AgentsCostFactArchiverFn",
            entry="backend/src/agents/workers/cost_fact_archiver",
            # Single-flight, as the invocations archiver is: concurrent MERGEs into
            # one Iceberg table conflict (ICEBERG_COMMIT_ERROR), and the queue feed
            # runs batches in parallel.
            reserved_concurrent_executions=1,
            handler="handler.handler",
            function_name="agents-cost-fact-archiver",
            description=(
                "Archives TTL-expired agent cost facts into the agents Iceberg "
                "namespace (hot -> cold), before the hot row is gone"
            ),
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                # Catalog, namespace, table and workgroup all come from the cold
                # tier construct, so the archiver cannot be pointed at a name the
                # deployed Iceberg table does not have.
                **(
                    self._props.cost_cold_tier.writer_environment(prefix="COST_")
                    if self._props.cost_cold_tier is not None
                    else {}
                ),
            },
        )

    def _create_invocations_archival(self, factory: LambdaFactory) -> None:
        """Wire the invocation durability path: Streams → projector → SQS → archiver.

        Skipped entirely when no invocations cold tier is configured, so an
        environment runs without one rather than half-wired.

        Contrast with ``_wire_cost_archiver_stream``: that one filters for ``REMOVE``
        because a cost fact is archived when its hot row expires. This filters for
        ``INSERT``/``MODIFY`` because an invocation is archived as it happens, which is
        what lets the archive fallback be truthful rather than lagging a TTL behind.
        """
        cold_tier = self._props.invocations_cold_tier
        if cold_tier is None:
            return

        # A nested stack of its own: the agents stack sits near CloudFormation's
        # 500-resource limit, and these 40-odd resources (main's invocation tiers,
        # fed by Fabric runs; have no other owner here.
        nested = AgentsInvocationTiersStack(self, "InvocationTiers")
        nested_factory = LambdaFactory(
            nested,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
                vpc=self._props.lambda_vpc,
                lambda_sg=self._props.lambda_sg,
            ),
        )

        observability = import_observability(
            nested,
            "InvocationsArchivalObservabilityWiring",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )

        buffer = ManagedQueue(
            nested,
            "AgentInvocationsArchival",
            ManagedQueueProps(
                name="agents-invocations-archival",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="agents",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Must exceed the archiver's own timeout, or SQS hands the batch to a
                # second archiver while the first is still committing it — and two
                # concurrent MERGEs of the same rows is the commit conflict batching
                # exists to avoid.
                visibility_timeout=Duration.minutes(6),
                # DynamoDB Streams retain 24h; this is what makes a multi-day writer
                # outage recoverable rather than lossy.
                retention_period=Duration.days(14),
            ),
        )

        cold_env = cold_tier.writer_environment(prefix="")

        projector = nested_factory.worker_function(
            "AgentsInvocationsProjectorFn",
            entry="backend/src/agents/workers",
            handler="invocations_projector.handler.handler",
            function_name="agents-invocations-projector",
            description="Projects agent invocation rows onto the conformed contract",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={"INVOCATIONS_QUEUE_URL": buffer.queue.queue_url},
        )
        buffer.queue.grant_send_messages(projector.function)
        projector.function.add_event_source(
            # Fed by the stream dispatcher (one run write, one message): the agents
            # stream keeps two readers per shard.
            lambda_events.SqsEventSource(
                self._fabric_workers.invocations_projector_queue.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        archiver = nested_factory.worker_function(
            "AgentsInvocationsArchiverFn",
            entry="backend/src/agents/workers",
            # SINGLE-FLIGHT, deliberately. Iceberg commits are optimistically
            # concurrent: two writers committing to one table at the same moment conflict
            # and one loses with ICEBERG_COMMIT_ERROR. SQS will happily run several
            # archiver invocations in parallel, and that is exactly what happened on the
            # first real batch in a dev account - one shape committed, the sibling failed.
            #
            # Reserved concurrency of 1 serialises the writer, which is the correct shape
            # for an Iceberg table: it accepts one commit at a time. Throughput is not the
            # constraint here - the batching window already coalesces a minute of
            # invocations into one commit, and the owner's constraint is explicitly that
            # volume is low.
            reserved_concurrent_executions=1,
            handler="invocations_archiver.handler.handler",
            function_name="agents-invocations-archiver",
            description="Archives agent invocations to the agents Iceberg export",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={
                **cold_env,
                "COLD_PARTITION_GRANULARITY": self._props.cold_partition_granularity,
            },
        )
        # grant_writer carries the s3tables:namespace condition plus the Athena and
        # Glue grants the write needs; reproducing them per domain is how they drift.
        cold_tier.grant_writer(archiver.function)
        archiver.function.add_event_source(
            lambda_events.SqsEventSource(
                buffer.queue,
                # One commit per batch is the point, so the batch is large and the
                # window generous. Partial batch responses keep a bad message from
                # blocking the rest.
                batch_size=1000,
                max_batching_window=Duration.seconds(60),
                report_batch_item_failures=True,
            )
        )

        self._invocations_projector = projector
        self._invocations_archiver = archiver

        # The indexer stays in this stack: it runs as the FGAC category role, whose
        # policy lives here, and grants on that role to nested resources would make
        # this stack and the nested one depend on each other.
        # --- fast tier indexer ----------------------------------------------
        #
        # A SECOND consumer of the run writes, not a step after the archiver. The two
        # tiers fail independently: an OpenSearch rejection must not stop the durable
        # export, and an Athena outage must not stop the interactive list. Chaining them
        # would make the weaker one gate the stronger.
        indexer = factory.worker_function(
            "AgentsInvocationsIndexerFn",
            entry="backend/src/agents/workers",
            handler="invocations_indexer.handler.handler",
            function_name="agents-invocations-indexer",
            description="Indexes agent invocations into the fast tier",
            # In the VPC, because the OpenSearch domain is VPC-only. Outside it the client
            # resolves the host and then hangs until the socket times out - the failure is a
            # ConnectionTimeout, not an auth or config error, so nothing in it points at
            # networking. Measured in a dev account against
            # vpc-<prefix>-<env>-search-*.us-east-1.es.amazonaws.com.
            vpc=True,
            domain_layer=self._props.agents_domain_layer,
            # The OpenSearch client layer, resolved from SSM the same way the models
            # indexer resolves it. This is the only function in this domain that writes to
            # OpenSearch directly - the META index worker is a stub that counts records and
            # never opens a client, so there was no existing path here to inherit.
            #
            # Without it the handler fails at import on `from opensearch_client import
            # get_client`, which surfaces as 18 silent invocations and no "Indexed" log
            # line: the stream is consumed and nothing is written.
            layers_extra=[
                OpenSearchClientLayerConstruct.from_ssm_lookup(
                    Stack.of(self),
                    "AgentsOsClientLayer",
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                )
            ],
            exclude=self._props._exclude,
            # The FGAC-scoped role, same as the META index worker. The category grants
            # write on this domain's patterns only, and `manage` so ISM rollover can act
            # on the stream — a role without it leaves indices rolling nowhere.
            execution_role=self._props.opensearch_fgac_role,
            environment_variables={
                "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
                # REQUIRED by opensearch_client.get_client, which reads it with
                # os.environ[...] rather than .get() - so its absence is a KeyError at
                # client construction, not a default. It surfaces as a traceback ending in
                # `<frozen os> __getitem__` that names no variable, which is why the
                # endpoint alone looked sufficient.
                "OPENSEARCH_REGION": Stack.of(self).region,
                "INVOCATIONS_INDEX": OpenSearch.AGENT_INVOCATIONS_WRITE_ALIAS,
            },
        )
        indexer.function.add_event_source(
            # Fed by the stream dispatcher (one run write, one message): the agents
            # stream keeps two readers per shard.
            lambda_events.SqsEventSource(
                self._fabric_workers.invocations_indexer_queue.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        self._invocations_indexer = indexer

        # --- archive reader -------------------------------------------------
        #
        # Separate from the API even though both are Python. An Athena query takes
        # seconds and is billed by bytes scanned, so running it inside the API function
        # would tie up compute sized for interactive reads and put one slow archive
        # query in the same concurrency pool as every fast one. It also keeps
        # athena:StartQueryExecution off the API role, so the interactive path cannot
        # query the lake at all — the blast radius worth having.
        reader = nested_factory.worker_function(
            "AgentsInvocationsArchiveReaderFn",
            entry="backend/src/agents/workers",
            handler="invocations_archiver.archive_reader.handler",
            function_name="agents-invocations-archive-reader",
            description="Serves archive-tier agent invocation queries from Iceberg",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={
                **cold_env,
                "COLD_PARTITION_GRANULARITY": self._props.cold_partition_granularity,
            },
        )
        # Read-only against the same table the archiver writes. grant_writer also
        # confers the Athena and Glue grants the SELECT needs; the namespace condition
        # keeps it off every other domain's export.
        cold_tier.grant_writer(reader.function)
        self._invocations_archive_reader = reader

        # No search reader. The recent rung is answered by the API in-process: the API is
        # VPC-attached and runs as the FGAC category role (see _create_api_lambda), which is
        # exactly the network position and backend role an OpenSearch read needs. A
        # separate reader on that same role also created a dependency cycle — the API's
        # invoke grant landed in the role policy the reader itself depends on.

        # The API discovers the reader by name and invokes it directly — the same shape
        # as the ONNX internal-lambda transport: one narrow grant on one ARN, no HTTP
        # hop and no second auth scheme.
        #
        # Set here rather than in _create_api_lambda because the API is created first;
        # referencing the reader there would be a cycle. The env var is also what the
        # list endpoint's coldQueryAvailable is gated on, so it is deliberately absent
        # when no cold tier is configured — the UI must not offer a deeper search that
        # nothing serves.
        # By name and ARN, not by reference: the reader is in the nested stack, and a
        # parent reference to it would make the parent depend on the nested stack it
        # also feeds (a cycle).
        reader_name = (
            f"{self._props.resource_prefix}-{self._props.environment}"
            "-agents-invocations-archive-reader"
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeInvocationsArchiveReader",
                actions=["lambda:InvokeFunction"],
                resources=[
                    Stack.of(self).format_arn(
                        service="lambda",
                        resource="function",
                        resource_name=reader_name,
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )
        self._api_fn.function.add_environment("INVOCATIONS_ARCHIVE_READER_FUNCTION", reader_name)

    def _create_task_callback_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """task_callback worker — resumes parked SFN steps on agent task completion.

        Consumes AgentTaskCompleted, resolves the task token from the run row,
        and SendTaskSuccess/Failure to unblock the pipeline
        agent-task node's .waitForTaskToken step (agentcore task loop, G3).
        """
        return factory.worker_function(
            "AgentsTaskCallbackFn",
            entry="backend/src/agents/workers/task_callback",
            handler="handler.handler",
            function_name="agents-task-callback",
            description="Resumes pipeline SFN steps when an agent task completes",
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props._exclude,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
            },
        )

    def _create_platform_seeder(self, factory: LambdaFactory) -> None:
        """PlatformSeeder: the ``Custom::AgentFabricSeed`` custom resource.

        Seeds the system-managed interface agent, its version and two ``live``
        deployments, the two shared runtime profiles, the platform skills, the
        ``medialake-api`` tool catalogue and the initial model profiles from the
        seed bundle. The bundle is built at synth time, uploaded as an asset, and
        its digest is ``SeedDigest``: any content change re-runs the seeder, and
        an unchanged bundle is a no-op. CloudFormation owns the lifecycle
        and the seeder creates no AWS resource (AGENTS.md backend rule 17).
        """
        import importlib.util
        import tempfile

        from aws_cdk import CustomResource
        from aws_cdk import aws_s3_assets as s3_assets

        from ..compute.custom_resource_provider import (
            CustomResourceProvider,
            CustomResourceProviderProps,
        )

        seeder_dir = Path(__file__).parent.parent.parent / "custom_resources" / "platform_seeder"
        spec = importlib.util.spec_from_file_location(
            "_platform_seed_bundle", seeder_dir / "bundle.py"
        )
        bundle_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bundle_module)
        # The manifest's model profiles are bare ids: resolve them for this Region.
        # One without a profile here is left out with a warning; the default
        # profile (default_claude_model's) is required, so build_bundle fails
        # closed when that is dropped.
        region = cdk.Stack.of(self).region
        resolve_model_id = None
        if not cdk.Token.is_unresolved(region):

            def resolve_model_id(model_id: str) -> str | None:
                try:
                    return BedrockModels.inference_id(
                        model_id, region, self._props.bedrock_geography
                    )
                except ValueError:
                    return None

        dropped: list[str] = []
        bundle = bundle_module.build_bundle(
            resolve_model_id=resolve_model_id,
            dropped=dropped,
            default_model_id=BedrockModels.claude_model_id(self._props.default_claude_model),
        )
        for model_id in dropped:
            cdk.Annotations.of(self).add_warning_v2(
                "medialake:seed-model-dropped",
                f"Bedrock model '{model_id}' has no inference profile for {region}"
                + (
                    f" in the '{self._props.bedrock_geography}' geography"
                    if self._props.bedrock_geography
                    else ""
                )
                + "; it is not seeded as an Agent Fabric model profile.",
            )
        data = bundle_module.bundle_bytes(bundle)
        digest = bundle_module.bundle_digest(data)
        bundle_file = Path(tempfile.mkdtemp(prefix="agent-fabric-seed-")) / "seed-bundle.json"
        bundle_file.write_bytes(data)
        bundle_asset = s3_assets.Asset(self, "PlatformSeedBundle", path=str(bundle_file))

        agent_id = f"{self._props.resource_prefix}_{self._props.environment}_interface_agent"
        seed_fn = factory.worker_function(
            "AgentsPlatformSeederFn",
            entry=str(seeder_dir),
            handler="handler.handler",
            function_name="agents-platform-seeder",
            description="Seeds the Agent Fabric platform records",
            domain_layer=self._props.agents_domain_layer,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                "AUTH_TABLE_NAME": self._props.auth_table_name,
                "INTERFACE_AGENT_ID": agent_id,
                "CHAT_RUNTIME_ARN": self._interface_agent.agent_runtime_arn,
                "CHAT_RUNTIME_ROLE_ARN": self._interface_agent.role.role_arn,
                "TASK_RUNTIME_ARN": self._workflow_runtime.agent_runtime_arn,
                "TASK_RUNTIME_ROLE_ARN": self._workflow_runtime.role.role_arn,
                # The LangGraph specialist's runtime and its agent.
                "LANGGRAPH_TASK_RUNTIME_ARN": self._langgraph.runtime.agent_runtime_arn,
                "LANGGRAPH_TASK_RUNTIME_ROLE_ARN": self._langgraph.runtime.role.role_arn,
                "LANGGRAPH_AGENT_ID": (
                    f"{self._props.resource_prefix}_{self._props.environment}_langgraph_specialist"
                ),
            },
        )
        seed_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SeedAgentsTable",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                    "dynamodb:TransactWriteItems",
                ],
                resources=[
                    self._props.agents_table.table_arn,
                    f"{self._props.agents_table.table_arn}/index/*",
                ],
            )
        )
        # The bundle object only: the seeder writes no agents/* or skills/* objects.
        seed_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SeedBundleRead",
                actions=["s3:GetObject"],
                resources=[bundle_asset.bucket.arn_for_objects(bundle_asset.s3_object_key)],
            )
        )
        if self._props.auth_table_name:
            # Deletes the retired SERVICE#agents-runtime record, and nothing
            # else in the auth table.
            seed_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="RetireServiceIdentity",
                    actions=["dynamodb:DeleteItem"],
                    resources=[
                        f"arn:aws:dynamodb:{cdk.Stack.of(self).region}:"
                        f"{cdk.Stack.of(self).account}:table/{self._props.auth_table_name}",
                    ],
                    conditions={
                        "ForAllValues:StringEquals": {
                            "dynamodb:LeadingKeys": ["SERVICE#agents-runtime"]
                        }
                    },
                )
            )

        provider = CustomResourceProvider(
            self,
            "PlatformSeederProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn.function,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        seed = CustomResource(
            self,
            "AgentFabricSeed",
            service_token=provider.service_token,
            resource_type="Custom::AgentFabricSeed",
            properties={
                "ResourcePrefix": self._props.resource_prefix,
                "Environment": self._props.environment,
                "SeedDigest": digest,
                "SeedBundleS3Uri": bundle_asset.s3_object_url,
            },
        )
        seed.node.add_dependency(self._interface_agent)
        seed.node.add_dependency(self._workflow_runtime)
        seed.node.add_dependency(self._langgraph.runtime)

    # ------------------------------------------------------------------
    # Event wiring
    # ------------------------------------------------------------------

    def _wire_stream_source(self) -> None:
        """DynamoDB Stream → index_agents (projects META records into OpenSearch)."""
        # A stream mapping with retries and no `on_failure` DROPS the batch once they
        # are exhausted: nothing holds it, nothing alarms, and the records age out of
        # the 24h stream unrecoverably — an agent silently missing from search with
        # nothing to replay. Enforced by tests/test_stream_dlq_invariant.py.
        observability = import_observability(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )
        index_dlq = ManagedDeadLetterQueue(
            self,
            "AgentsIndex",
            ManagedDeadLetterQueueProps(
                name="agents-index",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="agents",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
            ),
        ).dlq
        self._index_worker.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._props.agents_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=100,
                retry_attempts=3,
                bisect_batch_on_error=True,
                on_failure=lambda_events.SqsDlq(index_dlq),
            )
        )

    def _create_fabric_workers(self, factory: LambdaFactory) -> AgentsFabricWorkers:
        """The second stream reader and its consumers (Q4 A, Q5 A)."""
        observability = import_observability(
            self,
            "FabricWorkersObservability",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )
        region = cdk.Stack.of(self).region
        return AgentsFabricWorkers(
            self,
            "FabricWorkers",
            factory=factory,
            props=AgentsFabricWorkersProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
                agents_table=self._props.agents_table,
                agents_table_name=self._props.agents_table_name,
                agents_domain_layer=self._props.agents_domain_layer,
                exclude=self._props._exclude,
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                cost_archiver=self._cost_archiver,
                workflow_runtime=self._workflow_runtime,
                extra_task_runtimes=[self._langgraph.runtime],
                memory=self._memory,
                api_function=self._api_fn.function,
                invocations_cold_tier=self._props.invocations_cold_tier,
                cost_cold_tier=self._props.cost_cold_tier,
                run_store_bucket_arn=self._props.run_store_bucket_arn,
                api_endpoint=(
                    f"https://{self._props.rest_api.rest_api_id}.execute-api.{region}.amazonaws.com/v1"
                ),
                rest_api_id=self._props.rest_api.rest_api_id,
                removal_policy=self._props.removal_policy,
                extra_env={
                    "RECORD_RUN_CONTENT": "true" if self._props.record_run_content else "false",
                    "AGENT_RUN_STORE_BUCKET": self._props.run_store_bucket_name,
                },
            ),
        )

    def _wire_eventbridge_rule(self) -> None:
        """AgentCreated / AgentUpdated / AgentDeleted → sync_to_agentcore."""
        bus = events.EventBus.from_event_bus_name(
            self, "AgentsEventBus", self._props.event_bus_name
        )
        app_bus_rule(
            self,
            "AgentLifecycleRule",
            event_bus=bus,
            description="Routes agent lifecycle events to the AgentCore sync worker",
            event_pattern=events.EventPattern(
                source=[_EVENT_SOURCE],
                detail_type=_SYNC_DETAIL_TYPES,
            ),
            targets=[AppBusTarget.function(self._sync_worker.function)],
        )

        # AgentTaskCompleted → task_callback worker: resumes the parked
        # pipeline agent-task SFN step via SendTaskSuccess/Failure (G3).
        app_bus_rule(
            self,
            "AgentTaskCompletionRule",
            event_bus=bus,
            description="Routes agent task completions to the SFN task-token callback",
            event_pattern=events.EventPattern(
                source=[_EVENT_SOURCE],
                detail_type=_TASK_COMPLETION_DETAIL_TYPES,
            ),
            targets=[AppBusTarget.function(self._task_callback_worker.function)],
        )

    # ------------------------------------------------------------------
    # IAM
    # ------------------------------------------------------------------

    def _grant_permissions(self) -> None:
        """Grant DynamoDB, EventBridge, AgentCore, and Memory permissions."""
        table = self._props.agents_table

        # DynamoDB: API + sync worker read/write; GSI query.
        for construct in (self._api_fn, self._sync_worker):
            table.grant_read_write_data(construct.function)
            construct.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:Query"],
                    resources=[f"{table.table_arn}/index/*"],
                )
            )

        # cost_fact_archiver: reads the expired image off the stream and MERGEs it
        # into this domain's Iceberg namespace. Deliberately NOT granted any
        # DynamoDB read: the expired item arrives in the stream record's
        # OLD_IMAGE, so the archiver never needs to query the table it drains.
        #
        # The grant lives on the cold tier construct rather than being spelled out
        # here, because the only thing that confines it to one domain is a
        # namespace CONDITION on an unavoidably wildcard table ARN — see
        # ``ColdTierTable.grant_writer``. Reproducing that by hand per domain is
        # how one of them ends up without the condition.
        if self._props.cost_cold_tier is not None:
            self._props.cost_cold_tier.grant_writer(self._cost_archiver.function)

        # task_callback worker: reads the task token from the run row
        # (TENANT#{tenantId}#RUN#{runId}, META) and resumes the parked pipeline
        # step via SendTaskSuccess/Failure. GetItem on the table
        # only, no index; SendTaskHeartbeat is not used.
        self._task_callback_worker.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadRunTaskToken",
                actions=["dynamodb:GetItem"],
                resources=[table.table_arn],
            )
        )
        if self._props.run_store_bucket_arn:
            # The run's result document, when it is in the run store.
            self._task_callback_worker.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="ReadRunResult",
                    actions=["s3:GetObject"],
                    resources=[f"{self._props.run_store_bucket_arn}/agent-runs/*"],
                )
            )
        self._task_callback_worker.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "states:SendTaskSuccess",
                    "states:SendTaskFailure",
                ],
                # Task tokens are not ARN-scopable; SendTask* takes only the
                # opaque token, so the action cannot be resource-restricted.
                resources=["*"],
            )
        )
        # Write the agent result to the runtime-data bucket's node output.json
        # so the resumed step + downstream nodes read it via the standard
        # {payload_uri} contract. Scoped to the executions/ prefix of the
        # deterministically-named runtime-data bucket (name carries an
        # account-id fragment, hence the trailing wildcard).
        self._task_callback_worker.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[
                    f"arn:aws:s3:::{self._props.resource_prefix}-"
                    f"{self._props.environment}-runtime-data-*/executions/*"
                ],
            )
        )
        # The runtime-data bucket is encrypted with the Media Lake master key,
        # so writing output.json needs GenerateDataKey/Decrypt on it. Scoped to
        # the account's KMS keys (the master key ARN is not known here without a
        # cross-stack import); mirrors the pipeline perms-boundary KMS grant.
        self._task_callback_worker.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:GenerateDataKey", "kms:Decrypt"],
                resources=[f"arn:aws:kms:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:key/*"],
            )
        )

        # The run store: the API reads and writes agent-runs/* only, through
        # the platform key via S3.
        if self._props.run_store_bucket_arn:
            self._api_fn.function.add_environment(
                "AGENT_RUN_STORE_BUCKET", self._props.run_store_bucket_name
            )
            self._api_fn.function.add_environment(
                "RECORD_RUN_CONTENT", "true" if self._props.record_run_content else "false"
            )
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="RunStoreReadWrite",
                    actions=["s3:GetObject", "s3:PutObject"],
                    resources=[f"{self._props.run_store_bucket_arn}/agent-runs/*"],
                )
            )
        if self._props.kms_key_arn:
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="RunStoreKey",
                    actions=["kms:GenerateDataKey", "kms:Decrypt"],
                    resources=[self._props.kms_key_arn],
                    conditions={
                        "StringEquals": {
                            "kms:ViaService": f"s3.{cdk.Stack.of(self).region}.amazonaws.com"
                        }
                    },
                )
            )

        # EventBridge: API publishes domain events.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:"
                    f"event-bus/{self._props.event_bus_name}"
                ],
            )
        )

        # AgentCore for the API and the sync worker, scoped to this installation.
        self._grant_agentcore_install_access()

        self._grant_runtime_fabric_access()

        # The interface agent runtime reads media files from S3 for processing
        # (e.g. background removal). It fetches from the uploads, connector,
        # and derived buckets using URIs resolved via the Assets API. Uploads is
        # read by root (scratch/ for quick-analyze files, shared/ and user/ for
        # registered media), never as a whole bucket.
        # It also writes processed results to the derived bucket for inline display.
        self._interface_agent.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadMediaSources",
                actions=["s3:GetObject"],
                resources=[
                    f"arn:aws:s3:::{self._props.resource_prefix}-{self._props.environment}-uploads-*/scratch/*",
                    f"arn:aws:s3:::{self._props.resource_prefix}-{self._props.environment}-uploads-*/shared/*",
                    f"arn:aws:s3:::{self._props.resource_prefix}-{self._props.environment}-uploads-*/user/*",
                    f"arn:aws:s3:::*-connector-*-{cdk.Aws.ACCOUNT_ID}/*",
                    f"arn:aws:s3:::{self._props.resource_prefix}-{self._props.environment}-derived-*/*",
                    f"arn:aws:s3:::{self._props.resource_prefix}-{self._props.environment}-infrastructure-*/agents/*",
                ],
            )
        )

        # Write processed results (e.g. background removal output) to infrastructure bucket
        # (the derived bucket has tenant isolation policies that require principal tags).
        # Scoped to the EXACT bucket injected as AGENT_RESULTS_BUCKET so the
        # grant always matches the bucket the runtime actually writes to.
        self._interface_agent.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteAgentResults",
                actions=["s3:PutObject"],
                resources=[
                    f"arn:aws:s3:::{self._props.agent_results_bucket_name}/agents/*",
                ],
            )
        )

        # Publish the "Gateway tools unavailable" metric (see
        # extensions/agents/interface-agent/*/src/tools.py). The container reports
        # this itself because the condition it describes — configured Gateway,
        # unusable client — is only visible from inside the process, and it was
        # previously a WARNING nobody read while the agent served every turn with
        # no backend tools.
        #
        # PutMetricData takes no resource, so it cannot be scoped by ARN; the
        # namespace condition is the available narrowing and keeps this role from
        # writing anywhere else.
        self._interface_agent.add_to_role_policy(
            iam.PolicyStatement(
                sid="PublishAgentHealthMetrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {
                        "cloudwatch:namespace": [
                            _AGENT_METRIC_NAMESPACE,
                            AgentsServiceConstants.METRIC_NAMESPACE,
                        ]
                    },
                },
            )
        )

        # The API compiles revision artifacts and writes them to the
        # infrastructure bucket under agents/* keys (AgentRepository.put_artifact);
        # it also reads them back. The runtime only needs read (granted above via
        # ReadMediaSources on infrastructure agents/*).
        #
        # Skill version publishing (POST /agents/skills/{id}/versions) writes the
        # skill package to skills/{tenant}/{skill}/versions/{v}/package.json via
        # the same put_artifact path, so the API role also needs skills/*. Without
        # it, the DDB version write commits but the S3 PutObject fails with
        # AccessDenied and the endpoint returns 500 with partial state.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadWriteAgentArtifacts",
                actions=["s3:GetObject", "s3:PutObject"],
                resources=[
                    f"arn:aws:s3:::{self._props.agent_results_bucket_name}/agents/*",
                    f"arn:aws:s3:::{self._props.agent_results_bucket_name}/skills/*",
                ],
            )
        )

        # Scoped AgentCore Memory grants for the interface agent's memory.
        for construct in (self._api_fn, self._sync_worker):
            self._memory.grant_read(construct.function)
            self._memory.grant_write(construct.function)

        # Grant the Runtime execution role access to AgentCore Memory (for SessionManager).
        self._memory.grant_read(self._interface_agent)
        self._memory.grant_write(self._interface_agent)

        # API can invoke the interface agent runtime (for the invoke endpoint).
        self._interface_agent.grant_invoke(self._api_fn.function)

        # API can invoke the workflow runtime (for task invocations).
        self._workflow_runtime.grant_invoke(self._api_fn.function)
        self._langgraph.runtime.grant_invoke(self._api_fn.function)

    # AgentCore actions that the Service Authorization Reference gives no resource type, so IAM
    # can only authorize them on "*". Only the read-only list calls are kept; the creates,
    # payment, policy and other no-resource actions are not granted.
    _AGENTCORE_LISTS_WITHOUT_RESOURCE_LEVEL = (
        "bedrock-agentcore:ListAgentRuntimes",
        "bedrock-agentcore:ListAgentRuntimeEndpoints",
        "bedrock-agentcore:ListAgentRuntimeVersions",
        "bedrock-agentcore:ListGateways",
        "bedrock-agentcore:ListMemories",
    )

    def _grant_agentcore_install_access(self) -> None:
        """Read, list and invoke this installation's AgentCore resources (spec R20).

        Replaces ``bedrock-agentcore:*`` on ``*``. Action groups, not single
        actions, so a new read or invoke call in the agents code keeps working.

        * Writes are granted elsewhere: the Sid'd tool-registry and OAuth
          statements (gateway targets, credential providers, workload tokens)
          and the memory L2 grants. Runtimes, memories and gateways belong to
          CloudFormation, so no create, update or delete is granted here.
        * Token-vault and workload-identity ARNs are left out: ``Get*`` there
          would let the Lambda read stored credentials ((c)).
        * ``bedrock-agentcore-control`` is not an IAM service prefix; the
          control plane authorizes under ``bedrock-agentcore``.
        """
        stack = cdk.Stack.of(self)
        prefix, env = self._props.resource_prefix, self._props.environment
        arn = f"arn:{stack.partition}:bedrock-agentcore:{stack.region}:{stack.account}"
        named = self._agentcore_name("")  # "{prefix}_{env}_", runtime and memory names
        gateways = f"{prefix}-{env}-".lower()  # gateway ids are lower case
        for construct in (self._api_fn, self._sync_worker):
            construct.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AgentCoreInstallReadInvoke",
                    actions=[
                        "bedrock-agentcore:Get*",
                        "bedrock-agentcore:List*",
                        "bedrock-agentcore:Invoke*",
                        "bedrock-agentcore:Retrieve*",
                    ],
                    resources=[
                        f"{arn}:runtime/{named}*",
                        f"{arn}:memory/{named}*",
                        f"{arn}:gateway/{gateways}*",
                    ],
                )
            )
            # No resource type exists for these list actions (Service Authorization
            # Reference), so "*" is the only resource IAM accepts. Read-only discovery.
            construct.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AgentCoreListsWithoutResourceLevel",
                    actions=list(self._AGENTCORE_LISTS_WITHOUT_RESOURCE_LEVEL),
                    resources=["*"],
                )
            )

    def _grant_tool_registry(self) -> None:
        """ToolRegistry's runtime-created resources.

        * The agents API creates, finds and deletes each MCP server's gateway
          target, credential provider and BYOS secret. Secrets Manager rights
          are the six on ``agents-cred-*``, and ``GetSecretValue`` only through
          an AWS service, which the EXTERNAL provider creates need. The provider and target rights are on this gateway and
          on providers named ``{prefix}-{env}-cp-*``.
        * The health worker reads target status and lists the gateway's tools
          with the machine client's token (validation and probes).
        * The gateway role gets the AgentCore Identity token actions for those
          providers (outbound API key and OAuth).
        """
        stack = cdk.Stack.of(self)
        prefix, env = self._props.resource_prefix, self._props.environment
        arn = f"arn:{stack.partition}:bedrock-agentcore:{stack.region}:{stack.account}"
        vault = f"{arn}:token-vault/default"
        providers = [
            vault,
            f"{vault}/apikeycredentialprovider/{prefix}-{env}-cp-*",
            f"{vault}/oauth2credentialprovider/{prefix}-{env}-cp-*",
        ]
        secret = (
            f"arn:{stack.partition}:secretsmanager:{stack.region}:{stack.account}:"
            f"secret:{prefix}-{env}-agents-cred-*"
        )
        api = self._api_fn.function
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ToolRegistryCredentialSecrets",
                actions=[
                    "secretsmanager:CreateSecret",
                    "secretsmanager:DescribeSecret",
                    "secretsmanager:PutSecretValue",
                    "secretsmanager:PutResourcePolicy",
                    "secretsmanager:TagResource",
                    "secretsmanager:DeleteSecret",
                ],
                resources=[secret],
            )
        )
        # CreateApiKeyCredentialProvider / CreateOauth2CredentialProvider with
        # an EXTERNAL secret read it with the caller's credentials through
        # AgentCore (CloudTrail invokedBy bedrock-agentcore.amazonaws.com, live
        # live). Only through an AWS service: the Lambda code itself can
        # never read a value.
        via_service = {"Bool": {"aws:ViaAWSService": "true"}}
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ToolRegistryProviderReadsSecret",
                actions=["secretsmanager:GetSecretValue"],
                resources=[secret],
                conditions=via_service,
            )
        )
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ToolRegistryGatewayTargets",
                actions=[
                    "bedrock-agentcore:CreateGatewayTarget",
                    "bedrock-agentcore:UpdateGatewayTarget",
                    "bedrock-agentcore:GetGatewayTarget",
                    "bedrock-agentcore:ListGatewayTargets",
                    "bedrock-agentcore:SynchronizeGatewayTargets",
                    "bedrock-agentcore:DeleteGatewayTarget",
                ],
                resources=[self._gateway.attr_gateway_arn],
            )
        )
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ToolRegistryCredentialProviders",
                actions=[
                    "bedrock-agentcore:CreateTokenVault",
                    "bedrock-agentcore:GetTokenVault",
                    "bedrock-agentcore:CreateApiKeyCredentialProvider",
                    "bedrock-agentcore:GetApiKeyCredentialProvider",
                    "bedrock-agentcore:DeleteApiKeyCredentialProvider",
                    "bedrock-agentcore:CreateOauth2CredentialProvider",
                    "bedrock-agentcore:GetOauth2CredentialProvider",
                    "bedrock-agentcore:DeleteOauth2CredentialProvider",
                ],
                resources=providers,
            )
        )
        # Creating or synchronizing a target that uses a credential provider makes
        # AgentCore fetch that credential with the CALLER's identity, as the
        # gateway's workload identity (live 2026-11-23: CloudTrail
        # GetWorkloadAccessToken AccessDenied, invokedBy bedrock-agentcore.amazonaws.com,
        # once bedrock-agentcore:* was narrowed). Only through AgentCore: the
        # Lambda code itself still cannot read a credential ((c)).
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ToolRegistryTargetCredentialFetch",
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetResourceApiKey",
                    "bedrock-agentcore:GetResourceOauth2Token",
                ],
                resources=[
                    *providers,
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/"
                    f"{prefix}-{env}-interface-agent-gw-*",
                ],
                conditions=via_service,
            )
        )
        health = self._fabric_workers.deployment_health.function
        health.grant_invoke(api)
        env_values = {
            "AGENTS_GATEWAY_ID": self._gateway.attr_gateway_identifier,
            "AGENTS_GATEWAY_URL": self._gateway.attr_gateway_url,
            "RESOURCE_PREFIX": prefix,
        }
        # The run routes hand the browser its stream URL (run_catalog.runtime_stream_origin).
        if self._props.runtime_stream_origin:
            env_values["AGENTS_RUNTIME_STREAM_ORIGIN"] = self._props.runtime_stream_origin
        if isinstance(api, lambda_.Function):
            for key, value in env_values.items():
                api.add_environment(key, value)
            api.add_environment("AGENTS_SERVER_HEALTH_FUNCTION", health.function_name)
        # A retired server's unfinished teardown is retried by the health
        # cycle: deletes only, on the same resources.
        health.add_to_role_policy(
            iam.PolicyStatement(
                sid="RetryServerTeardown",
                actions=[
                    "bedrock-agentcore:DeleteGatewayTarget",
                    "bedrock-agentcore:ListGatewayTargets",
                    "bedrock-agentcore:DeleteApiKeyCredentialProvider",
                    "bedrock-agentcore:DeleteOauth2CredentialProvider",
                ],
                resources=[self._gateway.attr_gateway_arn, *providers],
            )
        )
        health.add_to_role_policy(
            iam.PolicyStatement(
                sid="RetryServerSecretDelete",
                actions=["secretsmanager:DeleteSecret"],
                resources=[secret],
            )
        )
        health.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadServerTargets",
                actions=["bedrock-agentcore:GetGatewayTarget"],
                resources=[self._gateway.attr_gateway_arn],
            )
        )
        if isinstance(health, lambda_.Function):
            for key, value in env_values.items():
                health.add_environment(key, value)
            health.add_environment("AGENTS_RUNTIME_CLIENT_ID", self._props.agents_runtime_client_id)
            health.add_environment(
                "AGENTS_RUNTIME_CLIENT_SECRET_ARN", self._props.agents_runtime_client_secret_arn
            )
            health.add_environment(
                "AGENTS_TOKEN_URL", f"https://{self._props.cognito_domain}/oauth2/token"
            )
            health.add_environment("AGENTS_RUNTIME_TOKEN_SCOPE", f"{prefix}-{env}-agents/runtime")
        if self._props.agents_runtime_client_secret_arn:
            health.add_to_role_policy(
                iam.PolicyStatement(
                    sid="ReadMachineClientSecret",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[self._props.agents_runtime_client_secret_arn],
                )
            )
        self._gateway_role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundWorkloadToken",
                actions=["bedrock-agentcore:GetWorkloadAccessToken"],
                resources=[
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/"
                    f"{prefix}-{env}-interface-agent-gw-*",
                ],
            )
        )
        # The Media Lake target's own credential: the gateway token
        # from its OAuth2 provider, whose EXTERNAL secret AgentCore reads on
        # the role's behalf.
        self._gateway_role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundGatewayToken",
                actions=["bedrock-agentcore:GetResourceOauth2Token"],
                resources=[
                    vault,
                    self._gateway_provider.attr_credential_provider_arn,
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/"
                    f"{prefix}-{env}-interface-agent-gw-*",
                ],
            )
        )
        if self._props.agents_gateway_client_secret_arn:
            self._gateway_role.add_to_policy(
                iam.PolicyStatement(
                    sid="OutboundGatewaySecret",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[self._props.agents_gateway_client_secret_arn],
                    conditions=via_service,
                )
            )
            # The gateway client's secret is read only through an AWS service
            # (AgentCore Identity), never directly by any principal.
            secretsmanager.CfnResourcePolicy(
                self,
                "GatewayClientSecretPolicy",
                secret_id=self._props.agents_gateway_client_secret_arn,
                block_public_policy=True,
                resource_policy={
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Sid": "ReadOnlyThroughAgentCore",
                            "Effect": "Deny",
                            "Principal": "*",
                            "Action": "secretsmanager:GetSecretValue",
                            "Resource": "*",
                            "Condition": {"Bool": {"aws:ViaAWSService": "false"}},
                        }
                    ],
                },
            )
        self._gateway_role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundServerSecrets",
                actions=["secretsmanager:GetSecretValue"],
                resources=[secret],
                conditions=via_service,
            )
        )
        self._gateway_role.add_to_policy(
            iam.PolicyStatement(
                sid="OutboundServerCredentials",
                actions=[
                    "bedrock-agentcore:GetResourceApiKey",
                    "bedrock-agentcore:GetResourceOauth2Token",
                ],
                # The token vault reads are also authorized on the gateway's
                # workload identity (live: GetResourceApiKey was denied
                # on workload-identity-directory/default without it).
                resources=[
                    *providers,  # the token vault and both provider kinds
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/"
                    f"{prefix}-{env}-interface-agent-gw-*",
                ],
            )
        )

    def _create_oauth_identity(self) -> None:
        """The agents API's half of the session binding. UIStack owns
        the CloudFront domain, so it creates the workload identity
        ``{p}-{e}-agents-oauth`` with the landing route as its only return URL and
        writes that URL to SSM; this stack deploys before UIStack, so the API reads
        the URL at run time (AGENTS_OAUTH_RETURN_URL_PARAM)."""
        stack = cdk.Stack.of(self)
        prefix, env = self._props.resource_prefix, self._props.environment
        arn = f"arn:{stack.partition}:bedrock-agentcore:{stack.region}:{stack.account}"
        name = f"{prefix}-{env}-agents-oauth"
        param = SSMPaths.agents_oauth_return_url(prefix, env)
        api = self._api_fn.function
        if isinstance(api, lambda_.Function):
            api.add_environment("AGENTS_OAUTH_WORKLOAD_NAME", name)
            api.add_environment("AGENTS_OAUTH_RETURN_URL_PARAM", param)
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadOAuthReturnUrl",
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:{stack.partition}:ssm:{stack.region}:{stack.account}:parameter{param}"
                ],
            )
        )
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="OAuthSessionBinding",
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                    "bedrock-agentcore:GetResourceOauth2Token",
                    "bedrock-agentcore:CompleteResourceTokenAuth",
                ],
                resources=[
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/{name}",
                    f"{arn}:token-vault/default",
                    f"{arn}:token-vault/default/oauth2credentialprovider/{prefix}-{env}-cp-*",
                ],
            )
        )

        # A user-delegated server's first sign-in completes the gateway target's
        # own session, bound to the gateway's service-linked workload identity.
        api.add_to_role_policy(
            iam.PolicyStatement(
                sid="TargetFirstSignIn",
                actions=["bedrock-agentcore:CompleteResourceTokenAuth"],
                resources=[
                    f"{arn}:workload-identity-directory/default",
                    f"{arn}:workload-identity-directory/default/workload-identity/"
                    f"{prefix}-{env}-interface-agent-gw-*",
                ],
            )
        )

    def _grant_runtime_fabric_access(self) -> None:
        """Both runtimes' run-contract grants.

        The runtime's calls need no IAM grant: ``/agents/{proxy+}`` is a CUSTOM method,
        and the custom authorizer's IAM strategy authorizes the runtime as the
        ``agents-run-contract`` service. Tool calls go through the gateway.

        * ``s3:PutObject`` on the run store's ``agent-runs/*`` and the key it needs
          through S3.
        * The IAM-inbound runtime's ``cloudwatch:PutMetricData`` on
          ``MediaLake/Agents``; the chat runtime's is above.
        * The machine secret: ``GetSecretValue`` for the IAM-inbound runtime,
          and a resource policy denying it to every other principal.
        """
        region = cdk.Stack.of(self).region
        for runtime in (self._interface_agent, self._workflow_runtime):
            if self._props.run_store_bucket_arn:
                runtime.add_to_role_policy(
                    iam.PolicyStatement(
                        sid="RunStoreWrite",
                        actions=["s3:PutObject"],
                        resources=[f"{self._props.run_store_bucket_arn}/agent-runs/*"],
                    )
                )
            if self._props.kms_key_arn:
                runtime.add_to_role_policy(
                    iam.PolicyStatement(
                        sid="RunStoreKey",
                        actions=["kms:GenerateDataKey", "kms:Decrypt"],
                        resources=[self._props.kms_key_arn],
                        conditions={
                            "StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"}
                        },
                    )
                )

        self._workflow_runtime.add_to_role_policy(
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

        secret_arn = self._props.agents_runtime_client_secret_arn
        if not secret_arn:
            return
        self._workflow_runtime.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadMachineClientSecret",
                actions=["secretsmanager:GetSecretValue"],
                resources=[secret_arn],
            )
        )
        secretsmanager.CfnResourcePolicy(
            self,
            "MachineClientSecretPolicy",
            secret_id=secret_arn,
            block_public_policy=True,
            resource_policy={
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "OnlyTheIamInboundRuntimeReads",
                        "Effect": "Deny",
                        "Principal": "*",
                        "Action": "secretsmanager:GetSecretValue",
                        "Resource": "*",
                        # The health worker lists the gateway's tools with the
                        # machine token (interim).
                        "Condition": {
                            "StringNotEquals": {
                                "aws:PrincipalArn": [
                                    self._workflow_runtime.role.role_arn,
                                    self._langgraph.runtime.role.role_arn,
                                    self._fabric_workers.deployment_health.function.role.role_arn,
                                ]
                            }
                        },
                    }
                ],
            },
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _create_gateway_tools_alarm(self) -> None:
        """Alarm when the agent is serving turns without its backend tools.

        WHY AN ALARM AND NOT JUST A LOG
        -------------------------------
        This exact failure ran in a deployed environment for a day. An `mcp`
        release renamed the streamable-HTTP client factory, the container's import
        raised, the Gateway client came back ``None``, and the agent kept
        answering — with one local tool instead of the whole MediaLake API. It
        reported itself healthy the entire time: the runtime was READY, the
        container was serving, no CloudWatch alarm existed for "works but useless",
        and the only trace was a WARNING among ordinary INFO. It surfaced because a
        person noticed the assistant behaving oddly.

        The metric is published by the container (see tools.py) rather than derived
        from a log metric filter, because the AgentCore runtime log group name
        contains a service-generated runtime id that is not known at synth time —
        there is no stable log group here to attach a filter to.

        ``treat_missing_data=NOT_BREACHING``: the metric is only emitted when the
        condition occurs, so most periods have no datapoint and that is the
        healthy state.
        """
        observability = import_observability(
            self,
            "GatewayToolsAlarmObservability",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )

        alarm = cloudwatch.Alarm(
            self,
            "InterfaceAgentGatewayToolsUnavailableAlarm",
            alarm_name=(
                f"{self._props.resource_prefix}-{self._props.environment}"
                "-agents-gateway-tools-unavailable"
            ),
            alarm_description=(
                "The interface agent could not build its AgentCore Gateway MCP "
                "client and is answering users without backend tools. Check the "
                "runtime log for GATEWAY_TOOLS_UNAVAILABLE and the Reason "
                "dimension; an import_failed reason usually means a dependency in "
                "the container's requirements.txt moved."
            ),
            metric=cloudwatch.Metric(
                namespace=_AGENT_METRIC_NAMESPACE,
                metric_name=_AGENT_TOOLS_UNAVAILABLE_METRIC,
                dimensions_map={"Environment": self._props.environment},
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            # One occurrence is the signal. The container publishes once per
            # process per reason, so a single datapoint already means every turn
            # served by that container is degraded.
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if observability.alarm_topic is not None:
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

    def _agentcore_name(self, base: str) -> str:
        """Build an AgentCore-safe name (letters/digits/underscore, <=48 chars).

        AgentCore runtime/memory names must start with a letter and may only
        contain ``[a-zA-Z0-9_]``.
        """
        prefix = self._props.resource_prefix.replace("-", "_")
        env = self._props.environment.replace("-", "_")
        name = f"{prefix}_{env}_{base}".replace("__", "_")
        return name[:48]

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api(self) -> ApiLambdaConstruct:
        """The Agents API Lambda construct."""
        return self._api_fn

    @property
    def sync_worker(self) -> PythonLambdaConstruct:
        """The sync_to_agentcore worker Lambda construct."""
        return self._sync_worker

    @property
    def index_worker(self) -> PythonLambdaConstruct:
        """The index_agents worker Lambda construct."""
        return self._index_worker

    @property
    def interface_agent(self) -> agentcore.Runtime:
        """The interface agent AgentCore Runtime."""
        return self._interface_agent

    @property
    def interface_agent_endpoint(self) -> agentcore.RuntimeEndpoint:
        """The stable production endpoint for the interface agent."""
        return self._interface_agent_endpoint

    @property
    def memory(self) -> agentcore.Memory:
        """The interface agent AgentCore Memory."""
        return self._memory

    @property
    def gateway(self) -> agentcore.CfnGateway:
        """The interface agent AgentCore Gateway (MCP tool surface)."""
        return self._gateway

    @property
    def gateway_mcp_url(self) -> str:
        """The Gateway MCP endpoint URL."""
        return self._gateway.attr_gateway_url

    @property
    def agent_image_repository(self) -> ecr.Repository:
        """ECR repository for the interface agent container image."""
        return self._agent_image_repo

    @property
    def workflow_runtime(self) -> agentcore.Runtime:
        """The Workflow Runtime (s2s task invocations, IAM auth, memory-less)."""
        return self._workflow_runtime

    @property
    def traced_runtimes(self) -> tuple[agentcore.Runtime, ...]:
        """The three runtimes whose trace delivery needs Transaction Search."""
        return (self._interface_agent, self._workflow_runtime, self._langgraph.runtime)
