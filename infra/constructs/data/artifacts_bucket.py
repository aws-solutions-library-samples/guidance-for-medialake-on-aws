"""The ``artifacts`` bucket: build output for layers, connectors, node Lambdas and node content.

One versioned bucket, partitioned by prefix (see :class:`constants.ArtifactsBucket`). It
lives in CoreStack because layers are built in LayerBuildStack, before DataPlaneStack
exists. Consumers resolve it by its deterministic name (:meth:`ArtifactsBucketConstruct.from_name`),
the same way the centralized logs bucket is found, and every grant they take is scoped to
their own prefix.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ArtifactsBucket, SSMPaths

from .._cdk import Construct


@dataclass
class ArtifactsBucketProps:
    """Properties for :class:`ArtifactsBucketConstruct`.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Build output is rebuilt on every deploy, so it is deleted with
            the stack by default.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ArtifactsBucketConstruct(Construct):
    """SSE-S3, versioned, private bucket for every build output."""

    def __init__(self, scope: Construct, construct_id: str, props: ArtifactsBucketProps) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "Bucket",
            bucket_name=ArtifactsBucket.bucket_name_for(
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            # Versioned so a layer or connector package can be rolled back.
            versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="IntelligentTiering",
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(
                                ArtifactsBucket.INTELLIGENT_TIERING_DAYS
                            ),
                        ),
                    ],
                ),
                s3.LifecycleRule(
                    id="NoncurrentVersionExpiration",
                    noncurrent_version_expiration=Duration.days(
                        ArtifactsBucket.NONCURRENT_VERSION_DAYS
                    ),
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
            ],
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
        )

        ssm.StringParameter(
            self,
            "BucketNameParam",
            parameter_name=SSMPaths.artifacts_bucket_name(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_name,
            description="Artifacts bucket name (layers, connectors, node lambdas, node content)",
        )
        ssm.StringParameter(
            self,
            "BucketArnParam",
            parameter_name=SSMPaths.artifacts_bucket_arn(props.resource_prefix, props.environment),
            string_value=self._bucket.bucket_arn,
            description="Artifacts bucket ARN",
        )

    @property
    def bucket(self) -> s3.IBucket:
        """The bucket."""
        return self._bucket

    @staticmethod
    def from_name(
        scope: Construct, construct_id: str, environment: str, resource_prefix: str
    ) -> s3.IBucket:
        """Import the artifacts bucket by its deterministic name (no cross-stack reference)."""
        stack = Stack.of(scope)
        return s3.Bucket.from_bucket_name(
            scope,
            construct_id,
            ArtifactsBucket.bucket_name_for(
                environment, resource_prefix, account_id=stack.account, region=stack.region
            ),
        )
