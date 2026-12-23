"""AutomatedUIDeployment construct for building and deploying React UI during CDK deploy."""

from dataclasses import dataclass

from aws_cdk import (
    Annotations,
    CfnOutput,
    CustomResource,
    Duration,
    RemovalPolicy,
    Stack,
    aws_lambda,
)
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from constants import CloudFront, CloudWatch, Lambda

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from ..data.buckets import SecureS3Bucket, SecureS3BucketProps
from .codebuild_trigger import CodeBuildTriggerConstruct, CodeBuildTriggerProps
from .frontend_site import (
    CloudFrontDistribution,
    CloudFrontDistributionProps,
)
from .private_ui import PrivateApiRoute, PrivateRuntimeRoute, PrivateUiSite, PrivateUiSiteProps

#: CodeBuild secondary-source identifier for the Claude plugin tree
#: (``$CODEBUILD_SRC_DIR_<id>``).
_PLUGIN_SOURCE_ID = "claude_plugin"
#: Published at ``/downloads/<zip>`` on the UI distribution.
_PLUGIN_ZIP = "media-lake-claude-plugin.zip"


@dataclass
class PrivateUiSettings:
    """What ``AutomatedUIDeployment`` needs to build the private front instead of CloudFront.

    The load balancer and its target groups are built here, around the UI bucket this
    construct creates; the caller supplies the network side (``PrivateUiSiteProps``
    without its bucket).
    """

    vpc: ec2.IVpc
    domain_name: str
    certificate_arn: str
    allowed_cidrs: list[str]
    s3_endpoint_id: str
    s3_network_interface_ids: list[str]
    hosted_zone_id: str | None = None
    hosted_zone_name: str | None = None
    api_route: PrivateApiRoute | None = None
    #: ``/runtimes/*``: the AI assistant's stream (``PrivateRuntimeRoute``).
    runtime_route: PrivateRuntimeRoute | None = None
    #: The Lambda behind ``/media/*`` (``constructs.edge.media_gate``).
    media_gate: aws_lambda.IFunction | None = None


@dataclass
class AutomatedUIDeploymentProps:
    """Properties for AutomatedUIDeployment construct.

    Attributes:
        ui_source_path: Path to the UI source directory (e.g., user_interface/)
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        friendly_name: Human-readable display name surfaced in the UI (default: "Media Lake")
        ui_debounce_ms: Debounce (ms) for UI inputs that drive a server fetch (default: 300)
        poster_frame_seconds: Seconds into a video of the still shown before it plays (default: 3)
        cognito_user_pool_id: Cognito User Pool ID
        cognito_user_pool_client_id: Cognito User Pool Client ID
        cognito_identity_pool_id: Cognito Identity Pool ID
        api_endpoint: API Gateway endpoint URL (legacy, for direct API access)
        api_gateway_endpoint: API Gateway endpoint URL for CloudFront routing
        websocket_endpoint: WebSocket API endpoint URL for real-time notifications
        x_origin_verify_secret: X-Origin-Verify secret for CloudFront integration
        custom_domain_name: Custom domain name (e.g., app.example.com)
        hosted_zone: Route 53 hosted zone for custom domain
        certificate: ACM certificate for custom domain (must be in us-east-1)
        web_acl_arn: CLOUDFRONT-scope WAF Web ACL ARN (created by EdgeStack in us-east-1)
        price_class: CloudFront price class (from infrastructure.cloudfront.price_class)
        static_ttls: (default, min, max) static-asset cache TTLs in seconds
        removal_policy: Removal policy for resources
        enable_access_logging: Enable S3 and CloudFront access logging
        logs_bucket: Centralized logs bucket (if not provided, creates its own)
        cloudfront_log_prefix: Prefix for CloudFront logs in the logs bucket
        s3_access_log_prefix: Prefix for S3 access logs in the logs bucket
    """

    ui_source_path: str
    environment: str
    resource_prefix: str
    friendly_name: str = "Media Lake"
    ui_debounce_ms: int = 300
    poster_frame_seconds: int = 3
    #: Subjects one review may carry — the request picker's ceiling.
    max_review_subjects: int = 500
    #: Days an entity stays in Trash (deploy config ``entities.trash.retention_days``),
    #: so the delete confirmation can say how long it can be restored.
    entity_trash_retention_days: int = 30
    #: ``reframe.enabled``: written to aws-exports.json as ``features.reframe``; the
    #: asset page offers Reframe only when it is true.
    reframe_enabled: bool = True
    #: Source of the per-deployment Claude plugin (``extensions/claude-plugin``). When set,
    #: the build renders ``.mcp.json`` with this deployment's MCP URL and publishes the ZIP
    #: at ``/downloads/media-lake-claude-plugin.zip``. None: no plugin is published.
    claude_plugin_source_path: str | None = None
    cognito_user_pool_id: str | None = None
    cognito_user_pool_client_id: str | None = None
    cognito_identity_pool_id: str | None = None
    api_endpoint: str | None = None
    # API Gateway integration for CloudFront routing
    api_gateway_endpoint: str | None = None
    # WebSocket endpoint for real-time notifications
    websocket_endpoint: str | None = None
    x_origin_verify_secret: secretsmanager.ISecret | None = None
    custom_domain_name: str | None = None
    hosted_zone: route53.IHostedZone | None = None
    certificate: acm.ICertificate | None = None
    # CLOUDFRONT-scope ACL ARN (cdk-nag AwsSolutions-CFR2). Created per environment
    # by EdgeStack in us-east-1 — CloudFront-scope ACLs cannot exist anywhere else.
    web_acl_arn: str | None = None
    price_class: cloudfront.PriceClass = cloudfront.PriceClass.PRICE_CLASS_100
    static_ttls: tuple[int, int, int] = (86400, 60, 31536000)
    # Optional CloudFront geo restriction (cdk-nag AwsSolutions-CFR1). A
    # distribution supports EITHER an allowlist OR a denylist, never both.
    geo_restriction_locations: list[str] | None = None
    geo_restriction_type: str = "allowlist"
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    enable_access_logging: bool = True
    logs_bucket: s3.IBucket | None = None
    cloudfront_log_prefix: str = "cloudfront/"
    s3_access_log_prefix: str = "s3-access/ui/"
    log_retention: logs.RetentionDays | None = None
    # Extra CloudFront behaviors merged onto the distribution (e.g. the
    # managed-media /media/* signed behaviors from MediaDelivery).
    additional_behaviors: dict[str, cloudfront.BehaviorOptions] | None = None
    #: ``network.private_deployment``: serve the UI from S3 behind an internal load balancer
    #: instead of CloudFront. None keeps the CloudFront distribution.
    private_site: PrivateUiSettings | None = None


class AutomatedUIDeployment(Construct):
    """High-level construct that automates UI build and deployment during CDK deploy.

    This construct:
    - Bundles UI source as a CDK asset
    - Creates S3 bucket for hosting
    - Creates CloudFront distribution with security headers
    - Creates CodeBuild project for building the UI
    - Triggers CodeBuild during stack deployment
    - Waits for build completion before stack succeeds
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AutomatedUIDeploymentProps,
    ) -> None:
        super().__init__(scope, construct_id)

        # Bundle UI source as CDK asset. The in-app user guide lives at
        # frontend/user-guide, so it travels with this asset.
        self._source_asset = s3_assets.Asset(
            self,
            "UISourceAsset",
            path=props.ui_source_path,
            exclude=[
                "node_modules",
                "dist",
                "build",
                ".git",
                "*.log",
                ".env.local",
                ".env.*.local",
            ],
        )

        # The Claude plugin travels as a second source so the build can render its
        # server entry with this distribution's own URL.
        self._plugin_asset = (
            s3_assets.Asset(self, "ClaudePluginSourceAsset", path=props.claude_plugin_source_path)
            if props.claude_plugin_source_path
            else None
        )

        # Use provided logs bucket or create a dedicated one
        # CloudFront logging requires ACLs to be enabled on the bucket
        self._logs_bucket = props.logs_bucket
        self._owns_logs_bucket = False

        if props.enable_access_logging and not self._logs_bucket:
            # Create a dedicated logs bucket if none provided
            self._owns_logs_bucket = True
            logs_bucket_construct = SecureS3Bucket(
                self,
                "AccessLogsBucket",
                props=SecureS3BucketProps(
                    bucket_name_suffix="access-logs",
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    enable_versioning=False,
                    enable_encryption=True,
                    removal_policy=props.removal_policy,
                    auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
                    is_cloudfront_logs_bucket=True,  # Enable ACLs for CloudFront logging
                ),
            )
            self._logs_bucket = logs_bucket_construct.bucket

        # Create UI hosting bucket. It keeps its platform name in both modes, so the
        # platform's wildcard S3 grants go on excluding it (constants.PlatformBuckets).
        # In private mode it uses S3-managed encryption: the load balancer's requests are
        # unsigned, and S3 does not serve a KMS-encrypted object to an unsigned request.
        private = props.private_site
        self._ui_bucket = SecureS3Bucket(
            self,
            "UIHostingBucket",
            props=SecureS3BucketProps(
                bucket_name_suffix="ui",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                enable_versioning=True,
                enable_encryption=private is None,
                removal_policy=props.removal_policy,
                auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
                enable_access_logging=props.enable_access_logging,
                access_logs_bucket=self._logs_bucket if props.enable_access_logging else None,
                access_logs_prefix=props.s3_access_log_prefix,
                # The deploy sync intentionally does NOT pass ``--delete`` (see
                # the post_build commands below): superseded content-hashed
                # chunks must outlive the deploy so sessions that are still
                # running the old build can finish lazy-loading their routes
                # instead of failing with "Failed to fetch dynamically imported
                # module".
                #
                # These rules bound what that costs: overwritten object versions
                # are reaped after the retention window, and abandoned multipart
                # uploads after a week. Chunks that are simply no longer produced
                # by any build are NOT expired here on purpose — a current-version
                # expiry keyed on age would delete a still-referenced chunk in any
                # environment that goes a retention window without deploying. They
                # accumulate instead (a build's assets are a few MB, so this is
                # cents per month); a scheduled reaper that diffs against the live
                # index.html is the complete answer if it ever matters.
                lifecycle_rules=[
                    s3.LifecycleRule(
                        id="ExpireSupersededAssetVersions",
                        enabled=True,
                        noncurrent_version_expiration=Duration.days(
                            CloudFront.UI_ASSET_RETENTION_DAYS
                        ),
                        abort_incomplete_multipart_upload_after=Duration.days(7),
                    ),
                ],
            ),
        )

        # The edge: a CloudFront distribution, or the private load balancer in its place.
        self._private = private is not None
        if private is not None:
            self._distribution = PrivateUiSite(
                self,
                "PrivateSite",
                props=PrivateUiSiteProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    bucket=self._ui_bucket.bucket,
                    vpc=private.vpc,
                    domain_name=private.domain_name,
                    certificate_arn=private.certificate_arn,
                    allowed_cidrs=private.allowed_cidrs,
                    s3_endpoint_id=private.s3_endpoint_id,
                    s3_network_interface_ids=private.s3_network_interface_ids,
                    hosted_zone_id=private.hosted_zone_id,
                    hosted_zone_name=private.hosted_zone_name,
                    api_route=private.api_route,
                    runtime_route=private.runtime_route,
                    media_gate=private.media_gate,
                ),
            )
        else:
            self._distribution = self._create_cloudfront_distribution(props)

        # Build environment variables for CodeBuild
        env_vars = self._build_environment_variables(props)

        # Create CodeBuild project
        self._codebuild_project = self._create_codebuild_project(props, env_vars)
        self._finish(props, env_vars)

    def _create_cloudfront_distribution(
        self, props: AutomatedUIDeploymentProps
    ) -> CloudFrontDistribution:
        """The public front: CloudFront over the UI bucket, with the media behaviors."""
        distribution = CloudFrontDistribution(
            self,
            "Distribution",
            props=CloudFrontDistributionProps(
                origin_bucket=self._ui_bucket.bucket,
                custom_domain_name=props.custom_domain_name,
                hosted_zone=props.hosted_zone,
                certificate=props.certificate,
                price_class=props.price_class,
                static_default_ttl_seconds=props.static_ttls[0],
                static_min_ttl_seconds=props.static_ttls[1],
                static_max_ttl_seconds=props.static_ttls[2],
                enable_logging=props.enable_access_logging,
                log_bucket=self._logs_bucket if props.enable_access_logging else None,
                log_prefix=props.cloudfront_log_prefix,
                web_acl_id=props.web_acl_arn,
                geo_restriction_locations=props.geo_restriction_locations,
                geo_restriction_type=props.geo_restriction_type,
                comment=f"Media Lake UI - {props.environment}",
                # API Gateway integration
                api_gateway_endpoint=props.api_gateway_endpoint,
                x_origin_verify_secret=props.x_origin_verify_secret,
                # Managed-media /media/* signed behaviors
                additional_behaviors=props.additional_behaviors,
            ),
        )

        # Acknowledge the wildcard KMS key policy warning for OAC with SSE-KMS
        # This warning is added by CDK when S3BucketOrigin.with_origin_access_control() is called
        # The wildcard is safe because the bucket policy restricts which distribution can access it
        # Must acknowledge AFTER distribution is created (when the warning is added to the bucket)
        Annotations.of(self._ui_bucket).acknowledge_warning(
            id="@aws-cdk/aws-cloudfront-origins:wildcardKeyPolicyForOac",
            message="Accepted: bucket policy restricts access to specific distribution",
        )
        return distribution

    def _finish(self, props: AutomatedUIDeploymentProps, env_vars: dict[str, str]) -> None:
        """The build trigger, the runtime config and the SSM parameters.

        Everything after the edge exists, and the same for both fronts.
        """
        # Create build trigger custom resource
        # Through the stack's shared CodeBuild trigger. The environment variables
        # are both StartBuild overrides and part of the resource's properties, so a
        # config change (a new API URL, say) rebuilds the UI. Synchronous: the
        # project's own timeout is 15 minutes.
        self._build_trigger = CodeBuildTriggerConstruct(
            self,
            "BuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._codebuild_project.project_name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                timeout_minutes=15,
                # The plugin ZIP is built by the same project, from a second source, so a
                # plugin-only change must rebuild too or the published ZIP goes stale.
                source_hash=(
                    f"{self._source_asset.asset_hash}:{self._plugin_asset.asset_hash}"
                    if self._plugin_asset
                    else self._source_asset.asset_hash
                ),
                environment_variables=env_vars,
            ),
        )
        self._build_trigger.resource.node.add_dependency(self._codebuild_project)

        # Ensure build trigger runs after distribution is created
        self._build_trigger.node.add_dependency(self._distribution)

        # Create aws-exports.json in S3 for runtime configuration
        self._create_aws_exports_config(props)

        # Create SSM parameters
        self._create_ssm_parameters(props)

        # Create outputs
        self._create_outputs()

    def _build_environment_variables(self, props: AutomatedUIDeploymentProps) -> dict[str, str]:
        """Build environment variables for CodeBuild."""
        stack = Stack.of(self)

        env_vars = {
            "VITE_APP_ENV": props.environment,
            "VITE_AWS_REGION": stack.region,
            "VITE_CLOUDFRONT_DOMAIN": self._distribution.domain_name,
            "VITE_FRIENDLY_NAME": props.friendly_name,
            "VITE_UI_DEBOUNCE_MS": str(props.ui_debounce_ms),
            "VITE_POSTER_FRAME_SECONDS": str(props.poster_frame_seconds),
            "VITE_MAX_REVIEW_SUBJECTS": str(props.max_review_subjects),
            "VITE_ENTITY_TRASH_RETENTION_DAYS": str(props.entity_trash_retention_days),
            "VITE_REFRAME_ENABLED": "true" if props.reframe_enabled else "false",
            "DESTINATION_BUCKET": self._ui_bucket.bucket_name,
            "DISTRIBUTION_ID": self._distribution.distribution_id,
            # This deployment's MCP endpoint (custom domain when configured): the one value
            # the Claude plugin needs that its source cannot know.
            "MCP_URL": f"{self._distribution.url}/mcp",
        }

        # Set VITE_API_BASE_URL for CloudFront API routing
        if props.api_gateway_endpoint:
            # Use the site's domain with /v1 path for API calls. CloudFront, or the
            # private load balancer's /v1 rule, forwards it to API Gateway.
            env_vars["VITE_API_BASE_URL"] = f"https://{self._distribution.domain_name}/v1"

        if props.cognito_user_pool_id:
            env_vars["VITE_COGNITO_USER_POOL_ID"] = props.cognito_user_pool_id

        if props.cognito_user_pool_client_id:
            env_vars["VITE_COGNITO_USER_POOL_CLIENT_ID"] = props.cognito_user_pool_client_id

        if props.cognito_identity_pool_id:
            env_vars["VITE_COGNITO_IDENTITY_POOL_ID"] = props.cognito_identity_pool_id

        # Legacy: direct API endpoint (for backwards compatibility)
        if props.api_endpoint:
            env_vars["VITE_API_ENDPOINT"] = props.api_endpoint

        # WebSocket endpoint for real-time notifications
        if props.websocket_endpoint:
            env_vars["VITE_WS_ENDPOINT"] = props.websocket_endpoint

        return env_vars

    def _create_codebuild_project(
        self,
        _props: AutomatedUIDeploymentProps,
        env_vars: dict[str, str],
    ) -> codebuild.Project:
        """Create the CodeBuild project for building and deploying the UI."""
        stack = Stack.of(self)

        # Resolve log retention from config or use default
        retention = _props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create log group
        log_group = logs.LogGroup(
            self,
            "BuildLogs",
            retention=retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Build environment variable objects
        build_env_vars = {
            key: codebuild.BuildEnvironmentVariable(value=value) for key, value in env_vars.items()
        }

        # Create buildspec with CPU parallelization optimizations
        # Uses LOCAL caching to avoid slow S3 cache upload/download (~10 min savings)
        buildspec = codebuild.BuildSpec.from_object(
            {
                "version": "0.2",
                "env": {
                    "variables": {
                        # Memory allocation for Node.js heap
                        "NODE_OPTIONS": "--max-old-space-size=8192",
                        # CPU parallelization: utilize all 8 cores on LARGE compute
                        "UV_THREADPOOL_SIZE": "8",
                        # pnpm store location for local caching
                        "PNPM_HOME": "/root/.local/share/pnpm",
                    },
                },
                "phases": {
                    "install": {
                        "runtime-versions": {"nodejs": 22},
                        "commands": [
                            # corepack is built into Node 22 — skip npm install -g pnpm
                            "corepack enable",
                            # Pin pnpm 10 (matches the layer/node builds). pnpm 9
                            # activation on the CodeBuild STANDARD_7_0 image was the
                            # source of the INSTALL-phase failure.
                            "corepack prepare pnpm@10.11.1 --activate",
                            # Set pnpm store inside project for local cache hit
                            "pnpm config set store-dir .pnpm-store",
                            # Frozen lockfile + prefer-offline uses cached store
                            "pnpm install --frozen-lockfile --prefer-offline",
                        ],
                    },
                    "build": {
                        "commands": [
                            "pnpm run build",
                        ],
                    },
                    "post_build": {
                        "commands": [
                            # Hashed assets: sync with long cache, skip unchanged files
                            "aws s3 sync dist/assets/ s3://$DESTINATION_BUCKET/assets/ --cache-control 'max-age=31536000,public,immutable'"
                            + self._skip_unchanged_flag(),
                            # index.html (SPA entry point): browsers revalidate it on every
                            # navigation (max-age=0, must-revalidate); CloudFront may serve
                            # it for up to 60 s, and the invalidation below drops it on deploy.
                            "aws s3 cp dist/index.html s3://$DESTINATION_BUCKET/index.html --cache-control 'public,max-age=0,s-maxage=60,must-revalidate'",
                            # JSON config files: no cache
                            "aws s3 sync dist/ s3://$DESTINATION_BUCKET/ --exclude '*' --include '*.json' --cache-control 'no-cache'",
                            # Other root files (favicon, etc.)
                            "aws s3 sync dist/ s3://$DESTINATION_BUCKET/ --exclude 'assets/*' --exclude 'index.html' --exclude '*.json' --cache-control 'max-age=86400,public'"
                            + self._skip_unchanged_flag(),
                            *self._plugin_publish_commands(),
                            # NOTE: superseded hashed assets are deliberately NOT
                            # deleted here. A deploy publishes new content hashes,
                            # and a session that is already open still holds the
                            # PREVIOUS build's module graph — deleting those chunks
                            # immediately makes the next lazy route it visits fail
                            # with "Failed to fetch dynamically imported module"
                            # (observed on the image viewer). Old versions are
                            # reaped by the bucket's ExpireSupersededAssetVersions
                            # lifecycle rule instead, which outlives any session,
                            # and the client self-heals via utils/chunkReload.ts.
                            *self._invalidation_commands(),
                        ],
                    },
                },
                "cache": {
                    "paths": [
                        # Cache pnpm content-addressable store (small, high hit rate)
                        ".pnpm-store/**/*",
                        # Cache Vite's transform cache for faster rebuilds
                        "node_modules/.vite/**/*",
                    ],
                },
            }
        )

        # Create project with local caching for faster builds
        project = codebuild.Project(
            self,
            "BuildProject",
            project_name=f"{stack.stack_name}-ui-build",
            description="Build and deploy UI to S3",
            source=codebuild.Source.s3(
                bucket=self._source_asset.bucket,
                path=self._source_asset.s3_object_key,
            ),
            secondary_sources=(
                [
                    codebuild.Source.s3(
                        bucket=self._plugin_asset.bucket,
                        path=self._plugin_asset.s3_object_key,
                        identifier=_PLUGIN_SOURCE_ID,
                    )
                ]
                if self._plugin_asset
                else None
            ),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.STANDARD_7_0,
                compute_type=codebuild.ComputeType.LARGE,  # 15GB RAM for large builds
                environment_variables=build_env_vars,
            ),
            build_spec=buildspec,
            timeout=Duration.minutes(15),
            # LOCAL cache avoids the ~10 min S3 cache upload/download overhead.
            # Docker layer cache not needed; custom cache stores pnpm store + vite cache.
            cache=codebuild.Cache.local(
                codebuild.LocalCacheMode.CUSTOM,
            ),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    log_group=log_group,
                    enabled=True,
                ),
            ),
        )

        # Grant permissions
        self._source_asset.grant_read(project)
        if self._plugin_asset:
            self._plugin_asset.grant_read(project)
        self._ui_bucket.bucket.grant_read_write(project)

        # Grant KMS permissions if bucket is encrypted
        if self._ui_bucket.kms_key:
            self._ui_bucket.kms_key.grant_encrypt_decrypt(project)

        # Grant CloudFront invalidation permission. The private front has no cache to
        # invalidate: the load balancer reads the bucket on every request.
        if not self._private:
            project.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["cloudfront:CreateInvalidation"],
                    resources=[
                        f"arn:aws:cloudfront::{stack.account}:distribution/{self._distribution.distribution_id}"
                    ],
                )
            )

        return project

    def _skip_unchanged_flag(self) -> str:
        """``--size-only`` for the CloudFront front, nothing for the private one.

        ``--size-only`` skips a file whose size did not change, which is every hashed
        asset a build did not touch. Behind CloudFront that is only a saving. Behind the
        load balancer it is a defect when an environment is switched from CloudFront:
        the files already in the bucket were written with the bucket's KMS key, the
        bucket now uses S3-managed encryption, and S3 answers an unsigned request for a
        KMS object with 400 ("Requests specifying Server Side Encryption with AWS KMS
        managed keys require AWS Signature Version 4"). Found on a test deploy, where the
        style sheet was the file that had not changed. Without the flag each build
        writes every file again, under the bucket's current encryption.
        """
        return "" if self._private else " --size-only"

    def _invalidation_commands(self) -> list[str]:
        """Drop the entry point and config from the CloudFront cache after a deploy.

        Hashed assets don't need it. '/' is its own cache key: the SPA router passes it
        through to the default root object (index.html). Nothing to do for the private
        front, which has no cache.
        """
        if self._private:
            return []
        return [
            "aws cloudfront create-invalidation --distribution-id $DISTRIBUTION_ID --paths '/' '/index.html' '/aws-exports.json' '/assets/index-*.css' '/downloads/*'"
        ]

    def _create_aws_exports_config(self, props: AutomatedUIDeploymentProps) -> None:
        """Create aws-exports.json in S3 for runtime configuration.

        This file is fetched by the frontend at runtime to configure Amplify/Cognito.
        Uses a Lambda-backed custom resource to read SSM parameters at deploy time
        and write the config to S3. This ensures values are always fresh from SSM.
        """
        from constants import SSMPaths

        stack = Stack.of(self)
        resource_prefix = props.resource_prefix

        # Resolve log retention from config or use default
        retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create log group for the config Lambda
        config_lambda_log_group = logs.LogGroup(
            self,
            "AwsExportsConfigFunctionLogGroup",
            retention=retention,
            removal_policy=props.removal_policy,
        )

        # Create Lambda function to generate aws-exports.json
        config_lambda = aws_lambda.Function(
            self,
            "AwsExportsConfigFunction",
            runtime=aws_lambda.Runtime.PYTHON_3_13,
            architecture=aws_lambda.Architecture.ARM_64,
            handler="index.handler",
            code=aws_lambda.Code.from_inline(self._get_aws_exports_lambda_code()),
            timeout=Duration.seconds(30),
            memory_size=Lambda.Memory.MINIMUM,
            log_group=config_lambda_log_group,
            environment={
                "BUCKET_NAME": self._ui_bucket.bucket_name,
                "REGION": stack.region,
                # The file is cached at the edge for up to 60 s; the generator
                # invalidates it here after writing it. Empty for the private front,
                # which has no cache: the generator then skips the invalidation.
                "DISTRIBUTION_ID": "" if self._private else self._distribution.distribution_id,
                "SSM_USER_POOL_ID": SSMPaths.cognito_user_pool_id(
                    resource_prefix, props.environment
                ),
                "SSM_USER_POOL_CLIENT_ID": SSMPaths.cognito_user_pool_client_id(
                    resource_prefix, props.environment
                ),
                "SSM_IDENTITY_POOL_ID": SSMPaths.cognito_identity_pool_id(
                    resource_prefix, props.environment
                ),
                # Enabled enterprise-federation IdP list. JSON array of
                # {name, label} written by AuthStack; emitted into aws-exports.json so
                # the deployed frontend can offer each IdP on the sign-in surface.
                # Never contains secrets. Optional: absent/empty → single Cognito button.
                "SSM_FEDERATED_IDPS": SSMPaths.cognito_federated_idps(
                    resource_prefix, props.environment
                ),
                "API_ENDPOINT": props.api_endpoint or "",
                # Cognito Hosted UI domain (e.g. "<prefix>-dev-1234567.auth.us-east-1.amazoncognito.com").
                # Written by AuthStack; if present, the generator emits the oauth block so
                # the deployed frontend can redirect to the Hosted UI for sign-in.
                "SSM_COGNITO_DOMAIN": SSMPaths.cognito_domain(resource_prefix, props.environment),
                # CloudFront distribution domain — used as the OAuth redirect origin.
                # Written by this construct (see _create_ssm_parameters).
                "SSM_CLOUDFRONT_DOMAIN": SSMPaths.cloudfront_domain(
                    resource_prefix, props.environment
                ),
                # Human-readable display name surfaced in the UI (e.g. "{name} Health").
                # Sourced from deployment config (DEPLOYMENT_DEFAULTS.friendly_name) and
                # written into aws-exports.json so the deployed app can render it at
                # runtime without a source rebuild.
                "FRIENDLY_NAME": props.friendly_name,
                # Debounce (ms) for UI inputs that drive a server fetch. Sourced from
                # deployment config (DEPLOYMENT_DEFAULTS.ui_debounce_ms) and written into
                # aws-exports.json so an operator can retune it per deployment without a
                # source rebuild — the reason it is config and not a frontend constant.
                "UI_DEBOUNCE_MS": str(props.ui_debounce_ms),
                # Seconds into a video of the still the UI shows before it plays. Sourced
                # from deployment config (DEPLOYMENT_DEFAULTS.poster_frame_seconds) and
                # written into aws-exports.json: it is looked up at display time, so an
                # operator can change it later without reprocessing any asset.
                "POSTER_FRAME_SECONDS": str(props.poster_frame_seconds),
                # The review subject cap: the API enforces it; the
                # request picker reads it so it can say "up to N" truthfully.
                "MAX_REVIEW_SUBJECTS": str(props.max_review_subjects),
                # Entity Trash retention: the delete confirmation
                # says how long a deleted entity can be restored.
                "ENTITY_TRASH_RETENTION_DAYS": str(props.entity_trash_retention_days),
                # Whether the deployment offers social reframing (reframe.enabled).
                "REFRAME_ENABLED": "true" if props.reframe_enabled else "false",
            },
        )

        # Grant permissions
        self._ui_bucket.bucket.grant_write(config_lambda)
        if self._ui_bucket.kms_key:
            self._ui_bucket.kms_key.grant_encrypt_decrypt(config_lambda)

        # Invalidate its own file at the edge after writing it (and nothing else).
        if not self._private:
            config_lambda.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["cloudfront:CreateInvalidation"],
                    resources=[
                        f"arn:aws:cloudfront::{stack.account}:distribution/{self._distribution.distribution_id}"
                    ],
                )
            )

        # Grant SSM read permissions
        config_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cognito_user_pool_id(resource_prefix, props.environment)}",
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cognito_user_pool_client_id(resource_prefix, props.environment)}",
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cognito_identity_pool_id(resource_prefix, props.environment)}",
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cognito_federated_idps(resource_prefix, props.environment)}",
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cognito_domain(resource_prefix, props.environment)}",
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{SSMPaths.cloudfront_domain(resource_prefix, props.environment)}",
                ],
            )
        )

        # Create custom resource provider with proper log group management
        provider = CustomResourceProvider(
            self,
            "AwsExportsConfigProvider",
            props=CustomResourceProviderProps(
                handler=config_lambda,
                removal_policy=props.removal_policy,
            ),
        )

        # Create custom resource - uses hash to trigger updates
        import hashlib

        # nosec B324 - MD5 used for non-security cache key generation, not cryptographic purposes
        # Bump the hash input ("federated-idps-v1") so existing stacks regenerate
        # aws-exports.json with the federatedIdps field on the next deploy,
        # and so a changed IdP list re-triggers generation.
        #
        # The lesson that rule encodes, learned twice now: any change to WHAT the
        # generator emits must append a token here, or existing stacks keep their
        # old aws-exports.json indefinitely (the custom resource only re-runs when
        # a property changes). The basemap feature skipped it and its `maps` block
        # never reached long-lived deployments — that block is retired outright
        # (the frontend probes the fixed same-origin proxy instead of reading
        # config), which is the other way to not have this problem: don't route
        # constants through the file at all.
        config_hash = hashlib.md5(
            f"{props.cognito_user_pool_id}{props.cognito_user_pool_client_id}{props.cognito_identity_pool_id}{props.api_endpoint}{props.friendly_name}{props.ui_debounce_ms}{props.reframe_enabled}agents-v1-friendly-v1-federated-idps-v1-ui-timing-v1-rfc8414-v1-edge-cache-v1-features-v1".encode(),
            usedforsecurity=False,
        ).hexdigest()[:8]

        config_resource = CustomResource(
            self,
            "AwsExportsConfig",
            service_token=provider.service_token,
            properties={
                # Include hash to force update when config changes
                "ConfigHash": config_hash,
                # Also include the source asset hash to update on code changes
                "SourceHash": self._source_asset.asset_hash,
            },
        )

        # Ensure config is written after the build completes
        config_resource.node.add_dependency(self._build_trigger)
        config_resource.node.add_dependency(self._distribution)

    def _get_aws_exports_lambda_code(self) -> str:
        """Return the Lambda code for generating aws-exports.json."""
        return '''
import json
import os
import time
import boto3

def handler(event, context):
    """Generate aws-exports.json from SSM parameters and write to S3."""
    request_type = event.get("RequestType", "Create")

    if request_type == "Delete":
        # Nothing to clean up
        return {"Status": "SUCCESS"}

    ssm = boto3.client("ssm")
    s3 = boto3.client("s3")

    # Read SSM parameters.
    #
    # Optional parameters (Hosted UI domain, federated IdPs, interface agent) may
    # legitimately not exist; only ParameterNotFound means "absent" for them. Any
    # other error, and any failure on a required parameter, raises: this runs under
    # the CDK Provider framework, which reports a normal return as SUCCESS. Swallowing
    # it wrote an aws-exports.json with empty Cognito ids and a green UIStack, and the
    # app could not sign anyone in.
    def get_ssm_param(name, required=False):
        try:
            response = ssm.get_parameter(Name=name)
        except ssm.exceptions.ParameterNotFound:
            if required:
                raise
            print(f"SSM parameter {name} not found; omitting it")
            return ""
        value = response["Parameter"]["Value"]
        if required and not value:
            raise RuntimeError(f"Required SSM parameter {name} is empty")
        return value

    user_pool_id = get_ssm_param(os.environ["SSM_USER_POOL_ID"], required=True)
    user_pool_client_id = get_ssm_param(os.environ["SSM_USER_POOL_CLIENT_ID"], required=True)
    identity_pool_id = get_ssm_param(os.environ["SSM_IDENTITY_POOL_ID"], required=True)

    # Build config
    config = {
        "region": os.environ["REGION"],
        "Auth": {
            "Cognito": {
                "userPoolId": user_pool_id,
                "userPoolClientId": user_pool_client_id,
                "identityPoolId": identity_pool_id,
            }
        }
    }

    # Human-readable display name surfaced in the UI (e.g. "{name} Health").
    config["friendlyName"] = os.environ.get("FRIENDLY_NAME", "") or "Media Lake"

    # UI timing knobs. Emitted only when the value parses and is in range, so a
    # malformed override falls through to the frontend's own default rather than
    # shipping a nonsense delay (e.g. a negative value would never fire).
    ui_config = {}
    raw_debounce = os.environ.get("UI_DEBOUNCE_MS", "").strip()
    if raw_debounce:
        try:
            debounce_ms = int(raw_debounce)
        except ValueError:
            debounce_ms = None
        if debounce_ms is not None and 0 <= debounce_ms <= 5000:
            ui_config["debounceMs"] = debounce_ms

    # Seconds into a video of the still shown before it plays. Same rule: emitted only
    # when it parses and is in range, so the frontend falls back to its own default.
    raw_poster = os.environ.get("POSTER_FRAME_SECONDS", "").strip()
    if raw_poster:
        try:
            poster_frame_seconds = int(raw_poster)
        except ValueError:
            poster_frame_seconds = None
        if poster_frame_seconds is not None and 0 <= poster_frame_seconds <= 3600:
            ui_config["posterFrameSeconds"] = poster_frame_seconds

    # The review subject cap the API enforces. Same rule.
    raw_review_subjects = os.environ.get("MAX_REVIEW_SUBJECTS", "").strip()
    if raw_review_subjects:
        try:
            max_review_subjects = int(raw_review_subjects)
        except ValueError:
            max_review_subjects = None
        if max_review_subjects is not None and 1 <= max_review_subjects <= 5000:
            ui_config["maxReviewSubjects"] = max_review_subjects

    # Entity Trash retention in days. Same rule.
    raw_trash_days = os.environ.get("ENTITY_TRASH_RETENTION_DAYS", "").strip()
    if raw_trash_days:
        try:
            trash_days = int(raw_trash_days)
        except ValueError:
            trash_days = None
        if trash_days is not None and 1 <= trash_days <= 3650:
            ui_config["entityTrashRetentionDays"] = trash_days

    if ui_config:
        config["ui"] = ui_config

    # Deployment-level feature switches. Always written, so the frontend never has
    # to guess between "off" and "an old file without the field".
    config["features"] = {
        "reframe": os.environ.get("REFRAME_ENABLED", "true").strip().lower() != "false",
    }

    # Add API endpoint if provided
    api_endpoint = os.environ.get("API_ENDPOINT", "")
    if api_endpoint:
        config["API"] = {"REST": {"endpoint": api_endpoint}}

    # Hosted UI / OAuth config. The Cognito Hosted UI domain and the
    # CloudFront distribution domain (used as redirect origin) are both written to
    # SSM by AuthStack and this construct respectively. If the domain param is
    # present, the frontend can redirect to the Hosted UI for sign-in; if absent,
    # the oauth block is omitted and signInWithRedirect will fail gracefully.
    cognito_domain_path = os.environ.get("SSM_COGNITO_DOMAIN", "")
    cognito_domain = get_ssm_param(cognito_domain_path) if cognito_domain_path else ""
    if cognito_domain:
        cloudfront_domain_path = os.environ.get("SSM_CLOUDFRONT_DOMAIN", "")
        cloudfront_domain = get_ssm_param(cloudfront_domain_path) if cloudfront_domain_path else ""
        redirect_origin = f"https://{cloudfront_domain}" if cloudfront_domain else ""
        config["Auth"]["Cognito"]["oauth"] = {
            "domain": cognito_domain,
            "redirectSignIn": f"{redirect_origin}/auth/callback" if redirect_origin else "",
            "redirectSignOut": redirect_origin,
            "scopes": ["openid", "email", "profile"],
        }
        print(f"  oauth.domain: {cognito_domain}")

    # The chat stream target is no longer build-time config: the browser takes
    # the runtime URL from POST /agents/runs (RunStart.stream).

    # Enabled enterprise-federation IdPs. A JSON array of {name, label}
    # objects (never secrets), written by AuthStack. Emitted so the deployed frontend
    # can offer each IdP on the sign-in surface. Absent/empty → the login page shows
    # only the default Cognito button (no regression).
    federated_idps_path = os.environ.get("SSM_FEDERATED_IDPS", "")
    federated_idps_raw = get_ssm_param(federated_idps_path) if federated_idps_path else ""
    if federated_idps_raw:
        try:
            federated_idps = json.loads(federated_idps_raw)
            if isinstance(federated_idps, list) and federated_idps:
                config["federatedIdps"] = federated_idps
        except Exception as e:
            print(f"Warning: Could not parse federated IdPs JSON: {e}")

    # Amazon Location Service basemap (entity-view map card): NOT emitted here.
    # The browser fetches the style/tiles from the same-origin, fixed
    # /v1/entities/maps/* proxy (ordinary Bearer-token auth), so there is no
    # deployment-specific fact for it to learn — the map name lives server-side
    # in the entities API's own environment. An earlier design emitted a
    # `maps.provider` block as an availability flag; it depended on this custom
    # resource re-running and went stale on long-lived deployments, silently
    # disabling the map platform-wide. The frontend now probes the proxy
    # directly (a failed style fetch falls back to the card placeholder).

    # Write to S3. Every value in it is a public identifier (no secret: the app
    # client has none), so CloudFront may keep it for up to 60 s (s-maxage) and save
    # an origin round trip on the boot's critical path, while browsers revalidate
    # it on every use (max-age=0, must-revalidate, against the S3 ETag).
    s3.put_object(
        Bucket=os.environ["BUCKET_NAME"],
        Key="aws-exports.json",
        Body=json.dumps(config, indent=2),
        ContentType="application/json",
        CacheControl="public, max-age=0, s-maxage=60, must-revalidate",
    )

    print(f"Successfully wrote aws-exports.json with userPoolClientId: {user_pool_client_id[:10]}...")

    # This runs after the UI build, whose own invalidation has already gone out, so
    # the edge would keep the previous file for up to 60 s: drop it now. A failure
    # raises, which fails the deploy (a Provider handler must never hide one).
    distribution_id = os.environ.get("DISTRIBUTION_ID", "")
    if distribution_id:
        reference = getattr(context, "aws_request_id", "") or str(time.time())
        boto3.client("cloudfront").create_invalidation(
            DistributionId=distribution_id,
            InvalidationBatch={
                "Paths": {"Quantity": 1, "Items": ["/aws-exports.json"]},
                "CallerReference": f"aws-exports-{reference}",
            },
        )

    # External-gateway fallback: Cognito's discovery omits
    # code_challenge_methods_supported, so MCP clients get an RFC 8414 document
    # here listing Cognito's public endpoints and S256. Public facts only.
    if cognito_domain and user_pool_id:
        region = os.environ.get("REGION", "")
        issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        metadata = {
            "issuer": issuer,
            "authorization_endpoint": f"https://{cognito_domain}/oauth2/authorize",
            "token_endpoint": f"https://{cognito_domain}/oauth2/token",
            "revocation_endpoint": f"https://{cognito_domain}/oauth2/revoke",
            "userinfo_endpoint": f"https://{cognito_domain}/oauth2/userInfo",
            "jwks_uri": f"{issuer}/.well-known/jwks.json",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
            "scopes_supported": ["openid", "email", "profile"],
        }
        s3.put_object(
            Bucket=os.environ["BUCKET_NAME"],
            Key=".well-known/oauth-authorization-server",
            Body=json.dumps(metadata, indent=2),
            ContentType="application/json",
            CacheControl="max-age=300",
        )

    return {"Status": "SUCCESS"}
'''

    def _create_ssm_parameters(self, props: AutomatedUIDeploymentProps) -> None:
        """Create SSM parameters for cross-stack references."""
        from constants import SSMPaths

        resource_prefix = props.resource_prefix

        ssm.StringParameter(
            self,
            "CloudFrontDomainParameter",
            parameter_name=SSMPaths.cloudfront_domain(resource_prefix, props.environment),
            string_value=self._distribution.domain_name,
            description="CloudFront distribution domain name",
        )

        ssm.StringParameter(
            self,
            "CloudFrontDistributionIdParameter",
            parameter_name=SSMPaths.cloudfront_distribution_id(resource_prefix, props.environment),
            string_value=self._distribution.distribution_id,
            description="CloudFront distribution ID",
        )

        ssm.StringParameter(
            self,
            "UIUrlParameter",
            parameter_name=SSMPaths.ui_url(resource_prefix, props.environment),
            string_value=self._distribution.url,
            description="UI URL",
        )

        ssm.StringParameter(
            self,
            "UIBucketNameParameter",
            parameter_name=SSMPaths.ui_bucket_name(resource_prefix, props.environment),
            string_value=self._ui_bucket.bucket_name,
            description="UI hosting S3 bucket name",
        )

        # Store CloudFront API URL for other services to discover
        if props.api_gateway_endpoint:
            cloudfront_api_url = f"https://{self._distribution.domain_name}/v1"
            ssm.StringParameter(
                self,
                "CloudFrontApiUrlParameter",
                parameter_name=SSMPaths.cloudfront_api_url(resource_prefix, props.environment),
                string_value=cloudfront_api_url,
                description="CloudFront API URL (domain + /v1) for API access through CloudFront",
            )

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs.

        These are plain stack outputs (no ``export_name``) for console
        visibility only. Cross-stack/tooling consumers read these values from
        SSM (see ``_create_ssm_parameters``) so there is no static, prefix-less
        export name to collide across deployments.
        """
        CfnOutput(
            self,
            "UIUrl",
            value=self._distribution.url,
            description="Media Lake UI URL",
        )

        CfnOutput(
            self,
            "CloudFrontDomainName",
            value=self._distribution.domain_name,
            description="CloudFront distribution domain name",
        )

        CfnOutput(
            self,
            "CloudFrontDistributionId",
            value=self._distribution.distribution_id,
            description="CloudFront distribution ID",
        )

        CfnOutput(
            self,
            "UIBucketName",
            value=self._ui_bucket.bucket_name,
            description="UI hosting S3 bucket name",
        )

    @property
    def distribution(self) -> CloudFrontDistribution:
        """Returns the CloudFront distribution construct."""
        return self._distribution

    @property
    def ui_bucket(self) -> SecureS3Bucket:
        """Returns the UI hosting bucket construct."""
        return self._ui_bucket

    @property
    def codebuild_project(self) -> codebuild.Project:
        """Returns the CodeBuild project."""
        return self._codebuild_project

    def _plugin_publish_commands(self) -> list[str]:
        """Render the plugin's server entry with this deployment's MCP URL and publish the ZIP.

        The ZIP is content the UI serves to signed-in users from Settings → AI assistants. It
        carries no credentials: only the URL, the skills and the manifests. ``no-cache`` so a
        redeploy's new version is picked up at once; ``/downloads/*`` is invalidated above.
        """
        if not self._plugin_asset:
            return []
        src = f"$CODEBUILD_SRC_DIR_{_PLUGIN_SOURCE_ID}"
        return [
            "echo 'Publishing the Claude plugin...'",
            f"test -f {src}/media-lake/.mcp.json.tmpl",
            # The URL is a CloudFront hostname or a custom domain: no characters that
            # need escaping in a sed replacement, and the template is checked in tests.
            f'sed "s#__MCP_URL__#$MCP_URL#" {src}/media-lake/.mcp.json.tmpl > {src}/media-lake/.mcp.json',
            f"rm {src}/media-lake/.mcp.json.tmpl",
            # The ZIP holds exactly one top-level directory, the plugin itself
            # (media-lake/.claude-plugin/plugin.json). Claude Desktop's upload requires the
            # manifest at the root or inside a single top-level directory, and refuses the
            # marketplace wrapper (.claude-plugin/marketplace.json + media-lake/) that lives
            # beside it in the source. Claude Code takes the same folder: --plugin-dir.
            f"(cd {src} && rm -f /tmp/{_PLUGIN_ZIP} && zip -qr /tmp/{_PLUGIN_ZIP} media-lake)",
            f"aws s3 cp /tmp/{_PLUGIN_ZIP} s3://$DESTINATION_BUCKET/downloads/{_PLUGIN_ZIP}"
            " --content-type application/zip --cache-control 'no-cache'",
        ]

    @property
    def url(self) -> str:
        """Returns the UI URL."""
        return self._distribution.url
