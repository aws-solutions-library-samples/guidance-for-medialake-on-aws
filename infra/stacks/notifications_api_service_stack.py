"""Notifications API Service stack for Media Lake.

Wires the consolidated Notifications REST API (list / unread-count / mark-read /
read-all / preferences / subscriptions / send / dismiss) onto the SHARED REST
API behind the single custom authorizer — replacing the dead standalone
``notification_api.py`` REST construct (own Cognito authorizer, never
instantiated).

The notifications DynamoDB table and the event-driven workers (router,
delivery, pipeline-bridge, realtime) + the WebSocket API remain owned by
``NotificationsStack``. This stack only adds the request/response REST surface,
referencing that table by deterministic name (no cross-stack ref).
"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class NotificationsApiServiceStackProps:
    """Properties for NotificationsApiServiceStack (cross-stack values via SSM/naming)."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    #: When True, DELETE /notifications/{id} soft-dismisses (retains the row with
    #: dismissed + dismissed_at) instead of hard-deleting. Default: hard delete.
    soft_dismiss: bool = False
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class NotificationsApiServiceStack(Stack):
    """Notifications API stack — owns the ``/notifications`` REST resource."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NotificationsApiServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )
        self._authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )

        # The notifications table is owned by NotificationsStack — reference it by
        # deterministic name (no cross-stack CFN dependency).
        self._notifications_table_name = ResourceNames.table_name(
            "notifications", props.environment, props.resource_prefix
        )
        # POST /notifications/send accepts a recipient only if they are an active
        # member of the caller's tenant; membership rows live in the Users table.
        self._users_table_name = ResourceNames.table_name(
            "users", props.environment, props.resource_prefix
        )

        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        # The shared REST API endpoint, kept VERBATIM (stage suffix included): the directory
        # client appends a bare path, so stripping the stage would resolve every internal call
        # to an unmatched route and API Gateway answers 403 before the authorizer runs.
        self._api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        self._notifications_api: ApiLambdaConstruct | None = None
        self._create_notifications_api()
        self._create_api_deployment()
        self._create_outputs()

    def _create_notifications_api(self) -> None:
        """Create the Notifications API Lambda at /notifications."""
        self._notifications_api = self._factory.api_function(
            "NotificationsApi",
            entry="backend/src/notifications",
            # Root handler.py re-exports from api.handler (canonical entry); with
            # the bundle root on sys.path, api/, utils/, models.py, domain/ all
            # resolve for the route modules.
            handler="handler.handler",
            resource_path="notifications",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Notifications Service API",
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                # The event-driven workers are owned + deployed by NotificationsStack;
                # keep them out of the API Lambda bundle.
                "*_handler.py",
                "websocket.py",
                "realtime/**",
            ],
            # EVENT_BUS_NAME is injected automatically by LambdaFactory.
            environment_variables={
                "NOTIFICATIONS_TABLE_NAME": self._notifications_table_name,
                "USERS_TABLE_NAME": self._users_table_name,
                # POST /notifications/send expands a team with GET /teams/{id}/members over SigV4.
                "PLATFORM_API_BASE_URL": self._api_gateway_endpoint,
                # Controls DELETE /notifications/{id} semantics: default
                # hard delete; "true" soft-dismisses (row retained for audit).
                "NOTIFICATIONS_SOFT_DISMISS": "true" if self._props.soft_dismiss else "false",
            },
        )

        # Read/write the notifications table (+ its GSI) for the REST operations.
        self._notifications_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                    "dynamodb:BatchWriteItem",
                ],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._notifications_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._notifications_table_name}/index/*",
                ],
            )
        )

        # Read the membership rows of a send's recipients, in batches (strongly consistent).
        self._notifications_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._users_table_name}"
                ],
            )
        )

        # Team expansion calls GET /teams/{id}/members. Reachability only: the authorizer
        # still holds the call to the notifications-service ceiling (teams.members:list).
        # Same grant as the bridges that expand teams (notifications_stack.py).
        self._notifications_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/teams/*"],
            )
        )

        # POST /notifications/send delivers in process, and delivery publishes the
        # RealtimePublishRequested frame to the bus, so the API Lambda needs
        # PutEvents on it.
        self._notifications_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )

    def _create_api_deployment(self) -> None:
        """Trigger a new API Gateway deployment so /notifications goes live."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        deps = [self._notifications_api] if self._notifications_api else []
        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="NotificationsApiServiceStack",
            depends_on=deps,
        )

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "NotificationsApiFunctionName",
            value=self._notifications_api.function.function_name if self._notifications_api else "",
            description="Notifications Service API Lambda function name",
        )
