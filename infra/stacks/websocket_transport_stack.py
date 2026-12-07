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
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import (
    CloudWatch,
    CollectionsService,
    Lambda,
    LambdaLayers,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.core import ManagedQueue, ManagedQueueProps, import_observability
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps
from constructs.edge.websocket_api import WebSocketApi, WebSocketApiProps

_WEBSOCKET_TRANSPORT_SRC = "backend/src/websocket_transport"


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
        # collections (collections:collection:{id}) and comments (comments:asset:{id}).
        #
        # OPTIONAL wiring: the collections authz table is looked up at SYNTH time
        # so a deployment where the collections domain is absent (its SSM table
        # params were never written) still deploys the realtime transport rather
        # than hard-failing on an unresolvable ``{{resolve:ssm:...}}`` reference.
        # When absent, the collections subscribe hook fails closed at runtime
        # (COLLECTIONS_TABLE_NAME unset) — the documented behavior — and no other
        # channel/domain is affected.
        default_route_environment: dict[str, str] = {}
        subscribe_authz_read_tables: list[dynamodb.ITable] = []
        collections_table_name = self._optional_ssm_lookup(
            CollectionsService.SSMPaths.table_name(props.resource_prefix, props.environment)
        )
        collections_table_arn = self._optional_ssm_lookup(
            CollectionsService.SSMPaths.table_arn(props.resource_prefix, props.environment)
        )
        if collections_table_name and collections_table_arn:
            collections_table = dynamodb.Table.from_table_attributes(
                self,
                "CollectionsTableForSubscribeAuthz",
                table_arn=collections_table_arn,
                encryption_key=kms.Key.from_key_arn(
                    self,
                    "CollectionsTableKmsKey",
                    ssm.StringParameter.value_for_string_parameter(
                        self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
                    ),
                ),
            )
            default_route_environment[CollectionsService.TABLE_ENV_VAR] = collections_table_name
            subscribe_authz_read_tables.append(collections_table)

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
                subscribe_authz_read_tables=subscribe_authz_read_tables,
            ),
        )

        # Central envelope fan-out: EventBridge rule → SQS buffer → fan-out Lambda.
        self._create_realtime_fanout(props)

        self._create_outputs()

    # --------------------------------------------------------------- ssm helper
    def _optional_ssm_lookup(self, name: str) -> str | None:
        """Return an SSM parameter value at SYNTH time, or None if it is absent.

        Uses a direct SSM read with the synth-time credentials so a parameter
        that does not exist (e.g. an optional cross-domain table in an
        environment where that domain was never deployed) degrades gracefully
        instead of producing an unresolvable ``{{resolve:ssm:...}}`` reference
        that fails the whole stack at deploy time.
        """
        try:
            import os

            import boto3
            from aws_cdk import Token

            # Read from the region THIS stack deploys to. The CLI region is only a
            # fallback for an env-agnostic stack (unit tests): once environments
            # span regions, the CLI region names some other environment's parameters.
            region = (
                (None if Token.is_unresolved(self.region) else self.region)
                or os.environ.get("CDK_DEFAULT_REGION")
                or os.environ.get("AWS_REGION")
            )
            if not region:
                return None
            return (
                boto3.client("ssm", region_name=region)
                .get_parameter(Name=name)
                .get("Parameter", {})
                .get("Value")
            )
        except Exception:  # noqa: BLE001 — absent/unreadable param → optional wiring skipped
            return None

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
