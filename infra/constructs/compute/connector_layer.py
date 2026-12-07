"""CDK construct for building the consolidated Connector Lambda Layer.

Builds native binaries (ffprobe, libmagic, pymediainfo, pikepdf) via
CodeBuild using the build-native-layer.yml buildspec. The build runs
on Amazon Linux 2023 (standard compute) to get correct shared libraries.

After building, CodeBuild publishes the layer via publish-layer-version
and writes the ARN to SSM, overwriting the placeholder seeded by
ConnectorServiceStack.

"""

from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import CodeBuild, ConnectorService, ResourceNames

from .._cdk import Construct


@dataclass
class ConnectorLayerProps:
    """Properties for ConnectorLayerConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        artifact_bucket: S3 bucket for large layer artifacts (>50MB)
        architecture: Target architecture (default: arm64)
        python_version: Python version (default: 3.13)
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket | None = None
    architecture: str = "arm64"
    python_version: str = "3.13"
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ConnectorLayerConstruct(Construct):
    """Builds the consolidated connector Lambda layer via CodeBuild.

    The layer contains native binaries and Python packages needed by
    the connector classification engine:
    - ffprobe (media container/codec detection)
    - libmagic + python-magic (MIME detection)
    - pymediainfo + libmediainfo (rich media metadata)
    - pikepdf + qpdf (PDF metadata and page count)

    Uses Amazon Linux 2023 standard compute (not Lambda compute)
    because the build requires yum/dnf package installation.
    """

    LAYER_NAME = "connector"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorLayerProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        # Resolve source path. The shared layers live at the repository root
        # (<repo>/layers), not under infra/. Anchor on this file's location so the
        # asset resolves regardless of the synth process cwd (cdk runs from the
        # repo root via cdk.json; pytest runs from infra/). This file lives at
        # infra/constructs/compute/connector_layer.py, so parents[3] is the repo root.
        source_path = str(Path(__file__).resolve().parents[3] / "layers")

        # Layer naming
        arch_short = props.architecture.replace("_", "")
        self._layer_full_name = (
            f"{props.resource_prefix}-{props.environment}-layer-{self.LAYER_NAME}"
            f"-py{props.python_version.replace('.', '')}-{arch_short}"
        )

        # SSM path for the connector layer ARN — matches what
        # ConnectorServiceStack._resolve_connector_layers() reads
        self._ssm_path = ConnectorService.SSMPaths.connector_layer_arn(
            props.resource_prefix, props.environment
        )

        # Bundle the layers source directory as a CDK asset for CodeBuild
        self._source_asset = s3_assets.Asset(
            self,
            "LayerSource",
            path=source_path,
            exclude=[
                "__pycache__",
                "*.pyc",
                ".pytest_cache",
                ".hypothesis",
                ".ruff_cache",
                ".mypy_cache",
                "*.egg-info",
                ".git",
                # Local test/dev virtualenvs (layers/.venv alone is 100s of
                # MB — staging it once filled the disk and, at deploy time,
                # would blow the Lambda-layer size budget).
                ".venv",
                ".venv/**",
                "**/.venv",
                "**/.venv/**",
                "node_modules",
                "**/node_modules/**",
            ],
        )

        # Resolve artifact bucket
        if props.artifact_bucket:
            self._artifact_bucket = props.artifact_bucket
        else:
            bucket_name = ResourceNames.bucket_name(
                "layer-artifacts",
                props.environment,
                props.resource_prefix,
                account_id=cdk.Stack.of(self).account,
                region=cdk.Stack.of(self).region,
            )
            self._artifact_bucket = s3.Bucket.from_bucket_name(self, "ArtifactBucket", bucket_name)

        # Create CodeBuild project
        self._project = self._create_build_project()

        # Grant permissions
        self._grant_permissions(stack)

    def _create_build_project(self) -> codebuild.Project:
        """Create CodeBuild project for native layer build.

        Uses standard Amazon Linux 2023 ARM64 image (not Lambda compute)
        because the build needs yum/dnf for native package installation.
        """
        # Use the build-native-layer.yml buildspec from the source bundle
        # (CodeBuild reads it from the source, not as a separate asset)
        build_spec = codebuild.BuildSpec.from_source_filename("buildspecs/build-native-layer.yml")

        # Amazon Linux 2023 ARM64 standard image
        if self._props.architecture == "arm64":
            build_image = codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0
        else:
            build_image = codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5

        project = codebuild.Project(
            self,
            "Project",
            project_name=(
                f"{self._props.resource_prefix}-{self._props.environment}-connector-layer"
            ),
            description="Build consolidated connector layer (ffprobe, libmagic, pymediainfo, pikepdf)",
            environment=codebuild.BuildEnvironment(
                build_image=build_image,
                compute_type=codebuild.ComputeType.SMALL,
            ),
            build_spec=build_spec,
            source=codebuild.Source.s3(
                bucket=self._source_asset.bucket,
                path=self._source_asset.s3_object_key,
            ),
            environment_variables={
                "LAYER_NAME": codebuild.BuildEnvironmentVariable(
                    value=self.LAYER_NAME,
                ),
                "ARCHITECTURE": codebuild.BuildEnvironmentVariable(
                    value=self._props.architecture,
                ),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(
                    value=self._props.environment,
                ),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._artifact_bucket.bucket_name,
                ),
                "PYTHON_VERSION": codebuild.BuildEnvironmentVariable(
                    value=self._props.python_version,
                ),
                "SSM_PATH_PREFIX": codebuild.BuildEnvironmentVariable(
                    # The buildspec appends /arn, /version, /built-at
                    value=f"/{self._props.resource_prefix}/{self._props.environment}/connectors/connector-layer",
                ),
                "LAYER_FULL_NAME": codebuild.BuildEnvironmentVariable(
                    value=self._layer_full_name,
                ),
                # Runs alongside ~30 parallel layer builds that all write SSM
                # at the same time — retry throttled AWS CLI calls with
                # adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
        )

        return project

    def _grant_permissions(self, stack: Stack) -> None:
        """Grant CodeBuild permissions for layer publishing and SSM writes."""
        # S3 read/write for large layer artifacts
        self._artifact_bucket.grant_read_write(self._project)

        # S3 read for source asset
        self._source_asset.grant_read(self._project)

        # Lambda layer publish
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:PublishLayerVersion", "lambda:GetLayerVersion"],
                resources=[f"arn:aws:lambda:{stack.region}:{stack.account}:layer:*"],
            )
        )

        # SSM parameter write — scoped to connector layer paths
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:PutParameter", "ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter/{self._props.resource_prefix}*/connectors/connector-layer*",
                ],
            )
        )

    @property
    def project(self) -> codebuild.IProject:
        """Get the CodeBuild project."""
        return self._project

    @property
    def project_name(self) -> str:
        """Get the CodeBuild project name."""
        return self._project.project_name

    @property
    def source_asset_hash(self) -> str:
        """Get the source asset hash for change detection."""
        return self._source_asset.asset_hash
