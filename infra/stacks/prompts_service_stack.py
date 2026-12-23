"""CDK stack for the Prompts Service.

Deploys:
- Prompts DynamoDB table (PK/SK + GSI1 for listing)
- Prompt-executions DynamoDB table (PK/SK + GSI1 + TTL + Streams for usage rollups)
- Prompts API Lambda (/prompts) + usage-ingest + usage-aggregate workers
- Usage SQS queue + DLQ and inbound EventBridge rules
- IAM permissions and the API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups. The Prompts Service owns
its DynamoDB tables (DataPlaneStack owns only shared stateful resources).

"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import SSMPaths
from constructs._cdk import Construct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig
from constructs.domain.prompts_service import PromptsService, PromptsServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class PromptsServiceStackProps:
    """Properties for PromptsServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    #: ``cost_retention.invocations_warm_total_days`` and ``prompt_usage_rollup_days``
    #:: the execution records' and rollups' TTLs.
    execution_retention_days: int = 90
    usage_rollup_days: int = 400
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PromptsServiceStack(Stack):
    """Prompts Service stack — owns /prompts API and the prompts/executions tables."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PromptsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        # --- Service-owned tables ---
        self._prompts_table = self._create_prompts_table()
        self._executions_table = self._create_executions_table()

        # --- SSM lookups ---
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
        api_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        # --- Domain layer lookup ---
        prompts_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="prompts",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Resolved from SSM at deploy time so a bucket NAME does not create a cross-stack
        # dependency on DataPlaneStack.
        runtime_data_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment)
        )
        core_kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
        )

        # --- Prompts Service construct ---
        self._service = PromptsService(
            self,
            "PromptsService",
            props=PromptsServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                api_endpoint=api_endpoint,
                prompts_table=self._prompts_table,
                prompts_table_name=self._prompts_table.table_name,
                executions_table=self._executions_table,
                executions_table_name=self._executions_table.table_name,
                prompts_domain_layer=prompts_domain_layer,
                runtime_data_bucket_name=runtime_data_bucket_name,
                core_kms_key_arn=core_kms_key_arn,
                execution_retention_days=props.execution_retention_days,
                usage_rollup_days=props.usage_rollup_days,
                removal_policy=props.removal_policy,
            ),
        )

        # --- API Gateway deployment ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="PromptsServiceStack",
            depends_on=[self._service],
        )

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_prompts_table(self) -> dynamodb.ITable:
        """Prompts catalog/draft/version table (GSI1 lists metadata items)."""
        table = DynamoDBTable(
            self,
            "PromptsTable",
            props=DynamoDBTableProps(
                table_name="prompts",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[GSIConfig(index_name="GSI1")],
                # Stream feeds the name-history relay (NAMEREV#/TOMBSTONE# rows →
                # ResourceRenamed/ResourceDeleted), so a committed rename is always
                # announced even when the request handler dies after the write.
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_IMAGE,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/prompts",
            ),
        )
        return table.table

    def _create_executions_table(self) -> dynamodb.ITable:
        """Prompt-executions table (GSI1 audit, TTL, Streams → aggregator)."""
        table = DynamoDBTable(
            self,
            "PromptExecutionsTable",
            props=DynamoDBTableProps(
                table_name="prompt-executions",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[GSIConfig(index_name="GSI1")],
                time_to_live_attribute="ttl",
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/prompts/executions"
                ),
            ),
        )
        return table.table

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        CfnOutput(self, "PromptsTableName", value=self._prompts_table.table_name)
        CfnOutput(self, "PromptExecutionsTableName", value=self._executions_table.table_name)
        if self._service.api:
            CfnOutput(self, "PromptsApiFunctionArn", value=self._service.api.function.function_arn)

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def prompts_table(self) -> dynamodb.ITable:
        return self._prompts_table

    @property
    def executions_table(self) -> dynamodb.ITable:
        return self._executions_table
