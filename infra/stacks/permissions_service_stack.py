"""CDK stack for the Permissions Service.

Deploys:
- Permissions DynamoDB table (PK/SK + GSI1 + GSI2, TTL, PITR)
- Permissions API Lambda (CRUD for permission sets)
- Resolution Worker Lambda (pre-computes team permissions)
- EventBridge rule (triggers worker on permission set changes)
- API Gateway deployment trigger

"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from config import ConfigManager
from constants import ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.domain.permissions_service import PermissionsService, PermissionsServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class PermissionsServiceStackProps:
    """Properties for PermissionsServiceStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        event_bus_name: EventBridge bus name for domain events.
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PermissionsServiceStack(Stack):
    """Permissions Service stack — owns /permissions API, DynamoDB table, and worker.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PermissionsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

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

        permissions_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="permissions",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Cross-domain targets the provisioning worker writes: the
        # users table (deterministic name, no SSM lookup needed) and the Cognito
        # user pool (SSM). The tenants API Lambda keeps its single-owner IAM —
        # provisioning is a separate worker owned by this domain.
        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _rp = _cm.get_config(props.environment).deployment.resource_prefix
        users_table_name = ResourceNames.table_name("users", props.environment, _rp)

        cognito_user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment),
        )

        # --- Permissions Service construct ---
        self._service = PermissionsService(
            self,
            "PermissionsService",
            props=PermissionsServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                permissions_domain_layer=permissions_domain_layer,
                removal_policy=props.removal_policy,
                users_table_name=users_table_name,
                cognito_user_pool_id=cognito_user_pool_id,
            ),
        )

        # --- API Gateway deployment ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="PermissionsServiceStack",
            depends_on=[self._service],
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def permissions_table(self) -> dynamodb.ITable:
        """The Permissions DynamoDB table (for cross-stack references, e.g. Pre-Token Lambda)."""
        return self._service.table

    @property
    def permissions_table_name(self) -> str:
        """The Permissions DynamoDB table name."""
        return self._service.table_name
