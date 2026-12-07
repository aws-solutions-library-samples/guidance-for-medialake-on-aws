"""CDK construct for the service deps layers (``LambdaLayers.SERVICE_DEPS_LAYERS``).

A service deps layer is a deps-only member of the layers workspace that a CDK-defined
Lambda attaches by name through ``LambdaLayers.SSMPaths.layer_arn`` — for example
``models-runtime`` (PyYAML + jsonschema) on ``modelctl-api`` and ``deploy_model``.

They are built exactly like the node-attachable layers (the shared ``build-layer.yml``
path, ``uv export --package <name>``) and differ only in who may attach them: no node
manifest may name one, so nothing is published to the node allowlist. Listing a name
in ``LambdaLayers.LAYER_NAMES`` alone builds nothing — this construct, and the trigger
``LayerBuildStack`` creates for each of its layers, are what build it.

Only the default variant (Python 3.13 / arm64, the ``LambdaFactory`` default and the
only one a consumer looks up) gets a placeholder; ``LayerBuildMatrixConstruct`` still
creates a project per architecture, as it does for every matrix-built layer.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import LambdaLayers
from repo_paths import repo_path

from .._cdk import Construct
from .layer_build_matrix import LayerBuildMatrixConstruct, LayerBuildMatrixProps

#: Same placeholder every other layer seeds, so ``cdk synth`` and a fresh deploy work
#: before the first build publishes the real ARN.
PLACEHOLDER_LAYER_ARN = "arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1"


@dataclass
class ServiceDepsLayersProps:
    """Properties for :class:`ServiceDepsLayersConstruct`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Resource prefix (e.g. ``ml2``).
        artifact_bucket: S3 bucket for build artifacts.
        removal_policy: Removal policy for resources.
        python_version: The consumed variant's Python version.
        architecture: The consumed variant's architecture.
        layers_source_path: Path to the layers workspace.
    """

    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    python_version: str = "3.13"
    architecture: str = "arm64"
    layers_source_path: str = repo_path("layers")


class ServiceDepsLayersConstruct(Construct):
    """Build projects and placeholder ARNs for every service deps layer."""

    def __init__(self, scope: Construct, construct_id: str, props: ServiceDepsLayersProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._layer_names = sorted(LambdaLayers.SERVICE_DEPS_LAYERS)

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
                ".venv",
            ],
        )
        self._build_matrix = LayerBuildMatrixConstruct(
            self,
            "BuildMatrix",
            props=LayerBuildMatrixProps(
                layer_names=self._layer_names,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=props.artifact_bucket,
                source_asset=self._source_asset,
                layers_source_path=props.layers_source_path,
            ),
        )

        self._placeholders: dict[str, list[ssm.StringParameter]] = {}
        for layer_name in self._layer_names:
            param = ssm.StringParameter(
                self,
                f"LayerArnParam-{layer_name.replace('-', '')}",
                parameter_name=LambdaLayers.SSMPaths.layer_arn(
                    resource_prefix=props.resource_prefix,
                    layer_name=layer_name,
                    python_version=props.python_version,
                    architecture=props.architecture,
                    environment=props.environment,
                ),
                string_value=PLACEHOLDER_LAYER_ARN,
                description=(
                    f"{layer_name} layer ARN (Python {props.python_version}, "
                    f"{props.architecture}) — {LambdaLayers.SERVICE_DEPS_LAYERS[layer_name]}"
                ),
            )
            self._placeholders[layer_name] = [param]

    @property
    def layer_names(self) -> list[str]:
        """The service deps layer names, sorted."""
        return list(self._layer_names)

    @property
    def source_asset_hash(self) -> str:
        """Changes when anything under ``layers/`` changes; re-fires the triggers."""
        return self._source_asset.asset_hash

    def placeholder_parameters_for(self, layer_name: str) -> list[ssm.StringParameter]:
        """The seeded placeholder parameters, so the trigger is ordered after them."""
        return list(self._placeholders.get(layer_name, []))

    def get_build_project(
        self, layer_name: str, python_version: str = "3.13", architecture: str = "arm64"
    ) -> codebuild.IProject | None:
        """One CodeBuild project, or ``None`` for a variant that is not built."""
        return self._build_matrix.get_project(
            layer_name=layer_name, python_version=python_version, architecture=architecture
        )
