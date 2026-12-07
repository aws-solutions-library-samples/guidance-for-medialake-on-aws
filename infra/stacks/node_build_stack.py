"""Node.js Lambda Build Stack for Media Lake.

Creates CodeBuild infrastructure for building all Node.js Lambda packages:
- Single CodeBuild project that builds all functions via a CDK-generated manifest
- S3 source asset upload of the entire backend/src/ directory
- Custom resource Lambda that triggers CodeBuild and polls for completion
- SSM parameter for artifact bucket name
- Hash-based change detection via CDK S3 asset fingerprint

"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import CloudWatch, CodeBuild, NodeLambdaBuild, ResourceNames
from constructs._cdk import Construct
from constructs.compute.node_artifact_digest import node_service_source_digest
from constructs.edge.codebuild_trigger import CodeBuildTriggerConstruct, CodeBuildTriggerProps


@dataclass
class NodeLambdaBuildDef:
    """Definition of a single Node.js Lambda function to be built.

    Attributes:
        service_name: Service name (e.g., "models")
        function_name: Function name (e.g., "models-api")
        source_path: Path to service source (e.g., "backend/src/models")
        entry_point: Entry point relative to service (e.g., "api/index")

    """

    service_name: str
    function_name: str
    source_path: str
    entry_point: str


@dataclass
class NodeBuildStackProps:
    """Properties for NodeBuildStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        artifact_bucket: Existing infrastructure S3 bucket for artifacts
        removal_policy: Removal policy for resources (default: DESTROY)
        trigger_builds: Whether to trigger CodeBuild during deployment (default: True)
        lambda_builds: List of Node.js Lambda build definitions
        log_retention: CloudWatch log retention period (default: from CloudWatch)

    """

    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    trigger_builds: bool = True
    lambda_builds: list[NodeLambdaBuildDef] = field(default_factory=list)
    log_retention: logs.RetentionDays | None = None


class NodeBuildStack(Stack):
    """CDK Stack for Node.js Lambda build infrastructure.

    Creates a single CodeBuild project that builds ALL Node.js Lambda functions
    via a CDK-generated manifest. Follows the proven CodeBuild-on-deploy pattern
    established by ConnectorBuildStack.

    Flow:
    1. CDK generates node-build-manifest.json from registered NodeLambdaBuildDef entries
    2. Entire backend/src/ directory is uploaded as S3 source asset
    3. Custom resource triggers CodeBuild during deployment
    4. CodeBuild iterates over manifest: typecheck, test, bundle, upload ZIP, write SSM
    5. Service stacks reference artifacts via SSM parameters

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NodeBuildStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("NodeBuildStackProps is required")
        self._props = props

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Store reference to the existing infrastructure bucket
        self._artifact_bucket = props.artifact_bucket or self._create_artifact_bucket()

        # Generate build manifest from registered lambda builds
        self._manifest = self._generate_build_manifest()

        # Create S3 source asset (backend/src/ + manifest)
        self._source_asset: s3_assets.Asset | None = None
        if props.trigger_builds:
            self._source_asset = self._create_source_asset()

        # Create CodeBuild project
        self._project = self._create_codebuild_project()

        # Trigger build via custom resource
        self._build_trigger: CodeBuildTriggerConstruct | None = None
        if props.trigger_builds and self._source_asset:
            self._trigger_build()

        # Store artifact bucket name in SSM + seed placeholder artifacts
        self._create_ssm_parameters()
        self._seed_placeholder_artifacts()

        # Create outputs
        self._create_outputs()

    def _create_artifact_bucket(self) -> s3.Bucket:
        """Create an S3 bucket for Node.js Lambda build artifacts.

        Only called when no external artifact_bucket is provided in props.
        """
        props = self._props
        stack = Stack.of(self)
        return s3.Bucket(
            self,
            "NodeLambdaArtifacts",
            bucket_name=ResourceNames.bucket_name(
                "node-lambda-artifacts",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
        )

    def _generate_build_manifest(self) -> dict:
        """Generate node-build-manifest.json from registered NodeLambdaBuildDef entries.


        Returns:
            Manifest dict with functions array.
        """
        functions = []
        for build_def in self._props.lambda_builds:
            functions.append(
                {
                    "service": build_def.service_name,
                    "name": build_def.function_name,
                    "sourcePath": build_def.source_path,
                    "entry": build_def.entry_point,
                    "handler": "index.handler",
                }
            )
        return {"functions": functions}

    def source_digests(self) -> dict[str, str]:
        """``{"<service>/<function>": digest}`` for every registered function."""
        return {
            f"{b.service_name}/{b.function_name}": node_service_source_digest(b.source_path)
            for b in self._props.lambda_builds
        }

    def _create_source_asset(self) -> s3_assets.Asset:
        """Upload backend/src/ directory as S3 source asset including manifest.

        Writes the generated manifest to a temp file inside backend/src/,
        then uploads the entire directory as a CDK S3 asset. The asset hash
        provides hash-based change detection.

        """
        backend_src_path = Path(__file__).parent.parent.parent / "backend" / "src"

        # Write manifest to the source directory so it's included in the asset
        manifest_path = backend_src_path / "node-build-manifest.json"
        manifest_path.write_text(json.dumps(self._manifest, indent=2))

        return s3_assets.Asset(
            self,
            "NodeLambdaSource",
            path=str(backend_src_path),
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/node_modules",
                "**/.pytest_cache",
                "**/dist",
                "**/.turbo",
            ],
        )

    def _create_codebuild_project(self) -> codebuild.Project:
        """Create single CodeBuild project for all Node.js Lambda builds.

        Uses ARM64 architecture, BUILD_GENERAL1_MEDIUM compute, Node.js 24 image,
        and the buildspec at layers/build_config/buildspec-node-lambda.yml.

        """
        props = self._props

        project_name = ResourceNames.codebuild_project_name(
            "node-lambdas",
            props.environment,
            props.resource_prefix,
        )

        # Use the buildspec from layers/build_config/
        buildspec_path = (
            Path(__file__).parent.parent.parent
            / "layers"
            / "build_config"
            / "buildspec-node-lambda.yml"
        )
        build_spec = codebuild.BuildSpec.from_asset(str(buildspec_path))

        # Configure source from S3 asset if available
        source = None
        if self._source_asset:
            source = codebuild.Source.s3(
                bucket=self._source_asset.bucket,
                path=self._source_asset.s3_object_key,
            )

        project = codebuild.Project(
            self,
            "NodeLambdaBuildProject",
            project_name=project_name,
            description="Builds all Node.js Lambda functions from CDK-generated manifest",
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
                compute_type=codebuild.ComputeType.MEDIUM,
            ),
            build_spec=build_spec,
            timeout=Duration.minutes(NodeLambdaBuild.BUILD_TIMEOUT_MINUTES),
            environment_variables={
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._artifact_bucket.bucket_name,
                ),
                "SSM_PREFIX": codebuild.BuildEnvironmentVariable(
                    value=f"/{props.resource_prefix}/{props.environment}",
                ),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(
                    value=props.environment,
                ),
                # Runs alongside ~30 parallel deploy-time builds that all
                # write SSM at the same time — retry throttled AWS CLI calls
                # with adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            source=source,
            # Cache the pnpm content-addressable store across builds so repeated
            # `pnpm install` runs skip re-downloading packages. Only effective in
            # tandem with the `cache:` section in buildspec-node-lambda.yml.
            cache=codebuild.Cache.bucket(
                self._artifact_bucket,
                prefix=f"codebuild-cache/node-lambdas-{props.environment}",
            ),
        )

        # Grant permissions
        self._grant_codebuild_permissions(project)

        return project

    def _grant_codebuild_permissions(self, project: codebuild.Project) -> None:
        """Grant least-privilege permissions to the CodeBuild project."""
        # S3: read/write to node-lambdas/ prefix in the artifact bucket
        self._artifact_bucket.grant_read_write(project)

        # Grant read access to source asset
        if self._source_asset:
            self._source_asset.grant_read(project)

        # SSM: write parameters under the node-lambdas/ path
        project.add_to_role_policy(
            iam.PolicyStatement(
                sid="SSMNodeLambdaParameters",
                actions=[
                    "ssm:PutParameter",
                    "ssm:GetParameter",
                ],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{self._props.resource_prefix}/{self._props.environment}/node-lambdas/*",
                ],
            )
        )

    def _trigger_build(self) -> None:
        """Run the CodeBuild project on deploy through the stack's shared trigger.

        Synchronous: the project's own timeout is
        ``NodeLambdaBuild.BUILD_TIMEOUT_MINUTES`` (15), inside the waiter's ceiling.
        The source hash also carries the manifest's function count, so adding or
        removing a function rebuilds even when no source file changed.

        """
        props = self._props
        source_hash = self._source_asset.asset_hash if self._source_asset else "no-source"
        self._build_trigger = CodeBuildTriggerConstruct(
            self,
            "NodeBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._project.project_name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                timeout_minutes=NodeLambdaBuild.BUILD_TIMEOUT_MINUTES,
                log_retention=self._log_retention,
                source_hash=f"{source_hash}-{len(props.lambda_builds)}",
                # Each function's source digest, written to SSM once it is built; the
                # service stack refuses an artifact whose digest differs from its own
                # synth (node_artifact_digest). Passed to the build rather than written
                # into node-build-manifest.json, which is tracked in git.
                environment_variables={"SOURCE_DIGESTS": json.dumps(self.source_digests())},
            ),
        )

    def _create_ssm_parameters(self) -> None:
        """Store artifact bucket name and seed placeholder artifact keys in SSM.

        Placeholder s3-key parameters are created for every registered Lambda build
        so that dependent stacks (e.g. ModelsServiceStack) can resolve them during
        the same ``cdk deploy --all``. CodeBuild overwrites them with real values
        when the build completes.

        """
        ssm.StringParameter(
            self,
            "ArtifactBucketNameParam",
            parameter_name=NodeLambdaBuild.SSMPaths.bucket_name(
                self._props.resource_prefix,
                self._props.environment,
            ),
            string_value=self._artifact_bucket.bucket_name,
            description="S3 bucket name for Node.js Lambda build artifacts",
        )

        # Seed placeholder artifact S3 key parameters for each registered Lambda.
        # CodeBuild overwrites these with real artifact paths on successful build.
        for build_def in self._props.lambda_builds:
            param_name = NodeLambdaBuild.SSMPaths.artifact_s3_key(
                self._props.resource_prefix,
                self._props.environment,
                build_def.service_name,
                build_def.function_name,
            )
            ssm.StringParameter(
                self,
                f"ArtifactKey-{build_def.service_name}-{build_def.function_name}",
                parameter_name=param_name,
                string_value=self._placeholder_s3_key(
                    build_def.service_name, build_def.function_name
                ),
                description=f"S3 key for {build_def.service_name}/{build_def.function_name} artifact (seeded by CDK, updated by CodeBuild)",
            )
            # Seeded so a service stack's freshness Rule fails with its own message
            # ("built from different source") rather than an unresolvable parameter.
            ssm.StringParameter(
                self,
                f"SourceDigest-{build_def.service_name}-{build_def.function_name}",
                parameter_name=NodeLambdaBuild.SSMPaths.source_digest(
                    self._props.resource_prefix,
                    self._props.environment,
                    build_def.service_name,
                    build_def.function_name,
                ),
                string_value="not-built",
                description=(
                    f"Source digest of {build_def.service_name}/{build_def.function_name}'s "
                    "current artifact (seeded by CDK, updated by CodeBuild)"
                ),
            )

    @staticmethod
    def _placeholder_s3_key(service_name: str, function_name: str) -> str:
        """Build the S3 key for a placeholder artifact."""
        return f"node-lambdas/{service_name}/{function_name}/placeholder.zip"

    def _seed_placeholder_artifacts(self) -> None:
        """Upload a minimal placeholder ZIP to S3 for each registered Lambda.

        Lambda's Code.from_bucket() validates the S3 key exists at creation time.
        Creates a single placeholder ZIP as a CDK S3 asset, then uses AwsCustomResource
        to copy it to each Lambda's expected S3 key path.
        """
        # Create a single placeholder Lambda ZIP as a CDK asset
        placeholder_path = str(Path(__file__).parent.parent / "assets" / "node-placeholder")
        placeholder_asset = s3_assets.Asset(
            self,
            "PlaceholderAsset",
            path=placeholder_path,
        )

        for build_def in self._props.lambda_builds:
            dest_key = self._placeholder_s3_key(build_def.service_name, build_def.function_name)
            cr.AwsCustomResource(
                self,
                f"SeedArtifact-{build_def.service_name}-{build_def.function_name}",
                on_create=cr.AwsSdkCall(
                    service="S3",
                    action="copyObject",
                    parameters={
                        "Bucket": self._artifact_bucket.bucket_name,
                        "Key": dest_key,
                        "CopySource": f"{placeholder_asset.s3_bucket_name}/{placeholder_asset.s3_object_key}",
                    },
                    physical_resource_id=cr.PhysicalResourceId.of(dest_key),
                ),
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["s3:GetObject"],
                            resources=[
                                f"arn:aws:s3:::{placeholder_asset.s3_bucket_name}/{placeholder_asset.s3_object_key}"
                            ],
                        ),
                        iam.PolicyStatement(
                            actions=["s3:PutObject"],
                            resources=[f"{self._artifact_bucket.bucket_arn}/{dest_key}"],
                        ),
                    ]
                ),
            )

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs for cross-stack visibility."""
        CfnOutput(
            self,
            "ArtifactBucketName",
            value=self._artifact_bucket.bucket_name,
            description="Node.js Lambda artifact bucket name",
        )

        CfnOutput(
            self,
            "CodeBuildProjectName",
            value=self._project.project_name,
            description="CodeBuild project for Node.js Lambda builds",
        )

        if self._source_asset:
            CfnOutput(
                self,
                "SourceAssetHash",
                value=self._source_asset.asset_hash,
                description="Hash of the Node.js Lambda source asset",
            )

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """Get the artifact bucket."""
        return self._artifact_bucket

    @property
    def project_name(self) -> str:
        """Get the CodeBuild project name."""
        return self._project.project_name

    @property
    def source_asset_hash(self) -> str | None:
        """Get the source asset hash for change detection."""
        return self._source_asset.asset_hash if self._source_asset else None
