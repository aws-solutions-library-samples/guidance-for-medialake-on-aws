"""Python Lambda construct for Media Lake.

This module provides the PythonLambdaConstruct which creates Python Lambda
functions by implementing the three BaseLambdaConstruct hooks:
- _get_runtime() → Python 3.13
- _build_layers() → Powertools Python managed layer + optional shared-utilities layer
- _resolve_code() → Code.from_asset(entry) or explicit code override

VPC support is handled via the inherited ``vpc_config`` prop on BaseLambdaProps.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import AssetHashType, Aws, CfnParameter, CfnRule, CfnRuleAssertion, Fn, Stack
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm

from constants import Lambda as LambdaConstants
from constants import LambdaLayers

from .._cdk import Construct
from .base_lambda import BaseLambdaConstruct, BaseLambdaProps
from .domain_layer_digest import ALLOW_STALE_CONTEXT_KEY, domain_layer_source_digest


@dataclass
class PythonLambdaProps(BaseLambdaProps):
    """Properties for PythonLambdaConstruct.

    Extends BaseLambdaProps with Python-specific fields for code packaging,
    handler defaults, and layer configuration.

    Attributes:
        entry: Path to Lambda source directory (for Code.from_asset).
        handler: Python handler path (default: "handler.handler").
        include_shared_utilities_layer: Whether to include the shared-utils layer.
        code: Explicit code override (takes precedence over entry).
        exclude: Files to exclude from the asset bundle.
    """

    entry: str = ""
    handler: str = "handler.handler"
    include_shared_utilities_layer: bool = True
    code: lambda_.Code | None = None
    exclude: list[str] = field(default_factory=list)


class PythonLambdaConstruct(BaseLambdaConstruct):
    """Python-specific Lambda construct implementing BaseLambdaConstruct hooks.

    Creates a Python Lambda function with:
    - Python 3.13 runtime (from constants)
    - Powertools Python managed layer (AWS public layer)
    - Optional shared-utilities layer (SSM lookup)
    - Code packaged via Code.from_asset(entry) or explicit code override
    - VPC support via inherited vpc_config prop

    This construct produces IDENTICAL CloudFormation output to the old
    BaseLambdaConstruct for existing Python Lambda configurations.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PythonLambdaProps,
    ) -> None:
        """Initialize PythonLambdaConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Python Lambda configuration properties
        """
        super().__init__(scope, construct_id, props)

    # ------------------------------------------------------------------
    # Hook implementations
    # ------------------------------------------------------------------

    def _get_runtime(self) -> lambda_.Runtime:
        """Return Python 3.13 runtime.

        Returns:
            lambda_.Runtime.PYTHON_3_13
        """
        return self._get_python_runtime()

    def _build_layers(self) -> list[lambda_.ILayerVersion]:
        """Return Powertools Python managed layer + optional shared-utilities layer.

        Returns:
            List of base layers for Python Lambda functions.
        """
        layers: list[lambda_.ILayerVersion] = []

        # Always attach Powertools Python managed layer
        layers.append(self._get_powertools_layer())

        # Optionally attach shared-utilities layer (SSM lookup)
        props: PythonLambdaProps = self._props  # type: ignore[assignment]
        if props.include_shared_utilities_layer:
            layers.append(self._get_shared_utilities_layer())

        return layers

    def _resolve_code(self) -> lambda_.Code:
        """Return Code.from_asset(entry) or explicit code override.

        Returns:
            Lambda code source.

        Raises:
            ValueError: If neither entry nor code is provided.
        """
        props: PythonLambdaProps = self._props  # type: ignore[assignment]

        # Explicit code override takes precedence
        if props.code is not None:
            return props.code

        # Fall back to Code.from_asset(entry)
        if props.entry:
            # Local dev/test residue must never ship in a Lambda asset. The
            # custom authorizer is its own uv package, so running its suite
            # grows a .venv IN the entry dir — which once ballooned the asset
            # past Lambda's 250MB unzipped limit and failed the deploy.
            exclude = [
                ".venv",
                ".venv/**",
                "**/__pycache__/**",
                ".pytest_cache/**",
                "htmlcov/**",
                "uv.lock",
                *(props.exclude or []),
            ]
            return lambda_.Code.from_asset(
                props.entry,
                exclude=exclude,
                # Hash the SOURCE, not the produced zip.
                #
                # The default (AssetHashType.OUTPUT) fingerprints the zip bytes,
                # which vary with file mtimes and entry ordering — so a rebuild that
                # changes nothing about the code can still produce a new hash. For a
                # function with provisioned concurrency that is a hard deploy
                # failure, not a cosmetic churn: CDK derives the
                # ``AWS::Lambda::Version`` logical id from that hash and asks
                # CloudFormation to create a new Version, while Lambda hashes the
                # EXTRACTED code, sees no change, and rejects the publish:
                #
                #   "A version for this Lambda function exists ( N ). Modify the
                #    function to create a new version."
                #
                # The stack then rolls back, taking every unrelated resource in the
                # same deploy with it. That deadlocked <prefix>-dev-ApiStack on the shared
                # custom authorizer: its $LATEST and :13 had identical CodeSha256,
                # identical layers and identical env vars, while the asset zip hashes
                # differed — so no deploy of that stack could succeed until the code
                # itself changed.
                #
                # SOURCE hashing makes the fingerprint track the files, so a no-op
                # rebuild is a no-op and a real edit is a real change.
                asset_hash_type=AssetHashType.SOURCE,
            )

        raise ValueError(
            "PythonLambdaConstruct requires either 'entry' or 'code' in props. "
            "Set entry to the Lambda source directory path, or provide an explicit "
            "Code object via the code prop."
        )

    # ------------------------------------------------------------------
    # Python-specific helper methods
    # ------------------------------------------------------------------

    @staticmethod
    def _get_python_runtime() -> lambda_.Runtime:
        """Get the Python runtime from constants.

        Uses PYTHON_3_13 with a fallback pattern matching the constant
        defined in constants.py (Lambda.PYTHON_RUNTIME = "python3.13").

        Returns:
            Python 3.13 Lambda runtime.
        """
        return lambda_.Runtime.PYTHON_3_13

    def _get_powertools_layer(self) -> lambda_.ILayerVersion:
        """Get the AWS Powertools Python managed layer.

        Constructs the layer ARN using the account ID and version from
        constants.py, matching the current region and architecture.

        Returns:
            Reference to the Powertools Python managed layer.
        """
        architecture = self._props.architecture
        layer_arn = LambdaConstants.powertools_layer_arn(
            region=Aws.REGION,
            architecture=architecture,
        )
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            layer_arn,
        )

    @staticmethod
    def lookup_domain_layer(
        scope: Construct,
        domain_name: str,
        resource_prefix: str,
        environment: str,
        python_version: str = LambdaConstants.PYTHON_VERSION,
        architecture: str = "arm64",
    ) -> lambda_.ILayerVersion:
        """Look up a domain layer ARN from SSM Parameter Store.

        Constructs the SSM path using the standard LambdaLayers.SSMPaths.layer_arn()
        pattern with layer_name="domain-{domain_name}" and returns an ILayerVersion
        reference resolved from the SSM parameter value.

        Args:
            scope: CDK scope for the SSM lookup and layer import.
            domain_name: Domain name (e.g., "assets", "nodes").
            resource_prefix: Resource prefix (e.g., "ml2").
            environment: Deployment environment (dev, staging, prod).
            python_version: Python version string (default from constants).
            architecture: Target architecture (default "arm64").

        Returns:
            ILayerVersion reference usable in CDK synthesis.
        """
        layer_name = f"domain-{domain_name}"
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=resource_prefix,
            layer_name=layer_name,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
        )
        layer_arn = ssm.StringParameter.value_for_string_parameter(scope, ssm_path)
        PythonLambdaConstruct._require_current_domain_layer(
            scope, layer_name, resource_prefix, environment, python_version, architecture
        )
        return lambda_.LayerVersion.from_layer_version_arn(
            scope,
            f"Domain{domain_name.replace('-', '').title()}Layer",
            layer_arn,
        )

    @staticmethod
    def _require_current_domain_layer(
        scope: Construct,
        layer_name: str,
        resource_prefix: str,
        environment: str,
        python_version: str,
        architecture: str,
    ) -> None:
        """Make CloudFormation refuse this stack when the layer in SSM is stale.

        The Rule compares the source digest the published layer was built from (SSM,
        written by its build) with the digest of this synth's sources. A stack deployed
        alone after a domain change therefore fails at changeset validation, before any
        resource changes, instead of running new handlers on old domain code. One Rule
        per layer per stack, however many functions use it. Skipped with
        ``-c allowStaleDomainLayers=true``.
        """
        stack = Stack.of(scope)
        if str(stack.node.try_get_context(ALLOW_STALE_CONTEXT_KEY)).lower() == "true":
            return
        safe = layer_name.replace("-", "").replace("_", "").title()
        rule_id = f"{safe}IsCurrent"
        if stack.node.try_find_child(rule_id) is not None:
            return
        built_from = CfnParameter(
            stack,
            f"{safe}SourceDigest",
            type="AWS::SSM::Parameter::Value<String>",
            default=LambdaLayers.SSMPaths.layer_source_digest(
                resource_prefix=resource_prefix,
                layer_name=layer_name,
                python_version=python_version,
                architecture=architecture,
                environment=environment,
            ),
            description=f"Source digest of the published {layer_name} layer (from SSM).",
        )
        expected = domain_layer_source_digest(layer_name.removeprefix("domain-"))
        CfnRule(
            stack,
            rule_id,
            assertions=[
                CfnRuleAssertion(
                    assert_=Fn.condition_equals(built_from.value_as_string, expected),
                    assert_description=(
                        f"The {layer_name} layer was built from different source than this "
                        f"deploy. Deploy {resource_prefix}-{environment}-LayerBuildStack "
                        "first, or in the same cdk deploy."
                    ),
                )
            ],
        )

    def _get_shared_utilities_layer(self) -> lambda_.ILayerVersion:
        """Get the shared-utilities layer via SSM parameter lookup.

        Looks up the layer ARN from SSM using the standard path convention
        defined in LambdaLayers.SSMPaths.layer_arn().

        Returns:
            Reference to the shared-utilities Lambda layer.
        """
        props: PythonLambdaProps = self._props  # type: ignore[assignment]

        # Build SSM path for the shared-utilities layer ARN
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=props.resource_prefix,
            layer_name="shared-utilities",
            python_version=LambdaConstants.PYTHON_VERSION,
            architecture=props.architecture,
            environment=props.environment,
        )

        # Look up the layer ARN from SSM
        layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ssm_path,
        )

        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "SharedUtilitiesLayer",
            layer_arn,
        )
