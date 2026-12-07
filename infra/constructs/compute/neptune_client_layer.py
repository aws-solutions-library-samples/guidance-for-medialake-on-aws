"""CDK construct for Neptune Client Lambda Layer with CodeBuild.

This module provides the NeptuneClientLayerConstruct which creates:
- CodeBuild projects for building layers (Python 3.12 & 3.13, ARM64 & x86_64)
- Lambda layers published directly from CodeBuild
- SSM parameters for layer ARN references

The layer provides:
- neptune_client: SigV4-authenticated openCypher client for the Neptune graph cluster
- httpx: Async HTTP client
- aws-requests-auth: AWS SigV4 request signing

Dependencies are built using CodeBuild with Lambda compute images to ensure
binary compatibility with Lambda runtime environments.

"""

from dataclasses import dataclass
from typing import Literal

from aws_cdk import RemovalPolicy
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import LambdaLayers
from repo_paths import repo_path

from .._cdk import Construct
from .layer_build_matrix import (
    LayerBuildMatrixConstruct,
    LayerBuildMatrixProps,
)
from .layer_lookup import LayerLookupConstruct
from .layer_storage import LayerStorageConstruct, LayerStorageProps


@dataclass
class NeptuneClientLayerProps:
    """Properties for NeptuneClientLayerConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        description: Layer description.
        removal_policy: Removal policy for resources.
        artifact_bucket: Optional S3 bucket for build artifacts.
        layers_source_path: Path to the layers source directory.
    """

    environment: str
    resource_prefix: str
    description: str = "Neptune SigV4 openCypher client layer for graph query Lambdas"
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    artifact_bucket: s3.IBucket | None = None
    layers_source_path: str = repo_path(
        "layers"
    )  # absolute: `"layers"` silently required cwd==repo root


class NeptuneClientLayerConstruct(Construct):
    """CDK construct for Neptune Client Lambda Layer.

    Creates CodeBuild projects that build and publish Lambda layers
    containing the Neptune openCypher Python client with SigV4 authentication,
    openCypher query helpers, and graph algorithm helpers.

    Uses the LayerBuildMatrixConstruct for creating build projects with
    Lambda compute images for guaranteed binary compatibility.

    Supports:
    - Python 3.12 and 3.13 runtimes
    - ARM64 and x86_64 architectures
    - Direct layer publishing to Lambda

    """

    LAYER_NAME = "neptune-client"
    PYTHON_VERSIONS = LambdaLayers.PYTHON_VERSIONS
    ARCHITECTURES = LambdaLayers.ARCHITECTURES

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NeptuneClientLayerProps,
    ) -> None:
        """Initialize NeptuneClientLayerConstruct."""
        super().__init__(scope, construct_id)

        self._props = props
        self._placeholder_params: list[ssm.StringParameter] = []

        # Create or use provided storage infrastructure
        if props.artifact_bucket:
            self._artifact_bucket = props.artifact_bucket
        else:
            storage = LayerStorageConstruct(
                self,
                "Storage",
                props=LayerStorageProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    removal_policy=props.removal_policy,
                ),
            )
            self._artifact_bucket = storage.artifact_bucket

        # Bundle layer source as CDK asset for CodeBuild
        self._source_asset = s3_assets.Asset(
            self,
            "LayerSourceAsset",
            path=props.layers_source_path,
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
                ".venv",
            ],
        )

        # Create build matrix using the new construct
        self._build_matrix = LayerBuildMatrixConstruct(
            self,
            "BuildMatrix",
            props=LayerBuildMatrixProps(
                layer_names=[self.LAYER_NAME],
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._artifact_bucket,
                source_asset=self._source_asset,
                layers_source_path=props.layers_source_path,
            ),
        )

        # Create placeholder SSM parameters
        self._create_ssm_parameters()

    def _create_ssm_parameters(self) -> None:
        """Create placeholder SSM parameters for layer ARNs.

        These placeholders ensure ``cdk synth`` succeeds on fresh deployments
        before CodeBuild has built and published the actual layer. The
        CodeBuild project overwrites these with real layer ARNs after build.

        The created parameters are collected so ``LayerBuildStack`` can order
        the build trigger AFTER them — see :attr:`placeholder_parameters`.
        """
        for python_version in self.PYTHON_VERSIONS:
            py_short = python_version.replace(".", "")
            for architecture in self.ARCHITECTURES:
                arch_safe = architecture.replace("_", "")
                self._placeholder_params.append(
                    ssm.StringParameter(
                        self,
                        f"LayerArnParam-py{py_short}-{arch_safe}",
                        parameter_name=LambdaLayers.SSMPaths.layer_arn(
                            resource_prefix=self._props.resource_prefix,
                            layer_name=self.LAYER_NAME,
                            python_version=python_version,
                            architecture=architecture,
                            environment=self._props.environment,
                        ),
                        string_value="arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1",
                        description=f"Neptune Client Layer ARN (Python {python_version}, {architecture})",
                    )
                )

    @property
    def placeholder_parameters(self) -> list[ssm.StringParameter]:
        """The seeded placeholder SSM parameters.

        Exposed so the build trigger can be ordered after them. Without that
        edge CloudFormation is free to write the placeholder AFTER CodeBuild has
        published the real ARN, which strands the parameter on
        ``…:layer:pending:1`` — an ARN Lambda rejects at ``CreateFunction``.
        """
        return list(self._placeholder_params)

    @property
    def build_projects(self) -> dict[str, codebuild.IProject]:
        """Get all CodeBuild projects."""
        result: dict[str, codebuild.IProject] = {}
        for python_version in self.PYTHON_VERSIONS:
            py_short = python_version.replace(".", "")
            for architecture in self.ARCHITECTURES:
                key = f"py{py_short}-{architecture}"
                project = self._build_matrix.get_project(
                    layer_name=self.LAYER_NAME,
                    python_version=python_version,
                    architecture=architecture,
                )
                if project:
                    result[key] = project
        return result

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """Get the artifact bucket."""
        return self._artifact_bucket

    @property
    def source_asset_hash(self) -> str:
        """Get the source asset hash — changes when layer source files change."""
        return self._source_asset.asset_hash

    def get_build_project(
        self,
        python_version: str = "3.13",
        architecture: str = "arm64",
    ) -> codebuild.IProject | None:
        """Get a specific CodeBuild project."""
        return self._build_matrix.get_project(
            layer_name=self.LAYER_NAME,
            python_version=python_version,
            architecture=architecture,
        )

    @staticmethod
    def get_ssm_parameter_path(
        resource_prefix: str,
        environment: str,
        python_version: str = "3.13",
        architecture: str = "arm64",
    ) -> str:
        """Get the SSM parameter path for a layer ARN."""
        return LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=resource_prefix,
            layer_name=NeptuneClientLayerConstruct.LAYER_NAME,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
        python_version: Literal["3.13"] = "3.13",
        architecture: Literal["x86_64", "arm64"] = "arm64",
    ) -> lambda_.ILayerVersion:
        """Look up Neptune Client layer from SSM parameter."""
        return LayerLookupConstruct.from_ssm(
            scope=scope,
            construct_id=construct_id,
            layer_name=NeptuneClientLayerConstruct.LAYER_NAME,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
            resource_prefix=resource_prefix,
        )
