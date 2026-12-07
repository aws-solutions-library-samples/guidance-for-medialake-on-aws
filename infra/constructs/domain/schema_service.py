"""Schema Service domain construct.

Creates the Schema API Lambda, IAM permissions for Schema DynamoDB table access.

Resources:
- Schema API Lambda (V2 blocks, fields, profiles, mounts + the capabilities contract)
- Schema event outbox (``schema-outbox`` table + sweep relay)
- IAM policies for Schema table access
- Domain layer (domain-schema) for shared domain/infra code

"""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events

from constants import EnvVars, PlatformObservability
from constants import SchemaService as SchemaSvcConst
from constructs.core.domain_tags import DomainTagAspect
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.event_outbox import OUTBOX_TABLE_ENV, EventOutbox, EventOutboxProps

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import ManagedQueue, ManagedQueueProps, import_observability
from .name_history_relay import NameHistoryRelay, NameHistoryRelayProps

#: ``Metrics(service=...)`` of ``backend/src/schema/workers/outbox_sweep``; the dimension
#: the schema outbox alarms read.
SCHEMA_OUTBOX_SWEEP_SERVICE = "schema-outbox-sweep"


@dataclass
class SchemaServiceProps:
    """Properties for SchemaService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming.
        event_bus_name: EventBridge bus name for domain events.
        rest_api: Imported API Gateway REST API.
        authorizer_id: API Gateway authorizer ID from SSM.
        schema_table: Schema DynamoDB table.
        schema_table_name: Schema table name string.
        schema_domain_layer: Per-domain Lambda layer (domain-schema).
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    schema_table: dynamodb.ITable
    schema_table_name: str
    schema_domain_layer: lambda_.ILayerVersion
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class SchemaService(Construct):
    """Schema Service — API Lambda with DynamoDB access."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SchemaServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # Lambda factory. No VPC: nothing in this construct talks to OpenSearch since the
        # `schema-0001` discovery index was deleted.
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        # Alarm topic + escalator ARN, resolved once and shared by every managed queue
        # this construct creates. ``import_observability`` names its child construct
        # deterministically, so calling it per wiring method raises a duplicate-id
        # error — and would also duplicate the SSM lookups it exists to collapse.
        self._observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Transactional outbox: every schema event is recorded in the same
        # TransactWriteItems as the record it announces; the writer publishes and clears
        # it, and the sweep (the relay) publishes whatever the bus refused. CDK owns the
        # table, the sweep and its schedule, so nothing here is a runtime resource.
        self._outbox = EventOutbox(
            self,
            "SchemaOutbox",
            props=EventOutboxProps(
                name="schema-outbox",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                encryption_key=None,
                removal_policy=props.removal_policy,
                factory=self._factory,
                sweep_entry="backend/src/schema/workers/outbox_sweep",
                domain_layer=props.schema_domain_layer,
                metrics_service=SCHEMA_OUTBOX_SWEEP_SERVICE,
                event_bus_name=props.event_bus_name,
                alarm_topic=self._observability.alarm_topic,
                sweep_exclude=[
                    "**/__pycache__",
                    "**/*.pyc",
                    "**/tests/**",
                    "api/**",
                    "domain/**",
                    "infra/**",
                ],
            ),
        )

        # API Lambda
        self._api_fn = self._create_api_lambda(self._factory)
        self._outbox.grant_writer(self._api_fn.function)

        # Records each mount removal's path-removal plan (PathRemovalRequested). A recorder
        # only: withdrawing index paths is the content-index reconciler's job.
        self._path_removal_fn = self._create_path_removal_recorder(self._factory)
        self._wire_path_removal_events()

        # schema DynamoDB stream → name-history relay (block display names, tombstones)
        NameHistoryRelay(
            self,
            "NameHistoryRelay",
            NameHistoryRelayProps(
                factory=self._factory,
                table=props.schema_table,
                domain="schema",
                entry="backend/src/schema/workers/name_history_relay",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                domain_layer=props.schema_domain_layer,
                removal_policy=props.removal_policy,
            ),
        )

        # The V2 catalog seeder. Created HERE because this construct owns the table, the
        # domain layer that carries `domain.catalog`, and the SYSTEM-partition IAM fence — but
        # it is TRIGGERED from the hydration stack, which runs last, so the catalog lands after
        # every service that reads it exists.
        self._seeder_fn = self._create_catalog_seeder(self._factory)
        self._outbox.grant_writer(self._seeder_fn.function)
        # Deploy-time only: invoked by PipelineHydrationStack's CatalogSeederProvider,
        # which imports it by name from another stack, so DomainTagAspect's per-stack
        # Provider scan cannot see the link. Attributed explicitly instead.
        DomainTagAspect.tag(self._seeder_fn, PlatformObservability.DOMAIN_UNATTRIBUTED)

        # Grants
        self._grant_permissions()

    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        """Create the Schema API Lambda.

        Outside the VPC and on its own factory role: it reads and writes only the schema
        table and the app bus.
        """
        return factory.api_function(
            "SchemaApiFn",
            entry="backend/src/schema/api",
            handler="handler.handler",
            resource_path="schemas",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Schema Service API — V2 blocks, fields, profiles and mounts",
            domain_layer=self._props.schema_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                EnvVars.SCHEMA_TABLE_NAME: self._props.schema_table_name,
                OUTBOX_TABLE_ENV: self._outbox.table.table_name,
            },
        )

    def _create_catalog_seeder(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Seeds the V2 catalog — fields, blocks, majors, the mediaType axis and its profiles.

        `domain/catalog.py` declares 59 fields, 14 blocks and 9 profiles and nothing wrote any
        of it: a deployed environment answered `items: 0` on every V2 list route and refused
        `POST /compositions/resolve` with SCHEMA-001. Everything a tenant authored worked;
        everything the platform ships was absent.

        Records go to the ``SYSTEM`` sentinel partition ONCE (one declaration of
        `duration`, not one per tenant) and the repository merges them into every tenant's
        reads. The IAM fence therefore names that partition and nothing else: this function
        physically CANNOT write a tenant's rows, so a bug here can never mint tenant records.
        It is the only seeder, so it runs on its own factory role rather than a shared
        permission class of one.

        Invoked by a custom resource in the hydration stack; no CR here, or it would run during
        this stack's deploy rather than at the end of the deployment.
        """
        seeder = factory.worker_function(
            "CatalogSeederFn",
            entry="backend/src/schema/workers/seed_catalog",
            handler="handler.handler",
            function_name="schema-catalog-seeder",
            description=(
                "Seeds the V2 catalog (fields, blocks, majors, mediaType axis, profiles) "
                "into the SYSTEM partition — additive and idempotent"
            ),
            domain_layer=self._props.schema_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={
                EnvVars.SCHEMA_TABLE_NAME: self._props.schema_table_name,
                # Its announcements are recorded with the majors it writes.
                OUTBOX_TABLE_ENV: self._outbox.table.table_name,
                # EVENT_BUS_NAME is injected by LambdaFactory and must not be set here. The seeder
                # needs it because it ANNOUNCES each major it seeds (`BlockVersionPublished`) — the
                # signal that applies the catalog's physical mappings and opens its segment lanes.
                # Only the PutEvents grant below was missing, so the emit failed silently and the
                # catalog was INERT: its namespaces absent from a `dynamic: false` mapping (values
                # accepted, stored in `_source`, never indexed) and its four segment lanes without
                # an eligibility row, so no segment was ever indexed at all.
            },
        )
        seeder.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CatalogSeederAnnouncePublishedMajors",
                actions=["events:PutEvents"],
                resources=[
                    Stack.of(self).format_arn(
                        service="events",
                        resource="event-bus",
                        resource_name=self._props.event_bus_name,
                    )
                ],
            )
        )
        seeder.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CatalogSeederSystemPartitionOnly",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    # Retirement only (catalog.RETIRED_PROFILES): the profile row and its
                    # mounts. Fenced by the same LeadingKeys condition as every write here,
                    # so it can delete nothing outside the SYSTEM partition.
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                    "dynamodb:BatchGetItem",
                    "dynamodb:BatchWriteItem",
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[
                    self._props.schema_table.table_arn,
                    f"{self._props.schema_table.table_arn}/index/*",
                ],
                conditions={
                    # Only the SYSTEM tenant partition — never a real tenant's rows.
                    "ForAllValues:StringEquals": {
                        "dynamodb:LeadingKeys": ["TENANT#SYSTEM"],
                    },
                },
            )
        )
        return seeder

    def _create_path_removal_recorder(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Writes one ``PATHREMOVAL#`` row per announced mount removal.

        Not in the VPC and on no OpenSearch role: it only writes DynamoDB rows in its own
        table, and giving a recorder index access would let it change an index.
        """
        return factory.worker_function(
            "SchemaPathRemovalFn",
            entry="backend/src/schema/workers/path_removal",
            handler="handler.handler",
            function_name="schema-path-removal",
            description=(
                "Records the path-removal plan of each schema profile mount removal "
                "(PathRemovalRequested), idempotently"
            ),
            domain_layer=self._props.schema_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={
                EnvVars.SCHEMA_TABLE_NAME: self._props.schema_table_name,
            },
        )

    def _wire_path_removal_events(self) -> None:
        """Route the schema service's own `PathRemovalRequested` -> SQS -> the recorder."""
        observability = self._observability
        queue = ManagedQueue(
            self,
            "SchemaPathRemoval",
            ManagedQueueProps(
                name="schema-path-removal",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="schema",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._path_removal_fn.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=10, report_batch_item_failures=True)
        )

        app_bus_rule(
            self,
            "SchemaPathRemovalRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SchemaPathRemovalBus", self._props.event_bus_name
            ),
            description="Routes schema mount removals to the path-removal recorder",
            event_pattern=events.EventPattern(
                source=[SchemaSvcConst.EVENT_SOURCE],
                detail_type=[SchemaSvcConst.EventTypes.PATH_REMOVAL_REQUESTED],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

    def _grant_permissions(self) -> None:
        """Grant IAM permissions for DynamoDB + EventBridge publishing.

        Every grant targets the API function's own role. The function used to run as the
        shared OpenSearch FGAC role, so these statements landed on a role other functions
        also assume; that role is no longer involved.
        """

        # Schema table read-write
        self._props.schema_table.grant_read_write_data(self._api_fn.function)

        # The path-removal recorder only puts its own PATHREMOVAL# rows (conditional put).
        self._props.schema_table.grant_write_data(self._path_removal_fn.function)

        # GSI access on schema table
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{self._props.schema_table.table_arn}/index/*"],
            )
        )

        # Publish domain events (the Block* lifecycle family) to the shared app event bus.
        # Without this grant, `publish_event` (fire-and-forget — it swallows the
        # PutEvents AccessDenied) silently drops every schema event, so no
        # consumer (e.g. the Entity Service entity-type projection) ever runs.
        app_event_bus = events.EventBus.from_event_bus_name(
            self, "AppEventBus", self._props.event_bus_name
        )
        app_event_bus.grant_put_events_to(self._api_fn.function)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api(self) -> ApiLambdaConstruct:
        """The Schema API Lambda construct."""
        return self._api_fn

    @property
    def outbox(self) -> EventOutbox:
        """The schema domain's transactional event outbox."""
        return self._outbox
