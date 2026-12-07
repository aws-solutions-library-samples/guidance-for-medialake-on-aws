"""Node.js Lambda construct for Media Lake.

This module provides the NodeLambdaConstruct which creates Node.js Lambda
functions by implementing the three BaseLambdaConstruct hooks:
- _get_runtime() → Node.js 24
- _build_layers() → Powertools TypeScript managed layer (optional)
- _resolve_code() → Code.from_bucket(bucket, key) or Code.from_asset(entry)

Additionally overrides _build_environment_variables() to add:
- NODE_OPTIONS: "--enable-source-maps" for readable CloudWatch stack traces
- POWERTOOLS_LOGGER_LOG_EVENT: based on debug_mode config

VPC support is handled via the inherited ``vpc_config`` prop on BaseLambdaProps.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Aws
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3

from constants import Lambda as LambdaConstants

from .._cdk import Construct
from .base_lambda import BaseLambdaConstruct, BaseLambdaProps


@dataclass
class NodeLambdaProps(BaseLambdaProps):
    """Properties for NodeLambdaConstruct.

    Extends BaseLambdaProps with Node.js-specific fields for code packaging,
    handler defaults, and layer configuration.

    Attributes:
        handler: Node.js handler path (default: "index.handler").
        include_powertools_layer: Whether to include the Powertools TS layer.
        artifact_bucket: S3 bucket containing CodeBuild artifacts.
        artifact_key: S3 key for the Lambda ZIP artifact.
        entry: Fallback path for local dev (Code.from_asset).
    """

    handler: str = "index.handler"
    include_powertools_layer: bool = True
    artifact_bucket: s3.IBucket | None = None
    artifact_key: str = ""
    entry: str = ""  # Fallback for local dev


class NodeLambdaConstruct(BaseLambdaConstruct):
    """Node.js-specific Lambda construct implementing BaseLambdaConstruct hooks.

    Creates a Node.js Lambda function with:
    - Node.js 24 runtime
    - Powertools TypeScript managed layer (optional, AWS public layer)
    - Code packaged via Code.from_bucket(bucket, key) or Code.from_asset(entry)
    - NODE_OPTIONS: "--enable-source-maps" for readable CloudWatch traces
    - POWERTOOLS_LOGGER_LOG_EVENT based on debug_mode config
    - VPC support via inherited vpc_config prop
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NodeLambdaProps,
    ) -> None:
        """Initialize NodeLambdaConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Node.js Lambda configuration properties
        """
        super().__init__(scope, construct_id, props)

    # ------------------------------------------------------------------
    # Hook implementations
    # ------------------------------------------------------------------

    def _get_runtime(self) -> lambda_.Runtime:
        """Return the Node.js 24 runtime.

        Attempts to use NODEJS_24_X if available in the CDK version,
        otherwise falls back to a custom Runtime with the nodejs24.x name.
        If that also fails, uses the fallback runtime from constants.

        Returns:
            Node.js Lambda runtime.
        """
        return self._get_node_runtime()

    def _build_layers(self) -> list[lambda_.ILayerVersion]:
        """Return Powertools TypeScript managed layer (optional).

        Returns:
            List of base layers for Node.js Lambda functions.
        """
        layers: list[lambda_.ILayerVersion] = []

        props: NodeLambdaProps = self._props  # type: ignore[assignment]
        if props.include_powertools_layer:
            layers.append(self._get_powertools_ts_layer())

        return layers

    def _resolve_code(self) -> lambda_.Code:
        """Return Code.from_bucket or Code.from_asset fallback.

        Returns:
            Lambda code source.

        Raises:
            ValueError: If neither artifact_bucket+artifact_key nor entry is provided.
        """
        props: NodeLambdaProps = self._props  # type: ignore[assignment]

        # S3 artifact from CodeBuild takes precedence
        if props.artifact_bucket is not None and props.artifact_key:
            return lambda_.Code.from_bucket(props.artifact_bucket, props.artifact_key)

        # Fall back to Code.from_asset(entry) for local dev
        if props.entry:
            return lambda_.Code.from_asset(props.entry)

        raise ValueError(
            "NodeLambdaConstruct requires either 'artifact_bucket' + 'artifact_key' "
            "or 'entry' in props. Set artifact_bucket and artifact_key for CodeBuild "
            "artifacts, or provide an entry path for local development."
        )

    def _build_environment_variables(self) -> dict[str, str]:
        """Extend base env vars with Node.js-specific settings.

        Adds:
        - NODE_OPTIONS: "--enable-source-maps" for readable CloudWatch stack traces
        - POWERTOOLS_LOGGER_LOG_EVENT: "true"/"false" based on debug_mode

        Returns:
            Dict containing all base env vars plus Node.js-specific vars.
        """
        env_vars = super()._build_environment_variables()
        env_vars["NODE_OPTIONS"] = "--enable-source-maps"
        env_vars["POWERTOOLS_LOGGER_LOG_EVENT"] = str(self._props.debug_mode).lower()
        return env_vars

    # ------------------------------------------------------------------
    # Node.js-specific helper methods
    # ------------------------------------------------------------------

    @staticmethod
    def _get_node_runtime() -> lambda_.Runtime:
        """Get the Node.js runtime with fallback.

        Attempts NODEJS_24_X first. If the CDK version doesn't have it,
        creates a custom Runtime. Falls back to NODE_RUNTIME_FALLBACK
        (nodejs24.x) as last resort.

        Returns:
            Node.js Lambda runtime.
        """
        # Try the CDK-native NODEJS_24_X constant
        runtime_24 = getattr(lambda_.Runtime, "NODEJS_24_X", None)
        if runtime_24 is not None:
            return runtime_24

        # CDK doesn't have NODEJS_24_X yet — create a custom runtime
        try:
            return lambda_.Runtime("nodejs24.x")
        except Exception:
            # Ultimate fallback via constants (nodejs24.x)
            return lambda_.Runtime(LambdaConstants.NODE_RUNTIME_FALLBACK)

    def _get_powertools_ts_layer(self) -> lambda_.ILayerVersion:
        """Get the AWS Powertools TypeScript managed layer.

        Constructs the layer ARN using the account ID and version from
        constants.py, matching the current region and architecture.

        Returns:
            Reference to the Powertools TypeScript managed layer.
        """
        architecture = self._props.architecture
        layer_arn = LambdaConstants.powertools_ts_layer_arn(
            region=Aws.REGION,
            architecture=architecture,
        )
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsTSLayer",
            layer_arn,
        )
