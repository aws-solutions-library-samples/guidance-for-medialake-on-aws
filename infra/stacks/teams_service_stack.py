"""CDK stack for the Teams Service.

Deploys:
- Teams DynamoDB table (PK/SK + GSI1 + GSI2 + TTL)
- Teams API Lambda (/teams)
- IAM permissions for the Teams DynamoDB table
- API Gateway deployment trigger

There are no system teams: a member's baseline access is their role. Teams are
created by tenant admins.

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
from constructs.domain.teams_service import TeamsService, TeamsServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class TeamsServiceStackProps:
    """Properties for TeamsServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class TeamsServiceStack(Stack):
    """Teams Service stack — owns /teams API resource and teams DynamoDB table.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.
    Delegates resource creation to the TeamsService construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: TeamsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Service-owned resources ---
        self._teams_table = self._create_teams_table()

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
        teams_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="teams",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Teams Service construct ---
        self._service = TeamsService(
            self,
            "TeamsService",
            props=TeamsServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                teams_table=self._teams_table,
                teams_table_name=self._teams_table.table_name,
                teams_domain_layer=teams_domain_layer,
                removal_policy=props.removal_policy,
                # Switches on the agents-interceptor principal on keep-existing; the guard matches the custom authorizer's
                # service id.
                agents_interceptor_role_name=(
                    f"{props.resource_prefix}-{props.environment}-agents-gateway-interceptor"
                ),
            ),
        )

        # --- API Gateway deployment ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="TeamsServiceStack",
            depends_on=[self._service],
        )

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_teams_table(self) -> dynamodb.ITable:
        """Create the Teams DynamoDB table with GSI1 + GSI2."""
        table_construct = DynamoDBTable(
            self,
            "TeamsTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.TEAMS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                    GSIConfig(index_name="GSI2"),
                ],
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(f"/{self._props.resource_prefix}/{self._props.environment}/teams"),
            ),
        )
        return table_construct.table

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "TeamsTableName",
            value=self._teams_table.table_name,
            description="Teams DynamoDB table name",
        )
        if self._service.api:
            CfnOutput(
                self,
                "TeamsApiFunctionArn",
                value=self._service.api.function.function_arn,
                description="Teams API Lambda function ARN",
            )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def teams_table(self) -> dynamodb.ITable:
        return self._teams_table

    @property
    def teams_api(self) -> ApiLambdaConstruct | None:
        return self._service.api
