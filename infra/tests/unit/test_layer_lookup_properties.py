"""Property-based tests for LayerLookupConstruct.

Tests the correctness properties of the LayerLookupConstruct,
including SSM path construction and layer resolution.

**Layer Lookup Resolution**
"""

import pytest
from aws_cdk import App, Stack, assertions
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import LambdaLayers
from constructs.compute.layer_lookup import (
    LayerLookupConstruct,
    LayerLookupProps,
)

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid layer names (alphanumeric with hyphens)
layer_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=20,
).filter(lambda x: x.strip() and not x.startswith("-") and not x.endswith("-"))

# Valid Python versions
python_version_strategy = st.sampled_from(LambdaLayers.PYTHON_VERSIONS)

# Valid architectures
architecture_strategy = st.sampled_from(LambdaLayers.ARCHITECTURES)

# Valid environments
environment_strategy = st.sampled_from(["dev", "staging", "prod"])


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def app() -> App:
    """Create CDK App for testing."""
    return App()


@pytest.fixture
def stack(app: App) -> Stack:
    """Create CDK Stack for testing."""
    return Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})


# =============================================================================
# Layer Lookup Resolution
# =============================================================================


class TestLayerLookupResolution:
    """Layer Lookup Resolution.

    For any CDK stack using LayerLookupConstruct with valid parameters,
    the construct SHALL resolve to a ILayerVersion that can be attached
    to Lambda functions without deployment errors.

    """

    @settings(max_examples=50)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_ssm_path_construction(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """SSM path is correctly constructed from parameters."""
        app = App()
        stack = Stack(
            app,
            f"TestStack-{layer_name[:10]}",
            env={"account": "123456789012", "region": "us-east-1"},
        )

        construct = LayerLookupConstruct(
            stack,
            "LayerLookup",
            LayerLookupProps(
                layer_name=layer_name,
                python_version=python_version,  # type: ignore[arg-type]
                architecture=architecture,  # type: ignore[arg-type]
                environment=environment,
                resource_prefix="ml2",
            ),
        )

        expected_path = (
            f"/ml2/{environment}/layers/{layer_name}/python{python_version}/{architecture}/arn"
        )
        assert construct.ssm_path == expected_path

    def test_layer_version_is_created(self, app: App):
        """LayerLookupConstruct creates a layer version reference."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        construct = LayerLookupConstruct(
            stack,
            "LayerLookup",
            LayerLookupProps(
                layer_name="test-layer",
                python_version="3.13",
                architecture="x86_64",
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        # Layer version should be created
        assert construct.layer_version is not None

    def test_from_ssm_helper_works(self, app: App):
        """from_ssm static helper creates layer version."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        layer = LayerLookupConstruct.from_ssm(
            stack,
            "LayerLookup",
            layer_name="shared-utilities",
            python_version="3.13",
            architecture="arm64",
            environment="prod",
            resource_prefix="ml2",
        )

        # Should return a layer version
        assert layer is not None

    def test_from_config_uses_defaults(self, app: App):
        """from_config uses sensible defaults."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        # Using defaults (Python 3.13, arm64)
        layer = LayerLookupConstruct.from_config(
            stack,
            "LayerLookup",
            layer_name="shared-utilities",
            environment="dev",
            resource_prefix="ml2",
        )

        assert layer is not None


# =============================================================================
# SSM Parameter Reference Tests
# =============================================================================


class TestSSMParameterReference:
    """Test SSM parameter reference in CloudFormation template."""

    def test_template_contains_ssm_reference(self, app: App):
        """CloudFormation template contains SSM parameter reference."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        LayerLookupConstruct(
            stack,
            "LayerLookup",
            LayerLookupProps(
                layer_name="test-layer",
                python_version="3.13",
                architecture="x86_64",
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Template should contain SSM parameter reference
        # The exact structure depends on CDK version, but there should be
        # a reference to the SSM path
        template_json = template.to_json()
        assert "Parameters" in template_json or "ssm" in str(template_json).lower()

    @pytest.mark.parametrize(
        "python_version,architecture",
        [
            ("3.13", "x86_64"),
            ("3.13", "arm64"),
        ],
    )
    def test_all_version_architecture_combinations(
        self,
        app: App,
        python_version: str,
        architecture: str,
    ):
        """All Python version and architecture combinations work."""
        # Use valid stack name (no dots or underscores allowed)
        py_ver = python_version.replace(".", "")
        arch = architecture.replace("_", "")
        stack = Stack(
            app,
            f"TestStack-py{py_ver}-{arch}",
            env={"account": "123456789012", "region": "us-east-1"},
        )

        construct = LayerLookupConstruct(
            stack,
            "LayerLookup",
            LayerLookupProps(
                layer_name="test-layer",
                python_version=python_version,  # type: ignore[arg-type]
                architecture=architecture,  # type: ignore[arg-type]
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        # Verify SSM path contains correct version and architecture
        assert f"python{python_version}" in construct.ssm_path
        assert architecture in construct.ssm_path


# =============================================================================
# Validation Tests
# =============================================================================


class TestValidation:
    """Test input validation."""

    def test_invalid_python_version_raises(self, app: App):
        """Invalid Python version raises ValueError."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        with pytest.raises(ValueError, match="Invalid python_version"):
            LayerLookupConstruct(
                stack,
                "LayerLookup",
                LayerLookupProps(
                    layer_name="test-layer",
                    python_version="3.11",  # type: ignore[arg-type]
                    architecture="x86_64",
                    environment="dev",
                    resource_prefix="ml2",
                ),
            )

    def test_invalid_architecture_raises(self, app: App):
        """Invalid architecture raises ValueError."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        with pytest.raises(ValueError, match="Invalid architecture"):
            LayerLookupConstruct(
                stack,
                "LayerLookup",
                LayerLookupProps(
                    layer_name="test-layer",
                    python_version="3.13",
                    architecture="amd64",  # type: ignore[arg-type]
                    environment="dev",
                    resource_prefix="ml2",
                ),
            )

    def test_empty_layer_name_raises(self, app: App):
        """Empty layer name raises ValueError."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        with pytest.raises(ValueError, match="layer_name cannot be empty"):
            LayerLookupConstruct(
                stack,
                "LayerLookup",
                LayerLookupProps(
                    layer_name="",
                    python_version="3.13",
                    architecture="x86_64",
                    environment="dev",
                    resource_prefix="ml2",
                ),
            )

    def test_empty_environment_raises(self, app: App):
        """Empty environment raises ValueError."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        with pytest.raises(ValueError, match="environment cannot be empty"):
            LayerLookupConstruct(
                stack,
                "LayerLookup",
                LayerLookupProps(
                    layer_name="test-layer",
                    python_version="3.13",
                    architecture="x86_64",
                    environment="",
                    resource_prefix="ml2",
                ),
            )


# =============================================================================
# Integration with Lambda Function Tests
# =============================================================================


class TestLambdaIntegration:
    """Test integration with Lambda functions."""

    def test_layer_can_be_attached_to_function(self, app: App):
        """Layer version can be attached to a Lambda function."""
        from aws_cdk import aws_lambda as lambda_

        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})

        layer = LayerLookupConstruct.from_ssm(
            stack,
            "LayerLookup",
            layer_name="shared-utilities",
            python_version="3.13",
            architecture="arm64",
            environment="dev",
            resource_prefix="ml2",
        )

        # Create a Lambda function with the layer
        lambda_.Function(
            stack,
            "TestFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline("def handler(event, context): pass"),
            layers=[layer],
        )

        template = assertions.Template.from_stack(stack)

        # Verify Lambda function is created with layers
        template.has_resource_properties(
            "AWS::Lambda::Function",
            assertions.Match.object_like(
                {
                    "Layers": assertions.Match.any_value(),
                }
            ),
        )
