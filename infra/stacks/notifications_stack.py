"""Notifications stack for real-time notification delivery.

Creates the complete notification infrastructure:
- DynamoDB table for notifications and WebSocket connections
- WebSocket API for real-time push
- EventBridge event bus for notification routing
- Router Lambda to process notification events
- Delivery Lambda to push to WebSocket clients
- Scheduled test notification generator

"""

from dataclasses import dataclass
from typing import Any

from aws_cdk import Aws, CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import (
    CloudWatch,
    Lambda,
    LambdaLayers,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.compute.shared_function_role import shared_function_role
from constructs.core import import_observability
from constructs.core.private_access import private_api_vpc_kwargs
from constructs.data.buffered_subscription import (
    BufferedSubscription,
    BufferedSubscriptionProps,
)
from constructs.data.event_bus import (
    NotificationEventBus,
    NotificationEventBusProps,
)
from constructs.data.eventsv2 import event_bus_env


@dataclass
class NotificationsStackProps:
    """Properties for NotificationsStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        event_bus_name: Central Media Lake EventBridge bus name (e.g.,
            ``<prefix>-dev-events``). The notifications domain attaches its
            router rule and the pipeline-bridge rule directly to this
            bus — there is no longer a dedicated notifications bus.
        removal_policy: Removal policy for resources
        log_retention: CloudWatch log retention period (default: from CloudWatch.DEFAULT_RETENTION_DAYS)
    """

    environment: str
    resource_prefix: str
    event_bus_name: str = ""
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    log_retention: logs.RetentionDays | None = None


class NotificationsStack(Stack):
    """CDK Stack for real-time notification infrastructure.

    This stack creates the complete notification system for pushing
    real-time notifications to connected WebSocket clients.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NotificationsStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Get Powertools layer for notification lambdas
        self._powertools_layer = self._get_powertools_layer()

        # Shared-utilities layer — the delivery/router/pipeline-bridge handlers
        # import `shared_utilities` at module load; without it they crash at
        # cold start (Runtime.ImportModuleError: No module named 'shared_utilities').
        self._shared_utils_layer = self._get_shared_utils_layer()

        # NOTE: domain-notifications layer is deferred — only contains domain/events.py,
        # minimal benefit. Handlers at domain root include domain/ in their ZIP directly.
        # Re-enable after running: bash layers/scripts/build-all.sh dev --parallel --wait

        # Create DynamoDB table for notifications and connections
        self._table = self._create_notifications_table()

        # The realtime WebSocket transport (WS API, connections table, envelope
        # fan-out) now lives in WebsocketTransportStack. Notifications is a
        # CONSUMER: the router Lambda publishes a RealtimePublishRequested
        # envelope on the ``notifications:user:{id}`` channel and the
        # transport fan-out delivers it — so this stack no longer needs the WS
        # endpoint or the connections table at all.

        # Create EventBridge event bus
        self._event_bus = NotificationEventBus(
            self,
            "EventBus",
            NotificationEventBusProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
            ),
        )
        # Publisher env for the bridges (built here, not by LambdaFactory): the
        # classic bus name plus, where EventsV2 exists, its ARN.
        self._bus_env = event_bus_env(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            event_bus_name=self._event_bus.event_bus_name,
        )
        # Alarm topic + DLQ escalator, resolved once and shared by every queue.
        self._observability = import_observability(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )

        # Create the pipeline → notifications bridge and attach its rule
        # to the central bus. The bridge listens for pipeline lifecycle
        # events and re-publishes ``NotificationRequested`` events that
        # the router rule (above) then delivers.
        self._pipeline_bridge_lambda = self._create_pipeline_bridge_lambda()
        self._subscribe(
            "PipelineBridgeSubscription",
            name="notification-pipeline-bridge",
            function=self._pipeline_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=[
                    "PipelineCreated",
                    "PipelineDeployed",
                    "PipelineDeploymentFailed",
                    # A refused automated start (schedule, connector): the owner is
                    # told, since no execution exists to show it.
                    "TriggerRejected",
                ],
            ),
        )

        # Create the execution → initiator-notification bridge and attach its
        # rule. Terminal execution events carry the launching user
        # (``initiator_user_id``); this bridge notifies that user's bell when a
        # workflow they launched finishes (agent-launched-workflow golden path).
        # Distinct from the realtime consumer below (live UI) and the pipeline
        # bridge above (authoring lifecycle → subscribers).
        self._agent_execution_bridge_lambda = self._create_agent_execution_bridge_lambda()
        self._subscribe(
            "AgentExecutionBridgeSubscription",
            name="notification-agent-execution-bridge",
            function=self._agent_execution_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=[
                    "ExecutionCompleted",
                    "ExecutionFailed",
                ],
            ),
        )
        # WF-04 path B: the same bridge Lambda also turns Agent Fabric
        # ``AgentInterruptOpened`` events (source ``media-lake.agents``) into
        # approver notifications. A separate rule is required because a single
        # EventPattern cannot express "(media-lake.pipelines AND
        # Execution*) OR (media-lake.agents AND AgentInterruptOpened)" without
        # cross-matching the two sources against each other's detail-types. Like
        # every notification consumer it is buffered: a bell that fails to land is
        # retried and, if it keeps failing, waits in a replayable DLQ.
        self._subscribe(
            "AgentInterruptBridgeSubscription",
            name="notification-agent-interrupt-bridge",
            function=self._agent_execution_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.agents"],
                detail_type=["AgentInterruptOpened"],
            ),
        )

        # Create the downloads → owner-notification bridge and attach its rule.
        # Asset download jobs (restore started, ready, failed) notify the user who
        # asked for the download — and only them — with a link to the job on /me,
        # which stays there after the notification is dismissed.
        self._downloads_bridge_lambda = self._create_downloads_bridge_lambda()
        self._subscribe(
            "DownloadsBridgeSubscription",
            name="notification-downloads-bridge",
            function=self._downloads_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=[
                    "DownloadRestoreStarted",
                    "DownloadReady",
                    "DownloadFailed",
                    # Storage tiering:
                    # the requester hears that a retrieval is readable, a placement
                    # landed or failed, and the counts of a finished bulk.
                    "ArchiveRetrievalCompleted",
                    "StorageTierChanged",
                    "StorageTierRequestFailed",
                    "StorageTierBulkCompleted",
                ],
            ),
        )

        # Create the Models → alias-owner bridge and attach its rule. A catalog sync that leaves an alias unable to run the prompts and
        # nodes following it names the owners on the event; each gets a bell.
        self._models_bridge_lambda = self._create_models_bridge_lambda()
        self._subscribe(
            "ModelsBridgeSubscription",
            name="notification-models-bridge",
            function=self._models_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["AliasFitChanged"],
            ),
        )

        # Create the review → notifications bridge and attach its rule.
        # Listens for Review Service lifecycle events (media-lake.reviews) and
        # re-publishes ``NotificationRequested`` events the router delivers
        # (assignment, decision outcomes, changes-requested, SLA breach,
        # resubmission, @mentions).
        self._reviews_bridge_lambda = self._create_reviews_bridge_lambda()
        self._subscribe(
            "ReviewsBridgeSubscription",
            name="notification-reviews-bridge",
            function=self._reviews_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.reviews"],
                detail_type=[
                    "ReviewAssigned",
                    "ReviewQueued",
                    "ReviewDecisionSubmitted",
                    "ReviewChangesRequested",
                    "ReviewSlaBreached",
                    "ReviewResubmitted",
                    "CommentCreated",
                ],
            ),
        )

        # Create the entity-view → superseded-author bridge and attach its rule.
        # Re-adopting an upstream template release replaces a tenant's
        # own published view, and the person whose work was replaced should hear it
        # from the product. ``superseded_author`` rides the event ONLY on a real
        # supersede and is omitted entirely for SYSTEM-partition (hydration /
        # shipped-seed) publishes, so the producer owns the suppression and this
        # rule stays a plain detail-type filter.
        self._entity_views_bridge_lambda = self._create_entity_views_bridge_lambda()
        self._subscribe(
            "EntityViewsBridgeSubscription",
            name="notification-entity-views-bridge",
            function=self._entity_views_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=[
                    "EntityViewPublished",
                    "EntityViewRolledBack",
                ],
            ),
        )

        # Create the integration-authorization → tenant-administrator bridge and
        # attach its rule. An OAuth integration whose sign-in was lost leaves the
        # connectors that use it to stop working; the connectors worker publishes
        # ``IntegrationReconnectRequired`` once per loss (carrying those connectors),
        # and the bridge tells each tenant administrator, with a link to reconnect.
        self._integration_authorization_bridge_lambda = (
            self._create_integration_authorization_bridge_lambda()
        )
        self._subscribe(
            "IntegrationAuthorizationBridgeSubscription",
            name="notification-integration-authorization-bridge",
            function=self._integration_authorization_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                detail_type=["IntegrationReconnectRequired"],
            ),
        )

        # Create the comment → mention-notification bridge and attach its rule.
        # It listens for ``CommentCreated`` from the shared comment engine
        # (asset comments now, entity comments later) and mints a
        # ``comment_mention`` bell for each mentioned user; the router honors
        # each recipient's preferences. Async so it never blocks the comment
        # write (asset-comments contract).
        self._comment_mention_bridge_lambda = self._create_comment_mention_bridge_lambda()
        self._subscribe(
            "CommentMentionBridgeSubscription",
            name="notification-comment-mention-bridge",
            function=self._comment_mention_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.comments"],
                detail_type=["CommentCreated"],
            ),
        )

        # Create the collection grant → grantee-notification bridge and attach its
        # rule. ``CollectionGranted`` names the single grantee (user or team) and the
        # collection, so no call back to Collections is needed; a team grantee is
        # expanded to its members (capped at 200). Revocations are deliberately not
        # matched. Buffered like every consumer: failures retry, then wait in the DLQ.
        self._collection_grants_bridge_lambda = self._create_collection_grants_bridge_lambda()
        self._subscribe(
            "CollectionGrantsBridgeSubscription",
            name="notification-collection-grants-bridge",
            function=self._collection_grants_bridge_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.collections"],
                detail_type=["CollectionGranted"],
            ),
        )

        # Tenant erasure: deletes a deleted tenant's notification rows and acknowledges
        # with TenantDataErased (domain notifications) for audit's erasure verification.
        self._tenant_erasure_lambda = self._create_tenant_erasure_lambda()
        self._tenant_erasure_subscription = self._subscribe(
            "TenantErasureSubscription",
            name="notification-tenant-erasure",
            function=self._tenant_erasure_lambda,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            max_concurrency=2,
        )
        # A long erasure continues itself: it queues the same event again when the
        # invocation runs short of time (its position is saved in the table).
        self._tenant_erasure_lambda.add_environment(
            "ERASURE_QUEUE_URL", self._tenant_erasure_subscription.queue.queue_url
        )
        self._tenant_erasure_subscription.queue.grant_send_messages(self._tenant_erasure_lambda)

        # dashboard-realtime, and the generic RealtimePublishRequested fan-out)
        # moved to WebsocketTransportStack. Per-domain realtime is now
        # published by the owning domain via shared_utilities.publish_realtime:
        # pipelines' execution_realtime_publisher worker and the dashboard route
        # emit envelopes the transport fan-out delivers. Notifications' own
        # per-user realtime push is published by the router Lambda on the
        # ``notifications:user:{id}`` channel.

        # Create outputs
        self._create_outputs()

    def _subscribe(
        self,
        construct_id: str,
        *,
        name: str,
        function: lambda_.Function,
        event_pattern: events.EventPattern,
        max_concurrency: int | None = None,
    ) -> BufferedSubscription:
        """Attach ``function`` to the central bus through a managed queue.

        Durable Event Handoff, reference implementation: EventBridge rule →
        ``ManagedQueue`` (encrypted, alarmed, escalated DLQ) → Lambda with
        partial-batch reporting. Every notification consumer goes through here
        so none can be wired as a bare Lambda target again.
        """
        return BufferedSubscription(
            self,
            construct_id,
            BufferedSubscriptionProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="notifications",
                event_bus=self._event_bus.event_bus,
                event_pattern=event_pattern,
                function=function,
                observability=self._observability,
                max_concurrency=max_concurrency,
            ),
        )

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

    def _get_shared_utils_layer(self) -> lambda_.ILayerVersion:
        """Resolve the shared-utilities Lambda layer from SSM.

        The notification handlers import ``shared_utilities`` at module load,
        so the delivery/router/pipeline-bridge Lambdas must have it attached.
        """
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
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "SharedUtilitiesLayer",
            layer_arn,
        )

    def _create_notifications_table(self) -> dynamodb.ITable:
        """Create DynamoDB table for notifications and WebSocket connections."""
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            GSIConfig,
        )

        table_construct = DynamoDBTable(
            self,
            "NotificationsTable",
            props=DynamoDBTableProps(
                table_name="notifications",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="TypeIndex",
                        partition_key_name="GSI1PK",
                        sort_key_name="GSI1SK",
                    ),
                ],
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/notifications",
            ),
        )
        return table_construct.table

    def _create_tenant_erasure_lambda(self) -> lambda_.Function:
        """Create the tenant-erasure worker Lambda.

        Reads the notifications table by key prefix, a page at a time, and deletes the
        rows of one deleted tenant (``backend/src/notifications/tenant_erasure_handler.py``).
        It has its own role: it is the only function here that scans the table and the
        only one that may delete from it, which the bridges' shared role must not gain.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-tenant-erasure"

        log_group = logs.LogGroup(
            self,
            "TenantErasureLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "TenantErasureFunction",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="tenant_erasure_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
            timeout=Duration.minutes(5),
            memory_size=Lambda.Memory.API_LIGHT,
            layers=[self._powertools_layer, self._shared_utils_layer],
            tracing=lambda_.Tracing.ACTIVE,
            environment={
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-tenant-erasure",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Scan (the tenant-prefix sweep), BatchWriteItem/DeleteItem (the erasure) and
        # PutItem/GetItem (the checkpoint row).
        self._table.grant_read_write_data(fn)
        # The ack. publish_event swallows an AccessDenied, so the grant is pinned by a
        # stack test.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )
        return fn

    def _private_api_vpc(self, permission_class: str) -> dict[str, Any]:
        """VPC arguments for a bridge that calls the shared API, when that API is private.

        ``permission_class`` names the bridge's shared role, which then also gets the
        network-interface policy: CDK adds it only to roles it creates.
        """
        return private_api_vpc_kwargs(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            role=shared_function_role(self, permission_class),
        )

    def _create_pipeline_bridge_lambda(self) -> lambda_.Function:
        """Create the pipeline → notifications bridge Lambda.

        Translates ``media-lake.pipelines`` lifecycle events into
        ``NotificationRequested`` events on the same central bus.
        Reuses the notifications-domain code base (subscription
        repository, models, channel router) so the bridge ships with
        the rest of the notifications service.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-pipeline-bridge"

        log_group = logs.LogGroup(
            self,
            "PipelineBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "PipelineBridgeFunction",
            # Same class as the other five bridges. ``notification-delivery`` was
            # the router's and ack worker's role; with both gone, keeping this one
            # function on it would be a role with a misleading name.
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="pipeline_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-pipeline-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Reads subscriptions and preferences, writes the recipient's inbox: the
        # bridge delivers in process now (no NotificationRequested hop).
        self._table.grant_read_write_data(fn)

        # The realtime toast still travels the bus (RealtimePublishRequested →
        # websocket transport).
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        return fn

    def _create_reviews_bridge_lambda(self) -> lambda_.Function:
        """Create the review → notifications bridge Lambda.

        Translates ``media-lake.reviews`` lifecycle events into
        ``NotificationRequested`` events on the same central bus. Recipients
        ride on the events themselves (assignees / requester / mentions) —
        no cross-domain table reads.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-reviews-bridge"

        log_group = logs.LogGroup(
            self,
            "ReviewsBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "ReviewsBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="reviews_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-reviews-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        return fn

    def _create_entity_views_bridge_lambda(self) -> lambda_.Function:
        """Create the entity-view → superseded-author bridge Lambda.

        Translates ``media-lake.entities`` view-lifecycle events into
        ``NotificationRequested`` events on the same central bus. The recipient
        rides on the event (``detail.superseded_author``), so there is no
        cross-domain table read and no second copy of the "was this an installer
        publish?" rule — the entities domain omits that field for SYSTEM-partition
        writes, which is the suppression.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-entity-views-bridge"

        log_group = logs.LogGroup(
            self,
            "EntityViewsBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "EntityViewsBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="entity_views_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-entity-views-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        return fn

    def _create_integration_authorization_bridge_lambda(self) -> lambda_.Function:
        """Create the integration-authorization → tenant-administrator bridge Lambda.

        Translates ``media-lake.connectors`` ``IntegrationReconnectRequired`` events
        into one notification per tenant administrator. The connectors ride on the
        event; the administrators are read from the Permissions service
        (``GET /permissions/tenant-admins``, SigV4, as ``NotificationsService``)
        rather than from the Users, Permissions and Teams tables, which this domain
        does not own.
        """
        prefix = self._props.resource_prefix
        function_name = (
            f"{prefix}-{self._props.environment}-notification-integration-authorization-bridge"
        )

        # The shared REST API endpoint, kept VERBATIM (stage suffix included): the
        # directory client appends a bare path (see the comment-mention bridge).
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(prefix, self._props.environment),
        )

        log_group = logs.LogGroup(
            self,
            "IntegrationAuthorizationBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "IntegrationAuthorizationBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="integration_authorization_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                # The administrator lookup calls GET /permissions/tenant-admins over SigV4.
                "PLATFORM_API_BASE_URL": api_gateway_endpoint,
                "POWERTOOLS_SERVICE_NAME": "notification-integration-authorization-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
            **self._private_api_vpc("notification-bridges"),
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        # Reachability for the administrator lookup; the authorizer then narrows the
        # caller to the SERVICE#notifications-service ceiling (permissions:list).
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/permissions/tenant-admins"
                ],
            )
        )

        return fn

    def _create_comment_mention_bridge_lambda(self) -> lambda_.Function:
        """Create the comment → mention-notification bridge Lambda.

        Translates ``media-lake.comments`` ``CommentCreated`` events into
        ``NotificationRequested`` events on the same central bus — one
        ``comment_mention`` bell per mentioned user (except the author). The
        recipients ride on the event (``detail.mentions``), so there is no
        cross-domain table read; the router honors each recipient's preferences.
        Subject-agnostic: asset comments now, entity comments later use the same
        bridge (the deep-link is derived from ``subject_type``).
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-comment-mention-bridge"

        # The shared REST API endpoint, resolved from SSM inside this stack (the
        # pattern collections/entities use) rather than threaded through props —
        # NotificationsStack takes no API dependency otherwise.
        #
        # The bridge needs it to expand a TEAM grantee into its members over
        # SigV4 (GET /teams/{id}/members). Without it the directory client
        # short-circuits, team mentions resolve to zero recipients, and the
        # mention is silently skipped — observed live on a test deployment. USER
        # mentions never needed it: their recipients ride on the event.
        #
        # Kept VERBATIM (stage suffix included): the directory client appends a
        # bare path, so stripping the stage would resolve every internal call to
        # an unmatched route and API Gateway answers 403 before the authorizer runs.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(prefix, self._props.environment),
        )

        log_group = logs.LogGroup(
            self,
            "CommentMentionBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "CommentMentionBridgeFunction",
            role=shared_function_role(self, "notification-team-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="comment_mention_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                # The bridge delivers in process (delivery.deliver reads preferences and
                # writes the inbox), so it needs the table like the other bridges.
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                # Team-mention expansion calls GET /teams/{id}/members over SigV4.
                "PLATFORM_API_BASE_URL": api_gateway_endpoint,
                "POWERTOOLS_SERVICE_NAME": "notification-comment-mention-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
            **self._private_api_vpc("notification-team-bridges"),
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        # Call the shared REST API to expand a TEAM grantee into its members
        # (GET /teams/{id}/members, SigV4). Scoped to this account's APIs; the
        # authorizer then narrows authority to the SERVICE#notifications-service
        # ceiling (teams.members:list), so this grant conveys reachability only.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/teams/*"],
            )
        )

        return fn

    def _create_collection_grants_bridge_lambda(self) -> lambda_.Function:
        """Create the collection grant → grantee-notification bridge Lambda.

        Translates ``media-lake.collections`` ``CollectionGranted`` events into
        ``collection_granted`` notifications for the single grantee on the event
        (a user, or the members of a team). Like the comment-mention bridge it
        expands a team over SigV4 (``GET /teams/{id}/members``), so the two share
        the ``notification-team-bridges`` execution role rather than minting one each.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-collection-grants-bridge"

        # Team expansion needs the shared REST API endpoint, kept VERBATIM (stage
        # suffix included): the directory client appends a bare path. Without it a
        # team grant resolves to zero recipients. A user grantee never needs it.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(prefix, self._props.environment),
        )

        log_group = logs.LogGroup(
            self,
            "CollectionGrantsBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "CollectionGrantsBridgeFunction",
            role=shared_function_role(self, "notification-team-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="collection_grants_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                # The bridge delivers in process (delivery.deliver reads preferences and
                # writes the inbox), so it needs the table like the other bridges.
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                # Team expansion calls GET /teams/{id}/members over SigV4.
                "PLATFORM_API_BASE_URL": api_gateway_endpoint,
                "POWERTOOLS_SERVICE_NAME": "notification-collection-grants-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
            **self._private_api_vpc("notification-team-bridges"),
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        # Call the shared REST API to expand a TEAM grantee into its members
        # (GET /teams/{id}/members, SigV4). Scoped to this account's APIs; the
        # authorizer then narrows authority to the SERVICE#notifications-service
        # ceiling (teams.members:list), so this grant conveys reachability only.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/teams/*"],
            )
        )

        return fn

    def _create_agent_execution_bridge_lambda(self) -> lambda_.Function:
        """Create the execution → initiator-notification bridge Lambda.

        Translates terminal ``media-lake.pipelines`` execution events
        (``ExecutionCompleted`` / ``ExecutionFailed``) into
        ``NotificationRequested`` events for the run's initiator — the
        agent-launched-workflow golden path (the user who kicked off the run
        gets a bell notification when it finishes). The recipient rides on the
        event (``detail.initiator_user_id``), so no cross-domain table read.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-agent-execution-bridge"

        log_group = logs.LogGroup(
            self,
            "AgentExecutionBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "AgentExecutionBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="agent_execution_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-agent-execution-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        return fn

    def _create_models_bridge_lambda(self) -> lambda_.Function:
        """Create the Models alias-fit → owner-notification bridge Lambda."""
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-models-bridge"
        log_group = logs.LogGroup(
            self,
            "ModelsBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )
        fn = lambda_.Function(
            self,
            "ModelsBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="models_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-models-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )
        # Delivers in process: reads preferences and writes the recipient's inbox; the
        # realtime toast still travels the bus.
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )
        return fn

    def _create_downloads_bridge_lambda(self) -> lambda_.Function:
        """Create the downloads → owner-notification bridge Lambda.

        Translates ``media-lake.assets`` download lifecycle events into
        ``NotificationRequested`` events for the job's owner
        (``detail.owner_user_id``) — no cross-domain table read.
        """
        prefix = self._props.resource_prefix
        function_name = f"{prefix}-{self._props.environment}-notification-downloads-bridge"

        log_group = logs.LogGroup(
            self,
            "DownloadsBridgeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=self._log_retention,
            removal_policy=self._props.removal_policy,
        )

        fn = lambda_.Function(
            self,
            "DownloadsBridgeFunction",
            role=shared_function_role(self, "notification-bridges"),
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="downloads_bridge_handler.handler",
            code=lambda_.Code.from_asset(
                "backend/src/notifications",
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
                "NOTIFICATIONS_TABLE_NAME": self._table.table_name,
                **self._bus_env,
                "POWERTOOLS_SERVICE_NAME": "notification-downloads-bridge",
                "POWERTOOLS_METRICS_NAMESPACE": f"{prefix}/Notifications",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "LOG_LEVEL": "INFO",
            },
            log_group=log_group,
        )

        # Reads preferences and writes the recipient's inbox: the bridge delivers
        # in process now (no NotificationRequested hop). The realtime toast still
        # travels the bus (RealtimePublishRequested → websocket transport).
        self._table.grant_read_write_data(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/"
                    f"{self._event_bus.event_bus_name}"
                ],
            )
        )

        return fn

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs."""
        CfnOutput(
            self,
            "EventBusName",
            value=self._event_bus.event_bus_name,
            description="EventBridge bus name for publishing notifications",
        )

        CfnOutput(
            self,
            "NotificationsTableName",
            value=self._table.table_name,
            description="DynamoDB table name for notifications",
        )

    @property
    def event_bus(self) -> NotificationEventBus:
        """Returns the EventBridge event bus construct."""
        return self._event_bus

    @property
    def table(self) -> dynamodb.ITable:
        """Returns the DynamoDB table."""
        return self._table
