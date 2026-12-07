"""Configuration data class for Lambda Layer builds.

This module provides the LayerBuildConfig dataclass which encapsulates
all configuration needed for a single layer build variant.

"""

from dataclasses import dataclass
from typing import Literal

from constants import LambdaLayers


@dataclass(frozen=True)
class LayerBuildConfig:
    """Configuration for a Lambda Layer build variant.

    This immutable dataclass holds all configuration needed to build
    a single layer variant (specific Python version + architecture).

    Attributes:
        layer_name: Name of the layer (e.g., "shared-utilities")
        python_version: Python version ("3.13")
        architecture: Target architecture ("x86_64" or "arm64")
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")

    """

    layer_name: str
    python_version: Literal["3.13"]
    architecture: Literal["x86_64", "arm64"]
    environment: str
    resource_prefix: str

    def __post_init__(self) -> None:
        """Validate configuration after initialization."""
        # Validate python_version
        if self.python_version not in LambdaLayers.PYTHON_VERSIONS:
            raise ValueError(
                f"Invalid python_version '{self.python_version}'. "
                f"Must be one of: {LambdaLayers.PYTHON_VERSIONS}"
            )

        # Validate architecture
        if self.architecture not in LambdaLayers.ARCHITECTURES:
            raise ValueError(
                f"Invalid architecture '{self.architecture}'. "
                f"Must be one of: {LambdaLayers.ARCHITECTURES}"
            )

        # Validate layer_name is not empty
        if not self.layer_name or not self.layer_name.strip():
            raise ValueError("layer_name cannot be empty")

        # Validate environment is not empty
        if not self.environment or not self.environment.strip():
            raise ValueError("environment cannot be empty")

    @property
    def project_name(self) -> str:
        """Generate CodeBuild project name.

        Format: {resource_prefix}-{env}-layer-{layer_name}-py{version}-{arch}

        Returns:
            Unique CodeBuild project name for this build variant
        """
        py_version = self.python_version.replace(".", "")
        return f"{self.resource_prefix}-{self.environment}-layer-{self.layer_name}-py{py_version}-{self.architecture}"

    @property
    def latest_s3_key(self) -> str | None:
        """Key this build copies its ZIP to for satellite regions, or None.

        Only the satellite variant of a satellite-synced layer has one (see
        ``LambdaLayers.SATELLITE_SYNCED_LAYERS``).
        """
        if self.layer_name not in LambdaLayers.SATELLITE_SYNCED_LAYERS:
            return None
        if (self.python_version, self.architecture) != LambdaLayers.SATELLITE_LAYER_VARIANT:
            return None
        return LambdaLayers.latest_s3_key(self.layer_name)

    @property
    def ssm_path_prefix(self) -> str:
        """Generate SSM parameter path prefix.

        Format: /{resource_prefix}/{env}/layers/{layer}/python{version}/{arch}

        Returns:
            SSM parameter path prefix for this layer variant
        """
        return LambdaLayers.SSMPaths.ssm_path_prefix(
            resource_prefix=self.resource_prefix,
            layer_name=self.layer_name,
            python_version=self.python_version,
            architecture=self.architecture,
            environment=self.environment,
        )

    @property
    def lambda_runtime(self) -> str:
        """Get Lambda runtime identifier.

        Returns:
            Lambda runtime string (e.g., "python3.13")
        """
        return f"python{self.python_version}"

    @property
    def site_packages_path(self) -> str:
        """Get site-packages path for layer ZIP structure.

        Lambda layers must have packages at:
        python/lib/python{version}/site-packages/

        Returns:
            Relative path for site-packages in layer ZIP

        """
        return f"python/lib/python{self.python_version}/site-packages"

    @property
    def codebuild_image(self) -> str:
        """Get CodeBuild Lambda compute image identifier.

        Returns:
            CodeBuild image ID for this Python version and architecture
        """
        return LambdaLayers.CodeBuildImages.get_image(
            python_version=self.python_version,
            architecture=self.architecture,
        )

    @property
    def layer_full_name(self) -> str:
        """Get full Lambda layer name for publishing.

        Format: {resource_prefix}-{env}-layer-{layer_name}-py{version}-{arch}

        Returns:
            Full layer name for Lambda publish-layer-version
        """
        py_version = self.python_version.replace(".", "")
        return f"{self.resource_prefix}-{self.environment}-layer-{self.layer_name}-py{py_version}-{self.architecture}"

    @property
    def ssm_arn_path(self) -> str:
        """Get SSM parameter path for layer ARN.

        Returns:
            Full SSM path for storing the layer ARN
        """
        return LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self.resource_prefix,
            layer_name=self.layer_name,
            python_version=self.python_version,
            architecture=self.architecture,
            environment=self.environment,
        )

    @property
    def ssm_version_path(self) -> str:
        """Get SSM parameter path for layer version.

        Returns:
            Full SSM path for storing the layer version number
        """
        return LambdaLayers.SSMPaths.layer_version(
            resource_prefix=self.resource_prefix,
            layer_name=self.layer_name,
            python_version=self.python_version,
            architecture=self.architecture,
            environment=self.environment,
        )

    @property
    def ssm_built_at_path(self) -> str:
        """Get SSM parameter path for build timestamp.

        Returns:
            Full SSM path for storing the build timestamp
        """
        return LambdaLayers.SSMPaths.layer_built_at(
            resource_prefix=self.resource_prefix,
            layer_name=self.layer_name,
            python_version=self.python_version,
            architecture=self.architecture,
            environment=self.environment,
        )

    @staticmethod
    def generate_all_variants(
        layer_name: str,
        environment: str,
        resource_prefix: str,
    ) -> list["LayerBuildConfig"]:
        """Generate all build variants for a layer.

        Creates configurations for all Python version × architecture
        combinations (4 variants total).

        Args:
            layer_name: Name of the layer
            environment: Deployment environment
            resource_prefix: Resource prefix (e.g., "ml2")

        Returns:
            List of 4 LayerBuildConfig instances

        """
        variants = []
        for python_version in LambdaLayers.PYTHON_VERSIONS:
            for architecture in LambdaLayers.ARCHITECTURES:
                variants.append(
                    LayerBuildConfig(
                        layer_name=layer_name,
                        python_version=python_version,  # type: ignore[arg-type]
                        architecture=architecture,  # type: ignore[arg-type]
                        environment=environment,
                        resource_prefix=resource_prefix,
                    )
                )
        return variants
