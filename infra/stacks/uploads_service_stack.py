"""Uploads Service stack for Media Lake.

Self-contained service stack that owns the ``/uploads`` API resource on the
shared REST API, behind the SINGLE custom authorizer (JWT/IAM/API-key). This
replaces the dead standalone HTTP-API-v2 (``upload_system.py``) that had its own
Cognito authorizer and was never wired onto the main gateway.

Owns:
- the ``upload-sessions`` DynamoDB table — TENANT-PARTITIONED (P4):
  ``PK=TENANT#{t}#UPLOAD#{uploadId}`` / ``SK=METADATA`` with the
  ``userId-createdAt-index`` GSI and TTL ``ttl``. Replaces the uploadId-keyed
  ``asset-uploads`` table, which carried no tenant key.
- the ``upload-aliases`` table — aliases (``PK=TENANT#{t}``/``SK=UPLOAD_ALIAS#{id}``),
  reverse-indexed UPLOAD_GRANT# items (+ ``resource-index`` GSI), and the
  denormalized UPLOAD_TARGET ALLOWLIST rows the custom authorizer's
  declared-entity resolver reads at decision time.
- one consolidated Uploads API Lambda at ``/uploads`` (presign — managed /
  scratch / connector-targeted / alias-targeted — sign-part / complete / abort,
  targets list, alias CRUD + grants), reading/writing both tables, the uploads
  S3 bucket (by root), connector buckets (write set, ABAC-governed at the edge),
  and the connectors API (read: bucket/prefix/uploadPermission resolution). It
  never registers an asset: the connector watching the uploads bucket does.
"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CfnOutput, CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, DynamoDB, ResourceNames, SSMPaths
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.core.managed_queue import ManagedQueue, ManagedQueueProps, import_observability
from constructs.core.s3_grants import outside_platform_buckets
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class UploadsServiceStackProps:
    """Properties for UploadsServiceStack (all cross-stack values via SSM/naming)."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    # Scratch session retention. The bucket expires scratch/ objects after one day
    # (UploadsBucket), so a value above 24h would outlive the object it describes.
    scratch_ttl_seconds: int = 24 * 60 * 60


class UploadsServiceStack(Stack):
    """Uploads Service stack — owns the ``/uploads`` API resource + tables."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: UploadsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Shared REST API + authorizer from SSM.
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

        # The uploads bucket (created in DataPlaneStack) — resolved by deterministic
        # name to avoid deploy-time SSM ordering coupling.
        self._uploads_bucket_name = ResourceNames.bucket_name(
            "uploads",
            props.environment,
            props.resource_prefix,
            account_id=self.account,
            region=self.region,
        )

        # Upload-sessions table — tenant-partitioned (P4). The rename from
        # ``asset-uploads`` (PK uploadId, no tenant key) forces a clean table
        # replacement; sessions are 24h-TTL ephemera, so no data migration is
        # needed.
        self._uploads_table = DynamoDBTable(
            self,
            "UploadSessionsTable",
            props=DynamoDBTableProps(
                table_name=DynamoDB.UPLOAD_SESSIONS_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                partition_key_name="PK",
                sort_key_name="SK",
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="userId-createdAt-index",
                        partition_key_name="userId",
                        sort_key_name="createdAt",
                    ),
                ],
                time_to_live_attribute="ttl",
                removal_policy=props.removal_policy,
            ),
        ).table

        # Aliases + grants + ALLOWLIST rows. The ``resource-index`` GSI serves the
        # resource→principals direction (the write-time allow-list recompute).
        self._aliases_table = DynamoDBTable(
            self,
            "UploadAliasesTable",
            props=DynamoDBTableProps(
                table_name=DynamoDB.UPLOAD_ALIASES_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                partition_key_name="PK",
                sort_key_name="SK",
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="resource-index",
                        partition_key_name="GSI1PK",
                        sort_key_name="GSI1SK",
                    ),
                ],
                removal_policy=props.removal_policy,
            ),
        ).table

        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        self._uploads_api: ApiLambdaConstruct | None = None
        self._create_uploads_api()
        self._create_asset_registered_worker()
        self._seed_managed_intake()
        self._create_api_deployment()
        self._create_outputs()

    def _create_uploads_api(self) -> None:
        """Create the consolidated Uploads API Lambda at /uploads."""
        props = self._props

        # SigV4-signed reads of the connectors API on the shared REST API; the IAM
        # strategy resolves SERVICE#uploads-service (seeded in ApiStack) from
        # X-Source-Service and scopes it to allowedActions.
        api_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )
        rest_api_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_id(props.resource_prefix, props.environment),
        )

        # Connector-targeted uploads read the connector through the connectors API
        # (GET /connectors, GET /connectors/{id}) on this service's identity, never
        # from the connectors domain's table.
        connectors_api_execute_arn = (
            f"arn:aws:execute-api:{self.region}:{self.account}:{rest_api_id}/v1/GET/connectors*"
        )

        self._uploads_api = self._factory.api_function(
            "UploadsApi",
            entry="backend/src/uploads",
            handler="api.handler.handler",
            resource_path="uploads",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Uploads Service API",
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "handlers/**"],
            environment_variables={
                "ASSET_UPLOADS_TABLE": self._uploads_table.table_name,
                "UPLOAD_ALIASES_TABLE": self._aliases_table.table_name,
                "S3_BUCKET": self._uploads_bucket_name,
                "PLATFORM_API_BASE_URL": api_endpoint,
                "SCRATCH_TTL": str(props.scratch_ttl_seconds),
            },
        )

        # Read/write the sessions + aliases tables.
        self._uploads_table.grant_read_write_data(self._uploads_api.function)
        self._aliases_table.grant_read_write_data(self._uploads_api.function)

        # Presign + multipart against the uploads bucket, by root. Scoped to the three
        # roots the contexts write (user/ and shared/ intake, scratch/); nothing here
        # may touch the rest of the bucket. ListBucket* are bucket-level actions.
        self._uploads_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:DeleteObject",
                    "s3:PutObjectTagging",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                ],
                resources=[
                    f"arn:aws:s3:::{self._uploads_bucket_name}/{root}/*"
                    for root in ("user", "shared", "scratch")
                ],
            )
        )
        self._uploads_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket", "s3:ListBucketMultipartUploads"],
                resources=[f"arn:aws:s3:::{self._uploads_bucket_name}"],
            )
        )

        # Connector-targeted uploads: presign into same-account connector buckets.
        # Broad on the bucket axis by necessity (connector buckets are created at
        # runtime, unknowable at deploy time) — mirroring the shipped Explorer
        # precedent (its API Lambda holds ListBucket/GetObject on arn:aws:s3:::*).
        # The governing control is the edge ABAC (Cedar 'upload' on the connector
        # instance) + the prefix jail; this grant is the ceiling, not the gate.
        # Cross-account buckets use the connectors service's AssumeRole signing
        # helpers instead of this grant.
        self._uploads_api.lambda_construct.add_to_role_policy(
            outside_platform_buckets(
                actions=[
                    "s3:PutObject",
                    "s3:PutObjectTagging",
                    # Completion verifies what actually landed with HeadObject
                    # (declared-size enforcement + eTag) — HeadObject needs
                    # GetObject, and ListBucket makes a missing object an honest
                    # 404 instead of a masked 403 (found live in a test deployment: connector
                    # completes failed 403 on head_object without these).
                    "s3:GetObject",
                    "s3:ListBucket",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                    "s3:ListBucketMultipartUploads",
                ],
                # Object-level actions (PutObject/GetObject/PutObjectTagging/
                # multipart) require the OBJECT ARN pattern; a bucket-only ARN
                # authorizes none of them. ListBucketMultipartUploads needs the
                # bucket ARN, so both patterns are required.
                # Every bucket EXCEPT the platform's own: the uploads bucket is granted
                # above by root, and no other platform bucket is this role's to touch.
                # The bucket axis stays '*' on purpose — a connector bucket can
                # be any bucket and they are created at runtime — but the grant
                # is constrained to the region this stack is deployed into. S3
                # bucket ARNs cannot carry a region, so aws:RequestedRegion is
                # the only mechanism available.
                #
                # NOTE: this is the list to update if same-account connector
                # buckets in OTHER regions are ever enabled — cross-region
                # connectors are supported in code (connector records carry
                # bucket_region and utils/s3._client is region-aware), so a
                # bucket outside this region will be denied here until its region
                # is added. Cross-ACCOUNT buckets are unaffected: they sign with
                # the connectors service's AssumeRole helpers, not this role.
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                account_id=self.account,
                conditions={"StringEquals": {"aws:RequestedRegion": [self.region]}},
            )
        )

        # The managed intake bucket (and every seeded alias that targets it) is
        # SSE-KMS under the core key. A presigned PUT is authorized as THIS role,
        # so without the key grant S3 accepts the signature and KMS refuses the
        # data key: the uploader's only target fails with a 403 that reads as an
        # S3 permission problem (found live on a test deployment; same failure the models
        # service hit saving into this bucket). Decrypt covers multipart
        # completion and the completion-time HeadObject/GetObject verification.
        self._uploads_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt", "kms:DescribeKey"],
                resources=[
                    ssm.StringParameter.value_for_string_parameter(
                        self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
                    )
                ],
            )
        )

        # SigV4 execute-api reads of the connectors API (connector-targeted uploads).
        self._uploads_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[connectors_api_execute_arn],
            )
        )

    def _create_asset_registered_worker(self) -> None:
        """Session→asset correlation (async intake loop).

        Central-bus EventBridge rule on Assets ``AssetCreated`` → SQS → Lambda.
        The event's ``upload_session_id`` (the medialake-upload-session object
        tag, carried through registration by EITHER registrant) is mapped back
        to the upload session: assetId + registrationStatus land on the row
        (the tray's polling surface) and ``UploadRegistered`` is emitted for
        Notifications. Without this consumer, connector-targeted uploads
        complete but the uploader never learns the resulting asset.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        correlate_mq = ManagedQueue(
            self,
            "AssetRegistered",
            ManagedQueueProps(
                name="uploads-asset-registered",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="uploads",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=3,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        correlate_queue = correlate_mq.queue

        central_bus = events.EventBus.from_event_bus_name(
            self, "AssetRegisteredCentralBus", props.event_bus_name
        )
        rule = app_bus_rule(
            self,
            "AssetRegisteredRule",
            rule_name=f"{prefix}-uploads-asset-registered",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["AssetCreated"],
            ),
            description=(
                "Routes AssetCreated to the uploads correlation worker "
                "(upload session -> asset linkage + UploadRegistered)"
            ),
        )
        rule.add_target(AppBusTarget.queue(correlate_queue))

        worker = self._factory.worker_function(
            "AssetRegisteredWorker",
            function_name="uploads-asset-registered",
            # Entry is the uploads package ROOT (like the API Lambda) so the
            # handler's sibling imports (events.py) resolve inside the bundle.
            entry="backend/src/uploads",
            handler="workers.asset_registered.handler.handler",
            description=(
                "Correlates AssetCreated events back to upload sessions and emits UploadRegistered"
            ),
            environment_variables={
                "ASSET_UPLOADS_TABLE": self._uploads_table.table_name,
                # The worker bundles the uploads package ROOT (so its sibling
                # `events` import resolves), and that package's config.py reads
                # S3_BUCKET / UPLOAD_ALIASES_TABLE at IMPORT time — without them
                # the worker dies with KeyError at init and every AssetCreated
                # correlation silently fails (found live in a test deployment: sessions never
                # reached registrationStatus=registered).
                "S3_BUCKET": self._uploads_bucket_name,
                "UPLOAD_ALIASES_TABLE": self._aliases_table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "handlers/**", "api/**"],
        )
        self._uploads_table.grant_read_write_data(worker.function)
        # publish_event SWALLOWS PutEvents failures (shared_utilities.events), so
        # without this grant UploadRegistered is never emitted and Notifications
        # go dark with no error — the same hazard asset_service_stack documents.
        worker.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )
        worker.function.add_event_source(
            lambda_events.SqsEventSource(
                correlate_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

    def _seed_managed_intake(self) -> None:
        """Seed the protected upload alias on the managed intake connector.

        The connector itself is the connectors domain's (``ConnectorServiceStack``
        seeds it). This stack owns the alias table, so it seeds the alias, naming the
        connector by its deterministic id; it reads no connector data and invokes no
        connector code.
        """
        props = self._props
        handler_path = Path(__file__).parent.parent / "custom_resources" / "seed_managed_intake"
        function_name = f"{props.resource_prefix}-{props.environment}-uploads-seed-intake"

        seed_log_group = logs.LogGroup(
            self,
            "SeedManagedIntakeLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )

        seed_fn = lambda_.Function(
            self,
            "SeedManagedIntakeFn",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(2),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description="Seeds the protected intake alias for the managed connector",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "uploads-seed-intake",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        self._aliases_table.grant_read_write_data(seed_fn)

        provider = CustomResourceProvider(
            self,
            "SeedManagedIntakeCRProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "SeedManagedIntakeCR",
            service_token=provider.service_token,
            properties={
                "UploadAliasesTableName": self._aliases_table.table_name,
                "UploadsBucketName": ssm.StringParameter.value_for_string_parameter(
                    self, f"/{props.resource_prefix}/{props.environment}/uploads/bucket-name"
                ),
                "DefaultTenantId": "default",
                # Bump to re-run the seeder. CloudFormation only invokes a custom
                # resource on Update when one of its PROPERTIES changes — a new
                # handler deployment alone leaves the resource untouched, so a fix
                # to a seeded row would otherwise silently never apply.
                # 2: default uploader-team grants on the intake alias.
                # 3: re-fire provisioning for an existing Worker, which now re-applies
                #    its role's current policy (kms:Decrypt for the SSE-KMS bucket).
                # 4: the alias only; the connector is the connectors domain's seed.
                "SeedRevision": "4",
            },
        )

    def _create_api_deployment(self) -> None:
        """Trigger a new API Gateway deployment so /uploads goes live."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        deps = [self._uploads_api] if self._uploads_api else []
        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="UploadsServiceStack",
            depends_on=deps,
        )

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "UploadsApiFunctionName",
            value=self._uploads_api.function.function_name if self._uploads_api else "",
            description="Uploads Service API Lambda function name",
        )
        CfnOutput(
            self,
            "UploadAliasesTableName",
            value=self._aliases_table.table_name,
            description="Upload aliases/grants/allowlist table name",
        )
