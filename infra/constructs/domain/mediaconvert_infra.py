"""MediaConvert infrastructure domain construct.

Creates MediaConvert-specific infrastructure prerequisites:
- MediaConvert execution role (trusts mediaconvert.amazonaws.com), including the
  Elemental Inference permissions MediaConvert "Smart" features need (smart crop
  in mediaconvert-submit 2.4.0 — the role creates and deletes a managed feed)
- An on-demand MediaConvert queue for pipeline jobs with ``maximum_concurrent_feeds``
  > 0; Smart-feature jobs are refused on a queue whose limit is 0 (the default queue).
  With reframing off (``reframe.enabled: false``) no queue and no Elemental Inference
  permission is created; pipeline jobs go to the account's ``Default`` queue.
- Media-assets output bucket with lifecycle rules
- AwsCustomResource for MediaConvert endpoint discovery (DescribeEndpoints)
- SSM parameters for execution role ARN, queue ARN, output bucket name, endpoint URL

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_iam as iam
from aws_cdk import aws_mediaconvert as mediaconvert
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    AwsCustomResourceWithLogGroup,
    AwsCustomResourceWithLogGroupProps,
)


@dataclass
class MediaConvertInfraProps:
    """Properties for MediaConvertInfra construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        resource_prefix: Resource prefix for naming (e.g., "mlake").
        removal_policy: Removal policy for resources (RETAIN for prod, DESTROY for dev).
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Elemental Inference feeds the pipeline queue may run at once (smart crop).
    #: MediaConvert refuses a value above the account's "Active feeds per account"
    #: quota (default 2) — the queue then fails to create — so the default is that
    #: floor; ``mediaconvert.max_concurrent_feeds`` in deploy-config.yaml raises it.
    max_concurrent_feeds: int = 2
    #: ``reframe.enabled``. False: no pipeline queue (jobs use the account's Default
    #: queue) and no Elemental Inference permissions, since nothing runs a Smart feature.
    reframe_enabled: bool = True


def default_queue_arn(scope: Construct) -> str:
    """ARN of the account's ``Default`` MediaConvert queue in the scope's region.

    MediaConvert creates this queue itself, so a deployment that may not call
    ``mediaconvert:CreateQueue`` can still submit jobs to it. Its concurrent-feed
    limit is 0, so it refuses Smart-feature (smart crop) jobs.
    """
    stack = cdk.Stack.of(scope)
    return f"arn:{stack.partition}:mediaconvert:{stack.region}:{stack.account}:queues/Default"


class MediaConvertInfra(Construct):
    """MediaConvert Infrastructure — execution role, output bucket, endpoint discovery.

    Creates all MediaConvert-specific infrastructure prerequisites needed by
    the mediaconvert-submit pipeline node.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: MediaConvertInfraProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._stack = cdk.Stack.of(self)

        # Create MediaConvert execution role (Req 14.1)
        self._create_execution_role()

        # Pipeline job queue (2.4.0): Smart features need a concurrent-feed budget.
        # Without reframing nothing needs one, so jobs go to the Default queue.
        if props.reframe_enabled:
            self._create_queue()
        else:
            self._queue = None
            self._queue_arn = default_queue_arn(self)

        # Create media-assets output bucket (Req 14.2)
        self._create_output_bucket()

        # Grant role permissions on the output bucket
        self._grant_role_permissions()

        # Discover MediaConvert endpoint via AwsCustomResource (Req 14.3)
        self._create_endpoint_discovery()

        # Store references in SSM (Req 14.3, 14.4, 14.5)
        self._create_ssm_parameters()

    def _create_execution_role(self) -> None:
        """Create MediaConvert execution role with trust policy for mediaconvert.amazonaws.com."""
        self._execution_role = iam.Role(
            self,
            "ExecutionRole",
            assumed_by=iam.ServicePrincipal("mediaconvert.amazonaws.com"),
            description="MediaConvert execution role for pipeline transcoding jobs",
        )

        # Grant S3 read on source buckets (any bucket within the org)
        self._execution_role.add_to_policy(
            iam.PolicyStatement(
                sid="S3ReadSourceBuckets",
                actions=[
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:GetBucketLocation",
                    "s3:ListBucket",
                ],
                resources=["arn:aws:s3:::*", "arn:aws:s3:::*/*"],
            )
        )

        # Grant KMS Decrypt/GenerateDataKey for encrypted buckets
        self._execution_role.add_to_policy(
            iam.PolicyStatement(
                sid="KMSDecryptForEncryptedBuckets",
                actions=[
                    "kms:Decrypt",
                    "kms:GenerateDataKey",
                ],
                resources=["*"],
                conditions={
                    "StringLike": {
                        "kms:ViaService": "s3.*.amazonaws.com",
                    }
                },
            )
        )

        # Smart features (smart crop, smart subtitling) run through an Elemental
        # Inference feed MediaConvert creates and deletes on the job's behalf, with
        # this role. Without these the job fails at submit with an AccessDenied the
        # pipeline author never configured. Feeds have no stable ARN before the job
        # runs, so the resource is "*", as the MediaConvert user guide prescribes.
        # With reframing off no job uses a Smart feature, so the role gets none.
        if not self._props.reframe_enabled:
            return
        self._execution_role.add_to_policy(
            iam.PolicyStatement(
                sid="ElementalInferenceSmartFeatures",
                actions=[
                    "elemental-inference:CreateFeed",
                    "elemental-inference:AssociateFeed",
                    "elemental-inference:PutMedia",
                    "elemental-inference:GetMetadata",
                    "elemental-inference:DeleteFeed",
                    "elemental-inference:TagResource",
                    "elemental-inference:GetFeed",
                ],
                resources=["*"],
            )
        )

    def _create_queue(self) -> None:
        """Create the on-demand MediaConvert queue pipeline jobs are submitted to."""
        props = self._props
        self._queue = mediaconvert.CfnQueue(
            self,
            "PipelineQueue",
            name=f"{props.resource_prefix}-{props.environment}-pipelines",
            pricing_plan="ON_DEMAND",
            description="Media Lake pipelines: proxies, frames, stems and social reframing",
            maximum_concurrent_feeds=props.max_concurrent_feeds,
        )
        self._queue_arn = self._queue.attr_arn

    def _create_output_bucket(self) -> None:
        """Create media-assets output bucket with lifecycle rules.

        When the stack has no concrete account/region (e.g., synth without
        ``CDK_DEFAULT_ACCOUNT``/``CDK_DEFAULT_REGION``), ``stack.account``/
        ``stack.region`` are unresolved CDK tokens that would render as
        ``${Token[...]}`` and produce an invalid S3 bucket name. In that
        case fall back to a deterministic name without the account/region
        suffix so synthesis still succeeds.
        """
        stack = self._stack
        props = self._props

        bucket_name = ResourceNames.bucket_name(
            "media-assets",
            props.environment,
            props.resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )

        self._output_bucket = s3.Bucket(
            self,
            "MediaAssetsBucket",
            bucket_name=bucket_name,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            versioned=False,
            encryption=s3.BucketEncryption.S3_MANAGED,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            # Browser uploads: the uploads service presigns PUT/POST URLs into
            # this bucket for the SPA (Uppy), which the browser calls
            # cross-origin — without CORS every presigned PUT preflight fails.
            # Presigned signatures gate actual access; mirrors UploadsBucket.
            cors=[
                s3.CorsRule(
                    allowed_methods=[
                        s3.HttpMethods.GET,
                        s3.HttpMethods.PUT,
                        s3.HttpMethods.POST,
                    ],
                    allowed_origins=["*"],  # Configure for production
                    allowed_headers=[
                        "Authorization",
                        "Content-Type",
                        "x-amz-date",
                        "x-amz-content-sha256",
                    ],
                    exposed_headers=["ETag", "Location"],
                    max_age=3000,
                ),
            ],
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="TransitionToIA",
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INFREQUENT_ACCESS,
                            transition_after=Duration.days(30),
                        ),
                    ],
                ),
                s3.LifecycleRule(
                    id="TransitionToGlacier",
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.GLACIER,
                            transition_after=Duration.days(180),
                        ),
                    ],
                ),
                # Scratch (ephemeral) uploads — agent drag-drop / quick-analyze
                # objects under scratch/ never become assets and must self-expire
                # (Upload Service v2). S3 lifecycle is day-granular; 1 day is the
                # floor matching the default 24h SCRATCH_TTL on the session rows.
                s3.LifecycleRule(
                    id="ExpireScratchUploads",
                    prefix="scratch/",
                    expiration=Duration.days(1),
                ),
                # Abort orphaned multipart uploads bucket-wide (P8): an upload
                # session that is never completed or aborted leaves parts behind
                # after its 24h session row TTLs out — unreachable through the API
                # (abort needs the session's s3UploadId) and billed indefinitely
                # without this rule.
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    abort_incomplete_multipart_upload_after=Duration.days(7),
                ),
            ],
        )

    def _grant_role_permissions(self) -> None:
        """Grant the execution role S3 write on the output bucket."""
        self._output_bucket.grant_write(self._execution_role)

    def _create_endpoint_discovery(self) -> None:
        """Create AwsCustomResource for MediaConvert endpoint discovery (DescribeEndpoints)."""
        describe_endpoints_call = cr.AwsSdkCall(
            service="MediaConvert",
            action="describeEndpoints",
            parameters={"MaxResults": 1},
            physical_resource_id=cr.PhysicalResourceId.of("MediaConvertEndpoint"),
        )

        endpoint_policy = cr.AwsCustomResourcePolicy.from_statements(
            [
                iam.PolicyStatement(
                    actions=["mediaconvert:DescribeEndpoints"],
                    resources=["*"],
                )
            ]
        )

        self._endpoint_resource = AwsCustomResourceWithLogGroup(
            self,
            "EndpointDiscovery",
            props=AwsCustomResourceWithLogGroupProps(
                on_create=describe_endpoints_call,
                on_update=describe_endpoints_call,
                policy=endpoint_policy,
                resource_type="Custom::MediaConvertEndpoint",
            ),
        )

        # Extract the endpoint URL from the response
        self._endpoint_url = self._endpoint_resource.get_response_field("Endpoints.0.Url")

    def _create_ssm_parameters(self) -> None:
        """Store execution role ARN, output bucket name, and endpoint URL in SSM."""
        props = self._props

        ssm.StringParameter(
            self,
            "ExecutionRoleArnParam",
            parameter_name=SSMPaths.mediaconvert_execution_role_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._execution_role.role_arn,
            description="MediaConvert execution role ARN for pipeline transcoding jobs",
        )

        ssm.StringParameter(
            self,
            "QueueArnParam",
            parameter_name=SSMPaths.mediaconvert_queue_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._queue_arn,
            description="MediaConvert queue ARN for pipeline transcoding jobs",
        )

        ssm.StringParameter(
            self,
            "OutputBucketNameParam",
            parameter_name=SSMPaths.mediaconvert_output_bucket_name(
                props.resource_prefix, props.environment
            ),
            string_value=self._output_bucket.bucket_name,
            description="MediaConvert media-assets output bucket name",
        )

        ssm.StringParameter(
            self,
            "EndpointUrlParam",
            parameter_name=SSMPaths.mediaconvert_endpoint_url(
                props.resource_prefix, props.environment
            ),
            string_value=self._endpoint_url,
            description="MediaConvert API endpoint URL (per-account)",
        )

    # -------------------------------------------------------------------------
    # Public properties
    # -------------------------------------------------------------------------

    @property
    def execution_role(self) -> iam.IRole:
        """The MediaConvert execution role."""
        return self._execution_role

    @property
    def queue(self) -> mediaconvert.CfnQueue | None:
        """The pipeline MediaConvert queue; None with reframing off (Default queue)."""
        return self._queue

    @property
    def queue_arn(self) -> str:
        """ARN pipeline jobs are submitted to: the pipeline queue or the Default queue."""
        return self._queue_arn

    @property
    def output_bucket(self) -> s3.IBucket:
        """The media-assets output bucket."""
        return self._output_bucket

    @property
    def endpoint_url(self) -> str:
        """The MediaConvert API endpoint URL (CloudFormation token)."""
        return self._endpoint_url
