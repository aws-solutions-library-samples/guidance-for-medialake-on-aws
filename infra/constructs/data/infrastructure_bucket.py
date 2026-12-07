"""Infrastructure S3 bucket for Media Lake shared resources.

This module provides the InfrastructureBucketConstruct which creates
a shared S3 bucket for:
- CodeBuild cache (UV packages, build artifacts)
- Lambda deployment packages
- Layer artifacts
- Temporary build outputs

The bucket uses intelligent tiering and lifecycle rules to optimize costs.
"""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass
class InfrastructureBucketProps:
    """Properties for InfrastructureBucketConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for the bucket
        cache_expiration_days: Days before cache objects expire
        enable_versioning: Enable versioning on the bucket
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    cache_expiration_days: int = 30
    enable_versioning: bool = False


class InfrastructureBucketConstruct(Construct):
    """Infrastructure S3 bucket for shared build and deployment resources.

    Creates an S3 bucket with prefixes for:
    - codebuild-cache/: CodeBuild caching (UV packages, dependencies)
    - lambda-packages/: Lambda deployment packages
    - layer-builds/: Layer build artifacts
    - temp/: Temporary build outputs (auto-expire)

    SSM Parameters:
    - /{resource_prefix}/{environment}/infrastructure/bucket-name
    - /{resource_prefix}/{environment}/infrastructure/bucket-arn
    """

    # Standard prefixes for organization
    class Prefixes:
        """S3 key prefixes for different artifact types."""

        CODEBUILD_CACHE = "codebuild-cache/"
        LAMBDA_PACKAGES = "lambda-packages/"
        LAYER_BUILDS = "layer-builds/"
        TEMP = "temp/"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: InfrastructureBucketProps,
    ) -> None:
        """Initialize InfrastructureBucketConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        # Create the infrastructure bucket
        self._bucket = s3.Bucket(
            self,
            "InfrastructureBucket",
            bucket_name=ResourceNames.bucket_name(
                "infrastructure",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            versioned=props.enable_versioning,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            # Agent media results (``agents/results/**``) are read by the browser
            # with `fetch`, not just rendered in an <img>. Displaying a presigned
            # URL needs no CORS, but reading its bytes does — so saving a
            # model-generated result as an asset failed with net::ERR_FAILED while
            # the very same image was visible on screen, which is a confusing
            # failure to debug from the UI alone.
            #
            # GET only, and no credentials: these objects are reached exclusively
            # through short-lived presigned URLs, so the browser needs to read them
            # and nothing more. Write access stays server-side.
            cors=[
                s3.CorsRule(
                    allowed_methods=[s3.HttpMethods.GET],
                    allowed_origins=["*"],
                    allowed_headers=["*"],
                    exposed_headers=["Content-Type", "Content-Length"],
                    max_age=3000,
                ),
            ],
            lifecycle_rules=[
                # CodeBuild cache - expire after configured days
                s3.LifecycleRule(
                    id="CodeBuildCacheExpiration",
                    prefix=self.Prefixes.CODEBUILD_CACHE,
                    expiration=Duration.days(props.cache_expiration_days),
                    enabled=True,
                ),
                # Temp artifacts - expire after 1 day
                s3.LifecycleRule(
                    id="TempArtifactExpiration",
                    prefix=self.Prefixes.TEMP,
                    expiration=Duration.days(1),
                    enabled=True,
                ),
                # Lambda packages - move to Intelligent Tiering after 30 days
                s3.LifecycleRule(
                    id="LambdaPackagesIntelligentTiering",
                    prefix=self.Prefixes.LAMBDA_PACKAGES,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(30),
                        ),
                    ],
                    enabled=True,
                ),
                # Layer builds - move to Intelligent Tiering after 30 days
                s3.LifecycleRule(
                    id="LayerBuildsIntelligentTiering",
                    prefix=self.Prefixes.LAYER_BUILDS,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(30),
                        ),
                    ],
                    enabled=True,
                ),
                # Abort incomplete multipart uploads after 1 day
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                    enabled=True,
                ),
            ],
        )

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters()

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm.StringParameter(
            self,
            "BucketNameParam",
            parameter_name=SSMPaths.infrastructure_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake infrastructure bucket name",
        )

        ssm.StringParameter(
            self,
            "BucketArnParam",
            parameter_name=SSMPaths.infrastructure_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake infrastructure bucket ARN",
        )

    @property
    def bucket(self) -> s3.IBucket:
        """Get the infrastructure S3 bucket."""
        return self._bucket

    @property
    def bucket_name(self) -> str:
        """Get the bucket name."""
        return self._bucket.bucket_name

    @property
    def bucket_arn(self) -> str:
        """Get the bucket ARN."""
        return self._bucket.bucket_arn

    def codebuild_cache_location(self, project_name: str) -> str:
        """Get the S3 cache location for a CodeBuild project.

        Args:
            project_name: Name of the CodeBuild project

        Returns:
            S3 URI for the cache location
        """
        return f"s3://{self.bucket_name}/{self.Prefixes.CODEBUILD_CACHE}{project_name}"

    def lambda_package_key(self, function_name: str, version: str) -> str:
        """Get the S3 key for a Lambda deployment package.

        Args:
            function_name: Name of the Lambda function
            version: Package version or hash

        Returns:
            S3 key for the deployment package
        """
        return f"{self.Prefixes.LAMBDA_PACKAGES}{function_name}/{version}/package.zip"

    def layer_build_key(self, layer_name: str, architecture: str, version: str) -> str:
        """Get the S3 key for a layer build artifact.

        Args:
            layer_name: Name of the layer
            architecture: Target architecture (x86_64 or arm64)
            version: Build version or hash

        Returns:
            S3 key for the layer artifact
        """
        return f"{self.Prefixes.LAYER_BUILDS}{layer_name}/{architecture}/{version}/layer.zip"

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> s3.IBucket:
        """Look up infrastructure bucket using deterministic naming.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            environment: Deployment environment
            resource_prefix: Resource prefix (e.g., "ml2")

        Returns:
            Reference to the infrastructure bucket
        """
        # Bucket name follows: {prefix}-{env}-infrastructure-{account7}-{region}
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "infrastructure",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )
        return s3.Bucket.from_bucket_name(
            scope,
            construct_id,
            bucket_name,
        )
