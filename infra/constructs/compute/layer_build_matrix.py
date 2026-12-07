"""CDK construct for orchestrating Lambda Layer build matrix.

This module provides the LayerBuildMatrixConstruct which creates
CodeBuild projects for all Python version × architecture combinations.

"""

from dataclasses import dataclass, field

from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from repo_paths import repo_path

from .._cdk import Construct
from .layer_build_config import LayerBuildConfig
from .layer_build_project import (
    LayerBuildProjectConstruct,
    LayerBuildProjectProps,
)


@dataclass
class LayerBuildMatrixProps:
    """Properties for LayerBuildMatrixConstruct.

    Attributes:
        layer_names: List of layer names to build
        environment: Deployment environment (dev, staging, prod)
        artifact_bucket: S3 bucket for large layer artifacts
        source_asset: S3 asset containing the layer source code
        layers_source_path: Path to the layers source directory

    """

    layer_names: list[str]
    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket
    source_asset: s3_assets.Asset | None = None
    layers_source_path: str = repo_path(
        "layers"
    )  # absolute: `"layers"` silently required cwd==repo root


@dataclass
class LayerBuildMatrixOutput:
    """Output from LayerBuildMatrixConstruct.

    Attributes:
        projects: Dictionary mapping config key to CodeBuild project
        configs: Dictionary mapping config key to LayerBuildConfig

    The config key format is: {layer_name}-py{version}-{architecture}
    """

    projects: dict[str, codebuild.IProject] = field(default_factory=dict)
    configs: dict[str, LayerBuildConfig] = field(default_factory=dict)


class LayerBuildMatrixConstruct(Construct):
    """CDK construct for orchestrating Lambda Layer build matrix.

    Creates CodeBuild projects for all Python version × architecture
    combinations for each layer. This results in 4 projects per layer:
    - Python 3.12 × x86_64
    - Python 3.12 × arm64
    - Python 3.13 × x86_64
    - Python 3.13 × arm64

    Example usage:
        ```python
        matrix = LayerBuildMatrixConstruct(
            self, "LayerMatrix",
            LayerBuildMatrixProps(
                layer_names=["shared-utilities", "data-access"],
                environment="dev",
                artifact_bucket=bucket,
            ),
        )

        # Access specific project
        project = matrix.get_project("shared-utilities", "3.13", "arm64")
        ```

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LayerBuildMatrixProps,
    ) -> None:
        """Initialize LayerBuildMatrixConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._output = LayerBuildMatrixOutput()

        # Create build projects for all layer × version × architecture combinations
        self._create_build_matrix()

    def _create_build_matrix(self) -> None:
        """Create CodeBuild projects for all combinations."""
        for layer_name in self._props.layer_names:
            # Generate all 4 variants for this layer
            variants = LayerBuildConfig.generate_all_variants(
                layer_name=layer_name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
            )

            for config in variants:
                # Create unique construct ID
                construct_id = self._get_construct_id(config)
                config_key = self._get_config_key(config)

                # Create CodeBuild project for this variant
                project_construct = LayerBuildProjectConstruct(
                    self,
                    construct_id,
                    LayerBuildProjectProps(
                        config=config,
                        artifact_bucket=self._props.artifact_bucket,
                        source_asset=self._props.source_asset,
                        layers_source_path=self._props.layers_source_path,
                    ),
                )

                # Store in output
                self._output.projects[config_key] = project_construct.project
                self._output.configs[config_key] = config

    def _get_construct_id(self, config: LayerBuildConfig) -> str:
        """Generate construct ID for a configuration.

        Args:
            config: Layer build configuration

        Returns:
            Unique construct ID
        """
        py_version = config.python_version.replace(".", "")
        return f"{config.layer_name}-py{py_version}-{config.architecture}"

    def _get_config_key(self, config: LayerBuildConfig) -> str:
        """Generate config key for a configuration.

        Args:
            config: Layer build configuration

        Returns:
            Config key in format: {layer_name}-py{version}-{architecture}
        """
        py_version = config.python_version.replace(".", "")
        return f"{config.layer_name}-py{py_version}-{config.architecture}"

    @property
    def projects(self) -> dict[str, codebuild.IProject]:
        """Get all CodeBuild projects.

        Returns:
            Dictionary mapping config key to CodeBuild project
        """
        return self._output.projects

    @property
    def configs(self) -> dict[str, LayerBuildConfig]:
        """Get all layer build configurations.

        Returns:
            Dictionary mapping config key to LayerBuildConfig
        """
        return self._output.configs

    @property
    def project_count(self) -> int:
        """Get total number of CodeBuild projects.

        Returns:
            Number of projects (should be 4 × number of layers)
        """
        return len(self._output.projects)

    def get_project(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
    ) -> codebuild.IProject | None:
        """Get a specific CodeBuild project.

        Args:
            layer_name: Name of the layer
            python_version: Python version ("3.13")
            architecture: Target architecture ("x86_64" or "arm64")

        Returns:
            CodeBuild project or None if not found
        """
        py_version = python_version.replace(".", "")
        config_key = f"{layer_name}-py{py_version}-{architecture}"
        return self._output.projects.get(config_key)

    def get_config(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
    ) -> LayerBuildConfig | None:
        """Get a specific layer build configuration.

        Args:
            layer_name: Name of the layer
            python_version: Python version ("3.13")
            architecture: Target architecture ("x86_64" or "arm64")

        Returns:
            LayerBuildConfig or None if not found
        """
        py_version = python_version.replace(".", "")
        config_key = f"{layer_name}-py{py_version}-{architecture}"
        return self._output.configs.get(config_key)

    def get_projects_for_layer(self, layer_name: str) -> dict[str, codebuild.IProject]:
        """Get all CodeBuild projects for a specific layer.

        Args:
            layer_name: Name of the layer

        Returns:
            Dictionary mapping config key to CodeBuild project
        """
        return {
            key: project
            for key, project in self._output.projects.items()
            if key.startswith(f"{layer_name}-")
        }

    def get_project_names(self) -> list[str]:
        """Get all CodeBuild project names.

        Returns:
            List of project names
        """
        return [config.project_name for config in self._output.configs.values()]
