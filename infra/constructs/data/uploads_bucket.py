"""Uploads S3 bucket: the one managed intake bucket.

**Holds** objects on their way into the catalog and the originals they become,
keyed tenant-first under a root that names who owns the result:

* ``user/{tenantId}/{userId}/…``: a person's own. Browser uploads from the UI land here.
* ``shared/{tenantId}/…``: tenant-owned, e.g. media saved out of a generative
  workflow into the shared library. The saver is recorded as attribution.
* ``scratch/{tenantId}/{userId}/…``: agent drag-and-drop and quick-analyze files.
  They never become assets and expire after one day.

**It holds registered originals permanently.** A connector watches this bucket
(except ``scratch/``), so the object it registers IS the asset's original ("source
original stays in its connector"). There is therefore no expiry on ``shared/`` or
``user/`` current objects, only on superseded versions and on ``scratch/``. A bucket
that took 30-day expiry on everything would have emptied every asset registered here.

**Versioned** because an object arrives pre-registration: an in-flight overwrite
must not destroy the only copy of bytes nobody has catalogued yet.

**Registered exactly once.** Uploads (the API) presigns and tags but never calls the
registration core. The connector worker registers the landed object from its S3 event
and raises ``ObjectIngested``, which is what the shipped pipeline templates trigger on.
Registering directly as well would double-register, and registering only directly
would produce an asset no pipeline ever processes.

**CORS** is written by ``UserInterfaceStack`` (``IntakeBucketCors``), not here: the
rule names the app's own origins, which do not exist until the distribution does, and
two writers would fight on every deploy. Presigned signatures are the access control.

**Not served by CloudFront.** Delivery reads a *representation*, which lives in a
connector or the Derived bucket. Attaching an OAC here would create a second read
path to unregistered bytes.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames

from .._cdk import Construct


@dataclass(frozen=True)
class UploadsBucketProps:
    """Properties for :class:`UploadsBucket`.

    Attributes:
        environment: Deployment environment (e.g. ``"dev"``).
        resource_prefix: Resource prefix (e.g. ``"ml2"``).
        kms_key: Customer-managed KMS key for SSE-KMS. The design specifies KMS here,
            unlike the Derived bucket: nothing reads this bucket through
            CloudFront, so there is no OAC principal to keep transparent.
        noncurrent_retention_days: Days a SUPERSEDED object version is kept.
            Replaces an ``abandonment_days`` that expired current objects too —
            which would have deleted the bytes of every asset registered from this
            bucket. See the lifecycle rules for why abandonment is not a real state
            here.
        removal_policy: Bucket removal policy. Defaults to ``DESTROY``.
    """

    environment: str
    resource_prefix: str
    kms_key: kms.IKey
    noncurrent_retention_days: int = 7
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class UploadsBucket(Construct):
    """The managed intake bucket."""

    #: Root prefix for tenant-owned intake.
    SHARED_PREFIX = "shared/"

    #: Root prefix for user-owned intake.
    USER_PREFIX = "user/"

    #: Root prefix for ephemeral files that never become assets. The managed intake
    #: connector excludes it (``managed_intake.SCRATCH_EXCLUDE``) and Uploads writes it
    #: from ``SCRATCH_KEY_PREFIX``; the three must agree.
    SCRATCH_PREFIX = "scratch/"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: UploadsBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "UploadsBucket",
            bucket_name=ResourceNames.bucket_name(
                "uploads",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=props.kms_key,
            bucket_key_enabled=True,
            # Versioning ON, unlike Derived. Intake objects are
            # pre-registration, and a presigned PUT that collides with another
            # would otherwise destroy the only copy of bytes nobody has catalogued
            # yet. Derived can skip it because its version lives in the key.
            versioned=True,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                # Noncurrent versions only. There is deliberately **no expiry on
                # current objects**, and that is a correction rather than an omission.
                #
                # This bucket is watched by a managed connector, so a completed PUT is
                # registered within seconds and the object IS the resulting asset's
                # original — "source original stays in its connector". A blanket
                # ``expiration`` would therefore delete the bytes of every asset ever
                # registered here on its 30th day, leaving an asset record pointing at
                # nothing. It shipped that way and would have taken 30 days to notice.
                #
                # Nor can a filter save it: S3 lifecycle can only match prefix or tag,
                # and nothing about a landed object distinguishes "registered" from
                # "abandoned" — the ``medialake-*`` tags are stamped before
                # registration, not by it.
                #
                # The abandonment the original rule was written for cannot really
                # happen now. It came from the pre-connector design, where a presigned
                # PUT landed and a separate completion call registered it, so a client
                # could abandon in between. With a connector watching the whole bucket
                # the only abandonable thing is an INCOMPLETE upload, which the rule
                # above already aborts after a day.
                # Scratch is never an asset, so it expires: current objects and the
                # versions an expiry leaves behind (the bucket is versioned, so an
                # expiry writes a delete marker and keeps the bytes as a noncurrent
                # version). The shorter of two rules applies, so this 1-day
                # noncurrent expiry wins over the 7-day bucket-wide one below.
                s3.LifecycleRule(
                    id="ExpireScratchUploads",
                    enabled=True,
                    prefix=self.SCRATCH_PREFIX,
                    expiration=Duration.days(1),
                    noncurrent_version_expiration=Duration.days(1),
                ),
                # Separate rule: S3 refuses an expired-delete-marker cleanup in the
                # same rule as a Days expiration.
                s3.LifecycleRule(
                    id="CleanScratchDeleteMarkers",
                    enabled=True,
                    prefix=self.SCRATCH_PREFIX,
                    expired_object_delete_marker=True,
                ),
                s3.LifecycleRule(
                    id="ExpireNoncurrentIntakeVersions",
                    enabled=True,
                    noncurrent_version_expiration=Duration.days(props.noncurrent_retention_days),
                ),
            ],
        )

        # Published so the connector seeder and the uploads service resolve the
        # same bucket without either importing the other's stack.
        ssm.StringParameter(
            self,
            "UploadsBucketNameParam",
            parameter_name=f"/{props.resource_prefix}/{props.environment}/uploads/bucket-name",
            string_value=self._bucket.bucket_name,
            description="Managed intake bucket for direct uploads and saved media",
        )

    @property
    def bucket(self) -> s3.IBucket:
        """The intake bucket."""
        return self._bucket
