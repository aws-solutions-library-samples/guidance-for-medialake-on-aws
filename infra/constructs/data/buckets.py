"""Secure S3 bucket construct with best practices for static website hosting."""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3

from constants import ResourceNames

from .._cdk import Construct


@dataclass
class SecureS3BucketProps:
    """Properties for SecureS3Bucket construct.

    Attributes:
        bucket_name_suffix: Optional suffix for bucket name (will be prefixed with stack info)
        enable_versioning: Enable versioning on the bucket (default: True)
        enable_encryption: Enable KMS encryption (default: True)
        use_existing_kms_key_arn: ARN of existing KMS key to use
        kms_key_alias: Alias for the KMS key (e.g., 'alias/my-bucket-key')
        removal_policy: Removal policy for the bucket (default: DESTROY)
        auto_delete_objects: Auto-delete objects on stack deletion (default: True)
        enable_access_logging: Enable server access logging
        access_logs_bucket: Bucket for access logs
        access_logs_prefix: Prefix for access log files
        cors_rules: CORS rules for the bucket
        lifecycle_rules: Lifecycle rules for the bucket
        intelligent_tiering_configurations: Intelligent tiering configurations for cost optimization
        is_cloudfront_logs_bucket: Enable ACLs for CloudFront logging (default: False)
        existing_bucket_arn: ARN of existing bucket to import instead of creating new
    """

    bucket_name_suffix: str | None = None
    environment: str | None = None
    resource_prefix: str | None = None
    enable_versioning: bool = True
    enable_encryption: bool = True
    use_existing_kms_key_arn: str | None = None
    kms_key_alias: str | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    auto_delete_objects: bool = True
    enable_access_logging: bool = False
    access_logs_bucket: s3.IBucket | None = None
    access_logs_prefix: str | None = None
    cors_rules: list[s3.CorsRule] | None = None
    lifecycle_rules: list[s3.LifecycleRule] | None = None
    intelligent_tiering_configurations: list[s3.IntelligentTieringConfiguration] | None = None
    is_cloudfront_logs_bucket: bool = False
    existing_bucket_arn: str | None = None


class SecureS3Bucket(Construct):
    """Secure S3 bucket with encryption, versioning, and security best practices.

    This construct creates an S3 bucket following AWS security best practices:
    - KMS encryption (customer-managed or AWS-managed)
    - Block all public access
    - Enforce SSL/TLS
    - Optional versioning
    - Optional access logging
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SecureS3BucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        stack = Stack.of(self)

        # If importing an existing bucket, skip creation
        if props.existing_bucket_arn:
            self._kms_key = None
            if props.use_existing_kms_key_arn:
                self._kms_key = kms.Key.from_key_arn(
                    self,
                    "ImportedBucketKey",
                    key_arn=props.use_existing_kms_key_arn,
                )
            self._bucket = s3.Bucket.from_bucket_arn(
                self,
                "ImportedBucket",
                bucket_arn=props.existing_bucket_arn,
            )
            return

        # Handle KMS key for bucket encryption
        self._kms_key = None  # Reset for non-import path
        if props.use_existing_kms_key_arn:
            self._kms_key = kms.Key.from_key_arn(
                self,
                "ImportedBucketKey",
                key_arn=props.use_existing_kms_key_arn,
            )
        elif props.enable_encryption:
            self._kms_key = kms.Key(
                self,
                "BucketEncryptionKey",
                removal_policy=props.removal_policy,
                enable_key_rotation=True,
                alias=props.kms_key_alias,
                description=f"KMS key for S3 bucket encryption - {construct_id}",
            )

        # Build bucket properties
        bucket_kwargs: dict = {
            "block_public_access": s3.BlockPublicAccess.BLOCK_ALL,
            "enforce_ssl": True,
            "versioned": props.enable_versioning,
            "removal_policy": props.removal_policy,
            "auto_delete_objects": props.auto_delete_objects,
        }

        # CloudFront logging requires ACLs to be enabled
        if props.is_cloudfront_logs_bucket:
            bucket_kwargs["object_ownership"] = s3.ObjectOwnership.BUCKET_OWNER_PREFERRED

        # Add encryption configuration
        if self._kms_key:
            bucket_kwargs["encryption"] = s3.BucketEncryption.KMS
            bucket_kwargs["encryption_key"] = self._kms_key
        else:
            bucket_kwargs["encryption"] = s3.BucketEncryption.S3_MANAGED

        # Add optional bucket name.
        # When environment + resource_prefix are provided, use the canonical
        # {resource_prefix}-{env}-{name}-{account7}-{region} pattern; otherwise
        # fall back to the stack-name-based name for backward compatibility.
        if props.bucket_name_suffix:
            if props.environment and props.resource_prefix:
                bucket_kwargs["bucket_name"] = ResourceNames.bucket_name(
                    props.bucket_name_suffix,
                    props.environment,
                    props.resource_prefix,
                    account_id=stack.account,
                    region=stack.region,
                )
            else:
                bucket_kwargs["bucket_name"] = (
                    f"{stack.stack_name.lower()}-{props.bucket_name_suffix}-{stack.account}"
                )

        # Add access logging if configured
        if props.enable_access_logging and props.access_logs_bucket:
            bucket_kwargs["server_access_logs_bucket"] = props.access_logs_bucket
            bucket_kwargs["server_access_logs_prefix"] = (
                props.access_logs_prefix or f"{construct_id}/"
            )

        # Add CORS rules if configured
        if props.cors_rules:
            bucket_kwargs["cors"] = props.cors_rules

        # Add lifecycle rules if configured
        if props.lifecycle_rules:
            bucket_kwargs["lifecycle_rules"] = props.lifecycle_rules

        # Add intelligent tiering configurations if configured
        if props.intelligent_tiering_configurations:
            bucket_kwargs["intelligent_tiering_configurations"] = (
                props.intelligent_tiering_configurations
            )

        # Create the bucket
        self._bucket = s3.Bucket(self, "Bucket", **bucket_kwargs)

    @property
    def bucket(self) -> s3.IBucket:
        """Returns the S3 bucket interface."""
        return self._bucket

    @property
    def bucket_arn(self) -> str:
        """Returns the bucket ARN."""
        return self._bucket.bucket_arn

    @property
    def bucket_name(self) -> str:
        """Returns the bucket name."""
        return self._bucket.bucket_name

    @property
    def kms_key(self) -> kms.IKey | None:
        """Returns the KMS key used for encryption, if any."""
        return self._kms_key

    @property
    def kms_key_arn(self) -> str | None:
        """Returns the KMS key ARN, if encryption is enabled."""
        return self._kms_key.key_arn if self._kms_key else None
