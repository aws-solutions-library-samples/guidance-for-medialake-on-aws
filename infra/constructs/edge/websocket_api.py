"""WebSocket API construct for real-time notification delivery.

Creates an API Gateway WebSocket API with Lambda integrations
for connection lifecycle and message handling.

"""

from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import Aws, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigwv2
from aws_cdk import aws_apigatewayv2_authorizers as apigwv2_authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, Lambda, LambdaLayers, Notifications

from .._cdk import Construct
from ..compute.shared_function_role import shared_function_role

# Resolve to the repo-root real ``backend`` dir (four parents from this file:
# constructs/edge/ -> constructs/ -> infra/ -> repo root) rather than the
# ``infra/backend`` symlink. CodeBuild checks out with core.symlinks=false,
# turning that symlink into a plain file and breaking asset staging.
_WEBSOCKET_TRANSPORT_SRC = str(
    Path(__file__).parent.parent.parent.parent / "backend" / "src" / "websocket_transport"
)

#: Never bundle test artifacts, caches, or a local uv virtualenv into the WS
#: Lambda ZIP — a stray ``.venv`` here blew the 250 MB unzipped Lambda limit.
_WS_ASSET_EXCLUDE = [
    "**/__pycache__",
    "**/*.pyc",
    "**/tests/**",
    "**/.venv/**",
    ".venv/**",
    "**/.pytest_cache/**",
    "uv.lock",
]


@dataclass
class WebSocketApiProps:
    """Properties for WebSocketApi construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        notifications_table: DynamoDB table for storing connections        cognito_user_pool_id: Cognito User Pool ID for authorization
        lambda_timeout_seconds: Lambda timeout in seconds (default: 60)
        lambda_memory_mb: Lambda memory in MB (default: 256)
        log_retention: CloudWatch log retention period (default: from CloudWatch.DEFAULT_RETENTION_DAYS)
    """

    environment: str
    resource_prefix: str
    notifications_table: dynamodb.ITable
    cognito_user_pool_id: str
    lambda_timeout_seconds: int = 60
    lambda_memory_mb: int = 256
    log_retention: logs.RetentionDays | None = None
    #: Extra environment variables for the ``$default`` (subscribe) Lambda.
    #:
    #: Per-domain subscribe-authorizer hooks run in that Lambda and resolve their
    #: own resource to decide whether a connection may watch a resource-scoped
    #: channel. A hook that cannot reach its table fails closed, so the table
    #: name has to be injected here rather than discovered.
    default_route_environment: dict[str, str] = field(default_factory=dict)
    #: Tables the ``$default`` Lambda may READ for subscribe authorization.
    #: Read-only on purpose: a subscribe decision never mutates domain data.
    subscribe_authz_read_tables: list[dynamodb.ITable] = field(default_factory=list)
    #: Auth's ``authz-projection`` table(s) the ``$default`` Lambda may read for subscribe
    #: authorization. Narrower than ``subscribe_authz_read_tables``: ``GetItem`` and
    #: ``BatchGetItem`` only (the resource row, then its path), no Query or Scan, and no
    #: write — the projection consumer is the only writer. The collections subscribe hook
    #: reads it, and the access-revocation worker (same stack) reads it too.
    subscribe_authz_projection_tables: list[dynamodb.ITable] = field(default_factory=list)
    #: The Collections table the ``$default`` Lambda reads for ONE thing: the collection's own
    #: row when the projection has none yet (a collection created a moment ago). ``GetItem``
    #: only, no Query or Scan, no write. The table is encrypted with the core key, so the
    #: Lambda also gets ``kms:Decrypt`` on ``subscribe_collections_key_arns``.
    subscribe_collections_tables: list[dynamodb.ITable] = field(default_factory=list)
    subscribe_collections_key_arns: list[str] = field(default_factory=list)
    #: The tenant config table (``TENANT#{t}`` / ``CONFIG``) the ``$default`` Lambda reads
    #: for tenant settings the subscribe hooks obey (the collections tenant-wide grant
    #: setting). ``GetItem`` only.
    subscribe_tenant_config_tables: list[dynamodb.ITable] = field(default_factory=list)


class WebSocketApi(Construct):
    """API Gateway WebSocket API for real-time notifications.

    This construct creates:
    - WebSocket API with $connect, $disconnect, $default routes
    - Lambda functions for each route
    - Lambda authorizer for $connect route
    - SSM parameters for cross-stack references

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: WebSocketApiProps,
    ) -> None:
        super().__init__(scope, construct_id)

        stack = Stack.of(self)

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Get Powertools layer for all notification lambdas
        self._powertools_layer = self._get_powertools_layer()

        # Shared-utilities layer — provides the `shared_utilities` package the
        # handlers import at module load. Without it $connect crashes at cold
        # start (Runtime.ImportModuleError: No module named 'shared_utilities')
        # and the WebSocket handshake returns 502.
        self._shared_utils_layer = self._get_shared_utils_layer(
            props.resource_prefix, props.environment
        )

        # Create Lambda authorizer
        authorizer_fn = self._create_authorizer_lambda(props, stack)

        # Create WebSocket handlers
        connect_fn = self._create_connect_lambda(props, stack)
        disconnect_fn = self._create_disconnect_lambda(props, stack)
        default_fn = self._create_default_lambda(props, stack)

        # Grant DynamoDB permissions
        props.notifications_table.grant_read_write_data(connect_fn)
        props.notifications_table.grant_read_write_data(disconnect_fn)
        props.notifications_table.grant_read_write_data(default_fn)

        # Subscribe-authorizer hooks run on $default and resolve their own
        # resource to decide whether a connection may watch a resource-scoped
        # channel. READ only — a subscribe decision never mutates domain data.
        for table in props.subscribe_authz_read_tables:
            table.grant_read_data(default_fn)
        for table in props.subscribe_authz_projection_tables:
            iam.Grant.add_to_principal(
                grantee=default_fn,
                actions=["dynamodb:GetItem", "dynamodb:BatchGetItem"],
                resource_arns=[table.table_arn],
            )
        for table in props.subscribe_collections_tables:
            iam.Grant.add_to_principal(
                grantee=default_fn, actions=["dynamodb:GetItem"], resource_arns=[table.table_arn]
            )
        if props.subscribe_collections_tables and props.subscribe_collections_key_arns:
            default_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["kms:Decrypt"], resources=props.subscribe_collections_key_arns
                )
            )
        for table in props.subscribe_tenant_config_tables:
            iam.Grant.add_to_principal(
                grantee=default_fn, actions=["dynamodb:GetItem"], resource_arns=[table.table_arn]
            )

        # Create WebSocket API
        prefix = props.resource_prefix
        self._api = apigwv2.WebSocketApi(
            self,
            "Api",
            api_name=f"{prefix}-{props.environment}-notifications-ws",
            connect_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "ConnectIntegration",
                    connect_fn,
                ),
                authorizer=apigwv2_authorizers.WebSocketLambdaAuthorizer(
                    "Authorizer",
                    authorizer_fn,
                    identity_source=["route.request.querystring.token"],
                ),
            ),
            disconnect_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "DisconnectIntegration",
                    disconnect_fn,
                ),
            ),
            default_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "DefaultIntegration",
                    default_fn,
                ),
            ),
        )

        # Create stage
        self._stage = apigwv2.WebSocketStage(
            self,
            "Stage",
            web_socket_api=self._api,
            stage_name=props.environment,
            auto_deploy=True,
        )

        # Access logging (cdk-nag AwsSolutions-APIG1). apigwv2 L2 does not expose
        # access log settings, so configure them on the underlying CfnStage.
        #
        # PRECONDITION, ACCOUNT-LEVEL AND NOT VISIBLE FROM HERE. For a WebSocket API —
        # unlike an HTTP API — API Gateway refuses to create a stage that has logging
        # configured until the account's CloudWatch Logs role ARN is set:
        #
        #   CloudWatch Logs role ARN must be set in account settings to enable logging
        #   (Service: ApiGatewayV2, Status Code: 400)
        #
        # That setting is AWS::ApiGateway::Account, a per-account per-REGION singleton.
        # This app provisions it in exactly one place — `cloud_watch_role=True` on the
        # RestApi in `constructs/edge/rest_api.py`, i.e. inside ApiStack — and cdk.json
        # sets `@aws-cdk/aws-apigateway:disableCloudWatchRole: true`, so that explicit
        # True is the only thing that creates it.
        #
        # The stack that owns this construct therefore MUST depend on ApiStack, and
        # `infra/app.py` declares that edge. It is expressed there rather than here
        # because a construct cannot add a dependency on a stack it does not know about,
        # and it is documented here because this is where the requirement originates:
        # the line below is what makes the account setting load-bearing.
        #
        # Measured on a dev account (us-east-2, 2026-08-28) before that edge existed:
        # NotificationsStack rolled back on this stage while ApiStack had not yet been
        # attempted, and `apigateway get-account` reported no cloudwatchRoleArn. It
        # reproduces only on an account+region where the setting was never written —
        # once written it survives stack deletion, which is why established
        # environments never saw it.
        access_log_group = logs.LogGroup(
            self,
            "AccessLogs",
            log_group_name=f"/aws/apigateway/{prefix}-{props.environment}-notifications-ws-access",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )
        cfn_stage = self._stage.node.default_child
        cfn_stage.access_log_settings = apigwv2.CfnStage.AccessLogSettingsProperty(
            destination_arn=access_log_group.log_group_arn,
            format=(
                '{"requestId":"$context.requestId",'
                '"ip":"$context.identity.sourceIp",'
                '"requestTime":"$context.requestTime",'
                '"routeKey":"$context.routeKey",'
                '"status":"$context.status",'
                '"connectionId":"$context.connectionId"}'
            ),
        )

        # Route-level throttling (WST-3 / best-practice: protect the WS API from
        # abuse without starving connect/disconnect). apigwv2 L2 does not expose
        # per-route throttling, and the L1 ``RouteSettingsProperty`` serialized a
        # camelCase field the CloudFormation Stage handler rejects
        # ("Unrecognized field throttlingBurstLimit"), so set the raw CFN
        # properties directly with the PascalCase keys CloudFormation expects:
        # - a loose default across all routes,
        # - a tighter target on $default (subscribe/heartbeat/ack) — the only
        #   route a connected client can spam, since $connect/$disconnect are
        #   lifecycle-bounded.
        cfn_stage.add_property_override(
            "DefaultRouteSettings",
            {"ThrottlingBurstLimit": 500, "ThrottlingRateLimit": 1000},
        )
        cfn_stage.add_property_override(
            "RouteSettings",
            {"$default": {"ThrottlingBurstLimit": 50, "ThrottlingRateLimit": 100}},
        )

        # Store references
        self._connect_fn = connect_fn
        self._disconnect_fn = disconnect_fn
        self._default_fn = default_fn
        self._environment = props.environment
        self._resource_prefix = props.resource_prefix

        # Create SSM parameters
        self._create_ssm_parameters(props.resource_prefix, props.environment)

    def _get_powertools_layer(self) -> lambda_.ILayerVersion:
        """Get the AWS Powertools managed layer.

        Returns:
            Reference to the Powertools layer for ARM64 architecture.
        """
        layer_arn = Lambda.powertools_layer_arn(Aws.REGION, "arm64")
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            layer_arn,
        )

    def _get_shared_utils_layer(
        self, resource_prefix: str, environment: str
    ) -> lambda_.ILayerVersion:
        """Resolve the shared-utilities Lambda layer from SSM.

        The notification handlers import ``shared_utilities`` (models, helpers)
        at module load, so every WebSocket Lambda must have this layer attached.
        """
        layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            LambdaLayers.SSMPaths.layer_arn(
                resource_prefix, "shared-utilities", "3.13", "arm64", environment
            ),
        )
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "SharedUtilitiesLayer",
            layer_arn,
        )

    def _create_authorizer_lambda(self, props: WebSocketApiProps, stack: Stack) -> lambda_.Function:
        """Create Lambda authorizer for WebSocket connections.

        The authorizer cryptographically verifies the Cognito access token's
        RS256 signature against the pool JWKS — parity with the REST custom
        authorizer, and a hard requirement (an unverified decode lets anyone who
        knows the public pool id + region forge a token for any user/tenant).
        Signature verification needs PyJWT + cryptography, provided by the shared
        ``authorizer-deps`` layer (the same layer the REST authorizer uses).
        """
        from ..compute.authorizer_deps_layer import AuthorizerDepsLayerConstruct

        prefix = props.resource_prefix
        function_name = f"{prefix}-{props.environment}-ws-authorizer"

        deps_layer = AuthorizerDepsLayerConstruct.from_ssm_lookup(
            self,
            "AuthorizerDepsLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
            python_version="3.13",
            architecture="arm64",
        )

        # Create log group explicitly (replaces deprecated log_retention)
        log_group = logs.LogGroup(
            self,
            "AuthorizerLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        return lambda_.Function(
            self,
            "AuthorizerFunction",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="index.handler",
            code=lambda_.Code.from_inline(self._get_authorizer_code()),
            timeout=Duration.seconds(10),
            # cryptography import + JWKS fetch need more than the 128 MB floor.
            memory_size=256,
            layers=[deps_layer],
            environment={
                "COGNITO_USER_POOL_ID": props.cognito_user_pool_id,
                "COGNITO_REGION": stack.region,
            },
            log_group=log_group,
        )

    def _create_connect_lambda(self, props: WebSocketApiProps, _stack: Stack) -> lambda_.Function:
        """Create Lambda for $connect route."""
        prefix = props.resource_prefix
        function_name = f"{prefix}-{props.environment}-ws-connect"

        # Create log group explicitly (replaces deprecated log_retention)
        log_group = logs.LogGroup(
            self,
            "ConnectLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        return lambda_.Function(
            self,
            "ConnectFunction",
            role=shared_function_role(self, "websocket-routes"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="ws.handlers.connect",
            code=lambda_.Code.from_asset(_WEBSOCKET_TRANSPORT_SRC, exclude=_WS_ASSET_EXCLUDE),
            timeout=Duration.seconds(props.lambda_timeout_seconds),
            memory_size=props.lambda_memory_mb,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "NOTIFICATIONS_TABLE_NAME": props.notifications_table.table_name,
                "CONNECTIONS_TABLE": props.notifications_table.table_name,
                "CONNECTION_TTL_HOURS": str(Notifications.CONNECTION_TTL_HOURS),
                "POWERTOOLS_SERVICE_NAME": "ws-connect",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

    def _create_disconnect_lambda(
        self, props: WebSocketApiProps, _stack: Stack
    ) -> lambda_.Function:
        """Create Lambda for $disconnect route."""
        prefix = props.resource_prefix
        function_name = f"{prefix}-{props.environment}-ws-disconnect"

        # Create log group explicitly (replaces deprecated log_retention)
        log_group = logs.LogGroup(
            self,
            "DisconnectLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        return lambda_.Function(
            self,
            "DisconnectFunction",
            role=shared_function_role(self, "websocket-routes"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="ws.handlers.disconnect",
            code=lambda_.Code.from_asset(_WEBSOCKET_TRANSPORT_SRC, exclude=_WS_ASSET_EXCLUDE),
            timeout=Duration.seconds(props.lambda_timeout_seconds),
            memory_size=props.lambda_memory_mb,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "NOTIFICATIONS_TABLE_NAME": props.notifications_table.table_name,
                "CONNECTIONS_TABLE": props.notifications_table.table_name,
                "POWERTOOLS_SERVICE_NAME": "ws-disconnect",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

    def _create_default_lambda(self, props: WebSocketApiProps, _stack: Stack) -> lambda_.Function:
        """Create Lambda for $default route."""
        prefix = props.resource_prefix
        function_name = f"{prefix}-{props.environment}-ws-default"

        # Create log group explicitly (replaces deprecated log_retention)
        log_group = logs.LogGroup(
            self,
            "DefaultLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        return lambda_.Function(
            self,
            "DefaultFunction",
            role=shared_function_role(self, "websocket-routes"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="ws.handlers.default_handler",
            code=lambda_.Code.from_asset(_WEBSOCKET_TRANSPORT_SRC, exclude=_WS_ASSET_EXCLUDE),
            timeout=Duration.seconds(props.lambda_timeout_seconds),
            memory_size=props.lambda_memory_mb,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "NOTIFICATIONS_TABLE_NAME": props.notifications_table.table_name,
                # ChannelRegistry (channel-subscribe/unsubscribe on $default) reads
                # CONNECTIONS_TABLE; subscription rows live in the same table as
                # connections. Without this the subscribe put_item fails with an
                # empty TableName and no subscription is ever recorded.
                "CONNECTIONS_TABLE": props.notifications_table.table_name,
                "POWERTOOLS_SERVICE_NAME": "ws-default",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
                # Per-domain subscribe-authorizer hooks resolve their own resource
                # to authorize resource-scoped channels; they fail closed without
                # their table name.
                **props.default_route_environment,
            },
            log_group=log_group,
        )

    def _get_authorizer_code(self) -> str:
        """Return inline code for the WebSocket $connect authorizer.

        Cryptographically verifies the Cognito access-token RS256 signature
        against the pool JWKS (PyJWT ``PyJWKClient`` from the attached
        ``authorizer-deps`` layer) before trusting any claim — parity with the
        REST custom authorizer. An unverified base64 decode would let anyone who
        knows the public pool id + region forge a token for any user/tenant.
        """
        return '''
import os

import jwt
from jwt import PyJWKClient

COGNITO_USER_POOL_ID = os.environ["COGNITO_USER_POOL_ID"]
COGNITO_REGION = os.environ["COGNITO_REGION"]
ISSUER = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"

# PyJWKClient caches signing keys across warm invocations.
_jwks_client = PyJWKClient(JWKS_URL, cache_keys=True)


def _verify(token):
    """Verify the RS256 signature + standard claims. Raises on any failure."""
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256":
        raise ValueError("unexpected alg")
    if not header.get("kid"):
        raise ValueError("missing kid")
    signing_key = _jwks_client.get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        issuer=ISSUER,
        options={
            "verify_signature": True,
            "verify_exp": True,
            "verify_iss": True,
            "verify_aud": False,
        },
    )
    # Access tokens only, like the REST authorizer. An ID token carries the
    # user's profile attributes; since aud is not checked here, accepting one
    # would let any token from the pool (including another app client's)
    # open a socket.
    if claims.get("token_use") != "access":
        raise ValueError("invalid token_use")
    return claims


def generate_policy(principal_id, effect, method_arn, context=None):
    """Build the execute-api Allow/Deny policy for this connection."""
    arn_parts = method_arn.split(":")
    api_gateway_arn = ":".join(arn_parts[0:5])
    api_parts = arn_parts[5].split("/")
    api_id = api_parts[0]
    stage = api_parts[1] if len(api_parts) > 1 else "*"
    resource = f"{api_gateway_arn}:{api_id}/{stage}/*"
    policy = {
        "principalId": principal_id,
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [{
                "Action": "execute-api:Invoke",
                "Effect": effect,
                "Resource": resource,
            }],
        },
    }
    if context:
        policy["context"] = context
    return policy


def handler(event, context):
    """WebSocket $connect authorizer — fails closed on any error."""
    method_arn = event.get("methodArn", "")
    query_params = event.get("queryStringParameters") or {}
    token = query_params.get("token")
    if not token:
        print("WS authorizer: no token")
        raise Exception("Unauthorized")
    try:
        claims = _verify(token)
    except Exception as e:
        print(f"WS authorizer: verification failed: {type(e).__name__}: {e}")
        raise Exception("Unauthorized")
    user_id = claims.get("sub")
    if not user_id:
        print("WS authorizer: no sub claim")
        raise Exception("Unauthorized")
    # Propagate the VERIFIED tenant claim so channel-subscribe (which fails
    # closed on an empty tenant) scopes subscriptions to the caller's tenant.
    return generate_policy(
        principal_id=user_id,
        effect="Allow",
        method_arn=method_arn,
        context={
            "userId": user_id,
            "email": claims.get("email", ""),
            "tenantId": claims.get("custom:tenant_id", ""),
            # The user's team ids in the active tenant (comma-separated, from the
            # verified access token, like the REST authorizer's custom:teams). The
            # collections subscribe check needs them for team ownership and team shares.
            # Absent from the token, it is "" and the user has no team access.
            "teams": claims.get("custom:teams", ""),
        },
    )
'''

    def _create_ssm_parameters(self, resource_prefix: str, environment: str) -> None:
        """Create SSM parameters for cross-stack references."""
        # WebSocket endpoint URL
        endpoint = f"{self._api.api_endpoint}/{environment}"

        ssm.StringParameter(
            self,
            "WebSocketEndpointParameter",
            parameter_name=Notifications.SSMPaths.websocket_endpoint(resource_prefix, environment),
            string_value=endpoint,
            description="WebSocket API endpoint URL",
        )

        ssm.StringParameter(
            self,
            "WebSocketApiIdParameter",
            parameter_name=Notifications.SSMPaths.websocket_api_id(resource_prefix, environment),
            string_value=self._api.api_id,
            description="WebSocket API ID",
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        _construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> str:
        """Look up the WebSocket endpoint from SSM parameters.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier (unused, for consistency)
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)

        Returns:
            The WebSocket endpoint URL
        """
        return ssm.StringParameter.value_from_lookup(
            scope,
            Notifications.SSMPaths.websocket_endpoint(resource_prefix, environment),
        )

    @property
    def api(self) -> apigwv2.WebSocketApi:
        """Returns the WebSocket API."""
        return self._api

    @property
    def stage(self) -> apigwv2.WebSocketStage:
        """Returns the WebSocket stage."""
        return self._stage

    @property
    def endpoint(self) -> str:
        """Returns the WebSocket endpoint URL."""
        return f"{self._api.api_endpoint}/{self._environment}"

    @property
    def callback_url(self) -> str:
        """Returns the callback URL for @connections API."""
        return f"https://{self._api.api_id}.execute-api.{Stack.of(self).region}.amazonaws.com/{self._environment}"

    @property
    def connect_function(self) -> lambda_.IFunction:
        """Returns the connect Lambda function."""
        return self._connect_fn

    @property
    def disconnect_function(self) -> lambda_.IFunction:
        """Returns the disconnect Lambda function."""
        return self._disconnect_fn

    @property
    def default_function(self) -> lambda_.IFunction:
        """Returns the default Lambda function."""
        return self._default_fn
