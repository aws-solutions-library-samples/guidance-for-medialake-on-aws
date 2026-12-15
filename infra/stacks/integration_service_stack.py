"""CDK stack for the Integration Service.

Deploys:
- Integrations DynamoDB table (PK/SK + GSI1 + GSI2 + GSI3, TTL, PITR, Streams)
- Integration API Lambda (CRUD, rotation, testing, internal resolution)
- Token Refresh Worker Lambda (SQS-triggered)
- Rotation Reminder Worker Lambda (EventBridge scheduled)
- SQS queue for token refresh
- IAM permissions for DynamoDB, Secrets Manager, EventBridge
- API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups.

"""

from dataclasses import dataclass, field

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_ssm as ssm

from constants import SSMPaths
from constructs._cdk import Construct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.domain.integration_service import IntegrationService, IntegrationServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class IntegrationServiceStackProps:
    """Properties for IntegrationServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        resource_prefix: Resource prefix for naming (e.g. "mlake").
        event_bus_name: EventBridge bus name for domain events.
        secret_resource_tags: Deployment tags to apply to runtime-created secrets.
        cmk_arn: Optional operator-supplied KMS key ARN for integration secrets.
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    secret_resource_tags: dict[str, str] = field(default_factory=dict)
    cmk_arn: str = ""
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class IntegrationServiceStack(Stack):
    """Integration Service stack — owns /integrations API, DynamoDB table, and workers.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.
    Delegates resource creation to the IntegrationService construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: IntegrationServiceStackProps,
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

        # --- Domain layer lookup ---
        integrations_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="integrations",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Integration Service construct ---
        self._service = IntegrationService(
            self,
            "IntegrationService",
            props=IntegrationServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                integrations_domain_layer=integrations_domain_layer,
                secret_resource_tags=props.secret_resource_tags,
                cmk_arn=props.cmk_arn,
                # Same rule as the API's CORS origins: localhost only outside prod.
                allow_localhost_oauth_redirect=props.environment != "prod",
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
            stack_label="IntegrationServiceStack",
            depends_on=[self._service],
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def integrations_table(self):
        """The Integrations DynamoDB table."""
        return self._service.table

    @property
    def integrations_table_name(self) -> str:
        """The Integrations DynamoDB table name."""
        return self._service.table_name
