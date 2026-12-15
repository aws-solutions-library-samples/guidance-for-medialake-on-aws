"""WebSocket Transport stack — the shared realtime transport (WST-3).

Owns the domain-agnostic realtime WebSocket plane, extracted out of
NotificationsStack:

- the dedicated ``websocket-connections`` DynamoDB table (connections,
  user→connection maps, and channel-subscription reverse-index rows);
- the API Gateway WebSocket API ($connect authorizer + connect/disconnect/
  default routes), bundled from ``backend/src/websocket_transport``;
- the central ``RealtimePublishRequested`` envelope fan-out: an SQS buffer and
  the single fan-out Lambda that delivers each envelope to the connections
  subscribed to its channels.

ANY domain publishes a ``RealtimePublishRequested`` envelope via
``shared_utilities.publish_realtime``; a bus rule buffers it through SQS to the
fan-out Lambda. Notifications and every other live surface are just consumers.

The WebSocket endpoint + api-id SSM parameters are published at the SAME paths
NotificationsStack used (``Notifications.SSMPaths.websocket_endpoint`` /
``websocket_api_id``) so existing consumers (UI, uploads, connectors) need no
change.

**Account-level precondition (load-bearing).** The WS stage enables access
logging, and API Gateway refuses to create a WebSocket stage with logging until
the account's CloudWatch Logs role ARN is set — a per-account per-region
singleton provisioned only by ApiStack. This stack MUST depend on ApiStack
(declared in ``app.py``), exactly as NotificationsStack did before it.
"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import (
    CloudWatch,
    CollectionsService,
    DynamoDB,
    Lambda,
    LambdaLayers,
    ResourceNames,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.core import ManagedQueue, ManagedQueueProps, import_observability
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps
from constructs.edge.websocket_api import WebSocketApi, WebSocketApiProps

_WEBSOCKET_TRANSPORT_SRC = "backend/src/websocket_transport"

#: Env var the collections subscribe hook and the access-revocation worker read the
#: projection table name from.
AUTHZ_PROJECTION_TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"

#: Env var the collections subscribe hook reads the Collections table name from (the
#: fallback for a collection whose projection row has not arrived yet).
COLLECTIONS_TABLE_ENV = CollectionsService.TABLE_ENV_VAR

#: Env var the same two read the tenant config table name from (the tenant-wide grant
#: setting, ``collections.tenant_wide_grants_enabled``).
TENANTS_TABLE_ENV = "TENANTS_TABLE_NAME"

#: Logical queue name (and discovery name) of the access-revocation subscription.
ACCESS_REVOCATION_NAME = "websocket-access-revocation"


@dataclass
class WebsocketTransportStackProps:
    """Properties for WebsocketTransportStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str = ""
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    log_retention: logs.RetentionDays | None = None


class WebsocketTransportStack(Stack):
    """CDK stack for the shared realtime WebSocket transport."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: WebsocketTransportStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )
        self._powertools_layer = self._get_powertools_layer()
        self._shared_utils_layer = self._get_shared_utils_layer()

        # Dedicated connections table (connections + user maps + channel
        # subscription reverse index). Split out of the notifications business
        # table (greenfield, no migration). TypeIndex mirrors the old table so
        # no consumer query shape changes; TTL on ``ttl`` reaps stale rows.
        self._connections_table = self._create_connections_table()

        user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment)
        )

        # Subscribe-authorizer hooks resolve their own resource on $default:
        # collections (collections:collection:{id}) from Auth's projection (below), and
        # comments (comments:asset:{id}).
        default_route_environment: dict[str, str] = {}

        # Auth's projection of collection access facts, read for the subscribe check. Same
        # deterministic-name import ApiStack's other tables use (ApiStack is a dependency
        # of this stack), so a deployment without Collections still deploys.
        projection_table_name = ResourceNames.table_name(
            DynamoDB.AUTHZ_PROJECTION_TABLE, props.environment, props.resource_prefix
        )
        projection_table = dynamodb.Table.from_table_name(
            self, "AuthzProjectionTableForSubscribeAuthz", projection_table_name
        )
        # The collections hook (and the access-revocation worker below) read the rows by
        # this name. Without it the hook fails closed and no collection channel subscribes.
        default_route_environment[AUTHZ_PROJECTION_TABLE_ENV] = projection_table_name

        # The Collections table, read for one thing: the collection's own row when the
        # projection has none yet (created a moment ago). Same deterministic name the other
        # stacks use. The hook reads the name from this env var; without it a missing
        # projection row simply denies.
        collections_table_name = ResourceNames.table_name(
            CollectionsService.COLLECTIONS_TABLE, props.environment, props.resource_prefix
        )
        collections_table = dynamodb.Table.from_table_name(
            self, "CollectionsTableForSubscribeAuthz", collections_table_name
        )
        default_route_environment[COLLECTIONS_TABLE_ENV] = collections_table_name
        # The table is encrypted with the core key, and DynamoDB decrypts with the caller's
        # credentials.
        core_kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
        )

        # The tenant config row holds the tenant setting a tenant-wide grant depends on
        # (``collections.tenant_wide_grants_enabled``). Imported by its deterministic name,
        # read with ``GetItem`` only; without it the hook treats the setting as off.
        tenants_table_name = ResourceNames.table_name(
            "config", props.environment, props.resource_prefix
        )
        tenants_table = dynamodb.Table.from_table_name(
            self, "TenantConfigTableForSubscribeAuthz", tenants_table_name
        )
        default_route_environment[TENANTS_TABLE_ENV] = tenants_table_name

        # The WebSocket API (bundled from the websocket_transport package).
        self._websocket_api = WebSocketApi(
            self,
            "WebSocketApi",
            WebSocketApiProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                notifications_table=self._connections_table,
                cognito_user_pool_id=user_pool_id,
                log_retention=self._log_retention,
                default_route_environment=default_route_environment,
                subscribe_authz_projection_tables=[projection_table],
                subscribe_collections_tables=[collections_table],
                subscribe_collections_key_arns=[core_kms_key_arn],
                subscribe_tenant_config_tables=[tenants_table],
            ),
        )

        # Central envelope fan-out: EventBridge rule → SQS buffer → fan-out Lambda.
        self._create_realtime_fanout(props)

        # Drop a collection subscription when an access change takes the subscriber's
        # level below viewer.
        self._create_access_revocation(
            props, projection_table, projection_table_name, tenants_table, tenants_table_name
        )

        self._create_outputs()

    # ------------------------------------------------------------------ layers
    def _get_powertools_layer(self) -> lambda_.ILayerVersion:
        from aws_cdk import Aws

        return lambda_.LayerVersion.from_layer_version_arn(
            self, "PowertoolsLayer", Lambda.powertools_layer_arn(Aws.REGION, "arm64")
        )

    def _get_shared_utils_layer(self) -> lambda_.ILayerVersion:
        layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            LambdaLayers.SSMPaths.layer_arn(
                self._props.resource_prefix,
                "shared-utilities",
                "3.13",
                "arm64",
                self._props.environment,
            ),
        )
        return lambda_.LayerVersion.from_layer_version_arn(self, "SharedUtilitiesLayer", layer_arn)

    # ------------------------------------------------------------------- table
    def _create_connections_table(self) -> dynamodb.ITable:
        table_construct = DynamoDBTable(
            self,
            "WebsocketConnectionsTable",
            props=DynamoDBTableProps(
                table_name="websocket-connections",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/websocket-transport"
                ),
            ),
        )
        return table_construct.table

    # ----------------------------------------------------------------- fan-out
    def _create_realtime_fanout(self, props: WebsocketTransportStackProps) -> None:
        observability = import_observability(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        self._realtime_fanout_mq = ManagedQueue(
            self,
            "RealtimeFanout",
            ManagedQueueProps(
                name="realtime-fanout",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="websocket_transport",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(60),
                # Realtime frames are worthless stale — expire rather than pile up.
                retention_period=Duration.minutes(10),
            ),
        )
        self._realtime_fanout_queue = self._realtime_fanout_mq.queue
        self._realtime_fanout_lambda = self._create_realtime_fanout_lambda()
        self._realtime_fanout_lambda.add_event_source(
            lambda_events.SqsEventSource(
                self._realtime_fanout_queue,
                # Latency over throughput: this hop sits between a published
                # frame and the user seeing it. With a batching window (which a
                # batch size above 10 requires) pickup from an idle queue took
                # up to 20 s on a test deployment (median 4 s); with none it took under
                # 0.5 s. Coalescing still applies within each batch of 10.
                batch_size=10,
                # The handler names each record whose delivery failed (a failed
                # subscription lookup or a non-gone send error) in
                # batchItemFailures; this flag makes Lambda honour it, so only
                # those records are redelivered.
                report_batch_item_failures=True,
            )
        )

        bus = events.EventBus.from_event_bus_name(self, "CentralBus", props.event_bus_name)
        app_bus_rule(
            self,
            "RealtimeFanoutRule",
            event_bus=bus,
            # Any first-party source may publish it. The source prefix only rules out
            # AWS service events, which never carry this type, so the consumer can
            # move to EventsV2 (an absent source would match satellite aws.* too).
            event_pattern=events.EventPattern(
                source=events.Match.prefix("media-lake."),
                detail_type=["RealtimePublishRequested"],
            ),
            targets=[AppBusTarget.queue(self._realtime_fanout_queue)],
        )

    def _create_realtime_fanout_lambda(self) -> lambda_.Function:
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-realtime-fanout"
        log_group = logs.LogGroup(
            self,
            "RealtimeFanoutLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )
        fn = lambda_.Function(
            self,
            "RealtimeFanoutFunction",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="ws.fanout_handler.handler",
            code=lambda_.Code.from_asset(
                _WEBSOCKET_TRANSPORT_SRC,
                exclude=[
                    "**/__pycache__",
                    "**/*.pyc",
                    "**/tests/**",
                    "**/.venv/**",
                    ".venv/**",
                    "**/.pytest_cache/**",
                    "uv.lock",
                ],
            ),
            timeout=Duration.seconds(60),
            memory_size=Lambda.Memory.API_LIGHT,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "CONNECTIONS_TABLE": self._connections_table.table_name,
                "WEBSOCKET_ENDPOINT": self._websocket_api.endpoint,
                "POWERTOOLS_SERVICE_NAME": "realtime-fanout",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/WebsocketTransport",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )
        # Read channel↔connection subscriptions to resolve fan-out targets, and
        # write to clean up stale connections.
        self._connections_table.grant_read_write_data(fn)
        # Post realtime frames to live WebSocket connections.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:ManageConnections"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    f"{self._websocket_api.api.api_id}/{self._props.environment}/POST/@connections/*"
                ],
            )
        )
        return fn

    # ------------------------------------------------------- access revocation
    def _create_access_revocation(
        self,
        props: WebsocketTransportStackProps,
        projection_table: dynamodb.ITable,
        projection_table_name: str,
        tenants_table: dynamodb.ITable,
        tenants_table_name: str,
    ) -> None:
        """``CollectionAccessChanged`` → queue (DLQ + alarms) → the subscription-drop worker.

        The worker finds the connections subscribed to the changed collection's channel and
        removes the subscription of each whose user can no longer read it. It reads the
        connection rows and subscription index (and deletes subscription rows), and reads
        the projection for the collection's ancestors: ``GetItem`` and ``BatchGetItem``
        only, no write. It publishes nothing and calls no WebSocket API; the client simply
        stops receiving.
        """
        prefix, environment = props.resource_prefix, props.environment
        function_name = f"{prefix}-{environment}-{ACCESS_REVOCATION_NAME}"
        log_group = logs.LogGroup(
            self,
            "AccessRevocationLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=props.removal_policy,
        )
        fn = lambda_.Function(
            self,
            "AccessRevocationFunction",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="ws.access_revocation.handler",
            code=lambda_.Code.from_asset(
                _WEBSOCKET_TRANSPORT_SRC,
                exclude=[
                    "**/__pycache__",
                    "**/*.pyc",
                    "**/tests/**",
                    "**/.venv/**",
                    ".venv/**",
                    "**/.pytest_cache/**",
                    "uv.lock",
                ],
            ),
            timeout=Duration.seconds(60),
            memory_size=Lambda.Memory.API_LIGHT,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "CONNECTIONS_TABLE": self._connections_table.table_name,
                AUTHZ_PROJECTION_TABLE_ENV: projection_table_name,
                TENANTS_TABLE_ENV: tenants_table_name,
                "POWERTOOLS_SERVICE_NAME": ACCESS_REVOCATION_NAME,
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/WebsocketTransport",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )
        # Subscriptions: list who is on a channel, read each connection, delete rows.
        self._connections_table.grant_read_write_data(fn)
        # The table ARN alone (``Table.grant`` would add ``/index/*``, which is never read).
        iam.Grant.add_to_principal(
            grantee=fn,
            actions=["dynamodb:GetItem", "dynamodb:BatchGetItem"],
            resource_arns=[projection_table.table_arn],
        )
        # The tenant-wide grant setting, so it keeps a subscription the subscribe check allowed.
        iam.Grant.add_to_principal(
            grantee=fn, actions=["dynamodb:GetItem"], resource_arns=[tenants_table.table_arn]
        )

        subscription = BufferedSubscription(
            self,
            "AccessRevocationSubscription",
            BufferedSubscriptionProps(
                name=ACCESS_REVOCATION_NAME,
                environment=environment,
                resource_prefix=prefix,
                domain="websocket_transport",
                event_bus=events.EventBus.from_event_bus_name(
                    self, "AccessEventBus", props.event_bus_name
                ),
                event_pattern=events.EventPattern(
                    source=[CollectionsService.EVENT_SOURCE],
                    detail_type=[CollectionsService.EventTypes.COLLECTION_ACCESS_CHANGED],
                ),
                function=fn,
                observability=import_observability(
                    self,
                    resource_prefix=prefix,
                    environment=environment,
                    construct_id="AccessRevocationObservability",
                ),
                # A burst of grant changes must not turn into unbounded table reads.
                max_concurrency=5,
            ),
        )
        self._access_revocation_queue = subscription.queue
        self._access_revocation_lambda = fn

    # ----------------------------------------------------------------- outputs
    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "WebSocketEndpoint",
            value=self._websocket_api.endpoint,
            description="WebSocket API endpoint URL",
        )
        CfnOutput(
            self,
            "ConnectionsTableName",
            value=self._connections_table.table_name,
            description="WebSocket connections table name",
        )

    # --------------------------------------------------------------- accessors
    @property
    def websocket_api(self) -> WebSocketApi:
        return self._websocket_api

    @property
    def connections_table(self) -> dynamodb.ITable:
        return self._connections_table
