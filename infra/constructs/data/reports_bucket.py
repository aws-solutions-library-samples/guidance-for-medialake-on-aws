"""The ``reports`` bucket: regenerable output, one top-level prefix per producer.

Athena query results (cold-tier domains, cost analytics, the conformed workgroup) and
connector sync manifests and completion reports live here. Nothing in it is
authoritative, so every prefix expires; see :class:`constants.Reports` for the layout.

Isolation is the prefix grant, not a bucket boundary. Domain stacks do not take a
reference to this construct: they derive the name with :meth:`constants.Reports.bucket_name`
and grant themselves one prefix through :func:`grant_reports_prefix`, which is the only
way a role should receive access to this bucket.

SSM parameters published:

* ``/{resource_prefix}/{environment}/reports/bucket-name``
* ``/{resource_prefix}/{environment}/reports/bucket-arn``
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import Reports, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class ReportsBucketProps:
    """Properties for :class:`ReportsBucket`."""

    environment: str
    resource_prefix: str
    #: Everything here is regenerable, so the stack-wide policy applies unchanged.
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    athena_cold_expiry_days: int = Reports.ATHENA_COLD_EXPIRY_DAYS
    athena_cost_analytics_expiry_days: int = Reports.ATHENA_COST_ANALYTICS_EXPIRY_DAYS
    connector_sync_expiry_days: int = Reports.CONNECTOR_SYNC_EXPIRY_DAYS


class ReportsBucket(Construct):
    """One S3 bucket for query results and sync reports, partitioned by prefix."""

    def __init__(self, scope: Construct, construct_id: str, *, props: ReportsBucketProps) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "ReportsBucket",
            bucket_name=Reports.bucket_name(
                props.resource_prefix, props.environment, stack.account, stack.region
            ),
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            # One expiry rule per top-level prefix and NO bucket-wide one: when two
            # rules cover an object S3 applies the earlier, so a short bucket-wide
            # rule would cut the longer prefix rules.
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                s3.LifecycleRule(
                    id="ExpireAthenaCold",
                    enabled=True,
                    prefix=Reports.ATHENA_COLD_PREFIX,
                    expiration=Duration.days(props.athena_cold_expiry_days),
                ),
                s3.LifecycleRule(
                    id="ExpireAthenaCostAnalytics",
                    enabled=True,
                    prefix=Reports.ATHENA_COST_ANALYTICS_PREFIX,
                    expiration=Duration.days(props.athena_cost_analytics_expiry_days),
                ),
                s3.LifecycleRule(
                    id="ExpireConnectorSync",
                    enabled=True,
                    prefix=Reports.CONNECTOR_SYNC_PREFIX,
                    expiration=Duration.days(props.connector_sync_expiry_days),
                ),
            ],
        )

        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.reports_bucket_name(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_name,
            description="Media Lake reports bucket name (Athena results, connector sync reports)",
        )
        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.reports_bucket_arn(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_arn,
            description="Media Lake reports bucket ARN",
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


def grant_reports_prefix(
    grantee: iam.IGrantable,
    *,
    bucket_name: str,
    prefix: str,
    sid: str,
    write: bool = True,
) -> None:
    """Grant ``grantee`` one prefix of the reports bucket, never the whole bucket.

    ``prefix`` is a key prefix ending in ``/``. Object actions are limited to
    ``{prefix}*``, and ``s3:ListBucket`` is limited by an ``s3:prefix`` condition.

    Two bucket-level actions cannot be narrowed to a prefix, so they share one
    unconditioned statement:

    * ``s3:GetBucketLocation`` discloses only the bucket's region.
    * ``s3:ListBucketMultipartUploads`` (writers only) does not support the
      ``s3:prefix`` condition key. A statement that conditions it on ``s3:prefix``
      never matches, which silently denies the action, and Athena's documented
      result-location permissions include it. It discloses the key names of
      in-progress multipart uploads, never object content.

    Args:
        sid: Statement id stem, unique per prefix within one role's policy.
        write: ``False`` for read-only (``GetObject`` and listing only).
    """
    if not prefix.endswith("/"):
        raise ValueError(f"reports prefix must end with '/': {prefix!r}")
    bucket_arn = f"arn:aws:s3:::{bucket_name}"
    principal = grantee.grant_principal
    principal.add_to_principal_policy(
        iam.PolicyStatement(
            sid=f"{sid}Location",
            actions=["s3:GetBucketLocation"] + (["s3:ListBucketMultipartUploads"] if write else []),
            resources=[bucket_arn],
        )
    )
    principal.add_to_principal_policy(
        iam.PolicyStatement(
            sid=f"{sid}List",
            actions=["s3:ListBucket"],
            resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": [f"{prefix}*"]}},
        )
    )
    object_actions = ["s3:GetObject"]
    if write:
        object_actions += [
            "s3:PutObject",
            "s3:AbortMultipartUpload",
            "s3:ListMultipartUploadParts",
        ]
    principal.add_to_principal_policy(
        iam.PolicyStatement(
            sid=f"{sid}Objects",
            actions=object_actions,
            resources=[f"{bucket_arn}/{prefix}*"],
        )
    )
