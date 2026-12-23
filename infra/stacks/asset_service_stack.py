"""CDK stack for the Asset Service.

Deploys:
- Assets DynamoDB table (PK/SK + one overloaded GSI1 + TTL + Streams)
- Assets API Lambda (GET/POST/PATCH/DELETE /assets)
- Trash Purge Worker Lambda (DynamoDB Streams — TTL purge_at expiry)
- Upload Cleanup Worker Lambda (scheduled hourly)
- Connector Deletion Worker Lambda (EventBridge → SQS)
- Index Assets Worker Lambda (EventBridge → SQS → OpenSearch)
- Index Segments Worker Lambda (DynamoDB Streams → OpenSearch, SK-filtered)
- API Gateway deployment trigger
- SSM parameters for cross-stack references

"""

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_mediaconvert as mediaconvert
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from config.limits import DeploymentLimits
from constants import (
    AssetService,
    CloudFront,
    CollectionsService,
    EnvVars,
    EventsV2,
    NeptuneGraph,
    ResourceNames,
    ReviewService,
    SchemaService,
    ServiceIdentity,
    SSMPaths,
)
from constants import ContentIndex as ContentIndexConst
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
from constructs.core.domain_tags import DomainTagAspect
from constructs.core.role_import import import_same_account_role
from constructs.core.rule_target_dlq import (
    RULE_TARGET_MAX_EVENT_AGE,
    RULE_TARGET_RETRY_ATTEMPTS,
    RuleTargetDlqs,
)
from constructs.core.run_verification_alarm import RunVerificationAlarm
from constructs.core.s3_grants import outside_platform_buckets
from constructs.data.app_bus import AppBusTarget, app_bus_rule, aws_service_rule
from constructs.data.event_outbox import EventOutbox, EventOutboxProps
from constructs.domain.mediaconvert_infra import default_queue_arn
from constructs.edge.rest_api import BaseApiGateway

#: The asset outbox sweep's metrics dimension (``backend/src/assets/workers/outbox_sweep``).
OUTBOX_SWEEP_SERVICE = "asset-outbox-sweep"


@dataclass
class AssetServiceStackProps:
    """Properties for AssetServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Optional KMS key encrypting Integration Service secrets: the media Lambda reads
    #: a TAMS integration's secret for native playback, so it is granted
    #: ``kms:Decrypt`` on it (via Secrets Manager only). "" for the AWS-managed key.
    integrations_cmk_arn: str = ""
    #: Count limits from the deployment config; see config.limits.
    limits: DeploymentLimits = field(default_factory=DeploymentLimits)
    #: Asset-download settings for the download Lambdas, from the ``downloads``
    #: deploy-config block (``DownloadsConfig.lambda_env()``).
    downloads_env: dict[str, str] = field(default_factory=dict)
    #: ``AssetVersionsConfig.lambda_env()``: the deploy-wide version retention default.
    asset_versions_env: dict[str, str] = field(default_factory=dict)
    #: ``reframe.enabled``. False: segment clips render on the account's ``Default``
    #: MediaConvert queue, so the deployment creates no MediaConvert queue at all.
    reframe_enabled: bool = True


#: Reading source bytes. ``GetObjectVersion`` because the catalog addresses every
#: retained S3 version: a presigned URL, a download or a copy
#: that names a ``VersionId`` is authorized against ``s3:GetObjectVersion``, not
#: ``s3:GetObject``, so without it every versioned read 403s.
_OBJECT_READ_ACTIONS = ["s3:GetObject", "s3:GetObjectVersion"]


class AssetServiceStack(Stack):
    """Asset Service stack — owns /assets API, DynamoDB table, and workers.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AssetServiceStackProps,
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
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
        )
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        assets_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, OsConst.CATEGORY_ASSETS
            ),
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )

        # --- Media delivery (/media CloudFront plane) — RUNTIME SSM reads ---
        # The /media signing config (CloudFront domain, signing Key-Pair-Id, and the
        # private-key secret ARN) is published to SSM by the MediaDelivery construct in
        # UserInterfaceStack — which deploys AFTER this stack, and ONLY when a signing
        # public key is provisioned (otherwise the parameters are never created at all).
        # Resolving them at CloudFormation deploy time (value_for_string_parameter) would
        # therefore break a fresh deploy with "Unable to fetch parameters [...] from
        # parameter store for this account." Instead we hand the Lambdas the SSM parameter
        # *paths* and let them read the values at runtime (see backend/src/media/api/routes
        # and backend/src/assets/domain/resolve_service.py), mirroring the Cognito
        # custom-message Lambda pattern. This decouples deploy ordering and degrades
        # gracefully when the /media plane is not configured.
        media_cloudfront_domain_ssm = SSMPaths.cloudfront_domain(resource_prefix, environment)
        ui_url_ssm = SSMPaths.ui_url(resource_prefix, environment)
        media_key_pair_id_ssm = SSMPaths.media_signing_key_pair_id(resource_prefix, environment)
        media_secret_arn_ssm = SSMPaths.media_signing_key_secret_arn(resource_prefix, environment)

        def _ssm_param_arn(path: str) -> str:
            # ``path`` already starts with "/"; the SSM ARN format is
            # ``...:parameter/<path-without-leading-slash>``, so concatenation is correct.
            return f"arn:aws:ssm:{self.region}:{self.account}:parameter{path}"

        # --- Service-owned resources ---
        encryption_key = kms.Key.from_key_arn(self, "KmsKey", kms_key_arn)

        # --- Reconstruct shared VPC / SG for OpenSearch-connected Lambdas ---
        assets_os_role = import_same_account_role(self, "AssetsOsRole", assets_os_role_arn)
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

        assets_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self, domain_name="assets", resource_prefix=resource_prefix, environment=environment
        )

        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self, "OsClientLayer", environment=environment, resource_prefix=resource_prefix
        )

        # --- DynamoDB table with 5 GSIs ---
        assets_table = self._create_assets_table(environment, encryption_key)

        # --- Dedicated duplicate-review store ---
        # Quarantined link_and_review candidates live here, separate from the main asset
        # model and the connector DLQ Human Review store. Invisible until human promotion.
        review_table = self._create_review_table(environment, encryption_key)

        # --- Shared API Gateway ---
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        # --- LambdaFactory ---
        factory = LambdaFactory(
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

        # --- Transactional outbox (assets redesign Unit A) ---
        # Lifecycle commands record their events here in the same transaction as the
        # change; the writer publishes and clears them, the sweep takes what is left.
        self._outbox = EventOutbox(
            self,
            "AssetOutbox",
            props=EventOutboxProps(
                name="asset-outbox",
                environment=environment,
                resource_prefix=resource_prefix,
                encryption_key=encryption_key,
                removal_policy=props.removal_policy,
                factory=factory,
                sweep_entry="backend/src/assets/workers/outbox_sweep",
                domain_layer=assets_domain_layer,
                metrics_service=OUTBOX_SWEEP_SERVICE,
                event_bus_name=props.event_bus_name,
                alarm_topic=observability.alarm_topic,
                sweep_exclude=[
                    "**/__pycache__",
                    "**/*.pyc",
                    "**/tests/**",
                    "domain/**",
                    "infra/**",
                ],
                # The asset event workers' shared role: the stack's role ceiling counts
                # every role.
                sweep_role=factory.role_class("asset-event-workers"),
            ),
        )
        outbox_table = self._outbox.table

        common_env = {
            "ASSETS_TABLE_NAME": assets_table.table_name,
            # Version retention default for connectors that inherit it (pruning
            # after each new version).
            **props.asset_versions_env,
            # shared_utilities.outbox.OUTBOX_TABLE_ENV
            "OUTBOX_TABLE_NAME": outbox_table.table_name,
            # The reserved storage roots (domain/storage_roots.py): platform buckets no
            # connector watches. Names are deterministic, so no cross-stack reference.
            "MANAGED_DERIVED_BUCKET": ResourceNames.bucket_name(
                "derived", environment, resource_prefix, account_id=self.account, region=self.region
            ),
            "MANAGED_UPLOADS_BUCKET": ResourceNames.bucket_name(
                "uploads",
                environment,
                resource_prefix,
                account_id=self.account,
                region=self.region,
            ),
            "MANAGED_PIPELINE_DATA_BUCKET": ResourceNames.bucket_name(
                "runtime-data",
                environment,
                resource_prefix,
                account_id=self.account,
                region=self.region,
            ),
        }

        # --- Versioned metadata writes ---
        # The Assets API resolves namespace promotion config from the Schema
        # Service (short-TTL resolve-at-read; unavailability fails closed to
        # candidate) and verifies a write's TRUE execution mode via the
        # Pipelines Service's internal verification route (IAM SigV4 — the
        # executions table stays a private detail of the pipelines domain;
        # failures fail closed to candidate, so deploy ordering never blocks).
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        metadata_versioning_env = {
            # Schema and Pipelines are both reached over the ONE shared API
            # Gateway; callers pick the destination with ServicePaths.
            #
            # The SSM value is the full invoke URL INCLUDING the ``/v1`` stage, and
            # that is exactly what this variable must carry: every consumer goes
            # through shared_utilities.service_urls, which appends a BARE resource
            # path (``service_url(ServicePaths.SCHEMAS)`` -> ``.../v1/schemas``).
            # This used to strip the stage with ``Fn.select(0, Fn.split("/v1", ...))``,
            # a leftover from the retired per-destination Schema Service URL variable
            # whose callers appended the stage themselves. Stage-less, every
            # service-to-service call resolved to an unmatched route and API Gateway
            # answered 403 BEFORE the authorizer ran — so the namespace-config
            # resolve failed closed and every segment write landed as `candidate`
            # with `gateReason: degraded_namespace_resolve`, while the marker-bar
            # lane list silently fell back to derived labels, groups and order.
            EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
        }

        COMMON_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]

        # The segment lane's maintenance queue (live-source-read-efficiency 6.3). Two
        # delayed messages ride it: the split-commit finisher (a write larger than one
        # transaction is staged and applied in batches by the request; the message, 60 s
        # out, resumes it if the request died) and the purge's second sweep (900 s out).
        # The visibility timeout covers a large resume: ~45 chunks per transaction, each
        # transaction a few hundred ms, plus the summaries.
        lane_maintenance_queue = ManagedQueue(
            self,
            "LaneMaintenance",
            ManagedQueueProps(
                name="assets-lane-maintenance",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(900),
                removal_policy=props.removal_policy,
            ),
        ).queue
        lane_maintenance_env = {"LANE_MAINTENANCE_QUEUE_URL": lane_maintenance_queue.queue_url}

        # --- Lambda functions ---

        # 1. Assets API
        # MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM drives the resolver's plane-selection:
        # managed (origin=managed) viewing_proxy Locations resolve to a /media CloudFront
        # URL; without it they degrade to an S3 presign. The resolver reads the value from
        # SSM at runtime (the parameter is written later by UIStack, or never when /media
        # is unconfigured), so ordering/optionality never blocks this stack's deploy.
        reviews_table_name = ResourceNames.table_name(
            ReviewService.REVIEWS_TABLE, environment, resource_prefix
        )
        # Pipeline renders. Version retention deletes the bytes of derivative versions
        # it prunes once nothing else on the asset names them; this is the
        # only bucket that cleanup may delete from.
        api_derived_bucket = ResourceNames.bucket_name(
            "derived", environment, resource_prefix, account_id=self.account, region=self.region
        )
        # Bulk storage placement fan-out: the API writes the
        # bulk rows and one message per chunk of items; the worker decides each item
        # through the same function the single /tier route uses.
        tier_bulk_mq = ManagedQueue(
            self,
            "TierBulk",
            ManagedQueueProps(
                name="assets-tier-bulk",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )

        self._api_fn = factory.api_function(
            "AssetsApiFn",
            entry="backend/src/assets/api",
            handler="handler.handler",
            resource_path="assets",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Assets Service API",
            domain_layer=assets_domain_layer,
            environment_variables={
                **common_env,
                **metadata_versioning_env,
                **lane_maintenance_env,
                "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM": media_cloudfront_domain_ssm,
                # The UI's public URL, for player links handed to assistants
                # (POST /assets/{id}/playback-link). Read at runtime: UIStack writes it.
                "UI_URL_SSM_PARAM": ui_url_ssm,
                # Never record handler responses in X-Ray: several routes return signed
                # or presigned media URLs (the MCP player embed, resolve), which are
                # bearer credentials until they expire. Traces keep timing and errors.
                "POWERTOOLS_TRACER_CAPTURE_RESPONSE": "false",
                "TIER_BULK_QUEUE_URL": tier_bulk_mq.queue.queue_url,
                "DERIVED_BUCKET_NAME": api_derived_bucket,
                # The same route signs the inline-player embed for MCP clients: the
                # proxy and poster of one asset, short-lived (api/embed_signing.py).
                "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM": media_key_pair_id_ssm,
                "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM": media_secret_arn_ssm,
                "DUPLICATE_REVIEW_TABLE_NAME": review_table.table_name,
                # The segment plane's review hold reads a review's status and pinned
                # versions. Deterministic name: no cross-stack dependency.
                "REVIEWS_TABLE_NAME": reviews_table_name,
                # Resolver caps and the comment engine's caps.
                **props.limits.assets_env(),
                **props.limits.lane_maintenance_env(),
            },
            exclude=[*COMMON_EXCLUDE],
            # Provisioned concurrency comes from the config hierarchy
            # (``infrastructure.lambda.provisioned_concurrency.functions["assets-api"]``,
            # two warm environments by default): an asset page's read, its playback
            # resolve and the media API's viewer check arrive together. API Gateway
            # invokes the ``live`` alias that holds them. SnapStart is dropped while
            # provisioned concurrency is set (they cannot share a version).
        )
        # A refused run verification lets the write land unverified and silently;
        # alarm on the verifier's failure lines.
        RunVerificationAlarm(
            self,
            "RunVerificationAlarm",
            log_group=self._api_fn.lambda_construct.log_group,
            service="assets-api",
            resource_prefix=resource_prefix,
            environment=environment,
            alarm_topic=observability.alarm_topic,
        )
        # The write path schedules the split-commit finisher.
        lane_maintenance_queue.grant_send_messages(self._api_fn.function)
        # Review hold: read-only on the Reviews table.
        for statement in self._reviews_read_statements(reviews_table_name, kms_key_arn):
            self._api_fn.function.add_to_role_policy(statement)
        # Read the CloudFront media domain and the UI URL from SSM at runtime
        # (see resolve_service.py and routes/playback_link.py), and the embed's signing
        # config (one GetParameters for domain, Key-Pair-Id, key secret ARN).
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter", "ssm:GetParameters"],
                resources=[
                    _ssm_param_arn(media_cloudfront_domain_ssm),
                    _ssm_param_arn(ui_url_ssm),
                    _ssm_param_arn(media_key_pair_id_ssm),
                    _ssm_param_arn(media_secret_arn_ssm),
                ],
            )
        )
        # The media signing private key, for the MCP player embed only. Scoped by the
        # secret's deterministic name, as for MediaApiFn below (its ARN is not known at
        # deploy time; "-*" is Secrets Manager's 6-character suffix).
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
                    # "-??????": exactly Secrets Manager's 6-character suffix, so a
                    # secret whose name merely starts with this one does not match.
                    f"{CloudFront.media_signing_private_key_secret_name(resource_prefix, environment)}-??????"
                ],
            )
        )
        # The sanctioned verification read — resolve
        # created_by_run_id == node_run_id → owning execution's true
        # is_test/draft binding via the public Pipelines route (pipelines:read,
        # SigV4). Failures in the write path fail closed to candidate.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/pipelines/node-runs/*",
                    # The agent run a gateway write names (origin: agent stamps).
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/agents/invocations/*/verification",
                ],
            )
        )
        # A Location naming a connector root the projection does not hold is repaired
        # from the connectors API (infra/root_directory.py) before it is refused.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/connectors/*/storage-root",
                ],
            )
        )
        # Resolve namespace promotion config from the
        # Schema Service through the shared API Gateway (IAM SigV4).
        #
        # V2 paths. This used to name ``GET /v1/schemas/namespaces/*``, which the V1
        # retirement deleted — a grant naming a route that cannot exist is not a narrow
        # boundary, it is an absent one, and the identity's real reach becomes whatever
        # the capability ceiling allows. Three reads, all GET:
        #   * ``/schemas/blocks``                       — the segment namespace catalog
        #   * ``/schemas/blocks/by-namespace/{ns}/config`` — the write-mode gate
        #   * ``/schemas/blocks/{blockId}/versions/{major}/artifact`` — the compiled artifact
        # The bare and wildcard forms are both listed because an execute-api ARN's resource
        # path is matched literally: ``blocks/*`` does not cover ``blocks``.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks/*",
                ],
            )
        )
        # The resolver presigns "connector"-origin bytes — e.g. a source_original
        # that still lives in a connector ingest bucket — with THIS Lambda's own
        # credentials (see backend/src/assets/domain/media_delivery.py +
        # resolve_service.py). A presigned URL is only as powerful as its signer,
        # so without s3:GetObject on those buckets the minted URL 403s on playback.
        # Same-account connector ingest buckets ({prefix}-{env}-*-ingest-{account}),
        # plus any bucket in this Region: a connector can watch a bucket of any name
        # (the download roles carry the same grant, found on a test deployment), and resolving a
        # connector object in one 403'd on playback (found on a test deployment). The gate is the
        # API, which only presigns a Location registered on an asset the caller may
        # read; the role is the ceiling. Cross-account connector buckets must still
        # grant this role read via their own bucket policy.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=_OBJECT_READ_ACTIONS,
                resources=[
                    f"arn:aws:s3:::{resource_prefix}-{environment}-*-ingest-{self.account}/*",
                ],
            )
        )
        # Any other bucket in this Region, but never a platform bucket: those are
        # named below, by prefix.
        self._api_fn.function.add_to_role_policy(
            outside_platform_buckets(
                _OBJECT_READ_ACTIONS,
                resource_prefix=resource_prefix,
                environment=environment,
                account_id=self.account,
                conditions={"StringEquals": {"aws:RequestedRegion": [self.region]}},
            )
        )
        # The platform buckets a Location can name through a managed root: Derived
        # (``managed:derived``, ``tenant/…``) and the runtime-data bucket
        # (``managed:pipeline-data``, where nodes register ``executions/{tenant}/…``
        # outputs before they are copied to Derived).
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=_OBJECT_READ_ACTIONS,
                resources=[
                    f"arn:aws:s3:::{api_derived_bucket}/tenant/*",
                    "arn:aws:s3:::"
                    + ResourceNames.bucket_name(
                        "runtime-data",
                        environment,
                        resource_prefix,
                        account_id=self.account,
                        region=self.region,
                    )
                    + "/executions/*",
                ],
            )
        )
        # Retention cleanup of pruned derivative bytes: the Derived bucket only, never
        # a connector (customer) bucket.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:DeleteObject"],
                resources=[f"arn:aws:s3:::{api_derived_bucket}/*"],
            )
        )
        # The uploads bucket too: an asset uploaded through the Media Lake intake keeps
        # its bytes there. Without this the resolver's presigned URL 403s, so every node
        # that reads such an asset (analyze-image found it on a test deployment) fails
        # "Could not download the media part". Only the two registered-original roots,
        # the same ones the downloads roles read; scratch/ never holds an asset. The
        # bucket is SSE-KMS with the core key, which this role may already decrypt via S3.
        uploads_bucket = ResourceNames.bucket_name(
            "uploads", environment, resource_prefix, account_id=self.account, region=self.region
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=_OBJECT_READ_ACTIONS,
                resources=[
                    f"arn:aws:s3:::{uploads_bucket}/{root}/*" for root in ("shared", "user")
                ],
            )
        )

        # The Assets API emits domain events (AssetCreated, RepresentationRegistered,
        # RepresentationReclassified, …) via shared_utilities.events.publish_event on the
        # central app bus — graph-sync, search indexing, and pipeline produced-asset
        # attribution all key off these. publish_event swallows PutEvents failures
        # (fire-and-forget), so without this grant the events silently never emit and those
        # downstreams go dark with no error. Grant PutEvents on the app bus.
        events.EventBus.from_event_bus_name(
            self, "AssetsApiAppBus", props.event_bus_name
        ).grant_put_events_to(self._api_fn.function)

        # 1b. Media API (POST /media/access-session) — mints the tenant-scoped
        # CloudFront signed cookies the SPA uses to read the managed /media/*
        # plane. Pure signer: reads the private key from Secrets Manager; no DB.
        media_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self, domain_name="media", resource_prefix=resource_prefix, environment=environment
        )
        media_signing_secret_name = CloudFront.media_signing_private_key_secret_name(
            resource_prefix, environment
        )
        self._media_api_fn = factory.api_function(
            "MediaApiFn",
            entry="backend/src/media/api",
            handler="handler.handler",
            resource_path="media",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Media Service API — CloudFront media-session signer",
            domain_layer=media_domain_layer,
            environment_variables={
                "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM": media_cloudfront_domain_ssm,
                "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM": media_key_pair_id_ssm,
                "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM": media_secret_arn_ssm,
                # The key's name, so it can be read in parallel with the parameter
                # lookup that publishes its ARN (which stays the authority).
                "MEDIA_SIGNING_KEY_SECRET_NAME": media_signing_secret_name,
                # 12 h: see DEFAULT_TTL_SECONDS in media/api/routes/access_session.py.
                "MEDIA_COOKIE_TTL_SECONDS": "43200",
                # What the TAMS store preview plays before a connector exists
                # (``media/tams/preview/...``): its window, in seconds.
                "TAMS_PREVIEW_WINDOW_SECONDS": str(AssetService.TAMS_PREVIEW_WINDOW_SECONDS),
                # Native TAMS playback checks the viewer through the assets service
                # and finds the store credential through the connectors and
                # integrations services, all on the shared API — the full invoke URL
                # INCLUDING the ``/v1`` stage.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            },
            exclude=[*COMMON_EXCLUDE],
            # Provisioned concurrency comes from the config hierarchy
            # (``infrastructure.lambda.provisioned_concurrency.functions["media-api"]``,
            # three warm environments by default): a TAMS asset page sends three
            # segment reads at once, and every sign-in waits on the session signer.
            # API Gateway invokes the ``live`` alias that holds them. SnapStart is
            # dropped while provisioned concurrency is set (they cannot share a
            # version).
            #
            # One full vCPU, for CPU rather than footprint (it uses ~145 MB). A
            # container beyond the warm ones still cold-starts, and that work is
            # CPU-bound and single-threaded — imports, boto3 client construction, the
            # one validated RSA key parse — so at 512 MB (~0.29 vCPU) it was measured
            # at 2.8–3.5 s end to end. Above 1,769 MB Lambda adds cores, which this
            # single-threaded path cannot use.
            profile=LambdaProfiles.API_PARALLEL,
        )
        DomainTagAspect.tag(self._media_api_fn, "media")
        # The media Lambda signs its service calls as ``media-service``: the two that
        # find a live-source asset's store credential. Bound on THIS role only (its own
        # ``medialake:service-ids`` tag, overriding the stack-wide AssetServiceStack
        # ids at a higher priority), so no other role of this stack may act as
        # media-service and the media Lambda acts as no assets identity. It keeps the
        # release flags reader, which every role of the stack carries.
        Tags.of(self._media_api_fn.function.role).add(
            ServiceIdentity.SERVICE_IDS_TAG,
            ServiceIdentity.tag_value(ServiceIdentity.ids_for_role("MediaApiFn")),
            include_resource_types=["AWS::IAM::Role"],
            priority=ServiceIdentity.ROLE_TAG_PRIORITY,
        )
        # ...and the network gate for those calls: execute-api:Invoke on the two routes
        # alone (the viewer check, GET /v1/assets/{id}, carries the viewer's token and
        # needs no grant). The asset's connector names its integration, the resolve
        # names the secret (live-source-tams-playback).
        self._media_api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/connectors/*",
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/POST/v1/integrations/*/resolve",
                ],
            )
        )
        # ...and the store credential itself. The media Lambda serves every tenant, so
        # the grant cannot be pinned to one tenant's tag the way a connector Worker's
        # is; it is the Integration Service's secret path for this deployment, and the
        # ARN it reads is the one the (audited, tenant-scoped) resolve returned.
        self._media_api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
                    f"{resource_prefix}-{environment}/*/integration/*"
                ],
            )
        )
        if props.integrations_cmk_arn:
            self._media_api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[props.integrations_cmk_arn],
                    conditions={
                        "StringEquals": {
                            "kms:ViaService": f"secretsmanager.{self.region}.amazonaws.com"
                        }
                    },
                )
            )
        # The signer resolves its config (CloudFront domain, Key-Pair-Id, private-key
        # secret ARN) from SSM at runtime — in ONE GetParameters call — and reads the
        # signing private key (PEM) from Secrets Manager. Grant read on the three SSM
        # parameter paths (GetParameter stays for the health route's probe)...
        self._media_api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter", "ssm:GetParameters"],
                resources=[
                    _ssm_param_arn(media_cloudfront_domain_ssm),
                    _ssm_param_arn(media_key_pair_id_ssm),
                    _ssm_param_arn(media_secret_arn_ssm),
                ],
            )
        )
        # ...and on the media signing private-key secret. Its ARN is not known at deploy
        # time (the secret is created later by MediaDelivery, and only when a signing key
        # is provisioned), so scope by the secret's deterministic name — the trailing "-*"
        # matches the 6-character suffix Secrets Manager appends to every secret ARN.
        self._media_api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
                    f"{media_signing_secret_name}-*"
                ],
            )
        )

        # 2. Trash Purge Worker (DynamoDB Streams — TTL purge_at expiry)
        trash_purge_fn = factory.worker_function(
            "TrashPurgeFn",
            # Its OWN role, never the asset-event-workers class: it alone may delete a
            # tenant's derived files, and the derived bucket's DenyUntaggedDerivedWrite
            # exempts it BY ROLE NAME (...-LambdaFactoryTrashPurgeFn...). On the shared
            # role that exemption would miss it and every purge would fail AccessDenied.
            entry="backend/src/assets/workers/trash_purge",
            handler="handler.handler",
            description="Trash Purge Worker — cascade-deletes assets whose TTL expired",
            domain_layer=assets_domain_layer,
            environment_variables={
                **common_env,
                **lane_maintenance_env,
                "DERIVED_BUCKET_NAME": api_derived_bucket,
            },
            exclude=COMMON_EXCLUDE,
        )
        # The purge schedules its own second sweep of the asset's lanes.
        lane_maintenance_queue.grant_send_messages(trash_purge_fn.function)
        # Delete, never write: the worker removes the files a purged asset's locations
        # recorded, and only under the tenant-first asset layout, so a connector's or an
        # upload's object is out of reach whatever a location row says.
        trash_purge_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeletePurgedAssetDerivedFiles",
                actions=["s3:DeleteObject"],
                resources=[f"arn:aws:s3:::{api_derived_bucket}/tenant/*/assets/*"],
            )
        )
        # A frame sequence records its frames as one location naming a key prefix, so
        # deleting them means listing that prefix (read-only, same asset layout).
        trash_purge_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListPurgedAssetDerivedPrefixes",
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{api_derived_bucket}"],
                conditions={"StringLike": {"s3:prefix": ["tenant/*/assets/*"]}},
            )
        )
        # AssetPermanentlyDeleted is how search, the entity graph and collections learn
        # the asset is gone. publish_event reports a failed PutEvents by returning None,
        # so without this grant every purge event was dropped.
        events.EventBus.from_event_bus_name(
            self, "TrashPurgeAppBus", props.event_bus_name
        ).grant_put_events_to(trash_purge_fn.function)

        # 2b. Lane Maintenance Worker (SQS, delayed): finishes a split commit the request
        # that staged it did not, and sweeps a purged lane a second time.
        lane_maintenance_fn = factory.worker_function(
            "LaneMaintenanceFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/lane_maintenance",
            handler="handler.handler",
            description="Lane Maintenance Worker — split-commit finisher and purge sweep",
            domain_layer=assets_domain_layer,
            environment_variables={
                **common_env,
                **lane_maintenance_env,
                **props.limits.lane_maintenance_env(),
            },
            exclude=COMMON_EXCLUDE,
        )
        lane_maintenance_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                lane_maintenance_queue,
                batch_size=1,  # one resume per invocation: each may run for minutes
                report_batch_item_failures=True,
            )
        )
        # An unfinished version is looked at again: the worker re-sends its own message.
        lane_maintenance_queue.grant_send_messages(lane_maintenance_fn.function)
        # The finisher emits the `written` event the request would have (AssetMetadataUpdated).
        events.EventBus.from_event_bus_name(
            self, "LaneMaintenanceAppBus", props.event_bus_name
        ).grant_put_events_to(lane_maintenance_fn.function)
        # TTL on META#CORE.purge_at expires the core row; the REMOVE stream record
        # triggers the worker to cascade-delete the rest of the asset tree.
        # A stream mapping with retries and no `on_failure` DROPS the batch once they
        # are exhausted. For THIS consumer that means an asset whose core row expired
        # never gets the rest of its tree cascade-deleted — orphaned rows nobody is
        # looking for. Enforced by tests/test_stream_dlq_invariant.py.
        trash_purge_dlq = ManagedDeadLetterQueue(
            self,
            "TrashPurge",
            ManagedDeadLetterQueueProps(
                name="assets-trash-purge",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        trash_purge_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                assets_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=10,
                retry_attempts=3,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(trash_purge_dlq),
                # Only TTL expiries of an asset core. Transactional deletes (purge itself,
                # review rows, ingest claims, a lane purge's own deletes) and other rows'
                # TTLs (a segment lane's, once lanes carry a retention) never invoke the
                # worker; the handler re-checks the image as defence in depth.
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.is_equal("REMOVE"),
                            "userIdentity": {
                                "type": lambda_.FilterRule.is_equal("Service"),
                                "principalId": lambda_.FilterRule.is_equal(
                                    "dynamodb.amazonaws.com"
                                ),
                            },
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.is_equal("META#CORE")}}
                            },
                        }
                    )
                ],
            )
        )

        # 2c. A removed representation's files (EventBridge → SQS → Trash Purge Worker).
        # POST /assets/{id}/representations/{rep}/remove deletes the rows and records
        # RepresentationRemoved (naming the managed files) in one transaction; the outbox
        # publishes it. The files are deleted by the trash purge worker, the one role the
        # derived bucket exempts for deletes, never by the assets API role. A refused delete
        # is redelivered, then dead-lettered, and the DLQ alarms (ManagedQueue).
        removed_files_mq = ManagedQueue(
            self,
            "RemovedRepresentationFiles",
            ManagedQueueProps(
                name="assets-removed-representation-files",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        trash_purge_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                removed_files_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "RemovedRepresentationFilesRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "RemovedRepresentationFilesBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["RepresentationRemoved"],
            ),
            targets=[AppBusTarget.queue(removed_files_mq.queue)],
        )

        # 3. Connector Deletion Worker (EventBridge → SQS → Lambda)
        connector_deleted_mq = ManagedQueue(
            self,
            "ConnectorDeleted",
            ManagedQueueProps(
                name="assets-connector-deleted",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        connector_deleted_queue = connector_deleted_mq.queue

        connector_deleted_fn = factory.worker_function(
            "ConnectorDeletedFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/handle_connector_deleted",
            handler="handler.handler",
            description="Connector Deletion Worker — orphans assets when a connector is deleted",
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=COMMON_EXCLUDE,
        )
        connector_deleted_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                connector_deleted_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        # EventBridge rule: ConnectorDeleted → SQS queue
        app_bus_rule(
            self,
            "ConnectorDeletedRule",
            event_bus=events.EventBus.from_event_bus_name(self, "AppBus", props.event_bus_name),
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                detail_type=["ConnectorDeleted"],
            ),
            targets=[AppBusTarget.queue(connector_deleted_queue)],
        )

        # 4. (cont.) Version restore failures (EventBridge → SQS → Lambda). The S3
        # connector publishes AssetVersionRestoreFailed when S3 refuses the copy back
        # the worker marks the representation's restore request
        # failed so the version listing, and the UI, report it.
        restore_failed_mq = ManagedQueue(
            self,
            "VersionRestoreFailed",
            ManagedQueueProps(
                name="assets-version-restore-failed",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        restore_failed_fn = factory.worker_function(
            "VersionRestoreFailedFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/handle_version_restore_failed",
            handler="handler.handler",
            description="Marks a representation's restore request failed when its copy fails",
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=COMMON_EXCLUDE,
        )
        restore_failed_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                restore_failed_mq.queue, batch_size=10, report_batch_item_failures=True
            )
        )
        tier_bulk_fn = factory.worker_function(
            "TierBulkFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/tier_bulk",
            handler="handler.handler",
            description="Bulk storage placement worker — decides each item of a bulk tier request",
            domain_layer=assets_domain_layer,
            environment_variables={
                **common_env,
                # It asks the connectors API for the Worker commands with the same
                # signed call the API Lambda makes, so it needs the gateway base URL
                # the API Lambda has. Found live: without it every bulk item failed
                # with "PLATFORM_API_BASE_URL is not configured" and stayed pending.
                **metadata_versioning_env,
                "TIER_BULK_QUEUE_URL": tier_bulk_mq.queue.queue_url,
            },
            exclude=COMMON_EXCLUDE,
        )
        tier_bulk_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                tier_bulk_mq.queue,
                batch_size=1,
                report_batch_item_failures=True,
                max_concurrency=10,
            )
        )
        tier_bulk_mq.queue.grant_send_messages(self._api_fn.function)
        # It announces StorageTierRequested per queued item and asks the connectors API
        # for the Worker commands (the same signed call the API makes).
        events.EventBus.from_event_bus_name(
            self, "AppBusTierBulkPublish", props.event_bus_name
        ).grant_put_events_to(tier_bulk_fn.function)

        # It republishes StorageTierRequestFailed on media-lake.assets (audit,
        # notifications, the async-job router).
        events.EventBus.from_event_bus_name(
            self, "AppBusRestoreFailedPublish", props.event_bus_name
        ).grant_put_events_to(restore_failed_fn.function)
        app_bus_rule(
            self,
            "VersionRestoreFailedRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "AppBusRestoreFailed", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                # The same Worker reports storage-tiering failures and the Expedited →
                # Standard downgrade; one queue, one worker.
                detail_type=[
                    "AssetVersionRestoreFailed",
                    "StorageTierRequestFailed",
                    "StorageTierRetrievalDowngraded",
                ],
            ),
            targets=[AppBusTarget.queue(restore_failed_mq.queue)],
        )

        # 4a. Storage root projection (EventBridge → SQS → Lambda). The assets domain's
        # copy of each connector's storage identity, from the connector lifecycle events
        # (contracts/events/connector-*.schema.json). Writes are conditioned on
        # config_rev, so redelivery and reordering are harmless.
        storage_roots_mq = ManagedQueue(
            self,
            "ProjectStorageRoots",
            ManagedQueueProps(
                name="assets-project-storage-roots",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Above the worker's 300 s timeout, or Lambda refuses the event source
                # mapping at deploy time (synth does not check it).
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        storage_roots_fn = factory.worker_function(
            "ProjectStorageRootsFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/project_storage_roots",
            handler="handler.handler",
            description="Projects connector lifecycle events into assets-owned storage roots",
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=COMMON_EXCLUDE,
        )
        storage_roots_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                storage_roots_mq.queue, batch_size=10, report_batch_item_failures=True
            )
        )
        app_bus_rule(
            self,
            "ProjectStorageRootsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "AppBusStorageRoots", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                detail_type=[
                    "ConnectorCreated",
                    "ConnectorUpdated",
                    "ConnectorEnabled",
                    "ConnectorDisabled",
                    "ConnectorDeleted",
                ],
            ),
            targets=[AppBusTarget.queue(storage_roots_mq.queue)],
        )
        self._add_storage_root_reconciler(
            factory=factory,
            assets_domain_layer=assets_domain_layer,
            # The reconciler calls the platform API (GET /tenants, the connectors
            # snapshots), so it needs the API base URL that common_env does not carry.
            common_env={**common_env, **metadata_versioning_env},
            exclude=COMMON_EXCLUDE,
            alarm_topic=observability.alarm_topic,
            resource_prefix=resource_prefix,
            environment=environment,
        )

        # The app bus, for the rules below that consume what pipeline nodes publish.
        node_events_bus = events.EventBus.from_event_bus_name(
            self, "NodeEventsBus", props.event_bus_name
        )

        # 4b'. Review Decision Worker (EventBridge → SQS → Lambda): an approved
        # review publishes the lane versions it reviewed (a crop plan held for review).
        review_decision_mq = ManagedQueue(
            self,
            "ReviewDecision",
            ManagedQueueProps(
                name="assets-review-decision",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        review_decision_fn = factory.worker_function(
            "ReviewDecisionFn",
            entry="backend/src/assets/workers/review_decision",
            handler="handler.handler",
            description="Publishes the lane versions an approved review reviewed",
            domain_layer=assets_domain_layer,
            environment_variables={**common_env, "REVIEWS_TABLE_NAME": reviews_table_name},
            exclude=COMMON_EXCLUDE,
        )
        review_decision_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                review_decision_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        events.Rule(
            self,
            "ReviewDecisionRule",
            event_bus=node_events_bus,
            event_pattern=events.EventPattern(
                source=[ReviewService.EVENT_SOURCE],
                detail_type=["ReviewDecisionSubmitted"],
                # ``decision`` is the verb (``approve``); ``status`` is the review's
                # outcome, which is what publishes.
                detail={"status": ["approved"]},
            ),
            targets=[events_targets.SqsQueue(review_decision_mq.queue)],
        )
        # It republishes MetadataAliasUpdated, and re-reads the decision from the review.
        node_events_bus.grant_put_events_to(review_decision_fn.function)
        for statement in self._reviews_read_statements(reviews_table_name, kms_key_arn):
            review_decision_fn.function.add_to_role_policy(statement)

        # 4c (deleted, timeline-metadata-model D4a/): the async segment
        # write path — SegmentBatchExtractedRule + its SQS queue/DLQ + the
        # apply_segment_batch worker — is GONE, not rewired. Segment writes are
        # synchronous (POST /assets/{id}/segments): a strict validation
        # rejection now reaches the caller in the response instead of a DLQ
        # nobody reads, and assembly-across-calls covers any lane too large for
        # one request. Producers (transcribe-audio) call the route via
        # MetadataWriteClient.

        # 4d. Apply Embedded Metadata Worker (EventBridge → SQS → Lambda)
        # Probe/extraction nodes publish EmbeddedMetadataExtracted; this worker
        # persists per-standard blocks (flat searchable field index, chunked
        # under the item cap) keyed to (repId, version) — embedded metadata is
        # queryable without re-probing files.
        apply_embedded_mq = ManagedQueue(
            self,
            "ApplyEmbeddedMetadata",
            ManagedQueueProps(
                name="assets-apply-embedded-metadata",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        apply_embedded_queue = apply_embedded_mq.queue

        apply_embedded_fn = factory.worker_function(
            "ApplyEmbeddedMetadataFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/apply_embedded_metadata",
            handler="handler.handler",
            description="Persists extracted embedded standards blocks per representation version",
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=COMMON_EXCLUDE,
        )
        apply_embedded_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                apply_embedded_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        # The worker also fills the named fields of every per-file block from the tags it
        # stores: it lists the active ``representation`` blocks and reads each one's compiled
        # artifact (two GET routes, both signed), and it announces the source file's written
        # namespaces with AssetMetadataUpdated so the asset is reindexed. publish_events reports
        # a failed PutEvents by returning None, so without the grant the reindex never fires.
        apply_embedded_fn.function.add_environment(
            EnvVars.PLATFORM_API_BASE_URL, api_gateway_endpoint
        )
        apply_embedded_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks/*",
                ],
            )
        )
        events.EventBus.from_event_bus_name(
            self, "AppBusEmbeddedMetadataPublish", props.event_bus_name
        ).grant_put_events_to(apply_embedded_fn.function)

        app_bus_rule(
            self,
            "EmbeddedMetadataExtractedRule",
            event_bus=node_events_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.nodes"],
                detail_type=["EmbeddedMetadataExtracted"],
            ),
            targets=[AppBusTarget.queue(apply_embedded_queue)],
        )

        # 4e. Project Namespace Eligibility Worker (block publishes → SQS → Lambda → DynamoDB)
        # A segment-plane block publish writes the lane's search eligibility row, which the
        # segment indexer reads before it indexes a row for that namespace.
        project_eligibility_queue = ManagedQueue(
            self,
            "ProjectNamespaceEligibility",
            ManagedQueueProps(
                name="assets-project-namespace-eligibility",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        ).queue

        project_eligibility_fn = factory.worker_function(
            "ProjectNamespaceEligibilityFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/project_namespace_eligibility",
            handler="handler.handler",
            description=(
                "Project Namespace Eligibility Worker — segment-plane block publishes into "
                "segment-lane search eligibility rows"
            ),
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=COMMON_EXCLUDE,
        )
        project_eligibility_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                project_eligibility_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        app_bus_rule(
            self,
            "NamespaceEligibilityEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "NamespaceEligibilityBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=[SchemaService.EVENT_SOURCE],
                detail_type=[
                    SchemaService.EventTypes.BLOCK_VERSION_PUBLISHED,
                    # An in-place change of the loose-blob switch moves the stored row.
                    SchemaService.EventTypes.BLOCK_SETTINGS_UPDATED,
                ],
            ),
            targets=[AppBusTarget.queue(project_eligibility_queue)],
        )

        # 5. Index Assets Worker (EventBridge → SQS → Lambda → OpenSearch)
        index_assets_mq = ManagedQueue(
            self,
            "IndexAssets",
            ManagedQueueProps(
                name="assets-index",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        index_assets_queue = index_assets_mq.queue
        # A write that finds the tenant's content index missing (still provisioning) is
        # parked here and retried: 15-minute visibility x 96 receives = the 24 h window,
        # then this queue's DLQ.
        index_assets_parked = self._parked_queue(
            "IndexAssetsParked",
            ContentIndexConst.PARKED_QUEUE_NAMES["index-assets"],
            environment,
            resource_prefix,
            observability,
            props.removal_policy,
        )

        # Entity lens (plan E.1): the indexer denormalises an asset's entity links onto its
        # document, which means READING the Entity Service's data table: the asset
        # partition's relationship rows and each linked entity's CORE. Imported by its
        # deterministic name ({prefix}-{env}-entities-data) rather than as a cross-stack
        # reference, so this stack neither depends on nor waits for the Entity Service.
        entities_table = dynamodb.Table.from_table_name(
            self,
            "EntitiesDataTableForIndexer",
            f"{resource_prefix}-{environment}-{NeptuneGraph.ENTITIES_DATA_TABLE_NAME}",
        )
        # On the shared execution ROLE, because that is what the worker runs as.
        entities_table.grant_read_data(assets_os_role)
        index_assets_fn = factory.worker_function(
            "IndexAssetsFn",
            entry="backend/src/assets/workers/index_assets",
            handler="handler.handler",
            execution_role=assets_os_role,
            domain_layer=assets_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description="Index Assets Worker — indexes asset events into OpenSearch",
            environment_variables={
                **common_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # The tenant's write alias is derived per document
                # (`content_indexes.resolve_write_target`), so there is no index name.
                ContentIndexConst.ENV_PARKED_QUEUE_URL: index_assets_parked.queue_url,
                "ENTITIES_DATA_TABLE_NAME": entities_table.table_name,
            },
            exclude=COMMON_EXCLUDE,
        )
        index_assets_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                index_assets_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        index_assets_parked.grant_send_messages(index_assets_fn.function)
        # Announces every document write and delete (DocumentIndexed / DocumentDeleted).
        events.EventBus.from_event_bus_name(
            self, "IndexAssetsAppBus", props.event_bus_name
        ).grant_put_events_to(index_assets_fn.function)
        index_assets_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                index_assets_parked,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        # EventBridge rule: media-lake.assets → SQS index queue. A detail-type LIST, not
        # the whole source: MediaWindowReady (one per live source per minute) and
        # SegmentsRedacted cannot change the asset document, and matching the source
        # re-indexed the asset on each. The list is mirrored from the domain's events
        # and pinned by infra/tests/test_asset_index_rule_mirror.py.
        app_bus_rule(
            self,
            "AssetEventsIndexRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "AssetEventsBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=[AssetService.EVENT_SOURCE],
                detail_type=list(AssetService.INDEX_DETAIL_TYPES),
            ),
            targets=[AppBusTarget.queue(index_assets_queue)],
        )
        # Entity events that change what an asset's documents say about entities (search
        # freshness). An asset-sourced link names the asset and reindexes it; an
        # entity↔entity edge, a merge or a delete names no asset, so the indexers fan out
        # through the entities table's reverse rows to every asset whose documents reach an
        # endpoint. Type-agnostic: any relationship type can change a related id. Both media
        # projections subscribe, so assets and their moments refresh together.
        entity_link_detail_types = [
            "AssetRelationshipCreated",
            "RelationshipCreated",
            "RelationshipDeleted",
            "EntityMerged",
            "EntityDeleted",
            # Entity NAMES ride the media documents: a rename or
            # alias change reindexes the linked media.
            "EntityUpdated",
            "EntityCreated",
            # Lifecycle: Trash, restore and the start of a purge
            # change whether an entity may appear on an asset's documents.
            "EntityTrashed",
            "EntityRestored",
            "EntityPurging",
        ]
        entity_link_bus = events.EventBus.from_event_bus_name(
            self, "AssetEntityLinkBus", props.event_bus_name
        )
        # Entity events are the only thing keeping search documents fresh, so a consumer
        # that cannot deliver must leave a record. Where the Region runs EventsV2 the
        # consumers are subscribers and their failures go to the stack's shared
        # delivery-failure queue (constructs.data.app_bus); on the classic bus each rule
        # target gets its own encrypted dead-letter queue with the platform DLQ alarms.
        # Both carry the same bounded retry policy.
        entity_link_dlqs: RuleTargetDlqs | None = None

        def _entity_link_target_options(key: str) -> dict:
            nonlocal entity_link_dlqs
            options: dict = {
                "retry_attempts": RULE_TARGET_RETRY_ATTEMPTS,
                "max_event_age": RULE_TARGET_MAX_EVENT_AGE,
            }
            if EventsV2.supported(self.region):
                return options
            if entity_link_dlqs is None:
                entity_link_dlqs = RuleTargetDlqs(
                    self,
                    "EntityLinkRuleDlqs",
                    environment=environment,
                    resource_prefix=resource_prefix,
                    domain="assets",
                    alarm_topic=observability.alarm_topic,
                    escalator_function_arn=observability.escalator_function_arn,
                    removal_policy=props.removal_policy,
                )
            stem = "".join(part.title() for part in key.split("-"))
            options["dead_letter_queue"] = entity_link_dlqs.create(
                f"{stem}EntityLinkDlq", f"assets-{key}-entity-link-rule"
            ).dlq
            return options

        app_bus_rule(
            self,
            "AssetEntityLinkIndexRule",
            event_bus=entity_link_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=entity_link_detail_types,
            ),
            targets=[
                AppBusTarget.queue(index_assets_queue, **_entity_link_target_options("asset-index"))
            ],
        )

        # 5a. Collection ids worker (Collections item events → SQS → Lambda → DynamoDB)
        # Keeps the asset's local copy of the collections that hold it (a segment item counts
        # for its owning asset) and asks the asset indexer above to rebuild the document, which
        # then carries `collection_ids`. The indexer's own queue is the rebuild channel, so no
        # event is published and nothing else reacts to the change.
        collection_ids_queue = ManagedQueue(
            self,
            "CollectionIds",
            ManagedQueueProps(
                name="assets-collection-ids",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        ).queue
        collection_ids_fn = factory.worker_function(
            "CollectionIdsFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/collection_ids",
            handler="handler.handler",
            description=(
                "Collection Ids Worker — keeps the asset's collection membership copy and "
                "requests a document rebuild"
            ),
            domain_layer=assets_domain_layer,
            environment_variables={**common_env, "INDEX_QUEUE_URL": index_assets_queue.queue_url},
            exclude=COMMON_EXCLUDE,
        )
        assets_table.grant_read_write_data(collection_ids_fn.function)
        index_assets_queue.grant_send_messages(collection_ids_fn.function)
        collection_ids_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                collection_ids_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "CollectionItemEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "CollectionItemEventsBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=[CollectionsService.EVENT_SOURCE],
                detail_type=["CollectionItemAdded", "CollectionItemRemoved"],
                # A segment item counts for its owning asset. Entity items go to Entities.
                detail={"kind": ["asset", "asset_segment"]},
            ),
            targets=[AppBusTarget.queue(collection_ids_queue)],
        )

        # 5b. Index Segments Worker (DynamoDB Streams → Lambda → OpenSearch)
        #
        # A STREAM rather than EventBridge, because the segment plane's production is
        # one `C#{chunk}` item per chunk of a lane (live-source-read-efficiency):
        # the chunk write IS the publication event, so reacting to it lets the worker
        # re-project exactly the chunk that changed from the source of truth, and it
        # covers windows, re-runs, promotes, reverts, restores, redactions and TTL
        # expiry with one trigger.
        #
        # Filtered to the four SK families that matter so the single-table noise never
        # reaches the function. `P#` (pending), `H#` (history), `V#`/`VA#` and `SUM#`
        # rows are deliberately NOT included: a chunk holds production and nothing
        # else, so unapproved content cannot reach search (C.5 / D.2).
        #
        # Without this the segment plane is write-only — commits persist rows and
        # chunks correctly, `segment` exists and is mapped, and nothing moves
        # one to the other.
        index_segments_dlq = ManagedDeadLetterQueue(
            self,
            "IndexSegments",
            ManagedDeadLetterQueueProps(
                name="assets-segments-indexer",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        index_segments_parked = self._parked_queue(
            "IndexSegmentsParked",
            ContentIndexConst.PARKED_QUEUE_NAMES["index-segments"],
            environment,
            resource_prefix,
            observability,
            props.removal_policy,
        )

        index_segments_fn = factory.worker_function(
            "IndexSegmentsFn",
            entry="backend/src/assets/workers/index_segments",
            handler="handler.handler",
            execution_role=assets_os_role,
            domain_layer=assets_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description=(
                "Index Segments Worker — projects approved segment versions "
                "(observations + chunks) into OpenSearch"
            ),
            environment_variables={
                **common_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # Writes go to the tenant's `segments_{t}_write` alias, derived per
                # document, so there is no index name.
                ContentIndexConst.ENV_PARKED_QUEUE_URL: index_segments_parked.queue_url,
                # Segment documents carry the owning asset's entity links,
                # read from the Entity Service's table like the asset indexer does.
                "ENTITIES_DATA_TABLE_NAME": entities_table.table_name,
            },
            exclude=COMMON_EXCLUDE,
        )
        # Entity-link freshness for the SEGMENT projection. The stream above never sees an
        # entity edge, so a second function on the same package consumes the entity events
        # (EventBridge → SQS) and rewrites the four entity fields on an asset's segment
        # documents in place. Its own queue and DLQ: a stuck entity refresh must not block
        # the stream, and a stream failure must not hide a refresh failure.
        segment_entity_links_mq = ManagedQueue(
            self,
            "IndexSegmentEntityLinks",
            ManagedQueueProps(
                name="assets-segments-entity-links",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        segment_entity_links_fn = factory.worker_function(
            "IndexSegmentEntityLinksFn",
            entry="backend/src/assets/workers/index_segments",
            handler="handler.entity_links_handler",
            execution_role=assets_os_role,
            domain_layer=assets_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description=(
                "Index Segments Worker (entity links) — refreshes the entity fields on an "
                "asset's segment documents after an entity link, merge or delete"
            ),
            environment_variables={
                **common_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                "ENTITIES_DATA_TABLE_NAME": entities_table.table_name,
            },
            exclude=COMMON_EXCLUDE,
        )
        segment_entity_links_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                segment_entity_links_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "SegmentEntityLinkIndexRule",
            event_bus=entity_link_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=entity_link_detail_types,
            ),
            targets=[
                AppBusTarget.queue(
                    segment_entity_links_mq.queue, **_entity_link_target_options("segment-links")
                )
            ],
        )
        index_segments_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                assets_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                # One commit writes the alias row TWICE — an INSERT creating the
                # candidate, then a MODIFY moving production — microseconds apart.
                # With the default zero window the ESM returns as soon as records
                # exist, so those two landed in SEPARATE invocations and each one
                # re-read the whole lane and re-bulked every document. Measured on
                # test deployment: two identical 16-document reindexes per commit.
                #
                # A short window collects them into one batch, where the worker's
                # unit-of-work dedup collapses them. Two seconds of extra latency on
                # an already-async projection is a good trade for halving the work,
                # and it compounds on a busy lane.
                max_batching_window=Duration.seconds(2),
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                # A stream record that keeps failing must land somewhere visible
                # rather than ageing out of the 24h stream unnoticed.
                on_failure=lambda_events.SqsDlq(index_segments_dlq),
                filters=[
                    # DynamoDB stream records expose the key map as ``Keys``
                    # (capitalized); Lambda filter field names are case-sensitive.
                    #
                    # A lane chunk (live-source-read-efficiency): production is one
                    # item per chunk, so a chunk's INSERT/MODIFY re-projects that chunk
                    # and its REMOVE (TTL) withdraws it. `H#`, `V#`, `VA#`, `P#`, `SUM#`
                    # never arrive. Continuation parts (`C#{c}#P{i}`) match the prefix
                    # too; the worker ignores them (`keys.is_chunk_base_sk`).
                    lambda_.FilterCriteria.filter(
                        {"dynamodb": {"Keys": {"SK": {"S": lambda_.FilterRule.begins_with("C#")}}}}
                    ),
                    # A lane's STATE — its `purged_at` withdraws the lane's documents.
                    lambda_.FilterCriteria.filter(
                        {"dynamodb": {"Keys": {"SK": {"S": lambda_.FilterRule.is_equal("STATE")}}}}
                    ),
                    # Denormalised asset facets (title / status / type). Its REMOVE
                    # also withdraws a deleted asset's documents.
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.is_equal("META#CORE")}}
                            }
                        }
                    ),
                ],
            )
        )

        # --- Asset downloads (asset-downloads plan) ---
        downloads = self._create_downloads(
            factory=factory,
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            domain_layer=assets_domain_layer,
            encryption_key=encryption_key,
            observability=observability,
            common_env=common_env,
            platform_env=metadata_versioning_env,
            exclude=COMMON_EXCLUDE,
            assets_table=assets_table,
        )

        # The connector Worker reports a download's failed retrieval on the same queue as
        # every other tiering failure; the consumer hands it to the download worker as a
        # ``retrieval_failed`` step, so it needs that one queue and nothing of the jobs.
        downloads["queue"].grant_send_messages(restore_failed_fn.function)
        restore_failed_fn.function.add_environment(
            "DOWNLOADS_QUEUE_URL", downloads["queue"].queue_url
        )

        # --- Tenant erasure (TenantDeletionRequested → queue → worker) ---
        self._create_tenant_erasure_worker(
            factory=factory,
            domain_layer=assets_domain_layer,
            common_env=common_env,
            exclude=COMMON_EXCLUDE,
            observability=observability,
            assets_table=assets_table,
            review_table=review_table,
            jobs_table=downloads["jobs_table"],
            downloads_bucket=downloads["bucket"],
            derived_bucket_name=api_derived_bucket,
        )

        # --- DynamoDB grants ---
        all_fns = [
            self._api_fn,
            trash_purge_fn,
            connector_deleted_fn,
            storage_roots_fn,
            review_decision_fn,
            apply_embedded_fn,
            project_eligibility_fn,
            tier_bulk_fn,
        ]
        for fn in all_fns:
            assets_table.grant_read_write_data(fn.function)

        # The functions that run lifecycle commands write their events to the outbox and
        # clear them once published; nothing else touches it.
        for fn in (self._api_fn, connector_deleted_fn):
            self._outbox.grant_writer(fn.function)

        # The asset indexer reads the asset rows, and writes exactly one: every full
        # (re)index allocates the asset's next search sequence with an atomic UpdateItem
        # on its SEQ row (AssetRepository.next_doc_seq), and an event for an asset that
        # is gone deletes that row again (discard_doc_seq), so it needs those two actions.
        assets_table.grant_read_data(index_assets_fn.function)
        assets_table.grant(index_assets_fn.function, "dynamodb:UpdateItem", "dynamodb:DeleteItem")
        # The segment indexer reads a lane's STATE and the chunk that changed, and
        # the asset META#CORE row (denormalised facets).
        assets_table.grant_read_data(index_segments_fn.function)
        # The entity-link refresher reads nothing from the assets table today, but it runs
        # the same package on the same role; a future read must not fail on a grant.
        assets_table.grant_read_data(segment_entity_links_fn.function)

        # The Assets API writes quarantined duplicate-review candidates (link_and_review).
        review_table.grant_read_write_data(self._api_fn.function)
        self._review_table = review_table

        # --- API Gateway deployment ---
        self._create_api_deployment(extra_depends_on=[downloads["api_fn"]])

        # SSM parameters are created automatically by DynamoDBTable construct
        # (see constructs/dynamodb_table.py _create_ssm_parameters)

        self._assets_table = assets_table

    # -----------------------------------------------------------------
    # DynamoDB table
    # -----------------------------------------------------------------

    # v2 four-axis model: ONE overloaded GSI1 (LOC# / HASH# / REFASSET#).
    # PK = TENANT#{t}#ASSET#{assetId} (no INV# partition). Status/type/owner/
    # connector filtering -> OpenSearch; trash purge -> TTL (purge_at) + Streams.
    def _create_tenant_erasure_worker(
        self,
        *,
        factory: LambdaFactory,
        domain_layer,
        common_env: dict[str, str],
        exclude: list[str],
        observability,
        assets_table: dynamodb.ITable,
        review_table: dynamodb.ITable,
        jobs_table: dynamodb.ITable,
        downloads_bucket,
        derived_bucket_name: str,
    ) -> None:
        """Erase a deleted tenant's assets data (``workers/tenant_erasure``).

        ``TenantDeletionRequested`` → managed queue (with its DLQ and alarms) → worker, then
        a ``TenantDataErased`` ack for audit's erasure verification. The worker has its OWN
        role, never the asset-event-workers class: it alone may scan the tables and delete
        files by tenant prefix, and the derived bucket's ``DenyUntaggedDerivedWrite`` exempts
        it by role name (``DerivedBucket``, ``…LambdaFactoryTenantErasur…``).

        Files: only the tenant's own prefix in the derived bucket (``tenant/*``) and in the
        downloads bucket (``tenants/*/downloads/*``). Nothing grants a connector bucket.
        """
        props = self._props
        fn = factory.worker_function(
            "TenantErasureFn",
            entry="backend/src/assets/workers/tenant_erasure",
            handler="handler.handler",
            description="Tenant erasure — deletes a deleted tenant's assets rows and files",
            domain_layer=domain_layer,
            environment_variables={
                **common_env,
                "DUPLICATE_REVIEW_TABLE_NAME": review_table.table_name,
                "DOWNLOAD_JOBS_TABLE_NAME": jobs_table.table_name,
                "DERIVED_BUCKET_NAME": derived_bucket_name,
                "DOWNLOADS_BUCKET_NAME": downloads_bucket.bucket_name,
            },
            exclude=exclude,
        )
        # The prefix sweep reads each table and deletes rows; the checkpoint row is a Put.
        for table in (assets_table, review_table, jobs_table):
            table.grant_read_write_data(fn.function)

        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteTenantDerivedFiles",
                actions=["s3:DeleteObject"],
                resources=[f"arn:aws:s3:::{derived_bucket_name}/tenant/*"],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListTenantDerivedFiles",
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{derived_bucket_name}"],
                conditions={"StringLike": {"s3:prefix": ["tenant/*"]}},
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeleteTenantDownloadFiles",
                actions=["s3:DeleteObject"],
                resources=[downloads_bucket.arn_for_objects("tenants/*/downloads/*")],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListTenantDownloadFiles",
                actions=["s3:ListBucket"],
                resources=[downloads_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": ["tenants/*/downloads/*"]}},
            )
        )
        # The ack. publish_event swallows an AccessDenied, so a stack test pins the grant.
        events.EventBus.from_event_bus_name(
            self, "TenantErasureAppBus", props.event_bus_name
        ).grant_put_events_to(fn.function)

        # Durable handoff, the same shape as the connector-deleted consumer: rule → managed
        # queue (with its DLQ and alarms) → worker. Above the worker's 300 s timeout, or
        # Lambda refuses the event source mapping at deploy time (synth does not check it).
        erasure_mq = ManagedQueue(
            self,
            "TenantErasure",
            ManagedQueueProps(
                name="assets-tenant-erasure",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(1800),
                removal_policy=props.removal_policy,
            ),
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                erasure_mq.queue,
                batch_size=1,
                max_concurrency=2,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "TenantErasureRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "TenantErasureRuleBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"], detail_type=["TenantDeletionRequested"]
            ),
            targets=[AppBusTarget.queue(erasure_mq.queue)],
        )
        # A long erasure continues itself: it queues the same event again when the
        # invocation runs short of time (its positions are saved in the tables).
        erasure_mq.queue.grant_send_messages(fn.function)
        fn.function.add_environment("ERASURE_QUEUE_URL", erasure_mq.queue.queue_url)

    def _add_storage_root_reconciler(
        self,
        *,
        factory: LambdaFactory,
        assets_domain_layer,
        common_env: dict[str, str],
        exclude: list[str],
        alarm_topic,
        resource_prefix: str,
        environment: str,
    ) -> None:
        """Repair the storage-root projection from the connectors API, daily.

        The projection follows connector lifecycle events, and an event published before
        this stack's subscription existed is never delivered: the managed intake connector
        is seeded by the connector stack, and stacks deploy in no fixed order. The worker
        lists tenants and each tenant's storage-root snapshots over the API and applies
        them like the events (``workers/reconcile_storage_roots``).

        No deploy-time run: a route that names a root the projection lacks repairs it on
        the spot (``infra/root_directory.py``), so the first upload after a deploy is not
        refused; the schedule catches the drift no request has touched yet (a paused or
        deleted connector whose event was lost).
        """
        from aws_cdk import aws_cloudwatch as cloudwatch
        from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions

        reconcile_fn = factory.worker_function(
            "ReconcileStorageRootsFn",
            execution_role=factory.role_class("asset-event-workers"),
            entry="backend/src/assets/workers/reconcile_storage_roots",
            handler="handler.handler",
            description="Repairs assets-owned storage roots from the connectors API",
            domain_layer=assets_domain_layer,
            environment_variables=common_env,
            exclude=exclude,
        )
        reconcile_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/tenants",
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/connectors/storage-roots",
                ],
            )
        )
        events.Rule(
            self,
            "ReconcileStorageRootsSchedule",
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[events_targets.LambdaFunction(reconcile_fn.function)],
        )

        failed = cloudwatch.Alarm(
            self,
            "ReconcileStorageRootsFailedAlarm",
            alarm_name=f"{resource_prefix}-{environment}-assets-root-reconcile-failed",
            metric=reconcile_fn.function.metric_errors(period=Duration.days(1), statistic="Sum"),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "The storage-root reconciler failed: some tenant's roots could not be "
                "repaired from the connectors API, so Locations naming them may be refused."
            ),
        )
        failed.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

    def _create_assets_table(
        self,
        environment: str,
        encryption_key: kms.IKey,
    ) -> dynamodb.ITable:
        """Create the assets DynamoDB table with PK/SK + one overloaded GSI1 + TTL + Streams."""
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            EncryptionType,
            GSIConfig,
        )

        table_construct = DynamoDBTable(
            self,
            "AssetsTable",
            props=DynamoDBTableProps(
                table_name="assets",
                environment=environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="purge_at",
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=encryption_key,
                removal_policy=self._props.removal_policy,
            ),
        )
        return table_construct.table

    # Dedicated duplicate-review store. Tenant-partitioned PK/SK, one overloaded GSI1
    # for tenant-scoped candidate listing, TTL (purge_at) for the bounded
    # escalation window. Separate from the assets table and the connector Human Review store.
    def _reviews_read_statements(
        self, reviews_table_name: str, kms_key_arn: str
    ) -> list[iam.PolicyStatement]:
        """Read-only on the Reviews table: a review's METADATA item and SUBJECT# rows.

        The table is CMK-encrypted with the core key, so the read needs Decrypt too.
        """
        return [
            iam.PolicyStatement(
                sid="ReadReviewsForSegmentHolds",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{reviews_table_name}"
                ],
            ),
            iam.PolicyStatement(
                sid="DecryptReviewsTable",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[kms_key_arn],
            ),
        ]

    def _create_review_table(
        self,
        environment: str,
        encryption_key: kms.IKey,
    ) -> dynamodb.ITable:
        """Create the dedicated duplicate-review store (PK/SK + GSI1 + TTL)."""
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            EncryptionType,
            GSIConfig,
        )

        table_construct = DynamoDBTable(
            self,
            "DuplicateReviewTable",
            props=DynamoDBTableProps(
                table_name="duplicate-review",
                environment=environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="purge_at",
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=encryption_key,
                removal_policy=self._props.removal_policy,
            ),
        )
        return table_construct.table

    def _parked_queue(
        self,
        construct_id: str,
        name: str,
        environment: str,
        resource_prefix: str,
        observability,
        removal_policy,
    ) -> sqs.IQueue:
        """An indexer's parked-writes queue: 15-minute visibility x 96 receives = 24 h."""
        return ManagedQueue(
            self,
            construct_id,
            ManagedQueueProps(
                name=name,
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(ContentIndexConst.PARKED_VISIBILITY_SECONDS),
                max_receive_count=ContentIndexConst.PARKED_MAX_RECEIVE_COUNT,
                removal_policy=removal_policy,
            ),
        ).queue

    # -----------------------------------------------------------------
    # API Gateway deployment
    # -----------------------------------------------------------------

    def _create_api_deployment(self, extra_depends_on: list | None = None) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="AssetServiceStack",
            depends_on=[self._api_fn, self._media_api_fn, *(extra_depends_on or [])],
        )

    # -----------------------------------------------------------------
    # Asset downloads
    # -----------------------------------------------------------------

    def _create_downloads(
        self,
        *,
        factory: LambdaFactory,
        rest_api,
        authorizer_id: str,
        domain_layer,
        encryption_key: kms.IKey,
        observability,
        common_env: dict[str, str],
        platform_env: dict[str, str],
        exclude: list[str],
        assets_table: dynamodb.ITable,
    ) -> dict:
        """Downloads: jobs table, Downloads API, step worker + queue, restore sweep.

        * ``/downloads`` is its own API Lambda (one Lambda per root resource) and the
          one entry point for every download, so its presigned-URL responses can be
          kept out of API Gateway body logging without losing it for ``/assets``.
        * One SQS queue carries every job step; the worker fans out and fans in on it.
        * A one-minute schedule runs the restore sweep and the stalled-job check.

        Reads of source bytes need ``s3:GetObject`` on wherever the bytes live: the
        same-account connector ingest buckets and the Derived bucket. A cross-account
        connector bucket must grant these roles read in its own bucket policy — the same
        requirement the resolver's presigned playback URLs already carry. Retrievals of
        offline files are not this service's: the worker asks the file's connector
        Worker (``restore_archived`` through ``POST /connectors/{id}/tier-object``), so no
        download role holds ``s3:RestoreObject``.
        """
        from constructs.data.downloads_bucket import DownloadsBucket
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            EncryptionType,
            GSIConfig,
        )

        props = self._props
        resource_prefix, environment = props.resource_prefix, props.environment

        jobs_table = DynamoDBTable(
            self,
            "DownloadJobsTable",
            props=DynamoDBTableProps(
                table_name="download-jobs",
                environment=environment,
                resource_prefix=resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                    GSIConfig(index_name="GSI2"),
                ],
                time_to_live_attribute="expires_at",
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=encryption_key,
                # Every row is temporary and reproducible by asking again; PITR would
                # only bill for restoring jobs whose zips have already expired.
                point_in_time_recovery=False,
                removal_policy=props.removal_policy,
            ),
        ).table

        downloads_bucket = DownloadsBucket.from_lookup(
            self, "DownloadsBucket", environment=environment, resource_prefix=resource_prefix
        )

        queue_mq = ManagedQueue(
            self,
            "Downloads",
            ManagedQueueProps(
                name="assets-downloads",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Must exceed the worker timeout (VCPU_2: 10 min) or a slow part batch
                # is redelivered while it is still running.
                visibility_timeout=Duration.minutes(15),
                removal_policy=props.removal_policy,
            ),
        )
        queue = queue_mq.queue
        # Stills, crops and page ranges (DEC-19) go to their own queue, consumed by the
        # cutter function that carries ffmpeg.
        cut_queue = ManagedQueue(
            self,
            "DownloadsCut",
            ManagedQueueProps(
                name="assets-downloads-cut",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="assets",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Must exceed the cutter's 15-minute timeout.
                visibility_timeout=Duration.minutes(16),
                removal_policy=props.removal_policy,
            ),
        ).queue

        # Segment clips (DEC-18): cut by MediaConvert on the downloads' OWN queue, so a
        # bin full of segments never waits behind pipeline transcodes (or the reverse),
        # and run as a role that can write only to the downloads bucket. With reframing
        # off the deployment creates no MediaConvert queue (some accounts may not call
        # CreateQueue), so clips share the Default queue with pipeline transcodes.
        if props.reframe_enabled:
            render_queue_arn = mediaconvert.CfnQueue(
                self,
                "DownloadsRenderQueue",
                name=f"{resource_prefix}-{environment}-downloads",
                pricing_plan="ON_DEMAND",
                description="Media Lake downloads: segment clips",
            ).attr_arn
        else:
            render_queue_arn = default_queue_arn(self)
        render_role = iam.Role(
            self,
            "DownloadRenderRole",
            assumed_by=iam.ServicePrincipal("mediaconvert.amazonaws.com"),
            description="MediaConvert role for download segment clips: read sources, write the downloads bucket",
        )

        env = {
            **common_env,
            "DOWNLOAD_JOBS_TABLE_NAME": jobs_table.table_name,
            "DOWNLOADS_BUCKET_NAME": downloads_bucket.bucket_name,
            "DOWNLOADS_QUEUE_URL": queue.queue_url,
            "DOWNLOADS_CUT_QUEUE_URL": cut_queue.queue_url,
            "DOWNLOADS_MEDIACONVERT_QUEUE_ARN": render_queue_arn,
            "DOWNLOADS_RENDER_ROLE_ARN": render_role.role_arn,
            **props.downloads_env,
        }

        api_fn = factory.api_function(
            "DownloadsApiFn",
            entry="backend/src/assets/downloads_api",
            handler="handler.handler",
            resource_path="downloads",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Downloads API — download jobs, URLs minted on click, restores",
            domain_layer=domain_layer,
            environment_variables=env,
            exclude=[*exclude],
            provisioned_concurrent_executions=0,
            # Resolving + HEADing up to 32 items at once is a thread fan-out; at
            # 512 MB (~0.29 vCPU) it would run nearly serially.
            profile=LambdaProfiles.API_PARALLEL,
        )

        # The worker and the sweep each have their own role: submitting a clip needs
        # iam:PassRole on the render role, which a shared permission class must never
        # hold (test_iam_role_ceiling), and the sweep only needs GetJob / CancelJob.
        worker_fn = factory.worker_function(
            "DownloadsWorkerFn",
            entry="backend/src/assets/workers/downloads",
            handler="handler.handler",
            description="Download worker — restores, CRC-32 pass, parallel multipart zip assembly",
            domain_layer=domain_layer,
            # It asks the connectors API to retrieve offline files (the signed call the
            # tier-bulk worker makes), so it needs the gateway base URL.
            environment_variables={**env, **platform_env},
            exclude=exclude,
            # Network bandwidth and CRC throughput scale with memory; two vCPUs keep
            # 16 concurrent range reads and the CRC loop busy.
            profile=LambdaProfiles.VCPU_2,
        )
        from constants import Lambda as LambdaConstants  # noqa: PLC0415
        from constants import LambdaLayers  # noqa: PLC0415

        ffmpeg_layer = lambda_.LayerVersion.from_layer_version_arn(
            self,
            "DownloadsFfmpegLayer",
            ssm.StringParameter.value_for_string_parameter(
                self,
                LambdaLayers.SSMPaths.layer_arn(
                    resource_prefix=resource_prefix,
                    layer_name="ffmpeg-python",
                    python_version=LambdaConstants.PYTHON_VERSION,
                    architecture="arm64",
                    environment=environment,
                ),
            ),
        )
        cut_fn = factory.worker_function(
            "DownloadsCutFn",
            entry="backend/src/assets/workers/download_cut",
            handler="handler.handler",
            description="Download cutter — stills, crops and PDF page ranges of segments",
            domain_layer=domain_layer,
            layers_extra=[ffmpeg_layer],
            environment_variables=env,
            exclude=exclude,
            # ffmpeg decodes from the keyframe before a still; two vCPUs and the full
            # 15 minutes cover a 4K long-GOP source. A PDF is read whole into /tmp.
            profile=LambdaProfiles.HEAVY,
        )
        cut_fn.function.node.default_child.add_property_override(
            "EphemeralStorage", {"Size": 10240}
        )
        cut_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                cut_queue, batch_size=1, report_batch_item_failures=True, max_concurrency=20
            )
        )

        worker_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                queue,
                batch_size=1,
                report_batch_item_failures=True,
                # One job's fan-out can enqueue hundreds of part batches; cap how much
                # of the account's Lambda concurrency downloads may take.
                max_concurrency=100,
            )
        )

        sweep_fn = factory.worker_function(
            "DownloadSweepFn",
            entry="backend/src/assets/workers/download_sweep",
            handler="handler.handler",
            description="Download sweep — restore completion checks and stalled-job recovery",
            domain_layer=domain_layer,
            environment_variables=env,
            exclude=exclude,
        )
        events.Rule(
            self,
            "DownloadSweepSchedule",
            schedule=events.Schedule.rate(Duration.minutes(1)),
            targets=[events_targets.LambdaFunction(sweep_fn.function)],
        )

        # Storage-tier sweep: every 15 minutes, re-reads
        # the open placement and retrieval requests, HEADs retrievals past their
        # estimated wait and records what S3 says, and closes requests the Worker's
        # Location PATCHes already settled. Needs only HEAD on connector buckets (the
        # same read ceiling downloads have); it never writes to them.
        tier_sweep_fn = factory.worker_function(
            "StorageTierSweepFn",
            entry="backend/src/assets/workers/storage_tier_sweep",
            handler="handler.handler",
            description="Storage-tier sweep — retrieval completion checks and stalled requests",
            domain_layer=domain_layer,
            environment_variables=env,
            exclude=exclude,
        )
        events.Rule(
            self,
            "StorageTierSweepSchedule",
            schedule=events.Schedule.rate(Duration.minutes(15)),
            targets=[events_targets.LambdaFunction(tier_sweep_fn.function)],
        )

        ingest_objects = f"arn:aws:s3:::{resource_prefix}-{environment}-*-ingest-{self.account}/*"
        derived_name = ResourceNames.bucket_name(
            "derived", environment, resource_prefix, account_id=self.account, region=self.region
        )
        derived_objects = f"arn:aws:s3:::{derived_name}/*"
        # The uploads bucket also holds registered ORIGINALS and does not match the
        # ``*-ingest-*`` connector pattern. It is SSE-KMS with the core key, hence the
        # kms:Decrypt grant below. Read by root: scratch/ never holds an asset.
        uploads_name = ResourceNames.bucket_name(
            "uploads", environment, resource_prefix, account_id=self.account, region=self.region
        )
        managed_objects = [f"arn:aws:s3:::{uploads_name}/{root}/*" for root in ("shared", "user")]
        # Representations a node registered at ``managed:pipeline-data`` and not yet
        # copied to Derived live under ``executions/`` in the runtime-data bucket.
        runtime_data_name = ResourceNames.bucket_name(
            "runtime-data",
            environment,
            resource_prefix,
            account_id=self.account,
            region=self.region,
        )
        managed_objects.append(f"arn:aws:s3:::{runtime_data_name}/executions/*")
        # A connector may watch ANY bucket in the account, under any name, and they are
        # created at runtime: the ``*-ingest-*`` pattern alone left every connector on a
        # customer-named bucket undownloadable (found on a test deployment with customer-named test-data buckets).
        # Same ceiling as the Uploads API's connector grant: any bucket, pinned to this
        # region (bucket ARNs carry no region, so aws:RequestedRegion is the only lever).
        # The gate is the API itself, which only ever reads a Location registered on an
        # asset the caller may download; the role is the ceiling.
        connector_condition = {"StringEquals": {"aws:RequestedRegion": [self.region]}}

        def connector_reads() -> iam.PolicyStatement:
            """Object reads on any non-platform bucket in this Region (platform ones are named)."""
            return outside_platform_buckets(
                _OBJECT_READ_ACTIONS,
                resource_prefix=resource_prefix,
                environment=environment,
                account_id=self.account,
                conditions=connector_condition,
            )

        jobs_table.grant_read_write_data(api_fn.function)
        queue.grant_send_messages(api_fn.function)
        for fn in (api_fn, worker_fn, sweep_fn, cut_fn, tier_sweep_fn):
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=_OBJECT_READ_ACTIONS,
                    resources=[ingest_objects, derived_objects, *managed_objects],
                )
            )
            fn.function.add_to_role_policy(connector_reads())
            encryption_key.grant_decrypt(fn.function)

        # The render role reads exactly what a download may read, and writes only
        # where the job's clips go: scratch (zipped clips) and the zip prefix (a clip
        # downloaded on its own lives as long as the job).
        render_role.add_to_policy(
            iam.PolicyStatement(
                actions=_OBJECT_READ_ACTIONS,
                resources=[ingest_objects, derived_objects, *managed_objects],
            )
        )
        render_role.add_to_policy(connector_reads())
        render_role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[
                    downloads_bucket.arn_for_objects("work/*"),
                    downloads_bucket.arn_for_objects("tenants/*"),
                ],
            )
        )
        encryption_key.grant_decrypt(render_role)
        # Connector buckets may use their own keys: decrypt only through S3.
        render_role.add_to_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt"],
                resources=["*"],
                conditions={"StringLike": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )
        # A retrieval resolves the file's connector root (infra/root_directory.py), which
        # repairs a root the projection does not hold yet from the connectors API.
        worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/connectors/*/storage-root",
                ],
            )
        )
        mc_jobs = f"arn:aws:mediaconvert:{self.region}:{self.account}:jobs/*"
        worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["mediaconvert:CreateJob"],
                resources=[render_queue_arn, mc_jobs],
            )
        )
        worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[render_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}},
            )
        )
        for fn in (worker_fn, sweep_fn):
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=[
                        "mediaconvert:GetJob",
                        "mediaconvert:CancelJob",
                        "mediaconvert:TagResource",
                    ],
                    resources=[mc_jobs],
                )
            )

        # A clip's completion comes back as MediaConvert's own state-change event. It
        # goes to the downloads queue as a render_done step; the pipelines' async-job
        # router excludes these events by the same user-metadata key.
        aws_service_rule(
            self,
            "DownloadRenderCompletionRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            description="Download segment clips: MediaConvert completions to the downloads queue",
            event_pattern=events.EventPattern(
                source=["aws.mediaconvert"],
                detail_type=["MediaConvert Job State Change"],
                detail={
                    "status": ["COMPLETE", "ERROR", "CANCELED"],
                    "queue": [render_queue_arn],
                    "userMetadata": {"download_job_id": [{"exists": True}]},
                },
            ),
            targets=[
                AppBusTarget.queue(
                    queue,
                    message=events.RuleTargetInput.from_object(
                        {
                            "type": "render_done",
                            "tenant_id": events.EventField.from_path(
                                "$.detail.userMetadata.tenant_id"
                            ),
                            "job_id": events.EventField.from_path(
                                "$.detail.userMetadata.download_job_id"
                            ),
                            "file_index": events.EventField.from_path(
                                "$.detail.userMetadata.file_index"
                            ),
                            "mc_job_id": events.EventField.from_path("$.detail.jobId"),
                            "status": events.EventField.from_path("$.detail.status"),
                        }
                    ),
                    # The same message on EventsV2, built from the delivered event.
                    v2_input=(
                        '{% {"type": "render_done", '
                        '"tenant_id": $events.Data.detail.userMetadata.tenant_id, '
                        '"job_id": $events.Data.detail.userMetadata.download_job_id, '
                        '"file_index": $events.Data.detail.userMetadata.file_index, '
                        '"mc_job_id": $events.Data.detail.jobId, '
                        '"status": $events.Data.detail.status} %}'
                    ),
                )
            ],
        )
        # A frame_sequence component (filmstrips, image sequences) is ONE Location that
        # names a folder; the API lists it to expand the selection into its frames.
        api_fn.function.add_to_role_policy(
            outside_platform_buckets(
                ["s3:ListBucket"],
                resource_prefix=resource_prefix,
                environment=environment,
                account_id=self.account,
                conditions=connector_condition,
            )
        )
        # The same expansion for sequences in a platform bucket, listed by prefix only.
        api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[
                    f"arn:aws:s3:::{derived_name}",
                    f"arn:aws:s3:::{uploads_name}",
                    f"arn:aws:s3:::{runtime_data_name}",
                ],
                conditions={
                    "StringLike": {"s3:prefix": ["tenant/*", "shared/*", "user/*", "executions/*"]}
                },
            )
        )
        assets_table.grant_read_data(api_fn.function)
        # Zips: the API presigns and removes them; the workers write and abort them.
        downloads_bucket.grant_read(api_fn.function)
        api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:DeleteObject"], resources=[downloads_bucket.arn_for_objects("*")]
            )
        )

        # The cutter settles files and may finish the job: it writes job rows, reads
        # assets (sidecars are written later by the worker), sends the next step, writes
        # its output and, when a job fails, clears the job's scratch and publishes.
        jobs_table.grant_read_write_data(cut_fn.function)
        assets_table.grant_read_data(cut_fn.function)
        queue.grant_send_messages(cut_fn.function)
        downloads_bucket.grant_read_write(cut_fn.function)
        downloads_bucket.grant_delete(cut_fn.function)
        cut_fn.function.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:ListBucket"], resources=[downloads_bucket.bucket_arn])
        )
        events.EventBus.from_event_bus_name(
            self, "DownloadsCutFnBus", props.event_bus_name
        ).grant_put_events_to(cut_fn.function)

        # The storage-tier sweep writes Location storage facts (as the Worker's PATCH
        # would) and the request rows, and announces completions on the bus.
        assets_table.grant_read_write_data(tier_sweep_fn.function)
        events.EventBus.from_event_bus_name(
            self, "StorageTierSweepFnBus", props.event_bus_name
        ).grant_put_events_to(tier_sweep_fn.function)
        DomainTagAspect.tag(tier_sweep_fn, "assets")

        for fn in (worker_fn, sweep_fn):
            cut_queue.grant_send_messages(fn.function)
            jobs_table.grant_read_write_data(fn.function)
            # Restore state is shared (the Location's storage_status) and the CRC-32
            # cache lives on the Location row.
            assets_table.grant_read_write_data(fn.function)
            queue.grant_send_messages(fn.function)
            downloads_bucket.grant_read_write(fn.function)
            downloads_bucket.grant_delete(fn.function)
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["s3:ListBucket"], resources=[downloads_bucket.bucket_arn]
                )
            )
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                    resources=[downloads_bucket.arn_for_objects("*")],
                )
            )
            events.EventBus.from_event_bus_name(
                self, f"{fn.node.id}Bus", props.event_bus_name
            ).grant_put_events_to(fn.function)

        DomainTagAspect.tag(api_fn, "assets")
        self._download_jobs_table = jobs_table
        return {
            "api_fn": api_fn,
            "worker_fn": worker_fn,
            "sweep_fn": sweep_fn,
            "queue": queue,
            "jobs_table": jobs_table,
            "bucket": downloads_bucket,
        }

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def assets_table(self) -> dynamodb.ITable:
        return self._assets_table
