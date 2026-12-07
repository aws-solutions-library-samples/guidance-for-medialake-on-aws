"""Dashboard Service domain construct.

Creates the Dashboard API Lambda, its IAM grants, and the deploy-time seed
custom resource for platform default + widget definitions. All infrastructure-
as-code for the Dashboard domain lives here, per the per-domain service-
construct convention (see ``TeamsService`` / ``PromptsService``).

"""

from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import CustomResource, Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import CloudWatch, EnvVars, Lambda, LambdaLayers

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct
from ..compute.custom_resource_provider import CustomResourceProvider, CustomResourceProviderProps

_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]


@dataclass
class DashboardServiceProps:
    """Properties for the DashboardService construct."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    dashboard_table: dynamodb.ITable
    dashboard_table_name: str
    dashboard_domain_layer: lambda_.ILayerVersion
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class DashboardService(Construct):
    """Dashboard Service — API Lambda + IAM grants + deploy-time seed."""

    def __init__(self, scope: Construct, construct_id: str, props: DashboardServiceProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        self._api_fn = self._create_api_lambda(factory)
        self._grant_permissions()
        self._create_seed_custom_resource()

    # ------------------------------------------------------------- Lambdas
    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        return factory.api_function(
            "DashboardApiFn",
            entry="backend/src/dashboard/api",
            handler="handler.handler",
            resource_path="dashboards",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description=(
                "Dashboard Service API — personal dashboards, resolution, "
                "governance tiers, widget definitions"
            ),
            domain_layer=self._props.dashboard_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.DASHBOARD_TABLE_NAME: self._props.dashboard_table_name,
            },
        )

    # ----------------------------------------------------------------- IAM
    def _grant_permissions(self) -> None:
        # API: dashboard table R/W + publish domain events on the shared bus.
        self._props.dashboard_table.grant_read_write_data(self._api_fn.function)
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:"
                    f"event-bus/{self._props.event_bus_name}"
                ],
            )
        )

    # ------------------------------------------------------------ Seeding
    def _create_seed_custom_resource(self) -> None:
        """Create custom resource to seed platform default + widget definitions.

        Seeds from a deploy-time JSON asset with a definitions hash. Uses
        API-wins reconciliation: records with last_modified_via == "api"
        are not overwritten unless force is set.
        """
        resource_prefix = self._props.resource_prefix
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        handler_path = Path(__file__).parent.parent.parent / "custom_resources" / "seed_dashboard"

        # Content hash of the definitions so CloudFormation re-invokes on change
        definitions_file = handler_path / "definitions.json"
        import hashlib

        definitions_content_hash = hashlib.sha256(definitions_file.read_bytes()).hexdigest()[:16]

        # Log group
        seed_log_group = logs.LogGroup(
            self,
            "SeedDashboardLogGroup",
            log_group_name=(
                f"/aws/lambda/{resource_prefix}-{self._props.environment}-dashboard-seed"
            ),
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Layers
        shared_utils_layer = self._lookup_shared_utilities_layer()

        # Seed Lambda function
        seed_fn = lambda_.Function(
            self,
            "SeedDashboardFn",
            function_name=f"{resource_prefix}-{self._props.environment}-dashboard-seed",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            layers=[shared_utils_layer],
            timeout=Duration.minutes(5),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds platform default dashboard and widget definitions",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "dashboard-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # Grant DynamoDB read/write to the seed Lambda
        self._props.dashboard_table.grant_read_write_data(seed_fn)

        # Provider with proper log group management
        provider = CustomResourceProvider(
            self,
            "SeedDashboardProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Custom Resource — triggers seeding on Create and Update
        CustomResource(
            self,
            "SeedDashboardCR",
            service_token=provider.service_token,
            properties={
                "TableName": self._props.dashboard_table.table_name,
                "DefinitionsHash": definitions_content_hash,
            },
        )

    def _lookup_shared_utilities_layer(self) -> lambda_.ILayerVersion:
        """Resolve the shared-utilities layer ARN from SSM for the seed Lambda."""
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self._props.resource_prefix,
            layer_name="shared-utilities",
            python_version=Lambda.PYTHON_VERSION,
            architecture="arm64",
            environment=self._props.environment,
        )
        from aws_cdk import aws_ssm as ssm

        layer_arn = ssm.StringParameter.value_for_string_parameter(self, ssm_path)
        return lambda_.LayerVersion.from_layer_version_arn(
            self, "SeedSharedUtilitiesLayer", layer_arn
        )

    # ---------------------------------------------------------- properties
    @property
    def api(self) -> ApiLambdaConstruct:
        return self._api_fn
