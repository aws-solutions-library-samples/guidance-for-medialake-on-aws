"""Downloads S3 bucket — where download zips and job scratch live (asset-downloads plan).

Two prefixes with independent lifecycles:

* ``tenants/{tenant}/downloads/{job}/…zip`` — the archives users download. Expire
  after ``downloads.zip_retention_days`` (default 5) and may be tiered with
  ``downloads.zip_storage_class`` / ``zip_transitions``. The ``DownloadJobs`` table's
  TTL is set to the same instant, so a job and its zip disappear together.
* ``work/{tenant}/{job}/…`` — job scratch (metadata sidecars, the part plan). The
  worker deletes it the moment a job completes, fails or is cancelled; the one-day
  expiry here is only the backstop for a worker that died first.

Incomplete multipart uploads (a cancelled or crashed zip) are aborted after
``downloads.abort_incomplete_multipart_days``.

No EFS and no ``/tmp``: a zip is assembled directly here as a multipart upload, so
there is no scratch file system to purge.

Encryption is SSE-S3, for the same reason as the Derived and Display buckets: a
presigned URL is only as strong as its signer, and SSE-KMS would add a cross-stack
``kms:Decrypt`` grant on the shared core key to every signer. ``BLOCK_ALL`` plus
short-lived presigned URLs minted per click are the read controls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct

_STORAGE_CLASSES = {
    "INTELLIGENT_TIERING": s3.StorageClass.INTELLIGENT_TIERING,
    "STANDARD_IA": s3.StorageClass.INFREQUENT_ACCESS,
    "ONEZONE_IA": s3.StorageClass.ONE_ZONE_INFREQUENT_ACCESS,
    "GLACIER_IR": s3.StorageClass.GLACIER_INSTANT_RETRIEVAL,
}


@dataclass(frozen=True)
class DownloadsBucketProps:
    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    zip_retention_days: int = 5
    #: ``(storage_class, after_days)`` pairs, validated by ``DownloadsConfig``.
    zip_transitions: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    abort_incomplete_multipart_days: int = 1
    scratch_expiration_days: int = 1


class DownloadsBucket(Construct):
    """Managed bucket for download zips.

    SSM parameters published:

    * ``/{resource_prefix}/{environment}/assets/downloads-bucket-name``
    * ``/{resource_prefix}/{environment}/assets/downloads-bucket-arn``
    """

    ZIP_PREFIX = "tenants/"
    SCRATCH_PREFIX = "work/"
    NAME = "downloads"

    def __init__(self, scope: Construct, construct_id: str, *, props: DownloadsBucketProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)

        zip_rule = s3.LifecycleRule(
            id="ExpireDownloadZips",
            enabled=True,
            prefix=self.ZIP_PREFIX,
            expiration=Duration.days(props.zip_retention_days),
            transitions=[
                s3.Transition(
                    storage_class=_STORAGE_CLASSES[storage_class],
                    transition_after=Duration.days(after_days),
                )
                for storage_class, after_days in props.zip_transitions
            ]
            or None,
        )
        self._bucket = s3.Bucket(
            self,
            "DownloadsBucket",
            bucket_name=ResourceNames.bucket_name(
                self.NAME,
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            # Every object here is a disposable copy with a fixed lifetime; versions
            # would only be a second thing to expire.
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                zip_rule,
                s3.LifecycleRule(
                    id="ExpireDownloadScratch",
                    enabled=True,
                    prefix=self.SCRATCH_PREFIX,
                    expiration=Duration.days(props.scratch_expiration_days),
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(
                        props.abort_incomplete_multipart_days
                    ),
                ),
            ],
        )

        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.downloads_bucket_name(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_name,
            description="Media Lake asset-downloads bucket name",
        )
        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.downloads_bucket_arn(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_arn,
            description="Media Lake asset-downloads bucket ARN",
        )

    @property
    def bucket(self) -> s3.IBucket:
        return self._bucket

    @staticmethod
    def from_lookup(
        scope: Construct, construct_id: str, *, environment: str, resource_prefix: str
    ) -> s3.IBucket:
        """Import the bucket by its deterministic name (no cross-stack export)."""
        stack = Stack.of(scope)
        name = ResourceNames.bucket_name(
            DownloadsBucket.NAME,
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(scope, construct_id, name)
