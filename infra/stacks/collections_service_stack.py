"""CollectionsServiceStack — owns ``/collections`` plus the async workers.

Fully self-contained: shared resources (VPC, API Gateway + authorizer, the
collections table name/ARN/stream ARN, the OpenSearch endpoint and the per-function
category roles, the event bus) are resolved from SSM rather than cross-stack
references. The table itself and the OpenSearch categories live in ``DataPlaneStack``.

Eight Lambdas (design: Infrastructure). **Each has its own role** carrying only what
it uses; no function shares a role with another, so a grant added for one never
reaches the rest:

* ``collections-api`` — every route (``/collections`` + ``/collection-types``)
  behind the single custom authorizer. Creates and deletes purge schedules.
* ``collections-indexer`` — table stream → the collections and items indexes,
  external versioning, bulk failures reported per record.
* ``collections-relay`` — table stream → the event bus. Every Collections event
  leaves through it, with the row version.
* ``collections-path-rewrite`` — SQS ← ``CollectionMoved``. Rewrites descendants'
  ``path``; alarmed on ``PathRewriteLagSeconds``.
* ``collections-saved-match`` — SQS ← ``SavedMatchHit`` / ``Miss`` /
  ``BackfillCompleted``.
* ``collections-lifecycle`` — SQS ← the deletion and membership events of Assets,
  Connectors, Entities, Tenants, Users and Teams.
* ``collections-purge-due`` — SQS ← the EventBridge Scheduler group's one-shot schedules.
* ``collections-erasure-sweeper`` — SQS ← ``TenantDeletionRequested``.

Every queue has a dead-letter queue and alarms; every stream consumer has a DLQ.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from constants import CollectionsService, EnvVars, SSMPaths
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    core_vpc_subnet_attributes,
    import_observability,
)
from constructs.core.role_import import import_same_account_role
from constructs.data.buffered_subscription import (
    BufferedSubscription,
    BufferedSubscriptionProps,
)
from constructs.edge.rest_api import BaseApiGateway

# The domain-collections layer ships ``domain/`` + ``infra/``, so they are
# excluded from every function bundle.
_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]

# DynamoDB actions, by what a function does with the table. A function gets the
# union of the sets it needs and nothing else.
_READ = ["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query"]
_PUT = "dynamodb:PutItem"
_UPDATE = "dynamodb:UpdateItem"
_DELETE = ["dynamodb:DeleteItem", "dynamodb:BatchWriteItem"]
#: A guarded write is one ``TransactWriteItems``: its ``Update`` needs ``UpdateItem`` and its
#: ``ConditionCheck`` needs this (there is no IAM action for the transaction itself).
#: Used by a move's guards and a purge's root check.
_CONDITION_CHECK = "dynamodb:ConditionCheckItem"
#: Metadata only; the API's health probe calls ``describe_table``.
_DESCRIBE_TABLE = "dynamodb:DescribeTable"

_S3_TAGGING = ["s3:PutObjectTagging", "s3:GetObjectTagging"]

_CE = CollectionsService.ConsumedEvents

#: How long a table-stream consumer waits to fill a batch of 25 before it runs.
RELAY_BATCHING_WINDOW = Duration.seconds(0)
INDEXER_BATCHING_WINDOW = Duration.seconds(1)


@dataclass
class CollectionsServiceStackProps:
    """Properties for CollectionsServiceStack (cross-stack values via SSM)."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class CollectionsServiceStack(Stack):
    """Collections Service — API, indexer, relay and the event-driven workers."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CollectionsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props
        environment = props.environment
        resource_prefix = props.resource_prefix
        self._observability = import_observability(
            self,
            resource_prefix=resource_prefix,
            environment=environment,
        )
        # Every alarm in this stack notifies the platform alarm topic.
        self._alarm_topic = self._observability.alarm_topic

        # ── SSM lookups ──────────────────────────────────────────────
        table_arn = ssm.StringParameter.value_for_string_parameter(
            self, CollectionsService.SSMPaths.table_arn(resource_prefix, environment)
        )
        self._table_arn = table_arn
        table_name = ssm.StringParameter.value_for_string_parameter(
            self, CollectionsService.SSMPaths.table_name(resource_prefix, environment)
        )
        stream_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            CollectionsService.SSMPaths.table_stream_arn(resource_prefix, environment),
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        # Base URL for the share dialog's directory read. The SSM value includes the
        # ``/v1`` stage, which is exactly what shared_utilities.service_urls expects —
        # it appends a BARE path. Stripping the stage would resolve every internal
        # call to an unmatched route, and API Gateway answers 403 BEFORE the
        # authorizer runs, so the picker would silently come back empty.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        # Curated cover art lives in the managed Display bucket (presentation-art).
        self._display_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.display_bucket_name(resource_prefix, environment)
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )

        # ── Resource reconstruction ──────────────────────────────────
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=resource_prefix, environment=environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        # Import by ARN only (CDK forbids both tableArn and tableName); the ARN
        # carries the name for grants. The four indexes are declared so index-scoped
        # grants and the stream consumers resolve.
        #
        # ``encryption_key`` is not optional here. The table is created in
        # DataPlaneStack with a customer-managed key, and DynamoDB decrypts with
        # the CALLER's credentials — so every table grant below must also carry
        # kms:Decrypt / kms:GenerateDataKey. An imported table has no key unless it
        # is passed, so CDK silently issued DynamoDB-only grants and every write
        # failed at runtime with
        # ``KMS key access denied ... not authorized to perform: kms:Decrypt``.
        # ``_grant_table`` attaches both halves, and the stream event sources use
        # the key for the stream read.
        self._table_kms_key = kms.Key.from_key_arn(
            self,
            "TableKmsKey",
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
            ),
        )
        self._collections_table = dynamodb.Table.from_table_attributes(
            self,
            "CollectionsTable",
            table_arn=table_arn,
            table_stream_arn=stream_arn,
            global_indexes=[
                CollectionsService.GSI_BY_PARENT,
                CollectionsService.GSI_BY_OWNER,
                CollectionsService.GSI_BY_GRANTEE,
                CollectionsService.GSI_BY_REF,
            ],
            encryption_key=self._table_kms_key,
        )

        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        self._domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="collections",
            resource_prefix=resource_prefix,
            environment=environment,
        )
        self._opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=environment,
            resource_prefix=resource_prefix,
        )

        self._event_bus = events.EventBus.from_event_bus_name(
            self, "AppEventBus", props.event_bus_name
        )

        self._common_env = {CollectionsService.TABLE_ENV_VAR: table_name}
        # Both client keys are REQUIRED by the layer's get_client(), which reads them
        # with os.environ[...] and raises KeyError otherwise.
        self._opensearch_env = {
            "OPENSEARCH_ENDPOINT": opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "OPENSEARCH_COLLECTION_INDEX": OsConst.INDEX_COLLECTIONS,
            "OPENSEARCH_COLLECTION_ITEMS_INDEX": OsConst.INDEX_COLLECTION_ITEMS,
        }

        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

        # EventBridge Scheduler: the group for one-shot purge schedules, the role
        # Scheduler assumes to deliver to the purge queue, and the queue itself.
        self._create_purge_scheduling()

        self._api_gateway_endpoint = api_gateway_endpoint
        self._create_api(rest_api, authorizer_id, api_gateway_endpoint)
        self._create_indexer()
        self._create_relay()
        self._create_path_rewrite()
        self._create_saved_match()
        self._create_lifecycle()
        self._create_purge()
        self._create_erasure_sweeper()
        self._large_collection_alarm()

        self._create_api_deployment()
        self._create_outputs()

    # -- shared helpers ----------------------------------------------------

    def _os_role(self, category: str) -> iam.IRole:
        """The OpenSearch FGAC role of one category, imported by name from SSM.

        Each function that touches OpenSearch runs as its own category's role
        (``DataPlaneStack`` maps it to exactly the indexes and actions that function
        needs), so no two functions share a role.
        """
        arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                self._props.resource_prefix, self._props.environment, category
            ),
        )
        return import_same_account_role(self, f"OsRole-{category}", arn)

    def _grant_table(self, grantee: iam.IGrantable, actions: list[str]) -> None:
        """Grant exactly ``actions`` on the table and its indexes, plus the key use.

        Hand-built (instead of ``grant_read_write_data``) so a function that only
        updates rows cannot also delete them.
        """
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=actions,
            resource_arns=[self._table_arn, f"{self._table_arn}/index/*"],
        )
        writes = any(a.split(":")[1] not in {"GetItem", "BatchGetItem", "Query"} for a in actions)
        self._table_kms_key.grant(
            grantee,
            *(
                ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*"]
                if writes
                else ["kms:Decrypt"]
            ),
        )

    def _grant_art_tagging(self, grantee: iam.IGrantable) -> None:
        """Tag (never read, write or delete) presentation-art objects for reclamation.

        The Display bucket's lifecycle rule reclaims only objects tagged
        ``medialake-superseded``, so releasing a cover means tagging it. Without this
        a purged collection's upload covers are orphaned forever.
        """
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=_S3_TAGGING,
            resource_arns=[f"arn:aws:s3:::{self._display_bucket_name}/tenant/*"],
        )

    def _grant_art_erasure(self, grantee: iam.IGrantable) -> None:
        """Delete every object and version under ``tenant/`` (tenant erasure), and list only there.

        The list is allowed only for keys starting ``tenant/``; the delete is on ``tenant/*``.
        Nothing else in the Display bucket is reachable.
        """
        bucket_arn = f"arn:aws:s3:::{self._display_bucket_name}"
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=["s3:ListBucket", "s3:ListBucketVersions"],
            resource_arns=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["tenant/*"]}},
        )
        iam.Grant.add_to_principal(
            grantee=grantee,
            actions=["s3:DeleteObject", "s3:DeleteObjectVersion"],
            resource_arns=[f"{bucket_arn}/tenant/*"],
        )

    def _depth_alarm(self, construct_id: str, name: str, queue: sqs.IQueue) -> cloudwatch.Alarm:
        """Alarm when a work queue holds more visible messages than it should.

        The DLQ alarms (``ManagedQueue``) only see failures; a consumer that is down
        or throttled fails nothing and lets the queue grow. Missing data is not
        breaching: SQS publishes no datapoint for an idle queue.
        """
        alarm = cloudwatch.Alarm(
            self,
            construct_id,
            alarm_name=(f"{self._props.resource_prefix}-{self._props.environment}-{name}-visible"),
            alarm_description=(
                f"{name} holds more than {CollectionsService.QUEUE_DEPTH_ALARM_THRESHOLD} "
                "visible messages: its consumer is down, throttled or too slow."
            ),
            metric=queue.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(5), statistic="Maximum"
            ),
            threshold=CollectionsService.QUEUE_DEPTH_ALARM_THRESHOLD,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=3,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._alarm_topic))
        return alarm

    def _stream_dlq(self, construct_id: str, name: str) -> ManagedDeadLetterQueue:
        """The failure destination of one table-stream consumer, alarmed and escalated."""
        return ManagedDeadLetterQueue(
            self,
            construct_id,
            props=ManagedDeadLetterQueueProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="collections",
                alarm_topic=self._alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        )

    def _stream_source(
        self,
        dlq: ManagedDeadLetterQueue,
        sort_keys: list[tuple[str, str]],
        *,
        max_batching_window: Duration,
    ) -> lambda_events.DynamoEventSource:
        """A table-stream event source filtered on sort keys.

        ``sort_keys`` is ``("equals" | "prefix", value)``. Only these rows reach the
        function; the others (favorites, types, erasure checkpoints) never invoke it.
        """
        filters = []
        for mode, value in sort_keys:
            rule = (
                lambda_.FilterRule.is_equal(value)
                if mode == "equals"
                else lambda_.FilterRule.begins_with(value)
            )
            filters.append(
                lambda_.FilterCriteria.filter({"dynamodb": {"Keys": {"SK": {"S": rule}}}})
            )
        return lambda_events.DynamoEventSource(
            self._collections_table,
            starting_position=lambda_.StartingPosition.TRIM_HORIZON,
            batch_size=25,
            max_batching_window=max_batching_window,
            retry_attempts=3,
            bisect_batch_on_error=True,
            report_batch_item_failures=True,
            on_failure=lambda_events.SqsDlq(dlq.queue),
            filters=filters,
        )

    def _worker(
        self,
        construct_id: str,
        *,
        name: str,
        entry: str,
        description: str,
        execution_role: iam.IRole | None = None,
        environment_variables: dict[str, str] | None = None,
    ) -> PythonLambdaConstruct:
        """One worker Lambda. Without ``execution_role`` the factory creates a role for it alone."""
        needs_search = execution_role is not None
        return self._factory.worker_function(
            construct_id,
            function_name=name,
            entry=entry,
            domain_layer=self._domain_layer,
            layers_extra=[self._opensearch_layer] if needs_search else None,
            execution_role=execution_role,
            vpc=True,
            environment_variables={
                **self._common_env,
                **(self._opensearch_env if needs_search else {}),
                **(environment_variables or {}),
            },
            description=description,
            exclude=_EXCLUDE,
        )

    def _subscribe(
        self,
        construct_id: str,
        *,
        name: str,
        function: lambda_.IFunction,
        event_pattern: events.EventPattern,
        max_concurrency: int,
    ) -> BufferedSubscription:
        """Rule → managed queue (with DLQ and alarms) → the function, plus a depth alarm."""
        subscription = BufferedSubscription(
            self,
            construct_id,
            BufferedSubscriptionProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="collections",
                event_bus=self._event_bus,
                event_pattern=event_pattern,
                function=function,
                observability=self._observability,
                max_concurrency=max_concurrency,
            ),
        )
        self._depth_alarm(f"{construct_id}DepthAlarm", name, subscription.queue)
        return subscription

    # -- purge scheduling --------------------------------------------------

    def _create_purge_scheduling(self) -> None:
        """The Scheduler group, the delivery role and the queue the purge worker reads.

        A root deletion creates a one-shot schedule in this group for
        ``deletedAt + 30 days``; recovery deletes it. The group name starts with
        ``{prefix}-{env}-`` so the Deprovision sweeper's ``schedule/*/{prefix}-{env}-*``
        grant reaches every schedule created at runtime. The API registers each schedule
        with ``RuntimeResourceRegistry`` when it creates it (T3.6).
        """
        prefix = self._props.resource_prefix
        env = self._props.environment
        self._purge_group_name = f"{prefix}-{env}-{CollectionsService.PURGE_SCHEDULE_GROUP_SUFFIX}"
        self._purge_group = scheduler.CfnScheduleGroup(
            self,
            "PurgeScheduleGroup",
            name=self._purge_group_name,
        )
        # The schedule target is a queue, not the function: a delivery Scheduler could
        # not make is retried and then dead-lettered like every other event here, and
        # the purge worker keeps the same partial-batch contract as the other consumers.
        self._purge_queue = ManagedQueue(
            self,
            "PurgeQueue",
            ManagedQueueProps(
                name=CollectionsService.PURGE_QUEUE,
                environment=env,
                resource_prefix=prefix,
                domain="collections",
                alarm_topic=self._alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                # A purge works through a subtree in checkpointed batches and may run
                # to the function timeout; the visibility timeout is a multiple of it.
                visibility_timeout=Duration.minutes(30),
            ),
        )
        self._depth_alarm(
            "PurgeQueueDepthAlarm", CollectionsService.PURGE_QUEUE, self._purge_queue.queue
        )
        self._purge_delivery_role = iam.Role(
            self,
            "PurgeScheduleDeliveryRole",
            assumed_by=iam.ServicePrincipal(
                "scheduler.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
            description="EventBridge Scheduler delivers collection purge schedules to the purge queue",
        )
        self._purge_queue.queue.grant_send_messages(self._purge_delivery_role)

    # -- collections-api ---------------------------------------------------

    def _create_api(self, rest_api, authorizer_id: str, api_gateway_endpoint: str) -> None:
        self._api = self._factory.api_function(
            "CollectionsApi",
            entry="backend/src/collections/api",
            handler="handler.handler",
            resource_path="collections",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            domain_layer=self._domain_layer,
            description="Collections Service API",
            exclude=_EXCLUDE,
            layers_extra=[self._opensearch_layer],
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_API),
            vpc=True,
            environment_variables={
                **self._common_env,
                **self._opensearch_env,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # Curated cover art (presentation-art). Stored in the managed
                # Display bucket and served at /media/display/*; never registered
                # as an Asset, so it cannot reach asset search or count toward a
                # collection's item count.
                "DISPLAY_BUCKET": self._display_bucket_name,
                # One-shot purge schedules (design: Hierarchy, Delete).
                "COLLECTIONS_PURGE_SCHEDULE_GROUP": self._purge_group_name,
                "COLLECTIONS_PURGE_QUEUE_ARN": self._purge_queue.queue.queue_arn,
                "COLLECTIONS_PURGE_DELIVERY_ROLE_ARN": self._purge_delivery_role.role_arn,
            },
        )
        fn = self._api.function

        # The service reads and writes rows. It publishes nothing: the relay reads the
        # stream and publishes, so a bus failure cannot drop an event (design: Events).
        self._grant_table(fn, [*_READ, _PUT, _UPDATE, *_DELETE, _CONDITION_CHECK])

        # Metadata only, no item access, and on the table itself (not its indexes, and
        # not ``*``). ``GET /collections/health`` probes the table with
        # ``describe_table`` to prove it exists and the role reaches it without
        # reading a row. Only this function serves that route, so the workers do not
        # get it. Its absence made the domain report ``error`` on a healthy
        # deployment — found by the post-deploy health check.
        iam.Grant.add_to_principal(
            grantee=fn,
            actions=[_DESCRIBE_TABLE],
            resource_arns=[self._table_arn],
        )

        # PUT/DELETE /collections/{id}/cover-art/{slot}. Tenant confinement is NOT
        # in this policy: one API role serves every tenant, so there is no single
        # prefix to scope to. It comes from the key being derived from the
        # authenticated request context in shared_utilities.display_art. The
        # bucket policy's job is keeping principals with accidental broad
        # PutObject (pipeline roles) out entirely; see DisplayBucket.
        #
        # The tagging actions are load-bearing: replacing a cover TAGS the previous
        # object and the bucket's lifecycle rule reclaims what is tagged.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsWritePresentationArt",
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:DeleteObject",
                    "s3:PutObjectTagging",
                    "s3:GetObjectTagging",
                    "s3:DeleteObjectTagging",
                ],
                resources=[f"arn:aws:s3:::{self._display_bucket_name}/tenant/*"],
            )
        )

        # Purge schedules: create on delete (update when a leftover one exists), delete on
        # recover. Only in this group, and the role it hands to Scheduler is only the
        # delivery role.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsPurgeSchedules",
                actions=[
                    "scheduler:CreateSchedule",
                    "scheduler:UpdateSchedule",
                    "scheduler:DeleteSchedule",
                ],
                resources=[
                    f"arn:aws:scheduler:{self.region}:{self.account}:schedule/"
                    f"{self._purge_group.name}/*"
                ],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsPassPurgeDeliveryRole",
                actions=["iam:PassRole"],
                resources=[self._purge_delivery_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}},
            )
        )

        # GET /collections/shareable-principals reads the user and team directories
        # over SigV4 so that PICKING a principal needs only the permission to share,
        # not the tenant-wide authority to enumerate users. Scoped to those two exact
        # list routes — read-only, no detail routes, no write methods. The capability
        # ceiling on top of this is the ``collections-service`` entry in
        # ``_seed_service_registry`` (api_stack.py), which grants list capabilities
        # only; this IAM grant is network reachability, that grant is authority, and
        # both are required.
        for route in ("users", "teams"):
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:aws:execute-api:{self.region}:{self.account}:*/v1/GET/{route}"
                    ],
                )
            )

        # The caller's team role comes from GET /teams/{id}/admin-check, the one Teams route the
        # Teams service guard lets this identity call besides the two list routes above.
        # A cover's asset is checked, a type's metadata is validated against its Schema block, and
        # a type's item rules read the media type of the assets being added. All go over SigV4 as
        # ``collections-service``: ``GET /schemas/blocks/by-namespace/{ns}`` and
        # ``.../{blockId}/versions/{major}/artifact`` (``schemas:read``) and the batch
        # ``POST /assets/resolve`` (``assets:read``, which also confirms an added asset exists) and
        # ``POST /entities/batch-get`` (``entities:read``). The capability ceiling is the
        # ``collections-service`` entry in ``_seed_service_registry`` (api_stack.py); this grant is
        # network reachability, that one is authority, and both are required.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/teams/*/admin-check",
                    # The tenant's collection settings, from the Tenants API (``tenants.settings:read``).
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/tenants/*/settings",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks/*",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/v1/assets/resolve",
                    # An added entity is confirmed to exist (``entities:read``), 100 ids a call.
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/v1/entities/batch-get",
                ],
            )
        )

        # Rules: the service registers, backfills, previews and deregisters a rule's saved
        # match in Search with its own identity. Network reachability only: the authority is
        # ``search.saved-matches:write`` in the ``collections-service`` ceiling (api_stack.py).
        for method, search_path in (
            ("PUT", "saved-matches/*"),
            ("DELETE", "saved-matches/*"),
            ("POST", "saved-matches/*"),
        ):
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:aws:execute-api:{self.region}:{self.account}:*/*/{method}/v1/search/{search_path}"
                    ],
                )
            )

        # ``/collection-types`` is a second top-level resource served by the same
        # Lambda; the factory wires one resource_path, so attach the other here.
        self._attach_collection_types_resource(rest_api, authorizer_id)

    # -- collections-indexer -----------------------------------------------

    def _create_indexer(self) -> None:
        self._indexer = self._worker(
            "CollectionsIndexerFn",
            name="collections-indexer",
            entry="backend/src/collections/workers/indexer",
            description="Collections indexer — table stream to the collections and items indexes",
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_INDEXER),
        )
        # Core rows feed the collections index, item rows feed the items index. Rule,
        # favorite and type rows are not indexed.
        self._indexer.function.add_event_source(
            self._stream_source(
                self._stream_dlq("IndexerDlq", "collections-indexer"),
                [("equals", CollectionsService.CORE_SORT_KEY), ("prefix", "ITEM#")],
                # A search index may lag a second; waiting longer to fill a batch of 25 only adds delay.
                max_batching_window=INDEXER_BATCHING_WINDOW,
            )
        )

    # -- collections-relay -------------------------------------------------

    def _create_relay(self) -> None:
        self._relay = self._worker(
            "CollectionsRelayFn",
            name="collections-relay",
            entry="backend/src/collections/workers/relay",
            description="Collections relay — table stream to the event bus, with the row version",
        )
        # The relay's whole job is the bus, and it reads nothing else.
        self._event_bus.grant_put_events_to(self._relay.function)
        self._relay.function.add_event_source(
            self._stream_source(
                self._stream_dlq("RelayDlq", "collections-relay"),
                [
                    ("equals", CollectionsService.CORE_SORT_KEY),
                    ("prefix", CollectionsService.ITEM_SK_PREFIX),
                    ("prefix", CollectionsService.RULE_SK_PREFIX),
                ],
                # No wait: an event is published as soon as the stream delivers the row. Waiting up
                # to 5 s to fill a batch of 25 delayed every create's access event by that long.
                max_batching_window=RELAY_BATCHING_WINDOW,
            )
        )

    # -- collections-path-rewrite ------------------------------------------

    def _create_path_rewrite(self) -> None:
        self._path_rewrite = self._worker(
            "CollectionsPathRewriteFn",
            name="collections-path-rewrite",
            entry="backend/src/collections/workers/path_rewrite",
            description="Collections path rewrite worker — rewrites descendants after a move",
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_PATH_REWRITE),
            environment_variables={
                "POWERTOOLS_METRICS_NAMESPACE": CollectionsService.PATH_REWRITE_METRIC_NAMESPACE,
                "POWERTOOLS_SERVICE_NAME": CollectionsService.PATH_REWRITE_METRIC_SERVICE,
            },
        )
        # Reads the moved collection and its descendants and writes ``path`` on core rows,
        # conditionally on the row it read and on the moved collection's version (one
        # transaction). It never creates or deletes a row.
        self._grant_table(self._path_rewrite.function, [*_READ, _UPDATE, _CONDITION_CHECK])
        self._path_rewrite_lag_alarm()
        self._subscribe(
            "PathRewriteSubscription",
            name="collections-path-rewrite",
            function=self._path_rewrite.function,
            event_pattern=events.EventPattern(
                source=[CollectionsService.EVENT_SOURCE],
                detail_type=[_CE.COLLECTION_MOVED],
            ),
            max_concurrency=5,
        )

    def _path_rewrite_lag_alarm(self) -> None:
        """Alarm when a move takes longer than the accepted window to reach its descendants.

        Until the rewrite finishes, descendants are evaluated against their old paths (design:
        Access). The window is accepted and bounded by this alarm. Missing data is not breaching:
        the worker publishes nothing while no move happens. A rewrite that never completes is
        caught by the queue's age and dead-letter alarms.
        """
        alarm = cloudwatch.Alarm(
            self,
            "PathRewriteLagAlarm",
            alarm_name=(
                f"{self._props.resource_prefix}-{self._props.environment}"
                "-collections-path-rewrite-lag"
            ),
            alarm_description=(
                "A collection move was not rewritten into its descendants' paths within "
                f"{CollectionsService.PATH_REWRITE_LAG_ALARM_SECONDS}s. Descendants are "
                "evaluated against their old paths until it finishes. Check the "
                "collections-path-rewrite function and its queue."
            ),
            metric=cloudwatch.Metric(
                namespace=CollectionsService.PATH_REWRITE_METRIC_NAMESPACE,
                metric_name=CollectionsService.PATH_REWRITE_LAG_METRIC,
                dimensions_map={"service": CollectionsService.PATH_REWRITE_METRIC_SERVICE},
                period=Duration.minutes(5),
                statistic="Maximum",
            ),
            threshold=CollectionsService.PATH_REWRITE_LAG_ALARM_SECONDS,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=2,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._alarm_topic))
        self._depth_limit_alarm()

    def _depth_limit_alarm(self) -> None:
        """Alarm when the path rewrite leaves a descendant on its old path for being too deep.

        The move-time depth check reads a lagging index, so a deeper subtree can slip past it.
        The worker then refuses to rewrite that branch and flags it ``path_rewrite_blocked``
        (access to it fails closed). Someone has to move it or accept it.
        """
        alarm = cloudwatch.Alarm(
            self,
            "PathRewriteDepthLimitAlarm",
            alarm_name=(
                f"{self._props.resource_prefix}-{self._props.environment}"
                "-collections-path-rewrite-depth-limit"
            ),
            alarm_description=(
                "A collection move would put descendants past the depth limit. They were left "
                "on their old path and flagged path_rewrite_blocked; access to them is not "
                "found for non-admins until they are moved. See the collections-path-rewrite logs."
            ),
            metric=cloudwatch.Metric(
                namespace=CollectionsService.PATH_REWRITE_METRIC_NAMESPACE,
                metric_name=CollectionsService.PATH_REWRITE_DEPTH_METRIC,
                dimensions_map={"service": CollectionsService.PATH_REWRITE_METRIC_SERVICE},
                period=Duration.minutes(5),
                statistic="Sum",
            ),
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._alarm_topic))

    def _large_collection_alarm(self) -> None:
        """Alarm when a collection holds more than 100000 items.

        Items per collection are not capped (decided), and a catch-all rule can pour a whole
        tenant into one collection, so this is the signal. The metric is written (at most once per
        collection per 10 minutes) after items are added by hand or by a rule. Missing data is
        not breaching: nothing is written while no collection is that large.
        """
        alarm = cloudwatch.Alarm(
            self,
            "LargeCollectionAlarm",
            alarm_name=(
                f"{self._props.resource_prefix}-{self._props.environment}"
                "-collections-large-collection"
            ),
            alarm_description=(
                f"A collection holds more than {CollectionsService.LARGE_COLLECTION_ITEMS} items. "
                "Items per collection are not capped; check for a catch-all rule or a runaway "
                "import (the log line names the tenant and collection)."
            ),
            metric=cloudwatch.Metric(
                namespace=CollectionsService.METRIC_NAMESPACE,
                metric_name=CollectionsService.LARGE_COLLECTION_METRIC,
                dimensions_map={"service": CollectionsService.METRIC_SERVICE},
                period=Duration.minutes(15),
                statistic="Sum",
            ),
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._alarm_topic))

    # -- collections-saved-match -------------------------------------------

    def _create_saved_match(self) -> None:
        self._saved_match = self._worker(
            "CollectionsSavedMatchFn",
            name="collections-saved-match",
            entry="backend/src/collections/workers/saved_match",
            description="Collections saved-match consumer — applies Search hits, misses and backfills",
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_SAVED_MATCH),
        )
        # Item rows are created, updated and deleted; rule rows are updated (state,
        # sweep) and deleted, with the core row's ``rule_count`` in the same transaction.
        # Nothing is bulk-deleted.
        self._grant_table(
            self._saved_match.function, [*_READ, _PUT, _UPDATE, "dynamodb:DeleteItem"]
        )
        subscription = self._subscribe(
            "SavedMatchSubscription",
            name="collections-saved-match",
            function=self._saved_match.function,
            event_pattern=events.EventPattern(
                source=[_CE.SEARCH_EVENT_SOURCE],
                detail_type=[
                    _CE.SAVED_MATCH_HIT,
                    _CE.SAVED_MATCH_MISS,
                    _CE.SAVED_MATCH_BACKFILL_COMPLETED,
                    _CE.SAVED_MATCH_FAILED,
                ],
            ),
            max_concurrency=10,
        )
        # The consumer's own queue also carries the rule jobs (sweep and delete): the worker
        # queues its continuation there and the API queues a rule delete. The worker finds the
        # queue from the record's ``eventSourceARN``; the API reads it from its environment.
        subscription.queue.grant_send_messages(self._saved_match.function)
        subscription.queue.grant_send_messages(self._api.function)
        self._api.function.add_environment(
            "COLLECTIONS_SAVED_MATCH_QUEUE_URL", subscription.queue.queue_url
        )

    # -- collections-lifecycle ---------------------------------------------

    def _create_lifecycle(self) -> None:
        self._lifecycle = self._worker(
            "CollectionsLifecycleFn",
            name="collections-lifecycle",
            entry="backend/src/collections/workers/lifecycle",
            description="Collections lifecycle consumer — item cleanup, owner rehoming, grant cleanup",
        )
        # Queries by-ref, by-owner and by-grantee; rewrites owners, grants and covers with
        # conditional updates; deletes item rows and favorites; writes the surviving
        # entity's item row when an entity merge repoints an item (a conditional put).
        # Every resulting event leaves through the relay, so it publishes nothing.
        self._grant_table(self._lifecycle.function, [*_READ, _PUT, _UPDATE, *_DELETE])
        self._subscribe(
            "LifecycleSubscription",
            name="collections-lifecycle",
            function=self._lifecycle.function,
            event_pattern=events.EventPattern(
                source=[
                    _CE.ASSET_EVENT_SOURCE,
                    _CE.CONNECTOR_EVENT_SOURCE,
                    _CE.ENTITY_EVENT_SOURCE,
                    _CE.TENANTS_EVENT_SOURCE,
                    _CE.USERS_EVENT_SOURCE,
                    _CE.TEAMS_EVENT_SOURCE,
                ],
                detail_type=[
                    _CE.ASSET_PERMANENTLY_DELETED,
                    _CE.OBJECT_DELETED,
                    _CE.ENTITY_DELETED,
                    _CE.ENTITY_MERGED,
                    _CE.MEMBER_REMOVED,
                    _CE.USER_DELETED,
                    _CE.TEAM_DELETED,
                ],
            ),
            max_concurrency=5,
        )

    # -- collections-purge -------------------------------------------------

    def _create_purge(self) -> None:
        self._purge = self._worker(
            "CollectionsPurgeFn",
            name="collections-purge",
            entry="backend/src/collections/workers/purge",
            description="Collections purge worker — removes an expired deleted subtree",
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_PURGE),
            environment_variables={
                # Search deregistration of a rule's saved match (a signed owner call).
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
                # Cover uploads are tagged for reclamation in the Display bucket.
                "DISPLAY_BUCKET": self._display_bucket_name,
                # The schedule it deletes when a purge ends (and its registry row).
                "COLLECTIONS_PURGE_SCHEDULE_GROUP": self._purge_group_name,
                "COLLECTIONS_PURGE_QUEUE_ARN": self._purge_queue.queue.queue_arn,
                "COLLECTIONS_PURGE_DELIVERY_ROLE_ARN": self._purge_delivery_role.role_arn,
            },
        )
        # Reads, claims the root and stamps descendants (UpdateItem), keeps a cover to tag
        # (UpdateItem), removes rows (DeleteItem, BatchWriteItem), and checks the root inside
        # a delete transaction (ConditionCheckItem). It puts no row.
        self._grant_table(self._purge.function, [*_READ, _UPDATE, *_DELETE, _CONDITION_CHECK])
        self._grant_art_tagging(self._purge.function)
        # A schedule is one-shot; the worker deletes the schedule of a root it purged
        # or found recovered. Only this group.
        self._purge.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsDeletePurgeSchedule",
                actions=["scheduler:DeleteSchedule"],
                resources=[
                    f"arn:aws:scheduler:{self.region}:{self.account}:schedule/"
                    f"{self._purge_group.name}/*"
                ],
            )
        )
        # DELETE /search/saved-matches/{ownerRef}: the one write the purge makes on Search.
        # Network reachability only; the authority is the collections-service ceiling.
        self._purge.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsDeregisterSavedMatches",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/DELETE/"
                    "v1/search/saved-matches/*"
                ],
            )
        )
        # ``report_batch_item_failures=True`` is written literally so the platform
        # invariant that scans for it can see it.
        self._purge.function.add_event_source(
            lambda_events.SqsEventSource(
                self._purge_queue.queue,
                batch_size=1,
                max_concurrency=5,
                report_batch_item_failures=True,
            )
        )

    # -- collections-erasure-sweeper ---------------------------------------

    def _create_erasure_sweeper(self) -> None:
        self._erasure = self._worker(
            "CollectionsErasureSweeperFn",
            name="collections-erasure-sweeper",
            entry="backend/src/collections/workers/erasure_sweeper",
            description="Collections erasure sweeper — erases a deleted tenant's collections",
            execution_role=self._os_role(CollectionsService.FGAC_CATEGORY_ERASURE),
            environment_variables={"DISPLAY_BUCKET": self._display_bucket_name},
        )
        # Pages through the tenant's partition prefix and checkpoints in one row under
        # the tenant's erasure key, so it needs the full row lifecycle.
        self._grant_table(self._erasure.function, [*_READ, _PUT, _UPDATE, *_DELETE])
        self._grant_art_erasure(self._erasure.function)
        # It acknowledges with ``TenantDataErased``.
        self._event_bus.grant_put_events_to(self._erasure.function)
        self._subscribe(
            "ErasureSubscription",
            name="collections-erasure",
            function=self._erasure.function,
            event_pattern=events.EventPattern(
                source=[_CE.TENANTS_EVENT_SOURCE],
                detail_type=[_CE.TENANT_DELETION_REQUESTED],
            ),
            max_concurrency=2,
        )

    # -- helpers -----------------------------------------------------------

    def _attach_collection_types_resource(self, rest_api, authorizer_id: str) -> None:
        """Wire ``/collection-types`` (+ ``/{typeId}``) onto the same Lambda.

        Collection types are a small tenant-config surface served by the same
        Lambda; giving them their own top-level resource keeps the URL honest
        rather than nesting them under a collection id.

        The authorizer is applied by L1 override (``CfnMethod``) — the same
        mechanism ``ApiLambdaConstruct`` uses — because the shared authorizer is
        resolved from SSM as a bare id, and CDK's L2 ``Authorizer`` cannot be
        constructed from one.
        """
        from aws_cdk import aws_apigateway as apigw

        integration = apigw.LambdaIntegration(
            self._api.function, proxy=True, allow_test_invoke=False
        )

        types_resource = rest_api.root.add_resource("collection-types")
        type_id_resource = types_resource.add_resource("{typeId}")
        schema_resource = type_id_resource.add_resource("schema")

        created: list[apigw.Method] = []
        for resource, methods in (
            (types_resource, ("GET", "POST")),
            (type_id_resource, ("GET", "PATCH", "DELETE")),
            (schema_resource, ("GET",)),
        ):
            for method in methods:
                created.append(resource.add_method(method, integration))

        for method_construct in created:
            cfn_method = method_construct.node.default_child
            if cfn_method is not None:
                cfn_method.authorization_type = "CUSTOM"
                cfn_method.authorizer_id = authorizer_id

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment so the routes go live."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="CollectionsServiceStack",
            depends_on=[self._api],
        )

    def _create_outputs(self) -> None:
        for output_id, function, description in (
            ("CollectionsApiFunctionName", self._api, "Collections Service API"),
            ("CollectionsIndexerFunctionName", self._indexer, "Collections indexer"),
            ("CollectionsRelayFunctionName", self._relay, "Collections relay"),
        ):
            CfnOutput(
                self,
                output_id,
                value=function.function.function_name,
                description=f"{description} Lambda function name",
            )

    # -- accessors ---------------------------------------------------------

    @property
    def api_function(self) -> ApiLambdaConstruct:
        """The Collections API Lambda construct."""
        return self._api
