"""CDK stack for the Dashboard Service.

Deploys:
- Dashboard DynamoDB table (PK/SK, PAY_PER_REQUEST, PITR, no GSIs — every
  access pattern is a single-partition read)
- Dashboard API Lambda (/dashboards)
- IAM permissions for the Dashboard DynamoDB table
- API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups. The Dashboard Service
owns its DynamoDB table (DataPlaneStack owns only shared stateful resources).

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
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps
from constructs.domain.dashboard_service import DashboardService, DashboardServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class DashboardServiceStackProps:
    """Properties for DashboardServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class DashboardServiceStack(Stack):
    """Dashboard Service stack — owns /dashboards API resource and dashboard table.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.
    Delegates resource creation to the DashboardService construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DashboardServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Service-owned resources ---
        self._dashboard_table = self._create_dashboard_table()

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
        dashboard_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="dashboard",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Dashboard Service construct ---
        self._service = DashboardService(
            self,
            "DashboardService",
            props=DashboardServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                dashboard_table=self._dashboard_table,
                dashboard_table_name=self._dashboard_table.table_name,
                dashboard_domain_layer=dashboard_domain_layer,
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
            stack_label="DashboardServiceStack",
            depends_on=[self._service],
        )

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_dashboard_table(self) -> dynamodb.ITable:
        """Create the Dashboard DynamoDB table (PAY_PER_REQUEST, PITR, no GSIs)."""
        table_construct = DynamoDBTable(
            self,
            "DashboardTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.DASHBOARD_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/dashboard"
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
            "DashboardTableName",
            value=self._dashboard_table.table_name,
            description="Dashboard DynamoDB table name",
        )
        if self._service.api:
            CfnOutput(
                self,
                "DashboardApiFunctionArn",
                value=self._service.api.function.function_arn,
                description="Dashboard API Lambda function ARN",
            )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def dashboard_table(self) -> dynamodb.ITable:
        return self._dashboard_table

    @property
    def dashboard_api(self) -> ApiLambdaConstruct | None:
        return self._service.api
