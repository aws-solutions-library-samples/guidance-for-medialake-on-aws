"""CDK stack for the Audit Service.

Deploys:
- Audit Worker Lambda (SQS → DynamoDB + the activity-events OpenSearch index)
- Audit Retry Worker Lambda (SQS → OpenSearch re-index)
- Activity Export worker (async, writes CSV/NDJSON to the runtime-data bucket)
- Audit API Lambda, mounted on /activity (list, facets, get, export)
- EventBridge rule to capture all domain events
- API Gateway deployment trigger

Retention: DynamoDB records expire via the table's NATIVE TTL on ``expires_at``
(no sweep Lambda); the hot index ages out under ISM; the Iceberg ``events``
table keeps everything.
"""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_ssm as ssm

from constants import ColdTier, EnvVars, SSMPaths
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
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
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class AuditServiceStackProps:
    """Properties for AuditServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Days an audit record is kept in DynamoDB (its TTL), from ``audit`` config.
    record_retention_days: int = OsConst.AUDIT_RECORD_DEFAULT_RETENTION_DAYS
    #: On tenant deletion: ``erase`` or ``retain`` the tenant's audit data.
    tenant_deletion: str = "erase"


class AuditServiceStack(Stack):
    """Audit Service stack — owns the /activity API and audit event processing.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AuditServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        resource_prefix = props.resource_prefix
        environment = props.environment

        # Shared by every managed queue in this stack, so the dead-letter alarms all
        # land on the one platform topic. Imported from SSM rather than passed from
        # CoreStack to avoid making CoreStack a build-time dependency of every
        # service stack.
        observability = import_observability(
            self,
            resource_prefix=resource_prefix,
            environment=environment,
        )

        # --- SSM lookups ---
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        activity_audit_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, OsConst.CATEGORY_ACTIVITY_AUDIT
            ),
        )
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        # The shared runtime-data bucket hosts export files under this domain's
        # own prefix (``activity-exports/``); the boundary is the prefix, so the
        # grants below are prefix-scoped, never ``bucket/*``.
        runtime_data_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(resource_prefix, environment)
        )
        runtime_data_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_arn(resource_prefix, environment)
        )

        # --- Service-owned resources ---
        from aws_cdk import aws_kms as kms

        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            EncryptionType,
        )

        encryption_key = kms.Key.from_key_arn(self, "KmsKey", kms_key_arn)

        audit_table_construct = DynamoDBTable(
            self,
            "AuditTable",
            props=DynamoDBTableProps(
                table_name="audit",
                environment=environment,
                resource_prefix=resource_prefix,
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=encryption_key,
                # Native TTL replaces the former daily full-table purge Scan: the
                # ingest worker stamps `expires_at` (epoch seconds) on every record.
                time_to_live_attribute="expires_at",
                removal_policy=props.removal_policy,
            ),
        )
        audit_table = audit_table_construct.table

        audit_ingest_mq = ManagedQueue(
            self,
            "AuditIngest",
            ManagedQueueProps(
                name="audit-ingest",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="audit",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        audit_ingest_queue = audit_ingest_mq.queue

        # The archiver's buffer: a minute of events becomes one Iceberg commit.
        archive_queue = ManagedQueue(
            self,
            "AuditArchive",
            ManagedQueueProps(
                name="audit-archive",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="audit",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Throttled receives of the single-flight archiver count here.
                max_receive_count=ColdTier.AUDIT_ARCHIVE_MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.minutes(6),
                removal_policy=props.removal_policy,
            ),
        ).queue

        # ManagedQueue owns the retry DLQ alarm. The local one it replaces was
        # threshold > 1 — a single dropped audit record never fired it — and had no
        # action, so nothing would have been notified either way.
        audit_retry_mq = ManagedQueue(
            self,
            "AuditIndexRetry",
            ManagedQueueProps(
                name="audit-index-retry",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="audit",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=5,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        audit_retry_queue = audit_retry_mq.queue

        # --- Resource reconstruction (shared infra from SSM) ---
        activity_audit_role = import_same_account_role(
            self, "ActivityAuditOsRole", activity_audit_role_arn
        )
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

        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        audit_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="audit",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._domain_layer = audit_domain_layer

        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # --- LambdaFactory ---
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

        # Shared env vars
        common_env = {
            "OPENSEARCH_ENDPOINT": opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "AUDIT_TABLE_NAME": audit_table.table_name,
        }

        # --- Lambda functions ---

        # 1. Audit Worker
        worker_fn = factory.worker_function(
            "AuditWorkerFn",
            entry="backend/src/audit/workers/index_audit_events",
            execution_role=activity_audit_role,
            domain_layer=audit_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                "AUDIT_INDEX_RETRY_QUEUE_URL": audit_retry_queue.queue_url,
                "AUDIT_DYNAMO_RETENTION_DAYS": str(self._props.record_retention_days),
                OsConst.ENV_ACTIVITY_EVENTS_WRITE_ALIAS: OsConst.ACTIVITY_EVENTS_WRITE_ALIAS,
                # The shared REST API (with its /v1 stage), read through
                # shared_utilities.service_urls. The worker asks the Users service for
                # the name of a user actor an event names by id only, signed as
                # SERVICE#audit-service (users:read).
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # Cross-domain READ over the signed API, scoped to the one route it calls.
        worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityActorNames",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/users/*"],
            )
        )
        worker_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                audit_ingest_queue,
                batch_size=10,
                # Bounded for the same reason as the lineage projector (it peaked at 410
                # concurrent executions in a bulk ingest), and because it writes to
                # OpenSearch, which a runaway consumer is the first thing to overload.
                max_concurrency=40,
                report_batch_item_failures=True,
            )
        )

        # 2. Audit Retry Worker
        retry_fn = factory.worker_function(
            "AuditRetryWorkerFn",
            entry="backend/src/audit/workers/retry_index",
            execution_role=activity_audit_role,
            domain_layer=audit_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                "AUDIT_INDEX_RETRY_QUEUE_URL": audit_retry_queue.queue_url,
                OsConst.ENV_ACTIVITY_EVENTS_WRITE_ALIAS: OsConst.ACTIVITY_EVENTS_WRITE_ALIAS,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        retry_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                audit_retry_queue, batch_size=5, report_batch_item_failures=True
            )
        )

        # (No purge Lambda: DynamoDB expiry is the table's native TTL on
        # `expires_at`, set above; the index lifecycle is ISM's.)

        # 3. Audit Deprovision + Erasure-Verification worker.
        # Subscribes to the tenant-erasure cascade: erases/retains the tenant's audit
        # data per compliance policy on TenantDeletionRequested, and verifies the
        # cross-domain cascade on each TenantDataErased ack.
        deprovision_fn = factory.worker_function(
            "AuditDeprovisionFn",
            entry="backend/src/audit/workers/deprovision_tenant",
            execution_role=activity_audit_role,
            domain_layer=audit_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                # Compliance retention policy: "erase" (default) or "retain".
                "AUDIT_ERASURE_MODE": self._props.tenant_deletion,
                # Erasure also deletes the tenant's export files (each is a
                # snapshot of the erased data) rather than waiting out the
                # prefix's 7-day lifecycle rule.
                "ACTIVITY_EXPORTS_BUCKET": runtime_data_bucket_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "infra/**"],
        )
        deprovision_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsErase",
                actions=["s3:DeleteObject"],
                resources=[f"{runtime_data_bucket_arn}/activity-exports/*"],
            )
        )
        deprovision_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsEraseList",
                actions=["s3:ListBucket"],
                resources=[runtime_data_bucket_arn],
                conditions={"StringLike": {"s3:prefix": "activity-exports/*"}},
            )
        )
        # Route only the cascade detail-types to the worker; EventBridge retries
        # + a DLQ ensure an erasure/verify failure is not silently dropped.
        audit_deprovision_dlq = ManagedDeadLetterQueue(
            self,
            "AuditDeprovision",
            ManagedDeadLetterQueueProps(
                name="audit-deprovision",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="audit",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        # The target's DLQ above catches only a failure to DELIVER the event. Once Lambda has
        # accepted it, a function error is retried twice by Lambda's async queue and then
        # dropped, which left a deleted tenant half-erased with no trace and no alarm. The
        # on-failure destination sends the exhausted event to the same alarmed queue.
        deprovision_fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(audit_deprovision_dlq),
            retry_attempts=2,
        )
        cascade_bus = events.EventBus.from_event_bus_name(self, "CascadeBus", props.event_bus_name)
        # The worker acknowledges each erasure by publishing TenantDataErased on
        # the same bus; without PutEvents the ack is rejected, the cascade can
        # never verify, and event-publish-failed fires. The function runs as the
        # shared activity-audit role, so this grant lands on that role.
        cascade_bus.grant_put_events_to(deprovision_fn.function)
        app_bus_rule(
            self,
            "TenantErasureCascadeRule",
            event_bus=cascade_bus,
            event_pattern=events.EventPattern(
                source=events.Match.prefix("media-lake."),
                detail_type=["TenantDeletionRequested", "TenantDataErased"],
            ),
            targets=[
                AppBusTarget.function(
                    deprovision_fn.function,
                    dead_letter_queue=audit_deprovision_dlq,
                    retry_attempts=3,
                )
            ],
        )

        # 4. Activity Export worker — one async invoke per POST /activity/export.
        # LONG_IO: the work is paging OpenSearch and one S3 put; 50k rows is
        # minutes of IO at worst, never compute.
        # Named explicitly so the API can carry the name (and the shared role an
        # invoke grant) as plain strings: referencing the function token from
        # the SHARED role's policy is a CloudFormation cycle (policy → function
        # → role → policy).
        export_fn_name = f"{resource_prefix}-{environment}-activity-export"
        export_fn = factory.worker_function(
            "ActivityExportFn",
            function_name="activity-export",
            entry="backend/src/audit/workers/export_activity",
            execution_role=activity_audit_role,
            domain_layer=audit_domain_layer,
            layers_extra=[opensearch_layer],
            profile=LambdaProfiles.LONG_IO,
            vpc=True,
            environment_variables={
                **common_env,
                OsConst.ENV_ACTIVITY_EVENTS_READ_ALIAS: OsConst.ACTIVITY_EVENTS_READ_ALIAS,
                "ACTIVITY_EXPORTS_BUCKET": runtime_data_bucket_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # Prefix-scoped S3 access. All five functions share one execution role,
        # so these statements accumulate on it — the boundary that matters is the
        # ``activity-exports/`` prefix, never the bucket. KMS via S3 only (the
        # bucket is CMK-encrypted).
        exports_objects_arn = f"{runtime_data_bucket_arn}/activity-exports/*"
        export_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsWrite",
                actions=["s3:PutObject"],
                resources=[exports_objects_arn],
            )
        )
        export_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsKey",
                actions=["kms:GenerateDataKey", "kms:Decrypt"],
                resources=[kms_key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"s3.{self.region}.{self.url_suffix}"}
                },
            )
        )

        # 5. Audit API — mounted on /activity (the user-facing name; "audit"
        # stays the internal stack/table/domain identifier).
        self._api_fn = factory.api_function(
            "AuditApiFn",
            entry="backend/src/audit/api",
            handler="handler.handler",
            resource_path="activity",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            execution_role=activity_audit_role,
            domain_layer=audit_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                OsConst.ENV_ACTIVITY_EVENTS_READ_ALIAS: OsConst.ACTIVITY_EVENTS_READ_ALIAS,
                "ACTIVITY_EXPORT_FUNCTION_NAME": export_fn_name,
                "ACTIVITY_EXPORTS_BUCKET": runtime_data_bucket_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # The API starts export jobs asynchronously and presigns their results.
        # Literal ARN, not grant_invoke: see export_fn_name above.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportInvoke",
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:{self.partition}:lambda:{self.region}:{self.account}:function:{export_fn_name}"
                ],
            )
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsRead",
                actions=["s3:GetObject"],
                resources=[exports_objects_arn],
            )
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ActivityExportsReadKey",
                actions=["kms:Decrypt"],
                resources=[kms_key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"s3.{self.region}.{self.url_suffix}"}
                },
            )
        )

        # --- EventBridge rule: capture all domain events ---
        app_bus_rule(
            self,
            "AllDomainEventsRule",
            event_bus=events.EventBus.from_event_bus_name(self, "AppBus", props.event_bus_name),
            # FgacDenial is published by the audit indexing worker when OpenSearch
            # refuses a write. Routed back into the queue that worker reads, a denial
            # that cannot be indexed re-queues itself without end. Excluded by
            # detail-type, not source: other media-lake.audit events stay audited.
            event_pattern=events.EventPattern(
                source=events.Match.prefix("media-lake."),
                detail_type=events.Match.anything_but(OsConst.EVENT_TYPE_FGAC_DENIAL),
            ),
            # The ingest queue feeds DynamoDB and OpenSearch; the archive queue
            # feeds the long-term copy in S3 Tables, 3).
            targets=[
                AppBusTarget.queue(audit_ingest_queue),
                AppBusTarget.queue(archive_queue),
            ],
        )

        # --- Cold tier: S3 Tables and 3) ---------------
        self._create_cold_tier(factory, deprovision_fn, archive_queue, audit_table)

        # --- DynamoDB grants ---
        all_fns = [worker_fn, retry_fn, deprovision_fn, export_fn, self._api_fn]
        for fn in all_fns:
            audit_table.grant_read_write_data(fn.function)

        # --- SQS grants ---
        audit_retry_queue.grant_send_messages(worker_fn.function)
        audit_retry_queue.grant_send_messages(retry_fn.function)

        # --- API Gateway deployment ---
        self._create_api_deployment()

    def _create_cold_tier(self, factory, deprovision_fn, archive_queue, audit_table) -> None:
        """The audit namespace's ``events`` table and its single-flight archiver.

        Access is IAM and Lake Formation rules only: the archiver may MERGE and the
        erasure worker may DELETE, through ``grant_writer``; there is no Object
        Lock bucket. The table outlives any hot window,
        so it is the record kept for the long term at S3 Tables cost.
        """
        from constructs.data.cold_tier_provisioner import ColdTierProvisioner
        from constructs.data.cold_tier_table import ColdTierTable, ColdTierTableProps

        props = self._props
        bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, ColdTier.SSMPaths.table_bucket_arn(props.resource_prefix, props.environment)
        )
        token = ColdTierProvisioner.from_ssm_lookup(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        cold_tier = ColdTierTable(
            self,
            "AuditColdTier",
            props=ColdTierTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="audit",
                purpose="events",
                table_name=ColdTier.AUDIT_EVENTS_TABLE,
                column_types=ColdTier.AUDIT_EVENTS_COLUMN_TYPES,
                key_columns=ColdTier.AUDIT_EVENTS_KEY_COLUMNS,
                table_bucket_arn=bucket_arn,
                provisioner_service_token=token,
                removal_policy=props.removal_policy,
            ),
        )
        cold_env = cold_tier.writer_environment(prefix="")
        archiver = factory.worker_function(
            "AuditArchiverFn",
            entry="backend/src/audit/workers/archive_audit_events",
            # Iceberg takes one commit at a time; parallel writers conflict.
            reserved_concurrent_executions=1,
            function_name="audit-archiver",
            description="Archives every platform event to the audit Iceberg table",
            domain_layer=self._domain_layer,
            environment_variables=cold_env,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**"],
        )
        cold_tier.grant_writer(archiver.function)
        # The archiver reads the tenant's erasure marker and drops events written after it.
        archiver.function.add_environment("AUDIT_TABLE_NAME", audit_table.table_name)
        audit_table.grant_read_data(archiver.function)
        archiver.function.add_event_source(
            lambda_events.SqsEventSource(
                archive_queue,
                # 100, not 1000: one batch is one MERGE per size-bounded chunk, and a
                # failed batch is redelivered whole, so a smaller batch limits both
                # the statement size and what one bad write drags to the DLQ.
                batch_size=100,
                max_batching_window=Duration.seconds(60),
                report_batch_item_failures=True,
            )
        )
        # Erase mode deletes the tenant's cold rows too (worker reads COLD_*).
        for key, value in cold_env.items():
            deprovision_fn.function.add_environment(key, value)
        cold_tier.grant_writer(deprovision_fn.function)

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="AuditServiceStack",
            depends_on=[self._api_fn],
        )
