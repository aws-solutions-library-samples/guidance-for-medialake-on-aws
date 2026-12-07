"""Playback event-journal S3 bucket.

The journal is the **authoritative longer-term event archive** for the
journal-first Playback pipeline: the Event Journal Writer commits immutable
batch objects + manifests here BEFORE any OpenSearch projection happens, and
recovery/reconciliation replays from these objects.

Object layout::

    playback-events/
      tenant_id={tenant}/event_date=YYYY-MM-DD/source={source}/shard={NN}/batch-{ulid}.ndjson.gz
    playback-event-manifests/
      tenant_id={tenant}/event_date=YYYY-MM-DD/manifest-{ulid}.json

Why a DEDICATED bucket: the pipeline-data bucket carries a bucket-wide 90-day
object expiry (executions are ephemeral there). The journal outlives both the
DynamoDB hot window and the OpenSearch event-stream ISM lifecycle — sharing
that bucket would silently expire the authoritative archive. This bucket has
its own lifecycle (IA at 30 days, NO expiration), encryption, and access
policy. Access is writer/reconciler-only via identity policies; there is no
tenant-tagged principal path here (runtime per-pipeline roles get no journal
access at all).

Retention: the bucket is RETAINed in production and destroyed elsewhere (the
same rule ``DynamoDBTableProps`` applies), so a production stack delete cannot
take the authoritative archive with it. A caller may pass an explicit
``removal_policy`` to override in either direction.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class PlaybackJournalBucketProps:
    """Properties for :class:`PlaybackJournalBucket`."""

    environment: str
    resource_prefix: str
    kms_key: kms.IKey
    #: Removal policy for the bucket. ``None`` (the default) resolves by
    #: environment, mirroring ``DynamoDBTableProps``: **RETAIN in prod /
    #: production, DESTROY everywhere else**. An explicit caller value always
    #: wins, so ephemeral environments can still opt into teardown — and a
    #: production caller must opt in EXPLICITLY to destroy the archive.
    #:
    #: ``auto_delete_objects`` is derived from the RESOLVED policy, so a
    #: retained bucket can never have its contents emptied on stack delete
    #: (retention with auto-delete left on would be worse than no retention).
    removal_policy: RemovalPolicy | None = None

    def resolved_removal_policy(self) -> RemovalPolicy:
        """The policy in effect: explicit value, else RETAIN only in production."""
        if self.removal_policy is not None:
            return self.removal_policy
        if self.environment in ("prod", "production"):
            return RemovalPolicy.RETAIN
        return RemovalPolicy.DESTROY


class PlaybackJournalBucket(Construct):
    """Dedicated S3 bucket for the Playback event journal.

    SSM Parameters published:

    * ``/{resource_prefix}/{environment}/pipelines/playback-journal-bucket-name``
    * ``/{resource_prefix}/{environment}/pipelines/playback-journal-bucket-arn``
    """

    #: Root prefixes for journal objects (mirrors
    #: backend/src/pipelines/infra/playback_mappings.py).
    EVENTS_PREFIX = "playback-events/"
    MANIFESTS_PREFIX = "playback-event-manifests/"

    #: Days before objects transition to Infrequent Access. The journal is
    #: written once and read only by recovery/reconciliation, so IA is the
    #: right resting class. There is deliberately NO expiration rule.
    TRANSITION_TO_IA_DAYS = 30

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: PlaybackJournalBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "PlaybackJournalBucket",
            bucket_name=ResourceNames.bucket_name(
                "playback-journal",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=props.kms_key,
            # Versioned: journal objects are immutable by contract; versioning
            # turns an accidental overwrite into a recoverable event instead
            # of silent archive corruption.
            versioned=True,
            removal_policy=props.resolved_removal_policy(),
            auto_delete_objects=props.resolved_removal_policy() == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="JournalRestingClass",
                    enabled=True,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INFREQUENT_ACCESS,
                            transition_after=Duration.days(self.TRANSITION_TO_IA_DAYS),
                        ),
                    ],
                    # NO expiration — the journal is the authoritative archive.
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                s3.LifecycleRule(
                    id="ExpireNoncurrentVersions",
                    enabled=True,
                    # Old versions only exist if something violated the
                    # write-once contract; keep them long enough to audit.
                    noncurrent_version_expiration=Duration.days(30),
                ),
            ],
        )

        self._create_ssm_parameters()

    def _create_ssm_parameters(self) -> None:
        """Publish the bucket name and ARN to SSM for cross-stack lookup."""
        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.playback_journal_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake Playback event-journal bucket name",
        )
        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.playback_journal_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake Playback event-journal bucket ARN",
        )

    @property
    def bucket(self) -> s3.IBucket:
        """The underlying S3 bucket."""
        return self._bucket

    @property
    def bucket_name(self) -> str:
        """Physical name of the bucket."""
        return self._bucket.bucket_name

    @property
    def bucket_arn(self) -> str:
        """ARN of the bucket."""
        return self._bucket.bucket_arn

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> s3.IBucket:
        """Import the journal bucket by its deterministic name."""
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "playback-journal",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(scope, construct_id, bucket_name)
