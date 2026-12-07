"""CodeBuild-based UI deployment construct for building and deploying React apps to S3."""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3

from constants import CloudWatch, ResourceNames

from .._cdk import Construct


@dataclass
class CodeBuildUIDeploymentProps:
    """Properties for CodeBuildUIDeployment construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix for naming (default: mlake)
        source_bucket: S3 bucket containing the source code (zipped)
        source_object_key: Object key for the source code zip file
        destination_bucket: S3 bucket to deploy built assets to
        distribution: CloudFront distribution to invalidate after deployment
        node_version: Node.js version to use (default: 22)
        build_command: Build command (default: npm run build)
        install_command: Install command (default: npm ci)
        output_directory: Build output directory (default: dist)
        environment_variables: Additional environment variables for the build
        build_timeout_minutes: Build timeout in minutes (default: 15)
        compute_type: CodeBuild compute type (default: SMALL)
        enable_cache: Enable S3 caching for node_modules (default: True)
        cache_bucket: S3 bucket for build cache
    """

    environment: str
    resource_prefix: str
    source_bucket: s3.IBucket
    source_object_key: str
    destination_bucket: s3.IBucket
    distribution: cloudfront.IDistribution | None = None
    node_version: int = 22
    build_command: str = "npm run build"
    install_command: str = "npm ci"
    output_directory: str = "dist"
    environment_variables: dict[str, str] | None = None
    build_timeout_minutes: int = 15
    compute_type: codebuild.ComputeType = codebuild.ComputeType.SMALL
    enable_cache: bool = True
    cache_bucket: s3.IBucket | None = None
    log_retention: logs.RetentionDays | None = None


class CodeBuildUIDeployment(Construct):
    """CodeBuild project for building and deploying React/Vite UI to S3.

    This construct creates a CodeBuild project that:
    - Pulls source code from S3
    - Installs dependencies with npm
    - Builds the application
    - Deploys to S3
    - Invalidates CloudFront cache (optional)

    The build uses AWS managed Node.js images for consistency and security.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CodeBuildUIDeploymentProps,
    ) -> None:
        super().__init__(scope, construct_id)

        # Generate resource names
        project_name = ResourceNames.codebuild_project_name(
            "ui-deploy",
            props.environment,
            props.resource_prefix,
        )
        log_group_name = f"/aws/codebuild/{project_name}"

        # Resolve log retention from config or use default
        retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create CloudWatch log group for build logs
        self._log_group = logs.LogGroup(
            self,
            "BuildLogs",
            log_group_name=log_group_name,
            retention=retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Build environment variables
        env_vars: dict[str, codebuild.BuildEnvironmentVariable] = {
            "DESTINATION_BUCKET": codebuild.BuildEnvironmentVariable(
                value=props.destination_bucket.bucket_name,
            ),
            "OUTPUT_DIR": codebuild.BuildEnvironmentVariable(
                value=props.output_directory,
            ),
        }

        # Add CloudFront distribution ID if provided
        if props.distribution:
            env_vars["DISTRIBUTION_ID"] = codebuild.BuildEnvironmentVariable(
                value=props.distribution.distribution_id,
            )

        # Add custom environment variables
        if props.environment_variables:
            for key, value in props.environment_variables.items():
                env_vars[key] = codebuild.BuildEnvironmentVariable(value=value)

        # Create buildspec
        buildspec = self._create_buildspec(props)

        # Configure caching
        cache_config = None
        if props.enable_cache:
            cache_bucket = props.cache_bucket or props.source_bucket
            cache_config = codebuild.Cache.bucket(
                cache_bucket,
                prefix="codebuild-cache/ui-build",
            )

        # Create CodeBuild project
        self._project = codebuild.Project(
            self,
            "BuildProject",
            project_name=project_name,
            description="Build and deploy UI to S3",
            source=codebuild.Source.s3(
                bucket=props.source_bucket,
                path=props.source_object_key,
            ),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.STANDARD_7_0,
                compute_type=props.compute_type,
                environment_variables=env_vars,
            ),
            build_spec=buildspec,
            timeout=Duration.minutes(props.build_timeout_minutes),
            cache=cache_config,
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    log_group=self._log_group,
                    enabled=True,
                ),
            ),
        )

        # Grant permissions
        self._grant_permissions(props)

    def _create_buildspec(self, props: CodeBuildUIDeploymentProps) -> codebuild.BuildSpec:
        """Create the buildspec for the CodeBuild project."""
        # Build post_build commands.
        #
        # Content-hashed assets are uploaded WITHOUT ``--delete`` on purpose. A
        # deploy publishes new hashes, and deleting the previous build's chunks
        # immediately breaks every session that is already open: the running SPA
        # still holds the old module graph, so the next lazy route it visits
        # requests a chunk that no longer exists and fails with "Failed to fetch
        # dynamically imported module". Superseded assets are instead reaped by
        # an S3 lifecycle rule (see UserInterfaceStack), which keeps them around
        # long enough for in-flight sessions to finish.
        #
        # index.html stays no-cache so a fresh load always resolves the current
        # hashes, and the client also self-heals via utils/chunkReload.ts.
        post_build_commands = [
            "echo 'Deploying to S3...'",
            f"aws s3 sync {props.output_directory}/ s3://$DESTINATION_BUCKET/ --cache-control 'max-age=31536000,public' --exclude 'index.html' --exclude '*.json'",
            f"aws s3 cp {props.output_directory}/index.html s3://$DESTINATION_BUCKET/index.html --cache-control 'no-cache,no-store,must-revalidate'",
            f"if [ -f {props.output_directory}/*.json ]; then aws s3 sync {props.output_directory}/ s3://$DESTINATION_BUCKET/ --exclude '*' --include '*.json' --cache-control 'no-cache'; fi",
        ]

        # Add CloudFront invalidation if distribution is provided
        if props.distribution:
            post_build_commands.append("echo 'Invalidating CloudFront cache...'")
            post_build_commands.append(
                "aws cloudfront create-invalidation --distribution-id $DISTRIBUTION_ID --paths '/*'"
            )

        # Build phases
        phases = {
            "install": {
                "runtime-versions": {
                    "nodejs": props.node_version,
                },
                "commands": [
                    "echo 'Installing dependencies...'",
                    props.install_command,
                ],
            },
            "build": {
                "commands": [
                    "echo 'Building application...'",
                    props.build_command,
                ],
            },
            "post_build": {
                "commands": post_build_commands,
            },
        }

        # Build cache configuration
        cache_config = {
            "paths": [
                "node_modules/**/*",
            ],
        }

        return codebuild.BuildSpec.from_object(
            {
                "version": "0.2",
                "phases": phases,
                "cache": cache_config,
            }
        )

    def _grant_permissions(self, props: CodeBuildUIDeploymentProps) -> None:
        """Grant necessary permissions to the CodeBuild project."""
        # Grant read access to source bucket
        props.source_bucket.grant_read(self._project)

        # Grant write access to destination bucket
        props.destination_bucket.grant_read_write(self._project)

        # Grant KMS permissions if buckets are encrypted
        if hasattr(props.destination_bucket, "encryption_key"):
            encryption_key = getattr(props.destination_bucket, "encryption_key", None)
            if encryption_key is not None:
                encryption_key.grant_encrypt_decrypt(self._project)

        # Grant CloudFront invalidation permission if distribution is provided
        if props.distribution:
            self._project.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["cloudfront:CreateInvalidation"],
                    resources=[
                        f"arn:aws:cloudfront::{Stack.of(self).account}:distribution/{props.distribution.distribution_id}"
                    ],
                )
            )

    @property
    def project(self) -> codebuild.Project:
        """Returns the CodeBuild project."""
        return self._project

    @property
    def project_arn(self) -> str:
        """Returns the CodeBuild project ARN."""
        return self._project.project_arn

    @property
    def project_name(self) -> str:
        """Returns the CodeBuild project name."""
        return self._project.project_name

    @property
    def log_group(self) -> logs.LogGroup:
        """Returns the CloudWatch log group for build logs."""
        return self._log_group
