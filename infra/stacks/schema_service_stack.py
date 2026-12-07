"""CDK stack for the Schema Service.

Deploys:
- Schema DynamoDB table (PK/SK + GSI1 + GSI2 + TTL)
- Schema API Lambda (/schemas)
- Schema event outbox (table + sweep relay, in the SchemaService construct)
- IAM permissions for Schema DynamoDB table
- API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups.

"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import DynamoDB as DynamoConst
from constants import SSMPaths
from constructs._cdk import Construct
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig
from constructs.domain.schema_service import SchemaService, SchemaServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class SchemaServiceStackProps:
    """Properties for SchemaServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class SchemaServiceStack(Stack):
    """Schema Service stack — owns /schemas API resource and schema DynamoDB table.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.
    Delegates resource creation to the SchemaService construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SchemaServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Service-owned resources ---
        self._schema_table = self._create_schema_table()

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

        # --- Domain layer lookup ---
        schema_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="schema",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Schema Service construct ---
        self._service = SchemaService(
            self,
            "SchemaService",
            props=SchemaServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                schema_table=self._schema_table,
                schema_table_name=self._schema_table.table_name,
                schema_domain_layer=schema_domain_layer,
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
            stack_label="SchemaServiceStack",
            depends_on=[self._service],
        )

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_schema_table(self) -> dynamodb.ITable:
        """Create the Schema DynamoDB table with GSI1 + GSI2 + TTL."""
        table_construct = DynamoDBTable(
            self,
            "SchemaTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.SCHEMA_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                    GSIConfig(index_name="GSI2"),
                ],
                time_to_live_attribute="ttl",
                # Stream feeds the name-history relay (block display-name NAMEREV#
                # rows and copy-to-namespace TOMBSTONE# rows → ResourceRenamed /
                # ResourceDeleted).
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_IMAGE,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/schema"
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
            "SchemaTableName",
            value=self._schema_table.table_name,
            description="Schema DynamoDB table name",
        )
        if self._service.api:
            CfnOutput(
                self,
                "SchemaApiFunctionArn",
                value=self._service.api.function.function_arn,
                description="Schema API Lambda function ARN",
            )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def schema_table(self) -> dynamodb.ITable:
        return self._schema_table

    @property
    def schema_api(self) -> ApiLambdaConstruct | None:
        return self._service.api

    @property
    def outbox_table(self) -> dynamodb.ITable:
        return self._service.outbox.table
