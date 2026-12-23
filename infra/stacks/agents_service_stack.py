"""CDK stack for the Agents Service.

Thin shell that instantiates the ``AgentsService`` domain construct, following
the per-domain service-construct convention (see ``TeamsServiceStack`` /
``SchemaServiceStack``). The stack:

- Owns the dedicated ``agents`` DynamoDB table (PK/SK + GSI1 + GSI2 + Streams)
- Resolves shared infrastructure (REST API, authorizer, Cognito, OpenSearch
  FGAC role, domain layer) from SSM
- Delegates ALL resource wiring — API Lambda, workers, the interface agent
  AgentCore Runtime + Memory, event sources, and IAM — to ``AgentsService``

"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, NestedStack, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ssm as ssm

from constants import AgentsServiceConstants, BedrockModels, ColdTier, SSMPaths
from constants import DynamoDB as DynamoConst
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core.private_access import gateway_private_endpoint, private_deployment
from constructs.core.role_import import import_same_account_role
from constructs.core.vpc_import import core_vpc_subnet_attributes
from constructs.data.cold_tier_provisioner import ColdTierProvisioner
from constructs.data.cold_tier_table import ColdTierTable, ColdTierTableProps
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig, ProjectionType
from constructs.domain.agents_service import AgentsService, AgentsServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class AgentsServiceStackProps:
    """Properties for AgentsServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time; no
    direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    interface_agent_image_tag: str = AgentsServiceConstants.INTERFACE_AGENT_IMAGE_TAG
    #: A pinned interface-agent model id; unset = ``default_claude_model``.
    interface_agent_model_id: str | None = None
    #: ``agents.default_claude_model`` (a ``BedrockModels.CLAUDE_MODELS`` name).
    default_claude_model: str = BedrockModels.DEFAULT_CLAUDE_MODEL
    #: ``agents.bedrock_geography``: unset = derived from the deployment Region.
    bedrock_geography: str | None = None
    #: Hot-tier lifetime for cost facts, from the ``cost_retention`` config
    #: block. Expiry is not deletion: the Streams REMOVE drives the archiver,
    #: which writes the cold tier BEFORE the warm copy is dropped.
    cost_fact_ttl_days: int = 7
    #: ``agents.runtime_tracing_enabled`` and ``agents.record_run_content``.
    runtime_tracing_enabled: bool = True
    record_run_content: bool = True
    #: ``agents.live_check_fixtures_enabled``: dev-only fixtures (off by default).
    live_check_fixtures_enabled: bool = False
    #: S3 Tables storage class for the invocations cold export. IMMUTABLE once the
    #: table exists, so it is set at creation or never.
    cold_storage_class: str = "INTELLIGENT_TIERING"
    #: Partition granularity for the invocations export.
    cold_partition_granularity: str = "day"
    #: Whether McpAccessStack deploys (mcp_access.enabled): the Gateway then admits the
    #: MCP client families and the interceptor learns their names.
    mcp_access_enabled: bool = True
    #: ``network.private_deployment.domain_name`` when the private UI is on: the browser then
    #: opens runtime streams on that site, whose load balancer forwards ``/runtimes/*``
    #: to the ``bedrock-agentcore`` interface endpoint. Unset = the public data plane.
    private_site_domain: str | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class AgentsLiveCheckFixturesStack(NestedStack):
    """The dev-only live-check fixtures, nested to keep the agents stack under 500.

    ``PlatformObservability.STACK_DOMAINS`` names it agents."""


class AgentsServiceStack(Stack):
    """Agents Service stack — owns /agents API resource and the agents table.

    Self-contained; looks up shared resources from SSM Parameter Store and
    delegates resource creation to the ``AgentsService`` construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AgentsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Service-owned stateful resource (agents DynamoDB table) ---
        self._agents_table = self._create_agents_table()

        # --- SSM lookups (shared infra) ---
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )
        cognito_user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment),
        )
        cognito_user_pool_client_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_client_id(props.resource_prefix, props.environment),
        )
        # MCP client families (McpAccessStack): admitted to the Gateway and named to the
        # interceptor. Both parameters are absent when MCP access is disabled.
        mcp_client_ids_csv = (
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.mcp_client_ids_csv(props.resource_prefix, props.environment)
            )
            if props.mcp_access_enabled
            else ""
        )
        mcp_client_ids_json = (
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.mcp_client_ids(props.resource_prefix, props.environment)
            )
            if props.mcp_access_enabled
            else ""
        )
        agents_runtime_client_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.agents_client_id(props.resource_prefix, props.environment, "runtime")
        )
        agents_runtime_client_secret_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.agents_client_secret_arn(props.resource_prefix, props.environment, "runtime"),
        )
        agents_gateway_client_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.agents_client_id(props.resource_prefix, props.environment, "gateway")
        )
        agents_external_gateway_client_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.agents_client_id(props.resource_prefix, props.environment, "external-gateway"),
        )
        agents_external_gateway_client_secret_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.agents_client_secret_arn(
                props.resource_prefix, props.environment, "external-gateway"
            ),
        )
        external_mcp_client_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.agents_client_id(props.resource_prefix, props.environment, "external-mcp"),
        )
        agents_gateway_client_secret_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.agents_client_secret_arn(props.resource_prefix, props.environment, "gateway"),
        )
        cognito_domain = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_domain(props.resource_prefix, props.environment)
        )
        run_store_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment)
        )
        run_store_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_arn(props.resource_prefix, props.environment)
        )
        kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
        )
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment),
        )
        # Infrastructure bucket (agent results destination) — resolved from SSM
        # and injected into the runtime; the agent has no fallback bucket name.
        agent_results_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.infrastructure_bucket_name(props.resource_prefix, props.environment),
        )
        agents_fgac_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix, props.environment, OsConst.CATEGORY_AGENTS
            ),
        )
        agents_fgac_role = import_same_account_role(self, "AgentsOsRole", agents_fgac_role_arn)

        # Auth table name (for seeding the agents-runtime service identity so the
        # runtime's S2S read calls pass the fail-closed IAMStrategy authorizer).
        auth_table_name = ssm.StringParameter.value_for_string_parameter(
            self,
            DynamoConst.SSMPaths.table_name(props.resource_prefix, "auth", props.environment),
        )

        # --- Domain layer lookup ---
        agents_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="agents",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Cold tier (this domain's own Iceberg namespace) ---
        # Created HERE, in the agents stack, not in the data plane: the namespace,
        # the table schema and the workgroup are agents-owned. Only the table
        # bucket underneath them is shared, and it is resolved from SSM so this
        # stack takes no CloudFormation export on the data plane.
        cold_table_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ColdTier.SSMPaths.table_bucket_arn(props.resource_prefix, props.environment),
        )
        # The provisioner owns the Iceberg table and the Lake Formation grant.
        # Resolving this token implies the provider has already registered itself
        # as a Lake Formation administrator, which every grant depends on.
        cold_provisioner_token = ColdTierProvisioner.from_ssm_lookup(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._cost_cold_tier = ColdTierTable(
            self,
            "CostColdTier",
            props=ColdTierTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="agents",
                purpose="cost",
                table_name=ColdTier.COST_FACTS_TABLE,
                # Schema read from the domain's own cold_mappings module — the
                # same module the archiver imports, so the table CDK creates and
                # the columns the archiver writes cannot drift.
                column_types=ColdTier.AGENT_COST_COLUMN_TYPES,
                key_columns=ColdTier.AGENT_COST_KEY_COLUMNS,
                table_bucket_arn=cold_table_bucket_arn,
                provisioner_service_token=cold_provisioner_token,
                removal_policy=props.removal_policy,
            ),
        )

        self._invocations_cold_tier = ColdTierTable(
            self,
            "InvocationsColdTier",
            props=ColdTierTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="agents",
                purpose="invocations",
                table_name=ColdTier.AGENT_INVOCATIONS_TABLE,
                column_types=ColdTier.AGENT_INVOCATIONS_COLUMN_TYPES,
                key_columns=ColdTier.AGENT_INVOCATIONS_KEY_COLUMNS,
                table_bucket_arn=cold_table_bucket_arn,
                provisioner_service_token=cold_provisioner_token,
                # Intelligent-Tiering must be chosen at CREATE — there is no
                # PutTableStorageClass, so a table created STANDARD can only change by
                # being recreated.
                storage_class=props.cold_storage_class,
                partition_granularity=props.cold_partition_granularity,
                removal_policy=props.removal_policy,
            ),
        )

        # --- VPC for private compute ---
        #
        # Imported here so the API Lambda can be VPC-attached. It has to be: the
        # OpenSearch endpoint resolved above is a VPC-only domain endpoint
        # (`vpc-…es.amazonaws.com`), which does not resolve from outside the VPC,
        # so agent search silently timed out on every request.
        #
        # Same import route as ModelsService, including the shared subnet helper —
        # it pairs each private subnet with the AZ it is really in and uses all of
        # them, which is what a hand-rolled two-AZ reconstruction kept getting
        # wrong.
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(props.resource_prefix, props.environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment)
        )
        agents_vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "AgentsVpc",
            vpc_id=vpc_id,
            **core_vpc_subnet_attributes(
                self,
                resource_prefix=props.resource_prefix,
                environment=props.environment,
            ),
        )
        agents_lambda_sg = ec2.SecurityGroup.from_security_group_id(
            self, "AgentsLambdaSg", lambda_sg_id
        )

        # --- Agents Service construct (all resource wiring lives here) ---
        self._service = AgentsService(
            self,
            "AgentsService",
            props=AgentsServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                agents_table=self._agents_table,
                agents_table_name=self._agents_table.table_name,
                cost_fact_ttl_days=props.cost_fact_ttl_days,
                cost_cold_tier=self._cost_cold_tier,
                invocations_cold_tier=self._invocations_cold_tier,
                cold_partition_granularity=props.cold_partition_granularity,
                opensearch_endpoint=opensearch_endpoint,
                opensearch_fgac_role=agents_fgac_role,
                cognito_user_pool_id=cognito_user_pool_id,
                cognito_user_pool_client_id=cognito_user_pool_client_id,
                mcp_client_ids_csv=mcp_client_ids_csv,
                mcp_client_ids_json=mcp_client_ids_json,
                agents_domain_layer=agents_domain_layer,
                agent_results_bucket_name=agent_results_bucket_name,
                auth_table_name=auth_table_name,
                enable_runtime_tracing=props.runtime_tracing_enabled,
                record_run_content=props.record_run_content,
                agents_runtime_client_id=agents_runtime_client_id,
                agents_runtime_client_secret_arn=agents_runtime_client_secret_arn,
                agents_gateway_client_id=agents_gateway_client_id,
                agents_external_gateway_client_id=agents_external_gateway_client_id,
                agents_external_gateway_client_secret_arn=agents_external_gateway_client_secret_arn,
                external_mcp_client_id=external_mcp_client_id,
                agents_gateway_client_secret_arn=agents_gateway_client_secret_arn,
                cognito_domain=cognito_domain,
                run_store_bucket_name=run_store_bucket_name,
                run_store_bucket_arn=run_store_bucket_arn,
                kms_key_arn=kms_key_arn,
                interface_agent_model_id=(
                    props.interface_agent_model_id
                    or BedrockModels.claude_model_id(props.default_claude_model)
                ),
                bedrock_geography=props.bedrock_geography,
                default_claude_model=props.default_claude_model,
                # lambda_vpc attaches the API Lambda to the VPC so it can resolve the
                # VPC-only OpenSearch endpoint. The AgentCore runtimes stay on public
                # networking, except with network.private_deployment: the runtimes call the
                # agents API themselves (fabric_run.py), and a private API answers
                # only through the execute-api endpoint in the VPC.
                lambda_vpc=agents_vpc,
                vpc=(
                    agents_vpc
                    if private_deployment(
                        resource_prefix=props.resource_prefix, environment=props.environment
                    )
                    else None
                ),
                # ...and the gateway's OpenAPI targets reach that API through it too.
                gateway_private_endpoint=gateway_private_endpoint(
                    self,
                    resource_prefix=props.resource_prefix,
                    environment=props.environment,
                    vpc=agents_vpc,
                ),
                runtime_stream_origin=(
                    f"https://{props.private_site_domain}" if props.private_site_domain else None
                ),
                lambda_sg=agents_lambda_sg,
                removal_policy=props.removal_policy,
            ),
        )

        # --- CloudWatch Transaction Search, before every trace delivery ---
        # A traced runtime's AWS::Logs::Delivery fails unless the account's X-Ray
        # trace segment destination is CloudWatch Logs. This makes it so (adopting
        # what another environment or workload already set) and orders all three
        # runtimes' deliveries after it. Nested: this stack is near the 500 limit.
        if props.runtime_tracing_enabled:
            from constructs.domain.agents_transaction_search import (
                AgentsTransactionSearchStack,
                TransactionSearch,
                TransactionSearchProps,
            )

            transaction_search = TransactionSearch(
                AgentsTransactionSearchStack(self, "TransactionSearch"),
                "TransactionSearch",
                props=TransactionSearchProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    event_bus_name=props.event_bus_name,
                    removal_policy=props.removal_policy,
                ),
            )
            for runtime in self._service.traced_runtimes:
                transaction_search.ensure_before(runtime)

        # --- API Gateway deployment ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="AgentsServiceStack",
            depends_on=[self._service],
        )

        # The interface agent runtime's ARN, for operators and the live check.
        # The browser no longer reads it: it takes the stream URL from RunStart.
        ssm.StringParameter(
            self,
            "InterfaceAgentRuntimeArnParam",
            parameter_name=(
                f"/{props.resource_prefix}/{props.environment}/agents/interface-agent-runtime-arn"
            ),
            string_value=self._service.interface_agent.agent_runtime_arn,
            description="Interface agent AgentCore Runtime ARN (for frontend direct invoke)",
        )

        # Dev-only live-check fixtures. The switch is written on every
        # deploy; the fixtures exist only when it is on.
        from constructs.domain.agents_live_check_fixtures import (
            LiveCheckFixtures,
            LiveCheckFixturesProps,
            publish_fixtures_switch,
        )

        publish_fixtures_switch(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            enabled=props.live_check_fixtures_enabled,
        )
        if props.live_check_fixtures_enabled:
            # Nested: with the fixtures on, the agents stack would pass
            # CloudFormation's 500-resource limit.
            LiveCheckFixtures(
                AgentsLiveCheckFixturesStack(self, "LiveCheckFixturesStack"),
                "LiveCheckFixtures",
                props=LiveCheckFixturesProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    event_bus_name=props.event_bus_name,
                    cognito_user_pool_id=cognito_user_pool_id,
                    removal_policy=props.removal_policy,
                ),
            )

        # The IAM-inbound runtime's ARN, beside the interface agent's.
        ssm.StringParameter(
            self,
            "WorkflowRuntimeArnParam",
            parameter_name=f"/{props.resource_prefix}/{props.environment}/agents/workflow-runtime-arn",
            string_value=self._service.workflow_runtime.agent_runtime_arn,
            description="IAM-inbound AgentCore Runtime ARN (task, child and external-agent runs)",
        )

        # Publish the AgentCore Gateway MCP endpoint URL to SSM (for external MCP
        # clients / diagnostics; the runtime already gets it via env var).
        ssm.StringParameter(
            self,
            "InterfaceAgentGatewayUrlParam",
            parameter_name=(f"/{props.resource_prefix}/{props.environment}/agents/gateway-mcp-url"),
            string_value=self._service.gateway_mcp_url,
            description="Interface agent AgentCore Gateway MCP endpoint URL",
        )

        # The platform records (interface agent, deployments, skills, tools and
        # model profiles) are seeded by PlatformSeeder inside the AgentsService
        # construct (Custom::AgentFabricSeed).

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_agents_table(self) -> dynamodb.ITable:
        """Create the Agents DynamoDB table with GSI1, GSI2, GSI3 and Streams."""
        table_construct = DynamoDBTable(
            self,
            "AgentsTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.AGENTS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                    GSIConfig(index_name="GSI2"),
                    # run lookup: sparse (only run rows carry GSI3PK/SK),
                    # INCLUDE projection of the run-lookup fields plus trace_id.
                    # DynamoDB adds one GSI per table update, so this commit
                    # adds only this one.
                    GSIConfig(
                        index_name="GSI3",
                        projection_type=ProjectionType.INCLUDE,
                        non_key_attributes=list(AgentsServiceConstants.RUN_INDEX_PROJECTION),
                    ),
                ],
                # Cost facts age out of the hot tier on this attribute. The
                # Streams REMOVE that expiry produces is what the archiver
                # consumes to write the cold tier, so the TTL is a tiering
                # trigger rather than a delete.
                time_to_live_attribute="ttl",
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/agents"
                ),
            ),
        )
        return table_construct.table

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "AgentsTableName",
            value=self._agents_table.table_name,
            description="Agents DynamoDB table name",
        )
        CfnOutput(
            self,
            "InterfaceAgentRuntimeArn",
            value=self._service.interface_agent.agent_runtime_arn,
            description="Interface agent AgentCore Runtime ARN",
        )
        CfnOutput(
            self,
            "InterfaceAgentMemoryId",
            value=self._service.memory.memory_id,
            description="Interface agent AgentCore Memory ID",
        )
        if self._service.api:
            CfnOutput(
                self,
                "AgentsApiFunctionArn",
                value=self._service.api.function.function_arn,
                description="Agents API Lambda function ARN",
            )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def agents_table(self) -> dynamodb.ITable:
        return self._agents_table

    @property
    def agents_api(self) -> ApiLambdaConstruct | None:
        return self._service.api
