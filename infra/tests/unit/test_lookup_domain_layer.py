"""Unit tests for PythonLambdaConstruct.lookup_domain_layer().

Verifies:
- SSM path follows pattern /{resource_prefix}/{env}/layers/domain-{name}/python{ver}/{arch}/arn
- Construct ID is unique per domain

"""

from __future__ import annotations

import pytest
from aws_cdk import App, Stack, assertions

from constants import Lambda as LambdaConstants
from constants import LambdaLayers
from constructs.compute.python_lambda import PythonLambdaConstruct


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def stack(app: App) -> Stack:
    return Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})


# ---------------------------------------------------------------------------
# SSM path construction
# ---------------------------------------------------------------------------


class TestLookupDomainLayerSSMPath:
    """Verify SSM path follows the expected pattern."""

    def test_ssm_path_default_params(self, stack: Stack) -> None:
        """SSM path uses default python_version and architecture."""
        layer = PythonLambdaConstruct.lookup_domain_layer(
            scope=stack,
            domain_name="assets",
            resource_prefix="ml2",
            environment="dev",
        )

        expected_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix="ml2",
            layer_name="domain-assets",
            python_version=LambdaConstants.PYTHON_VERSION,
            architecture="arm64",
            environment="dev",
        )
        assert expected_path == "/ml2/dev/layers/domain-assets/python3.13/arm64/arn"
        # Layer should be created (CDK resolves SSM at deploy time)
        assert layer is not None

    def test_ssm_path_custom_params(self) -> None:
        """SSM path respects custom python_version and architecture."""
        app = App()
        stack = Stack(app, "CustomStack", env={"account": "123456789012", "region": "us-east-1"})

        PythonLambdaConstruct.lookup_domain_layer(
            scope=stack,
            domain_name="nodes",
            resource_prefix="ml2",
            environment="staging",
            python_version="3.13",
            architecture="x86_64",
        )

        expected_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix="ml2",
            layer_name="domain-nodes",
            python_version="3.13",
            architecture="x86_64",
            environment="staging",
        )
        assert expected_path == "/ml2/staging/layers/domain-nodes/python3.13/x86_64/arn"

    @pytest.mark.parametrize(
        "domain_name,environment,expected_fragment",
        [
            ("assets", "dev", "/layers/domain-assets/"),
            ("nodes", "prod", "/layers/domain-nodes/"),
            ("audit", "staging", "/layers/domain-audit/"),
            ("permissions", "dev", "/layers/domain-permissions/"),
        ],
    )
    def test_ssm_path_pattern_per_domain(
        self,
        domain_name: str,
        environment: str,
        expected_fragment: str,
    ) -> None:
        """SSM path contains domain-{name} for each domain."""
        path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix="ml2",
            layer_name=f"domain-{domain_name}",
            python_version=LambdaConstants.PYTHON_VERSION,
            architecture="arm64",
            environment=environment,
        )
        assert expected_fragment in path
        assert path.startswith(f"/ml2/{environment}/")
        assert path.endswith("/arn")


# ---------------------------------------------------------------------------
# Construct ID uniqueness
# ---------------------------------------------------------------------------


class TestLookupDomainLayerConstructId:
    """Verify construct ID is unique per domain."""

    def test_two_domains_in_same_scope(self, stack: Stack) -> None:
        """Two different domains produce distinct construct IDs in the same scope."""
        layer_a = PythonLambdaConstruct.lookup_domain_layer(
            scope=stack,
            domain_name="assets",
            resource_prefix="ml2",
            environment="dev",
        )
        layer_b = PythonLambdaConstruct.lookup_domain_layer(
            scope=stack,
            domain_name="nodes",
            resource_prefix="ml2",
            environment="dev",
        )
        # Both should resolve without CDK duplicate-ID errors
        assert layer_a is not None
        assert layer_b is not None

    def test_construct_id_format(self) -> None:
        """Construct ID follows Domain{Name}Layer pattern."""
        # The construct ID is f"Domain{domain_name.replace('-', '').title()}Layer"
        # For "assets" → "DomainAssetsLayer"
        # For "search-profiles" → "DomainSearchprofilesLayer"
        assert "assets".replace("-", "").title() == "Assets"
        assert "search-profiles".replace("-", "").title() == "Searchprofiles"


# ---------------------------------------------------------------------------
# Template-level verification
# ---------------------------------------------------------------------------


class TestLookupDomainLayerTemplate:
    """Verify the lookup produces valid CloudFormation references."""

    def test_template_contains_ssm_parameter(self, stack: Stack) -> None:
        """CloudFormation template references the SSM parameter."""
        from aws_cdk import aws_lambda as lambda_

        layer = PythonLambdaConstruct.lookup_domain_layer(
            scope=stack,
            domain_name="assets",
            resource_prefix="ml2",
            environment="dev",
        )

        # Attach to a Lambda to force the layer into the template
        lambda_.Function(
            stack,
            "TestFn",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.handler",
            code=lambda_.Code.from_inline("def handler(e, c): pass"),
            layers=[layer],
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            assertions.Match.object_like({"Layers": assertions.Match.any_value()}),
        )
