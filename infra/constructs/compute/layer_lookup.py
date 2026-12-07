"""CDK construct for looking up Lambda Layer ARNs from SSM.

This module provides the LayerLookupConstruct which resolves layer ARNs
from SSM Parameter Store at deployment time.

"""

from dataclasses import dataclass
from typing import Literal

from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm

from constants import LambdaLayers

from .._cdk import Construct


@dataclass
class LayerLookupProps:
    """Properties for LayerLookupConstruct.

    Attributes:
        layer_name: Name of the layer to look up (e.g., "shared-utilities")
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


class LayerLookupConstruct(Construct):
    """CDK construct for looking up Lambda Layer ARNs from SSM.

    This construct resolves layer ARNs from SSM Parameter Store at
    deployment time, allowing Lambda functions to reference layers
    built by the CodeBuild system.

    The SSM parameter path follows the pattern:
    /{prefix}/{env}/layers/{layer-name}/python{version}/{arch}/arn

    Example usage:
        ```python
        layer = LayerLookupConstruct.from_ssm(
            self, "SharedUtils",
            layer_name="shared-utilities",
            python_version="3.13",
            architecture="arm64",
            environment="dev",
        )

        lambda_fn = lambda_.Function(
            self, "MyFunction",
            layers=[layer],
            ...
        )
        ```

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LayerLookupProps,
    ) -> None:
        """Initialize LayerLookupConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties

        Raises:
            ValueError: If python_version or architecture is invalid
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._validate_props()
        self._layer_version = self._lookup_layer()

    def _validate_props(self) -> None:
        """Validate properties.

        Raises:
            ValueError: If python_version or architecture is invalid
        """
        if self._props.python_version not in LambdaLayers.PYTHON_VERSIONS:
            raise ValueError(
                f"Invalid python_version '{self._props.python_version}'. "
                f"Must be one of: {LambdaLayers.PYTHON_VERSIONS}"
            )

        if self._props.architecture not in LambdaLayers.ARCHITECTURES:
            raise ValueError(
                f"Invalid architecture '{self._props.architecture}'. "
                f"Must be one of: {LambdaLayers.ARCHITECTURES}"
            )

        if not self._props.layer_name or not self._props.layer_name.strip():
            raise ValueError("layer_name cannot be empty")

        if not self._props.environment or not self._props.environment.strip():
            raise ValueError("environment cannot be empty")

    def _lookup_layer(self) -> lambda_.ILayerVersion:
        """Look up layer ARN from SSM and create layer reference.

        Uses valueForStringParameter for deploy-time resolution,
        which means the SSM parameter must exist when the stack
        is deployed.

        Returns:
            Lambda layer version reference

        """
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self._props.resource_prefix,
            layer_name=self._props.layer_name,
            python_version=self._props.python_version,
            architecture=self._props.architecture,
            environment=self._props.environment,
        )

        # Use valueForStringParameter for deploy-time resolution
        layer_arn = ssm.StringParameter.value_for_string_parameter(self, ssm_path)

        return lambda_.LayerVersion.from_layer_version_arn(self, "Layer", layer_arn)

    @property
    def layer_version(self) -> lambda_.ILayerVersion:
        """Get the Lambda layer version.

        Returns:
            Lambda layer version that can be attached to functions
        """
        return self._layer_version

    @property
    def ssm_path(self) -> str:
        """Get the SSM parameter path used for lookup.

        Returns:
            SSM parameter path for the layer ARN
        """
        return LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self._props.resource_prefix,
            layer_name=self._props.layer_name,
            python_version=self._props.python_version,
            architecture=self._props.architecture,
            environment=self._props.environment,
        )

    @staticmethod
    def from_ssm(
        scope: Construct,
        construct_id: str,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
        resource_prefix: str,
    ) -> lambda_.ILayerVersion:
        """Static helper for quick layer lookup.

        This is a convenience method that creates a LayerLookupConstruct
        and returns just the layer version.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            layer_name: Name of the layer (e.g., "shared-utilities")
            python_version: Python version ("3.13")
            architecture: Target architecture ("x86_64" or "arm64")
            environment: Deployment environment
            resource_prefix: Resource prefix (e.g., "ml2")

        Returns:
            Lambda layer version that can be attached to functions

        Example:
            ```python
            layer = LayerLookupConstruct.from_ssm(
                self, "SharedUtils",
                layer_name="shared-utilities",
                python_version="3.13",
                architecture="arm64",
                environment="dev",
            )
            ```

        """
        construct = LayerLookupConstruct(
            scope,
            construct_id,
            LayerLookupProps(
                layer_name=layer_name,
                python_version=python_version,  # type: ignore[arg-type]
                architecture=architecture,  # type: ignore[arg-type]
                environment=environment,
                resource_prefix=resource_prefix,
            ),
        )
        return construct.layer_version

    @staticmethod
    def from_config(
        scope: Construct,
        construct_id: str,
        layer_name: str,
        environment: str,
        resource_prefix: str,
        python_version: str = "3.13",
        architecture: str = "arm64",
    ) -> lambda_.ILayerVersion:
        """Look up layer with sensible defaults.

        Convenience method that uses Python 3.13 and arm64 as defaults,
        which are the recommended settings for new Lambda functions.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            layer_name: Name of the layer
            environment: Deployment environment
            python_version: Python version (default: "3.13")
            architecture: Target architecture (default: "arm64")
            resource_prefix: Resource prefix (e.g., "ml2")

        Returns:
            Lambda layer version that can be attached to functions
        """
        return LayerLookupConstruct.from_ssm(
            scope=scope,
            construct_id=construct_id,
            layer_name=layer_name,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
            resource_prefix=resource_prefix,
        )
