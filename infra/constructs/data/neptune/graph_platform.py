"""NeptuneGraphPlatform construct — Neptune Serverless cluster, IAM, sync queues, workers, alarms.

Provisions the entity graph on a Neptune Database Serverless cluster:

- a cluster with IAM database auth, KMS storage encryption (the shared CoreStack
  key), audit-log export and a serverless capacity range taken from the
  environment's ``neptune`` sizing in deploy-config.yaml;
- one ``db.serverless`` writer plus ``reader_count`` serverless readers, spread
  across the VPC's private subnets' AZs so a reader is a real failover target;
- a dedicated security group admitting only LambdaSG on 8182;
- least-privilege ``neptune-db`` read and write roles scoped to the cluster
  resource id;
- the graph-sync and identity-resolution pipelines (EventBridge rule → SQS FIFO
  with DLQ → worker Lambda);
- SSM parameters for cross-stack consumption and capacity/cache alarms.

When an ``alarm_topic`` is provided every alarm publishes to it on entering ALARM.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_neptune as neptune
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm
from cdk_nag import NagSuppressions

from constants import (
    CloudWatch,
    NeptuneClusterSizing,
    NeptuneGraph,
    NeptuneServerlessProfiles,
    ResourceNames,
    ServiceIdentity,
)
from constructs._cdk import Construct
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps
from constructs.compute.layer_lookup import LayerLookupConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import ManagedQueue, ManagedQueueProps, ObservabilityWiring
from constructs.data.eventsv2 import v2_bus_arn_for
from constructs.data.eventsv2_subscription import V2QueueSubscription, V2QueueSubscriptionProps

#: cdk-nag's Neptune checks a deliberately small environment fails. Suppressed only
#: when the resolved sizing actually fails them, so a production-sized cluster that
#: regresses still reports.
_NAG_MULTI_AZ = "AwsSolutions-N1"
_NAG_BACKUP_RETENTION = "AwsSolutions-N3"
_NAG_MIN_BACKUP_DAYS = 7


def parameter_group_family(engine_version: str) -> str:
    """The cluster parameter group family for an engine version: ``1.3.2.0`` → ``neptune1.3``."""
    major, minor = engine_version.split(".")[:2]
    return f"neptune{major}.{minor}"


@dataclass
class NeptuneGraphPlatformProps:
    """Configuration properties for the NeptuneGraphPlatform construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix from config (e.g., 'ml2').
        vpc: VPC whose private subnets host the cluster.
        lambda_sg: Lambda security group allowed ingress on port 8182.
        kms_key: Shared KMS key for storage encryption at rest.
        event_bus: EventBridge bus carrying the domain events the graph mirrors.
        sizing: Resolved capacity/resilience settings
            (``config.neptune.resolve()``). Defaults to the ``dev`` profile.
        engine_version: Neptune engine version, or ``None`` for
            ``NeptuneGraph.DEFAULT_ENGINE_VERSION``. The parameter group family is
            derived from it, so the two can never disagree.
        removal_policy: Removal policy when deletion protection is off. With
            deletion protection on the cluster is always SNAPSHOT, so a stack
            delete keeps a final snapshot.
        alarm_topic: Optional SNS topic for every alarm this construct creates.
        escalator_function_arn: The DLQ escalator consuming this construct's
            dead-letter queues (a direct reference: same stack).
    """

    environment: str
    resource_prefix: str
    vpc: ec2.IVpc
    lambda_sg: ec2.ISecurityGroup
    kms_key: kms.IKey
    event_bus: events.IEventBus
    sizing: NeptuneClusterSizing = NeptuneServerlessProfiles.BY_NAME[
        NeptuneServerlessProfiles.DEFAULT
    ]
    engine_version: str | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    alarm_topic: sns.ITopic | None = None
    escalator_function_arn: str | None = None


class NeptuneGraphPlatform(Construct):
    """CDK construct for the Neptune Serverless entity graph and its sync pipeline.

    Creates:
    - Neptune DB cluster (serverless scaling, IAM auth, KMS, audit log export)
    - ``db.serverless`` writer + ``sizing.reader_count`` readers
    - DB subnet group (private subnets) and cluster parameter group
    - NeptuneSG (ingress 8182 from LambdaSG only)
    - NeptuneReadRole / NeptuneWriteRole (``neptune-db`` data actions)
    - GraphSyncQueue + rule + GraphSyncWorker (domain events → openCypher MERGE)
    - SSM parameters (writer/read endpoint, port, cluster resource id, role ARNs)
    - CloudWatch alarms (NCU utilization, buffer cache hit ratio; DLQ depth via
      ManagedQueue)

    The IdentityResolutionWorker is deployed via :meth:`add_identity_resolution_worker`,
    called by ``DataPlaneStack`` after the SearchPlatform's FGAC categories are
    finalized. It resolves duplicate entities with a 3-pass algorithm (OpenSearch
    keyword match + graph structural match + score threshold).
    """

    def __init__(
        self, scope: Construct, construct_id: str, *, props: NeptuneGraphPlatformProps
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        sizing = props.sizing

        # Every physical name below derives from ``{prefix}-{env}-neptune``, the same
        # ``ResourceNames`` convention as the rest of the platform, so the cluster and
        # everything that belongs to it sort together in the console and in billing.
        cluster_name = ResourceNames.format("neptune", props.environment, props.resource_prefix)
        self._cluster_name = cluster_name

        # ── Security Group ────────────────────────────────────────────
        # Neptune Database serves HTTPS on 8182 only. Only Lambda functions (via
        # LambdaSG) are admitted.
        self._security_group = ec2.SecurityGroup(
            self,
            "NeptuneSG",
            vpc=props.vpc,
            security_group_name=cluster_name,
            allow_all_outbound=False,
            description="Neptune graph cluster - HTTPS from Lambda on port 8182",
        )
        self._security_group.add_ingress_rule(
            peer=props.lambda_sg,
            connection=ec2.Port.tcp(NeptuneGraph.PORT),
            description="Allow HTTPS from LambdaSG on port 8182",
        )

        # ── Subnet group (private subnets) ────────────────────────────
        private_subnets = props.vpc.select_subnets(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS)
        self._subnet_group = neptune.CfnDBSubnetGroup(
            self,
            "SubnetGroup",
            db_subnet_group_name=cluster_name,
            db_subnet_group_description="Private subnets for the Neptune graph cluster",
            subnet_ids=private_subnets.subnet_ids,
        )

        engine_version = props.engine_version or NeptuneGraph.DEFAULT_ENGINE_VERSION

        # ── Cluster parameter group ───────────────────────────────────
        # Audit log on (exported to CloudWatch below) and a server-side query
        # timeout no longer than the client's, so an abandoned query does not keep
        # burning NCUs after the caller has given up.
        # The family is part of the name: an engine upgrade to a new family needs a
        # new group (replacement), and a fixed name would make that replacement fail.
        family = parameter_group_family(engine_version)
        self._parameter_group = neptune.CfnDBClusterParameterGroup(
            self,
            "ClusterParameterGroup",
            name=f"{cluster_name}-{family.replace('.', '-')}",
            family=family,
            description=f"Neptune graph cluster parameters ({cluster_name})",
            parameters={
                "neptune_enable_audit_log": "1",
                "neptune_query_timeout": str(NeptuneGraph.QUERY_TIMEOUT_MS),
            },
        )

        # ── Audit log group ───────────────────────────────────────────
        # Owned here rather than left to Neptune's first log export: a group the
        # service creates on its own has no retention (kept forever) and none of the
        # stack's tags. The name is the one Neptune exports to.
        self._audit_log_group = logs.LogGroup(
            self,
            "AuditLogGroup",
            log_group_name=f"/aws/neptune/{cluster_name}/audit",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=props.removal_policy,
        )

        # ── Cluster ───────────────────────────────────────────────────
        self._cluster = neptune.CfnDBCluster(
            self,
            "Cluster",
            db_cluster_identifier=cluster_name,
            engine_version=engine_version,
            serverless_scaling_configuration=neptune.CfnDBCluster.ServerlessScalingConfigurationProperty(
                min_capacity=sizing.min_capacity_ncu,
                max_capacity=sizing.max_capacity_ncu,
            ),
            db_subnet_group_name=self._subnet_group.ref,
            db_cluster_parameter_group_name=self._parameter_group.ref,
            vpc_security_group_ids=[self._security_group.security_group_id],
            db_port=NeptuneGraph.PORT,
            iam_auth_enabled=True,
            storage_encrypted=True,
            kms_key_id=props.kms_key.key_arn,
            backup_retention_period=sizing.backup_retention_days,
            deletion_protection=sizing.deletion_protection,
            copy_tags_to_snapshot=True,
            enable_cloudwatch_logs_exports=list(NeptuneGraph.CLOUDWATCH_LOG_EXPORTS),
        )
        self._cluster.add_dependency(self._subnet_group)
        self._cluster.node.add_dependency(self._audit_log_group)
        self._cluster.apply_removal_policy(
            RemovalPolicy.SNAPSHOT if sizing.deletion_protection else props.removal_policy
        )

        # ── Instances ─────────────────────────────────────────────────
        # Writer in the first private AZ, readers round-robin over the others so a
        # reader is never in the writer's AZ while another AZ is available. With a
        # single AZ the placement is left to Neptune.
        azs = list(private_subnets.availability_zones)

        def _az(index: int) -> str | None:
            return azs[index % len(azs)] if len(azs) > 1 else None

        self._writer = self._create_instance(
            "Writer", identifier=f"{cluster_name}-writer", availability_zone=_az(0)
        )
        self._readers = [
            self._create_instance(
                f"Reader{i + 1}",
                identifier=f"{cluster_name}-reader-{i + 1}",
                availability_zone=_az(i + 1),
            )
            for i in range(sizing.reader_count)
        ]

        self._suppress_sized_down_nag_findings()

        # ── IAM Roles ────────────────────────────────────────────────
        self._create_iam_roles()

        # ── Graph sync pipeline ──────────────────────────────────────
        self._create_graph_sync_queue()
        self._create_eventbridge_rule()
        self._deploy_graph_sync_worker()

        # ── SSM Parameters ────────────────────────────────────────────
        self._publish_ssm_parameters()

        # ── CloudWatch Alarms ─────────────────────────────────────────
        self._create_cloudwatch_alarms()

    def _create_instance(
        self, construct_id: str, *, identifier: str, availability_zone: str | None
    ):
        instance = neptune.CfnDBInstance(
            self,
            construct_id,
            db_instance_identifier=identifier,
            db_instance_class=NeptuneGraph.SERVERLESS_INSTANCE_CLASS,
            db_cluster_identifier=self._cluster.ref,
            availability_zone=availability_zone,
            auto_minor_version_upgrade=True,
        )
        instance.add_dependency(self._cluster)
        # An instance is deleted with its cluster; its own policy just has to not
        # outlive the cluster's.
        instance.apply_removal_policy(RemovalPolicy.DESTROY)
        return instance

    def _suppress_sized_down_nag_findings(self) -> None:
        """Suppress the cdk-nag Neptune findings the configured sizing fails on purpose."""
        sizing = self._props.sizing
        suppressions = []
        if sizing.reader_count == 0:
            suppressions.append(
                {
                    "id": _NAG_MULTI_AZ,
                    "reason": (
                        "ACCEPTED: this environment's neptune sizing has no reader "
                        "(dev profile or override). The production profile adds a "
                        "reader in a second AZ."
                    ),
                }
            )
        if sizing.backup_retention_days < _NAG_MIN_BACKUP_DAYS:
            suppressions.append(
                {
                    "id": _NAG_BACKUP_RETENTION,
                    "reason": (
                        "ACCEPTED: this environment's neptune sizing keeps "
                        f"{sizing.backup_retention_days}-day backups (dev profile or "
                        "override); the graph is a projection rebuilt from DynamoDB. "
                        "The production profile keeps 14 days."
                    ),
                }
            )
        if suppressions:
            NagSuppressions.add_resource_suppressions(self._cluster, suppressions)

    # ─────────────────────────────────────────────────────────────────────
    # IAM Roles
    # ─────────────────────────────────────────────────────────────────────

    @property
    def _data_resource_arn(self) -> str:
        """The ``neptune-db`` IAM resource for this cluster's data plane."""
        stack = Stack.of(self)
        return (
            f"arn:{stack.partition}:neptune-db:{stack.region}:{stack.account}:"
            f"{self._cluster.attr_cluster_resource_id}/*"
        )

    def _create_iam_roles(self) -> None:
        """Create least-privilege ``neptune-db`` roles.

        ReadRole: domain API Lambdas (entities API, identity resolution).
        WriteRole: graph sync and lineage workers.

        Both roles carry the basic-execution and VPC-access managed policies:
        every consumer runs in the VPC and reaches the cluster through the
        LambdaSG → NeptuneSG rule.
        """
        basic_execution = iam.ManagedPolicy.from_aws_managed_policy_name(
            "service-role/AWSLambdaBasicExecutionRole"
        )
        vpc_access = iam.ManagedPolicy.from_aws_managed_policy_name(
            "service-role/AWSLambdaVPCAccessExecutionRole"
        )

        self._read_role = iam.Role(
            self,
            "NeptuneReadRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Read-only access to the Neptune graph for domain API Lambdas",
            managed_policies=[basic_execution, vpc_access],
        )
        self._read_role.add_to_policy(
            iam.PolicyStatement(
                actions=list(NeptuneGraph.READ_ACTIONS),
                resources=[self._data_resource_arn],
            )
        )

        self._write_role = iam.Role(
            self,
            "NeptuneWriteRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Read/write/delete access to the Neptune graph for sync workers",
            managed_policies=[basic_execution, vpc_access],
        )
        self._write_role.add_to_policy(
            iam.PolicyStatement(
                actions=list(NeptuneGraph.WRITE_ACTIONS),
                resources=[self._data_resource_arn],
            )
        )
        # Both roles also run functions of stacks that deploy after the API (the lineage
        # projector), which read release flags as the role they run as. The per-stack
        # tag loop in app.py gives this stack no identity, so the reader is tagged here.
        # They still act as no service.
        for shared_role in (self._read_role, self._write_role):
            Tags.of(shared_role).add(
                ServiceIdentity.SERVICE_IDS_TAG,
                ServiceIdentity.tag_value(ServiceIdentity.ids_for_shared_role()),
            )

    def grant_read(self, grantee: iam.IGrantable) -> None:
        """Grant read-only graph access (for roles created outside this construct)."""
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=list(NeptuneGraph.READ_ACTIONS),
            resource_arns=[self._data_resource_arn],
        )

    def _graph_env(self, *, writes: bool) -> dict[str, str]:
        """Lambda environment for the neptune-client: endpoint host and port."""
        return {
            NeptuneGraph.ENV_ENDPOINT: self.writer_endpoint if writes else self.read_endpoint,
            NeptuneGraph.ENV_PORT: str(NeptuneGraph.PORT),
        }

    # ─────────────────────────────────────────────────────────────────────
    # Graph sync queue
    # ─────────────────────────────────────────────────────────────────────

    def _create_graph_sync_queue(self) -> None:
        """Create SQS FIFO queue with dead-letter queue for graph sync events.

        FIFO ensures ordered processing per message group (tenant).
        DLQ captures messages that fail after maxReceiveCount retries.

        """
        props = self._props

        # Main FIFO queue + its alarmed, discoverable DLQ.
        self._graph_sync_mq = ManagedQueue(
            self,
            "GraphSync",
            ManagedQueueProps(
                name="graph-sync",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="entities",
                alarm_topic=props.alarm_topic,
                escalator_function_arn=props.escalator_function_arn,
                max_receive_count=NeptuneGraph.MAX_RECEIVE_COUNT,
                fifo=True,
                content_based_deduplication=True,
                # One group per aggregate: groups consume in parallel.
                high_throughput_fifo=True,
                visibility_timeout=Duration.minutes(6),
            ),
        )
        self._graph_sync_queue = self._graph_sync_mq.queue
        self._graph_sync_dlq = self._graph_sync_mq.dlq

    # ─────────────────────────────────────────────────────────────────────
    # EventBridge Rule
    # ─────────────────────────────────────────────────────────────────────

    def _create_eventbridge_rule(self) -> None:
        """Create EventBridge rule routing domain events to GraphSyncQueue.

        Matches on 3 event sources and all supported domain event types
        defined in NeptuneGraph.GRAPH_SYNC_EVENT_TYPES.

        """
        props = self._props
        rule_name = ResourceNames.format(
            "graph-sync-rule", props.environment, props.resource_prefix
        )

        pattern = events.EventPattern(
            source=NeptuneGraph.EVENT_SOURCES,
            detail_type=NeptuneGraph.GRAPH_SYNC_EVENT_TYPES,
        )
        # EventsV2: one message group per aggregate (the publisher's EventGroupId),
        # so one poison event holds only its own asset/entity/collection instead of
        # all graph sync for every tenant (defect E-2). An edge event may now
        # arrive before its endpoint vertex; the worker raises
        # MissingEdgeEndpointError and the record retries until the vertex exists.
        if self._subscribe_v2(
            "GraphSyncV2",
            name="graph-sync",
            pattern=pattern,
            queue=self._graph_sync_queue,
            description="Domain events to the graph sync FIFO queue (Neptune mirror).",
        ):
            self._graph_sync_rule = None
            return
        self._graph_sync_rule = events.Rule(
            self,
            "GraphSyncRule",
            rule_name=rule_name,
            event_bus=props.event_bus,
            event_pattern=pattern,
            description="Routes domain events to GraphSyncQueue for Neptune graph sync",
        )
        self._graph_sync_rule.add_target(
            events_targets.SqsQueue(
                self._graph_sync_queue,
                message_group_id="graph-sync",
            )
        )

    def _subscribe_v2(
        self,
        construct_id: str,
        *,
        name: str,
        pattern: events.EventPattern,
        queue: sqs.IQueue,
        description: str,
    ) -> bool:
        """Feed a FIFO queue from an ordered V2 subscriber; ``False`` where V2 is absent."""
        props = self._props
        bus_arn = v2_bus_arn_for(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        if bus_arn is None:
            return False
        V2QueueSubscription(
            self,
            construct_id,
            V2QueueSubscriptionProps(
                name=name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="entities",
                bus_arn=bus_arn,
                event_pattern=pattern,
                queue=queue,
                fifo=True,
                # Either may be absent in a unit test; both are optional downstream.
                observability=ObservabilityWiring(
                    alarm_topic=props.alarm_topic,  # type: ignore[arg-type]
                    escalator_function_arn=props.escalator_function_arn,  # type: ignore[arg-type]
                ),
                description=description,
            ),
        )
        return True

    # ─────────────────────────────────────────────────────────────────────
    # GraphSyncWorker Lambda
    # ─────────────────────────────────────────────────────────────────────

    def _deploy_graph_sync_worker(self) -> None:
        """Deploy GraphSyncWorker Lambda with SQS event source mapping.

        Uses LambdaFactory with BACKGROUND profile (1024 MB, 5 min timeout).
        Attaches NeptuneWriteRole as execution role.
        Attaches neptune-client layer via SSM lookup.
        Configures SQS event source with batch size 10 and partial batch failure reporting.

        """
        props = self._props

        # Look up neptune-client layer from SSM
        neptune_client_layer = LayerLookupConstruct.from_config(
            scope=self,
            construct_id="NeptuneClientLayer",
            layer_name="neptune-client",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # Create LambdaFactory for the worker
        event_bus_name = f"{props.resource_prefix}-{props.environment}-events"
        factory = LambdaFactory(
            self,
            "GraphSyncFactory",
            props=LambdaFactoryProps(
                vpc=props.vpc,
                lambda_sg=props.lambda_sg,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=event_bus_name,
            ),
        )

        entities_data_table_name = ResourceNames.table_name(
            NeptuneGraph.ENTITIES_DATA_TABLE_NAME, props.environment, props.resource_prefix
        )

        # Deploy GraphSyncWorker Lambda
        self._graph_sync_worker = factory.worker_function(
            "GraphSyncWorker",
            entry="backend/src/entities/workers/graph_sync",
            handler="handler.handler",
            execution_role=self._write_role,
            layers_extra=[neptune_client_layer],
            vpc=True,
            description="Consumes domain events from SQS and syncs them to the Neptune graph",
            environment_variables={
                **self._graph_env(writes=True),
                # A late EntityCreated/EntityUpdated must not recreate the vertex of an
                # entity that is trashed, purging or purged: the worker reads
                # the entity's CORE row first. The table lives in the entity stack, which
                # deploys after this one, so the name is derived by the table naming
                # convention rather than referenced.
                "GRAPH_SYNC_CHECK_ENTITY_STATE": "1",
                "ENTITIES_DATA_TABLE_NAME": entities_data_table_name,
            },
        )
        # Read-only, one action: the worker issues a single consistent GetItem on CORE.
        self._write_role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadEntityStateForGraphSync",
                actions=["dynamodb:GetItem"],
                resources=[
                    Stack.of(self).format_arn(
                        service="dynamodb",
                        resource="table",
                        resource_name=entities_data_table_name,
                    )
                ],
            )
        )

        # Grant SQS consume permissions to the write role
        self._graph_sync_queue.grant_consume_messages(self._write_role)

        # Configure SQS event source mapping (batch size 10)
        self._graph_sync_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                self._graph_sync_queue,
                batch_size=NeptuneGraph.BATCH_SIZE,
                report_batch_item_failures=True,
            )
        )

    # ─────────────────────────────────────────────────────────────────────
    # IdentityResolutionWorker — queue, EventBridge rule, Lambda
    # ─────────────────────────────────────────────────────────────────────

    def add_identity_resolution_worker(
        self,
        *,
        opensearch_endpoint: str,
        opensearch_domain_arn: str,
        opensearch_client_layer: lambda_.ILayerVersion,
    ) -> None:
        """Deploy the IdentityResolutionWorker Lambda with SQS event source mapping.

        This is a deferred setup step called by ``DataPlaneStack`` AFTER the
        ``OpenSearchPlatform`` has finalized its FGAC categories. The worker
        needs to read both the Neptune graph (structural match) and OpenSearch
        (keyword match) so it requires the OpenSearch domain endpoint and ARN
        which are only known after platform finalization.

        Creates:

        - ``EntitiesIdentityResolutionDLQ`` — FIFO dead-letter queue (14-day retention)
        - ``EntitiesIdentityResolutionQueue`` — FIFO queue with DLQ redrive (max receive 3)
        - ``EntitiesIdentityResolutionReviewQueue`` — standard queue for Pass 3
          human-review candidate pairs (with its own DLQ)
        - ``EntitiesIdentityResolutionRule`` — EventBridge rule on the app bus
          scoped to ``media-lake.entities`` source + ``EntityCreated`` detail-type
          (see :data:`NeptuneGraph.IDENTITY_RESOLUTION_EVENT_TYPES`)
        - ``IdentityResolutionWorker`` — Lambda using BACKGROUND profile
          (1024 MB / 5 min) with the existing ``NeptuneReadRole`` as the
          execution role (structural match is read-only —).

        Permissions added to the read role:

        - ``es:ESHttpGet``/``es:ESHttpPost`` on ``entities-*`` indices for the
          OpenSearch keyword match.
        - SQS ``ReceiveMessage``/``DeleteMessage`` on the resolution queue.
        - SQS ``SendMessage`` on the review queue (Pass 3 review path).
        - EventBridge ``PutEvents`` on the application event bus so Pass 3
          auto-merge can publish ``EntityMerged`` events.

        Layers attached: ``neptune-client`` (already required by the read role's
        Lambdas) and ``opensearch-client`` (for SigV4 ``opensearch-py`` access).
        ``shared-utilities`` is auto-attached by ``LambdaFactory``.

        Args:
            opensearch_endpoint: HTTPS endpoint for the OpenSearch domain
                (without the ``https://`` prefix).
            opensearch_domain_arn: ARN of the OpenSearch domain — used to
                scope ``es:ESHttp*`` policy resources to ``entities-*`` indices.
            opensearch_client_layer: ``opensearch-client`` Lambda layer providing
                the SigV4 ``opensearch-py`` client.

        """
        self._create_identity_resolution_queue()
        self._create_identity_resolution_eventbridge_rule()
        # Its own call, not inside the method above: that one returns early on the
        # EventsV2 path, which left IdentityNameScanRequested with no subscription.
        self._create_name_scan_rule()
        self._deploy_identity_resolution_worker(
            opensearch_endpoint=opensearch_endpoint,
            opensearch_domain_arn=opensearch_domain_arn,
            opensearch_client_layer=opensearch_client_layer,
        )
        # No separate alarm step: ManagedQueue creates the DLQ depth alarm at the
        # same moment it creates the queue, so it cannot lag behind a lazily wired
        # worker the way the hand-rolled alarm did.

    def _create_identity_resolution_queue(self) -> None:
        """Create the EntitiesIdentityResolutionQueue (SQS FIFO) with a DLQ.

        Also creates the EntitiesIdentityResolutionReviewQueue (standard) for
        Pass 3 (human-review) candidate pairs. The review queue is standard
        rather than FIFO because the resolver enqueues review messages with
        only a JSON body and no message group id; ordering between review
        items is not required.

        The main resolution queue is FIFO so identity resolution for entities
        arriving in rapid succession is processed in deterministic order per
        ``message_group_id`` (one per tenant). The DLQ uses the same
        ``MAX_RECEIVE_COUNT`` (3) and 14-day retention as the other graph
        sync queues for operator visibility on persistent failures.

        """
        props = self._props

        # Main FIFO queue + its alarmed, discoverable DLQ. Visibility timeout of
        # 6 minutes matches the BACKGROUND Lambda timeout (5 min) plus buffer for
        # partial batch retries.
        self._identity_resolution_mq = ManagedQueue(
            self,
            "EntitiesIdentityResolution",
            ManagedQueueProps(
                name="entities-identity-resolution",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="entities",
                alarm_topic=props.alarm_topic,
                escalator_function_arn=props.escalator_function_arn,
                max_receive_count=NeptuneGraph.MAX_RECEIVE_COUNT,
                fifo=True,
                content_based_deduplication=True,
                # One group per aggregate: groups consume in parallel.
                high_throughput_fifo=True,
                visibility_timeout=Duration.minutes(6),
            ),
        )
        self._identity_resolution_queue = self._identity_resolution_mq.queue
        self._identity_resolution_dlq = self._identity_resolution_mq.dlq

        # ── Pass 3 review queue (standard) ────────────────────────────
        # Receives candidate-pair messages whose combined score is in
        # [REVIEW_THRESHOLD, HIGH_CONFIDENCE_THRESHOLD). The resolver
        # enqueues these with a plain JSON body (no MessageGroupId), so a
        # standard queue is appropriate. A DLQ is attached for operator
        # visibility on poison messages.
        self._identity_resolution_review_mq = ManagedQueue(
            self,
            "EntitiesIdentityResolutionReview",
            ManagedQueueProps(
                name="entities-identity-resolution-review",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="entities",
                alarm_topic=props.alarm_topic,
                escalator_function_arn=props.escalator_function_arn,
                max_receive_count=NeptuneGraph.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.minutes(6),
            ),
        )
        self._identity_resolution_review_queue = self._identity_resolution_review_mq.queue
        self._identity_resolution_review_dlq = self._identity_resolution_review_mq.dlq

        # person-faces the entities stack's `identity_proposals` worker is this
        # queue's only consumer. It reads the queue from these two parameters and grants
        # itself consumption there; a grant made here would reference the entities
        # stack's role from the data plane (a cycle at synth).
        ssm.StringParameter(
            self,
            "IdentityReviewQueueArnParam",
            parameter_name=NeptuneGraph.SSMPaths.identity_review_queue_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._identity_resolution_review_queue.queue_arn,
            description="EntitiesIdentityResolutionReview queue ARN (identity proposals worker)",
        )
        ssm.StringParameter(
            self,
            "IdentityReviewQueueUrlParam",
            parameter_name=NeptuneGraph.SSMPaths.identity_review_queue_url(
                props.resource_prefix, props.environment
            ),
            string_value=self._identity_resolution_review_queue.queue_url,
            description="EntitiesIdentityResolutionReview queue URL (identity proposals worker)",
        )

    def _create_identity_resolution_eventbridge_rule(self) -> None:
        """Create EventBridge rule routing EntityCreated events to the resolution queue.

        Identity resolution only runs on entity creation. ``EntityUpdated``
        and ``EntityMerged`` events are intentionally excluded because the
        algorithm matches a brand-new entity against the existing graph —
        once an entity has been merged or updated, re-running resolution
        would not yield meaningful new candidates.

        """
        props = self._props
        rule_name = ResourceNames.format(
            "entities-identity-resolution-rule", props.environment, props.resource_prefix
        )

        pattern = events.EventPattern(
            source=["media-lake.entities"],
            detail_type=NeptuneGraph.IDENTITY_RESOLUTION_EVENT_TYPES,
        )
        # EventsV2: grouped per entity, so resolutions run in parallel across
        # entities instead of one global group.
        if self._subscribe_v2(
            "EntitiesIdentityResolutionV2",
            name="entities-identity-resolution",
            pattern=pattern,
            queue=self._identity_resolution_queue,
            description="EntityCreated to the identity resolution FIFO queue.",
        ):
            self._identity_resolution_rule = None
            return
        self._identity_resolution_rule = events.Rule(
            self,
            "EntitiesIdentityResolutionRule",
            rule_name=rule_name,
            event_bus=props.event_bus,
            event_pattern=pattern,
            description=(
                "Routes EntityCreated events to EntitiesIdentityResolutionQueue "
                "for 3-pass duplicate-entity resolution"
            ),
        )
        self._identity_resolution_rule.add_target(
            events_targets.SqsQueue(
                self._identity_resolution_queue,
                message_group_id="entities-identity-resolution",
            )
        )

    def _create_name_scan_rule(self) -> None:
        """Route ``IdentityNameScanRequested`` to the resolution queue (person-faces).

        The worker's ``_process_record`` branches on the detail type; the scan proposes
        name-variant pairs to the review queue and never merges.
        """
        props = self._props
        pattern = events.EventPattern(
            source=["media-lake.entities"],
            detail_type=NeptuneGraph.IDENTITY_NAME_SCAN_EVENT_TYPES,
        )
        if self._subscribe_v2(
            "EntitiesIdentityNameScanV2",
            name="entities-identity-name-scan",
            pattern=pattern,
            queue=self._identity_resolution_queue,
            description="IdentityNameScanRequested to the identity resolution FIFO queue.",
        ):
            return
        rule = events.Rule(
            self,
            "IdentityNameScanRequestedRule",
            rule_name=ResourceNames.format(
                "entities-identity-name-scan-rule", props.environment, props.resource_prefix
            ),
            event_bus=props.event_bus,
            event_pattern=pattern,
            description="Routes a tenant's name-variant scan request to the resolution queue",
        )
        rule.add_target(
            events_targets.SqsQueue(
                self._identity_resolution_queue,
                message_group_id="entities-identity-name-scan",
            )
        )

    def _deploy_identity_resolution_worker(
        self,
        *,
        opensearch_endpoint: str,
        opensearch_domain_arn: str,
        opensearch_client_layer: lambda_.ILayerVersion,
    ) -> None:
        """Deploy the IdentityResolutionWorker Lambda.

        Uses the existing ``NeptuneReadRole`` as the execution role
        because both passes (OpenSearch keyword match + Neptune structural
        match) are read-only. The role already has
        ``AWSLambdaBasicExecutionRole`` and ``AWSLambdaVPCAccessExecutionRole``
        attached by ``_create_iam_roles``.

        """
        props = self._props
        stack = Stack.of(self)

        # ── Look up neptune-client layer from SSM ─────────────────────
        # NOTE: a separate construct id from the GraphSync lookup so
        # the layer lookups don't collide in the construct tree.
        neptune_client_layer = LayerLookupConstruct.from_config(
            scope=self,
            construct_id="IdentityResolutionNeptuneClientLayer",
            layer_name="neptune-client",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # Domain-entities layer — provides the ``domain`` + ``infra`` packages
        # the worker imports (``domain.graph_models.MatchScore``,
        # ``infra.graph_gateway.EntityAnalyticsGateway``, ``domain.events``).
        # Without it the function fails at init with "No module named 'domain'".
        entities_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            scope=self,
            domain_name="entities",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # ── LambdaFactory ─────────────────────────────────────────────
        event_bus_name = f"{props.resource_prefix}-{props.environment}-events"
        factory = LambdaFactory(
            self,
            "IdentityResolutionFactory",
            props=LambdaFactoryProps(
                vpc=props.vpc,
                lambda_sg=props.lambda_sg,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=event_bus_name,
            ),
        )

        # ── Deploy IdentityResolutionWorker Lambda ────────────────────
        # Read role is sufficient — the worker only reads from OpenSearch
        # (Pass 1 keyword match) and Neptune (Pass 2 structural match);
        # Pass 3 (auto-merge) is delegated to a separate process via
        # EventBridge.
        self._identity_resolution_worker = factory.worker_function(
            "IdentityResolutionWorker",
            entry="backend/src/entities/workers/identity_resolution",
            handler="handler.handler",
            execution_role=self._read_role,
            domain_layer=entities_domain_layer,
            layers_extra=[neptune_client_layer, opensearch_client_layer],
            vpc=True,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**"],
            description=(
                "Resolves duplicate entities via OpenSearch keyword match + "
                "Neptune graph structural match (3-pass algorithm)"
            ),
            environment_variables={
                **self._graph_env(writes=False),
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": stack.region,
                # Pass 3 — review-queue routing. Resolver enqueues candidate
                # pairs whose combined score is in [0.60, 0.85).
                "REVIEW_QUEUE_URL": self._identity_resolution_review_queue.queue_url,
            },
        )

        # ── OpenSearch read access scoped to the entity indices ───────
        # Pass 1 queries the tenant's entities index (`entities_{t}_read`, kind
        # entity) for keyword-match candidates. FGAC enforces tenant
        # isolation on top of these IAM permissions.
        self._read_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=[
                    "es:ESHttpGet",
                    "es:ESHttpPost",
                ],
                resources=[
                    f"{opensearch_domain_arn}/entities_*",
                    f"{opensearch_domain_arn}/entities_*/_search",
                ],
            )
        )

        # ── Grant SQS consume permissions on the resolution queue ─────
        self._identity_resolution_queue.grant_consume_messages(self._read_role)

        # ── Pass 3 side effects ───────────────────────────────────────
        # Auto-merge (score >= 0.85) publishes an EntityMerged event to the
        # app event bus so the GraphSyncWorker can rewire edges. Review
        # (0.60 <= score < 0.85) sends a candidate-pair message to the
        # review queue. Both are required.
        self._props.event_bus.grant_put_events_to(self._read_role)
        self._identity_resolution_review_queue.grant_send_messages(self._read_role)

        # ── Configure SQS event source mapping ────────────────────────
        self._identity_resolution_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                self._identity_resolution_queue,
                batch_size=NeptuneGraph.BATCH_SIZE,
                report_batch_item_failures=True,
            )
        )

    # ─────────────────────────────────────────────────────────────────────
    # SSM Parameters
    # ─────────────────────────────────────────────────────────────────────

    def _publish_ssm_parameters(self) -> None:
        """Publish the cluster's connection details and roles for cross-stack lookup.

        Paths are defined in ``NeptuneGraph.SSMPaths``. ``read-endpoint`` is already
        resolved from the sizing (reader endpoint when reads are routed to readers,
        otherwise the writer), so consumers never make that choice themselves.
        """
        props = self._props
        paths = NeptuneGraph.SSMPaths
        params = [
            (
                "WriterEndpointParam",
                paths.writer_endpoint,
                self.writer_endpoint,
                "Neptune cluster (writer) endpoint host",
            ),
            (
                "ReadEndpointParam",
                paths.read_endpoint,
                self.read_endpoint,
                "Neptune endpoint host for read-only Lambdas",
            ),
            ("PortParam", paths.port, str(NeptuneGraph.PORT), "Neptune cluster port"),
            (
                "ClusterResourceIdParam",
                paths.cluster_resource_id,
                self.cluster_resource_id,
                "Neptune cluster resource id (IAM neptune-db resource)",
            ),
            (
                "ReadRoleArnParam",
                paths.read_role_arn,
                self._read_role.role_arn,
                "Neptune read role ARN for domain API Lambdas",
            ),
            (
                "WriteRoleArnParam",
                paths.write_role_arn,
                self._write_role.role_arn,
                "Neptune write role ARN for sync workers",
            ),
        ]
        for construct_id, path, value, description in params:
            ssm.StringParameter(
                self,
                construct_id,
                parameter_name=path(props.resource_prefix, props.environment),
                string_value=value,
                description=description,
            )

    # ─────────────────────────────────────────────────────────────────────
    # CloudWatch Alarms
    # ─────────────────────────────────────────────────────────────────────

    def _create_cloudwatch_alarms(self) -> None:
        """Create the cluster-level capacity alarms.

        - ``NcuUtilizationAlarm``: average ``NCUUtilization`` (capacity as a share of
          ``max_capacity_ncu``) above 80% for 15 minutes. The cluster is pinned
          against its ceiling and queries will start queueing; raise
          ``max_capacity_ncu``.
        - ``BufferCacheHitRatioAlarm``: ``BufferCacheHitRatio`` below 90% for 15
          minutes. The working set no longer fits in memory at the current
          capacity; raise ``min_capacity_ncu`` so the floor keeps it cached.

        DLQ-depth alarms are created by :class:`ManagedQueue` with the queues.
        """
        dimensions = {"DBClusterIdentifier": self._cluster.ref}

        ncu_alarm = cloudwatch.Alarm(
            self,
            "NcuUtilizationAlarm",
            alarm_name=f"{self._cluster_name}-ncu-utilization",
            metric=cloudwatch.Metric(
                namespace="AWS/Neptune",
                metric_name="NCUUtilization",
                dimensions_map=dimensions,
                statistic="Average",
                period=Duration.minutes(5),
            ),
            threshold=NeptuneGraph.NCU_UTILIZATION_ALARM_PERCENT,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            alarm_description=(
                "Neptune graph cluster is running near its max_capacity_ncu ceiling — "
                "raise neptune.max_capacity_ncu in deploy-config.yaml"
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

        cache_alarm = cloudwatch.Alarm(
            self,
            "BufferCacheHitRatioAlarm",
            alarm_name=f"{self._cluster_name}-buffer-cache-hit-ratio",
            metric=cloudwatch.Metric(
                namespace="AWS/Neptune",
                metric_name="BufferCacheHitRatio",
                dimensions_map=dimensions,
                statistic="Average",
                period=Duration.minutes(5),
            ),
            threshold=NeptuneGraph.BUFFER_CACHE_HIT_RATIO_ALARM_PERCENT,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            alarm_description=(
                "Neptune graph buffer cache hit ratio is low — the working set no longer "
                "fits in memory; raise neptune.min_capacity_ncu in deploy-config.yaml"
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

        self._attach_alarm_actions(ncu_alarm, cache_alarm)

    def _attach_alarm_actions(self, *alarms: cloudwatch.Alarm) -> None:
        """Attach the configured SNS topic to each alarm (no-op without a topic)."""
        topic = self._props.alarm_topic
        if topic is None:
            return
        action = cloudwatch_actions.SnsAction(topic)
        for alarm in alarms:
            alarm.add_alarm_action(action)

    # ─────────────────────────────────────────────────────────────────────
    # Public Properties
    # ─────────────────────────────────────────────────────────────────────

    @property
    def cluster(self) -> neptune.CfnDBCluster:
        """The Neptune DB cluster."""
        return self._cluster

    @property
    def writer_instance(self) -> neptune.CfnDBInstance:
        """The serverless writer instance."""
        return self._writer

    @property
    def reader_instances(self) -> list[neptune.CfnDBInstance]:
        """The serverless reader instances (empty for a writer-only cluster)."""
        return list(self._readers)

    @property
    def writer_endpoint(self) -> str:
        """Cluster (writer) endpoint host."""
        return self._cluster.attr_endpoint

    @property
    def read_endpoint(self) -> str:
        """Endpoint host read-only Lambdas use: the reader endpoint when routed, else the writer."""
        if self._props.sizing.route_reads_to_readers:
            return self._cluster.attr_read_endpoint
        return self._cluster.attr_endpoint

    @property
    def cluster_resource_id(self) -> str:
        """Cluster resource id (``cluster-XXXX``), the IAM ``neptune-db`` resource."""
        return self._cluster.attr_cluster_resource_id

    @property
    def data_resource_arn(self) -> str:
        """``neptune-db`` IAM resource ARN covering this cluster's data plane."""
        return self._data_resource_arn

    @property
    def security_group(self) -> ec2.ISecurityGroup:
        """The security group controlling access to the cluster."""
        return self._security_group

    @property
    def read_role(self) -> iam.IRole:
        """IAM role with read-only ``neptune-db`` permissions for domain API Lambdas."""
        return self._read_role

    @property
    def write_role(self) -> iam.IRole:
        """IAM role with read/write/delete ``neptune-db`` permissions for sync workers."""
        return self._write_role

    @property
    def graph_sync_queue(self) -> sqs.IQueue:
        """The SQS FIFO queue for graph sync events."""
        return self._graph_sync_queue

    @property
    def graph_sync_dlq(self) -> sqs.IQueue:
        """The dead-letter queue for failed graph sync messages."""
        return self._graph_sync_dlq

    @property
    def graph_sync_worker_function(self):
        """The GraphSyncWorker Lambda construct."""
        return self._graph_sync_worker

    @property
    def identity_resolution_queue(self) -> sqs.IQueue:
        """The SQS FIFO queue for identity-resolution events.

        Available only after :meth:`add_identity_resolution_worker` has been
        called by ``DataPlaneStack``.
        """
        return self._identity_resolution_queue

    @property
    def identity_resolution_dlq(self) -> sqs.IQueue:
        """The dead-letter queue for failed identity-resolution messages.

        Available only after :meth:`add_identity_resolution_worker`.
        """
        return self._identity_resolution_dlq

    @property
    def identity_resolution_worker_function(self):
        """The IdentityResolutionWorker Lambda construct.

        Available only after :meth:`add_identity_resolution_worker`.
        """
        return self._identity_resolution_worker

    @property
    def identity_resolution_review_queue(self) -> sqs.IQueue:
        """The standard SQS queue for Pass 3 human-review candidate pairs.

        Available only after :meth:`add_identity_resolution_worker`.
        """
        return self._identity_resolution_review_queue

    @property
    def identity_resolution_review_dlq(self) -> sqs.IQueue:
        """The dead-letter queue for failed review-queue messages.

        Available only after :meth:`add_identity_resolution_worker`.
        """
        return self._identity_resolution_review_dlq
