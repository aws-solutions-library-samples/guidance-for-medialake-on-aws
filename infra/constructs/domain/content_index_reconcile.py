"""The reconcile plane of one per-tenant content index family (design 7.4-7.7).

One construct, instantiated by the indexes service once per family (assets, entities,
vectors): an EventBridge rule and a router Lambda that re-sends every trigger to a FIFO
queue keyed by ``{family}#{tenant}``, one reconciler consuming that queue with a bounded
concurrency, a 15-minute sweep, one deploy custom resource that converges the baseline, and
the alarms that watch the plane. The reconcile logic is
``shared_utilities.tenant_index.reconcile``; this construct only wires it.

**Where vectors differ.** ``api_gateway_endpoint=None`` says the family derives nothing from
Schema's block catalog, so there is no ``BlockVersionPublished`` rule, no
``PLATFORM_API_BASE_URL``, no ``execute-api`` grant and no ``pending-schemas`` alarm (an
alarm whose series has no emitter would sit in OK for ever and read as coverage).

**Parked writes are not here.** A write that finds its index missing is parked by the
indexer that made it, in the indexer's own stack, because the indexer is both the producer
and the consumer of that queue and no stack may reference another domain's functions.

**Durability.** The rule targets are direct ``LambdaFunction`` targets with
``retry_attempts=2`` and a ``ManagedDeadLetterQueue``. The router only re-sends into the
FIFO ``ManagedQueue``, which has its own DLQ and alarms, and a trigger lost between the bus
and the router is healed by the next sweep.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_sqs as sqs

from constants import ContentIndex as ContentIndexConst
from constants import EnvVars, SchemaService, Tenants
from repo_paths import REPO_ROOT

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from ..compute.lambda_factory import LambdaFactory
from ..compute.lambda_profiles import LambdaProfile, LambdaProfiles
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    ObservabilityWiring,
    fingerprint_files,
)

__all__ = [
    "WORKER_ENTRY",
    "ContentIndexReconcile",
    "ContentIndexReconcileProps",
    "baseline_fingerprint_inputs",
]

#: The one worker package. It holds the queue consumer (``handler.py``), the router
#: (``router.py``) and the deploy handler (``deploy_handler.py``).
WORKER_ENTRY = "backend/src/indexes/workers/content_index_reconcile"

_INDEXES_INFRA = REPO_ROOT / "backend" / "src" / "indexes" / "infra"

#: The tenant lifecycle detail-types that create or tombstone a row.
_TENANT_DETAIL_TYPES: tuple[str, ...] = (
    Tenants.TENANT_CREATED,
    Tenants.TENANT_REACTIVATED,
    Tenants.TENANT_DELETION_REQUESTED,
)

#: The schema detail-types that can change a mapping: a publish, and an index setting changed in
#: place (an index flag or the loose-blob switch). Deprecation and archive never do: an index
#: only grows.
_SCHEMA_DETAIL_TYPES: tuple[str, ...] = (
    SchemaService.EventTypes.BLOCK_VERSION_PUBLISHED,
    SchemaService.EventTypes.BLOCK_SETTINGS_UPDATED,
)


def baseline_fingerprint_inputs(family: str) -> tuple[Path, ...]:
    """What a family's baseline custom resource fingerprints.

    The family's bundled baseline file and the module that turns it into an index body.
    Both must exist: ``fingerprint_files`` raises at synth rather than hashing a missing
    input to a constant, which would deploy a baseline change inert.
    """
    return (
        _INDEXES_INFRA / "baselines" / f"{family}.baseline.json",
        _INDEXES_INFRA / "content_index_baselines.py",
    )


@dataclass
class ContentIndexReconcileProps:
    """Properties for :class:`ContentIndexReconcile`.

    Attributes:
        family: ``ContentIndex.FAMILY_ASSETS``, ``FAMILY_ENTITIES`` or ``FAMILY_VECTORS``.
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        event_bus_name: The platform event bus.
        factory: The indexes stack's ``LambdaFactory``.
        domain_layer: The indexes domain layer, which carries ``infra/baselines``.
        opensearch_layer: The OpenSearch client layer.
        opensearch_endpoint: The domain endpoint.
        reconcile_role: The imported ``indexes-reconcile`` FGAC category role. The
            reconciler and the deploy handler run as it.
        table_name: The indexes service's table: the ``CONTENTINDEX`` rows and the
            mapping token bucket.
        observability: The platform alarm topic and DLQ escalator.
        api_gateway_endpoint: ``PLATFORM_API_BASE_URL`` for ``GET /v1/schemas/mappings``,
            or ``None`` for a family whose mapping is not derived from the block catalog.
        common_env: Environment variables every function carries.
        exclude: Asset exclude list.
        removal_policy: CDK removal policy for the queues.
    """

    family: str
    environment: str
    resource_prefix: str
    event_bus_name: str
    factory: LambdaFactory
    domain_layer: lambda_.ILayerVersion
    opensearch_layer: lambda_.ILayerVersion
    opensearch_endpoint: str
    reconcile_role: iam.IRole
    table_name: str
    observability: ObservabilityWiring
    api_gateway_endpoint: str | None = None
    common_env: dict[str, str] = field(default_factory=dict)
    exclude: tuple[str, ...] = ()
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ContentIndexReconcile(Construct):
    """One family's reconcile plane: router, FIFO queue, reconciler, deploy CR and alarms."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ContentIndexReconcileProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        family = props.family
        stack = Stack.of(self)
        exclude = list(props.exclude)
        table_arn = (
            f"arn:{stack.partition}:dynamodb:{stack.region}:{stack.account}"
            f":table/{props.table_name}"
        )

        # ── The FIFO queue ───────────────────────────────────────────
        # Deduplication is explicit ({eventId}#{tenant}), so two different triggers with
        # identical bodies (a sweep tick and an event fan-out) are not collapsed. The
        # visibility timeout exceeds the reconciler's 15 minutes, or a slow run is
        # delivered twice and the copies fight for the row's revision.
        self._queue = ManagedQueue(
            self,
            "ReconcileQueue",
            ManagedQueueProps(
                name=ContentIndexConst.QUEUE_NAMES[family],
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="indexes",
                alarm_topic=props.observability.alarm_topic,
                escalator_function_arn=props.observability.escalator_function_arn,
                fifo=True,
                content_based_deduplication=False,
                visibility_timeout=Duration.minutes(16),
                removal_policy=props.removal_policy,
            ),
        )

        # ── The router ───────────────────────────────────────────────
        # EventBridge FIFO targets accept only a static group id, so a rule cannot key the
        # group by tenant. The router needs no OpenSearch and no VPC.
        router_env = {
            **props.common_env,
            "CONFIG_TABLE_NAME": props.table_name,
            ContentIndexConst.ENV_FAMILY: family,
            ContentIndexConst.ENV_QUEUE_URL: self._queue.queue.queue_url,
            "POWERTOOLS_METRICS_NAMESPACE": ContentIndexConst.METRIC_NAMESPACE,
            "POWERTOOLS_SERVICE_NAME": f"{ContentIndexConst.metric_service(family)}-router",
        }
        self._router = props.factory.worker_function(
            f"{_pascal(family)}ReconcileRouterFn",
            entry=WORKER_ENTRY,
            handler="router.handler",
            function_name=f"{family}-reconcile-router",
            description=(
                f"{family} reconcile router: re-sends every trigger to the FIFO queue keyed "
                "by tenant and fans a sweep or a system publish out over the CONTENTINDEX rows"
            ),
            # One role for the three families' routers: the same permission class
            # (send to a reconcile queue, read the rows), and one role instead of three.
            execution_role=props.factory.role_class("content-index-routers"),
            domain_layer=props.domain_layer,
            environment_variables=router_env,
            exclude=exclude,
        )
        self._queue.queue.grant_send_messages(self._router.function)
        # The fan-out reads the family's own rows and nothing else.
        self._router.function.add_to_role_policy(
            iam.PolicyStatement(
                sid=f"{_pascal(family)}RouterReadsRows",
                actions=["dynamodb:Query", "dynamodb:GetItem"],
                resources=[table_arn],
            )
        )

        bus = events.EventBus.from_event_bus_name(self, "Bus", props.event_bus_name)
        router_target_dlq = ManagedDeadLetterQueue(
            self,
            "ReconcileRouterTarget",
            ManagedDeadLetterQueueProps(
                name=f"{family}-reconcile-router",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="indexes",
                alarm_topic=props.observability.alarm_topic,
                escalator_function_arn=props.observability.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        # The target's DLQ catches only a failure to DELIVER. A router run that raised
        # (the FIFO queue refused the send) would be retried by Lambda twice and dropped,
        # and a lost TenantDeletionRequested is not healed by the sweep, which reads rows.
        self._router.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(router_target_dlq),
            retry_attempts=2,
        )
        router_target = events_targets.LambdaFunction(
            self._router.function, retry_attempts=2, dead_letter_queue=router_target_dlq
        )
        events.Rule(
            self,
            "ReconcileTriggers",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=[Tenants.EVENT_SOURCE],
                detail_type=list(_TENANT_DETAIL_TYPES),
            ),
            description=f"Tenant lifecycle triggers for the {family} content index",
            targets=[router_target],
        )
        owner = ContentIndexConst.ERASURE_OWNERS.get(family)
        if owner is not None:
            # The owning domain's erasure ack releases the index deletion (the request only
            # tombstones), so no write in flight meets a missing index before the owner has
            # recorded that the tenant is being erased.
            events.Rule(
                self,
                "ReconcileErasureAck",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=[owner[0]],
                    detail_type=[ContentIndexConst.OWNER_ACK_DETAIL_TYPE],
                    detail={"domain": [owner[1]]},
                ),
                description=f"The {owner[1]} domain's erasure ack: delete the {family} indexes",
                targets=[router_target],
            )
        # A second rule: an EventBridge pattern ANDs its fields, so one rule naming both
        # sources and all detail types would match neither pair.
        if props.api_gateway_endpoint is not None:
            events.Rule(
                self,
                "SchemaPublishTriggers",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=[SchemaService.EVENT_SOURCE],
                    detail_type=list(_SCHEMA_DETAIL_TYPES),
                ),
                description=f"Block publishes that can change the {family} mapping",
                targets=[router_target],
            )
        events.Rule(
            self,
            "ReconcileSweep",
            schedule=events.Schedule.rate(
                Duration.minutes(ContentIndexConst.SWEEP_INTERVAL_MINUTES)
            ),
            description=f"Periodic {family} content-index reconcile sweep",
            targets=[
                events_targets.LambdaFunction(
                    self._router.function,
                    event=events.RuleTargetInput.from_object(
                        {"mode": ContentIndexConst.SWEEP_MODE}
                    ),
                )
            ],
        )

        # ── The reconciler ───────────────────────────────────────────
        reconcile_env = {
            **props.common_env,
            "CONFIG_TABLE_NAME": props.table_name,
            "OPENSEARCH_ENDPOINT": props.opensearch_endpoint,
            "OPENSEARCH_REGION": stack.region,
            ContentIndexConst.ENV_FAMILY: family,
            # Set explicitly: the alarms below watch this namespace and this ``service``
            # dimension, and an alarm on any other series watches one nothing writes.
            "POWERTOOLS_METRICS_NAMESPACE": ContentIndexConst.METRIC_NAMESPACE,
            "POWERTOOLS_SERVICE_NAME": ContentIndexConst.metric_service(family),
        }
        if props.api_gateway_endpoint is not None:
            reconcile_env[EnvVars.PLATFORM_API_BASE_URL] = props.api_gateway_endpoint
        self._reconciler = props.factory.worker_function(
            f"{_pascal(family)}ReconcileIndexFn",
            entry=WORKER_ENTRY,
            handler="handler.handler",
            function_name=f"{family}-reconcile-index",
            description=(
                f"{family} reconcile worker: makes one tenant's {family}_{{t}} index match "
                "its baseline and Schema's published block mappings"
            ),
            execution_role=props.reconcile_role,
            domain_layer=props.domain_layer,
            layers_extra=[props.opensearch_layer],
            vpc=True,
            profile=_reconcile_profile(family),
            environment_variables=reconcile_env,
            exclude=exclude,
        )
        self._reconciler.function.add_event_source(
            lambda_events.SqsEventSource(
                self._queue.queue,
                batch_size=1,
                report_batch_item_failures=True,
                # A system publish fans out to one message per tenant and each run talks
                # to one cluster; without this a hundred-tenant deploy would open a
                # hundred concurrent runs. No batching window: FIFO sources refuse one.
                max_concurrency=ContentIndexConst.MAX_CONCURRENCY,
            )
        )
        # The rows and the token bucket, and the two events every run publishes. Without
        # PutEvents ``publish_event`` returns None and the run fails, by design.
        props.reconcile_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"{_pascal(family)}ContentIndexRows",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                ],
                resources=[table_arn],
            )
        )
        bus.grant_put_events_to(props.reconcile_role)
        if props.api_gateway_endpoint is not None:
            # The catalog read only. The query string is not part of an execute-api
            # resource path, so this one ARN covers every page of every read.
            props.reconcile_role.add_to_principal_policy(
                iam.PolicyStatement(
                    sid=f"{_pascal(family)}ReadBlockMappings",
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:{stack.partition}:execute-api:{stack.region}:{stack.account}"
                        ":*/v1/GET/schemas/mappings"
                    ],
                )
            )

        # ── The baseline deploy custom resource ──────────────────────
        deploy_fn = props.factory.worker_function(
            f"{_pascal(family)}BaselineDeployFn",
            entry=WORKER_ENTRY,
            handler="deploy_handler.handler",
            function_name=f"{family}-index-baseline",
            description=(
                f"{family} index baseline: creates the default tenant's index, applies "
                "baseline additions to live indexes and enqueues a reconcile per row"
            ),
            execution_role=props.reconcile_role,
            domain_layer=props.domain_layer,
            layers_extra=[props.opensearch_layer],
            vpc=True,
            profile=_reconcile_profile(family),
            environment_variables={
                **reconcile_env,
                ContentIndexConst.ENV_QUEUE_URL: self._queue.queue.queue_url,
                "POWERTOOLS_SERVICE_NAME": f"{family}-index-baseline",
            },
            exclude=exclude,
        )
        self._queue.queue.grant_send_messages(props.reconcile_role)
        provider = CustomResourceProvider(
            self,
            "BaselineProvider",
            props=CustomResourceProviderProps(
                handler=deploy_fn.function,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        self._custom_resource = CustomResource(
            self,
            "BaselineCR",
            service_token=provider.service_token,
            properties={
                ContentIndexConst.FINGERPRINT_PROPERTY: fingerprint_files(
                    *baseline_fingerprint_inputs(family)
                ),
                "Family": family,
            },
        )

        self._alarms = self._add_alarms()

    # -----------------------------------------------------------------
    # Alarms
    # -----------------------------------------------------------------

    def _metric(self, name: str, *, statistic: str, period: Duration) -> cloudwatch.Metric:
        return cloudwatch.Metric(
            namespace=ContentIndexConst.METRIC_NAMESPACE,
            metric_name=name,
            dimensions_map={"service": ContentIndexConst.metric_service(self._props.family)},
            statistic=statistic,
            period=period,
        )

    def _alarm(
        self,
        construct_id: str,
        *,
        signal: str,
        description: str,
        metric: cloudwatch.IMetric,
        threshold: float,
    ) -> cloudwatch.Alarm:
        """One alarm on the platform topic. Every series is written only when there is
        something to report, so "no datapoint" is the healthy state."""
        props = self._props
        alarm = cloudwatch.Alarm(
            self,
            construct_id,
            alarm_name=ContentIndexConst.alarm_name(
                props.resource_prefix, props.environment, props.family, signal
            ),
            alarm_description=(
                f"{description} Runbook: openwiki/runbooks/{ContentIndexConst.RUNBOOK}."
            ),
            metric=metric,
            threshold=threshold,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(props.observability.alarm_topic))
        return alarm

    def _add_alarms(self) -> tuple[cloudwatch.Alarm, ...]:
        props = self._props
        family = props.family
        minutes_5 = Duration.minutes(5)
        alarms: list[cloudwatch.Alarm] = []

        if props.api_gateway_endpoint is not None:
            alarms.append(
                self._alarm(
                    "PendingSchemasAlarm",
                    signal=ContentIndexConst.ALARM_PENDING_SCHEMAS,
                    description=(
                        f"A {family} CONTENTINDEX row has waited for the schema API for more "
                        f"than {ContentIndexConst.PENDING_SCHEMAS_ALARM_SECONDS // 60} minutes, "
                        "so the tenant's block fields are not mapped."
                    ),
                    metric=self._metric(
                        ContentIndexConst.METRIC_PENDING_SCHEMAS_AGE,
                        statistic="Maximum",
                        period=minutes_5,
                    ),
                    threshold=ContentIndexConst.PENDING_SCHEMAS_ALARM_SECONDS,
                )
            )
        alarms.append(
            self._alarm(
                "FieldCapacityAlarm",
                signal=ContentIndexConst.ALARM_FIELD_COUNT,
                description=(
                    f"A tenant's {family} index has passed "
                    f"{ContentIndexConst.FIELD_CAPACITY_ALARM_THRESHOLD} mapped fields, 70% "
                    f"of its total_fields limit of {ContentIndexConst.TOTAL_FIELDS_LIMIT}."
                ),
                metric=self._metric(
                    ContentIndexConst.METRIC_MAPPED_FIELDS,
                    statistic="Maximum",
                    period=Duration.hours(1),
                ),
                threshold=ContentIndexConst.FIELD_CAPACITY_ALARM_THRESHOLD,
            )
        )
        alarms.append(
            self._alarm(
                "TotalFieldsRefusedAlarm",
                signal=ContentIndexConst.ALARM_TOTAL_FIELDS_REFUSED,
                description=(
                    f"A {family} namespace was refused at index.mapping.total_fields.limit, "
                    "so its paths stay pending and its fields are unqueryable."
                ),
                metric=self._metric(
                    ContentIndexConst.METRIC_TOTAL_FIELDS_REFUSED,
                    statistic="Sum",
                    period=minutes_5,
                ),
                threshold=0,
            )
        )
        alarms.append(
            self._alarm(
                "RefusedCapacityAlarm",
                signal=ContentIndexConst.ALARM_REFUSED_CAPACITY,
                description=(
                    f"The capacity guard refused to create a {family} index: the cluster has "
                    "no shard headroom at the 10% margin, so the tenant stays provisioning "
                    "until the domain is upsized and the next sweep runs."
                ),
                metric=self._metric(
                    ContentIndexConst.METRIC_REFUSED_CAPACITY,
                    statistic="Sum",
                    period=minutes_5,
                ),
                threshold=0,
            )
        )
        return tuple(alarms)

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def queue(self) -> sqs.IQueue:
        """The family's reconcile FIFO queue."""
        return self._queue.queue

    @property
    def router(self) -> PythonLambdaConstruct:
        return self._router

    @property
    def reconciler(self) -> PythonLambdaConstruct:
        return self._reconciler

    @property
    def custom_resource(self) -> CustomResource:
        return self._custom_resource

    @property
    def alarms(self) -> tuple[cloudwatch.Alarm, ...]:
        return self._alarms


def _pascal(family: str) -> str:
    return family[:1].upper() + family[1:]


def _reconcile_profile(family: str) -> LambdaProfile:
    """The full 15-minute budget at background memory: a run waits, it does not compute."""
    return LambdaProfiles.custom(
        name=f"{family}-reconcile",
        memory_size_mb=LambdaProfiles.BACKGROUND.memory_size_mb,
        timeout_seconds=900,
        description=f"{family} content-index reconcile: catalog reads, mappings, backfills",
    )
