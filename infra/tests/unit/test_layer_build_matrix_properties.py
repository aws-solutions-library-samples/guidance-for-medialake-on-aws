"""Property-based tests for LayerBuildMatrixConstruct.

Tests the correctness properties of the LayerBuildMatrixConstruct,
including build matrix completeness.

**Build Matrix Completeness**
"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_s3 as s3
from hypothesis import given, settings
from hypothesis import strategies as st

from constructs.compute.layer_build_matrix import (
    LayerBuildMatrixConstruct,
    LayerBuildMatrixProps,
)

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid layer names (alphanumeric with hyphens)
layer_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=15,
).filter(lambda x: x.strip() and not x.startswith("-") and not x.endswith("-"))

# Valid environments
environment_strategy = st.sampled_from(["dev", "staging", "prod"])

# List of layer names (1-3 layers)
layer_names_strategy = st.lists(
    layer_name_strategy,
    min_size=1,
    max_size=3,
    unique=True,
)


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


@pytest.fixture
def artifact_bucket(stack: Stack) -> s3.Bucket:
    """Create test artifact bucket."""
    return s3.Bucket(stack, "ArtifactBucket")


# =============================================================================
# Build Matrix Completeness
# =============================================================================


class TestBuildMatrixCompleteness:
    """Build Matrix Completeness.

    For any layer name L and environment E, triggering a full build
    SHALL produce exactly 2 layer variants (py313-x86_64, py313-arm64)
    with corresponding SSM parameters.

    """

    def test_single_layer_produces_two_projects(self, app: App):
        """Single layer produces exactly 2 CodeBuild projects (py313 × 2 arches)."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        assert matrix.project_count == 2

    def test_multiple_layers_produce_correct_count(self, app: App):
        """Multiple layers produce 2 projects per layer."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        layer_names = ["layer-a", "layer-b", "layer-c"]
        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=layer_names,
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        assert matrix.project_count == len(layer_names) * 2

    def test_all_version_architecture_combinations_present(self, app: App):
        """All Python version × architecture combinations are present."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        # Check both py313 combinations exist (3.12 removed)
        expected_keys = [
            "test-layer-py313-x86_64",
            "test-layer-py313-arm64",
        ]

        for key in expected_keys:
            assert key in matrix.projects, f"Missing project for {key}"
            assert key in matrix.configs, f"Missing config for {key}"

    # Each example synthesizes a CDK construct tree, which takes hundreds of ms
    # under `-n auto` contention — well past hypothesis' 200 ms default deadline.
    # Sibling CDK property tests set an explicit deadline for the same reason;
    # without one this test flakes only in the parallel full-suite run.
    @settings(max_examples=20, deadline=60000)
    @given(
        layer_names=layer_names_strategy,
        environment=environment_strategy,
    )
    def test_project_count_equals_layers_times_two(
        self,
        layer_names: list[str],
        environment: str,
    ):
        """Project count equals number of layers × 2."""
        app = App()
        stack = Stack(
            app,
            f"TestStack-{len(layer_names)}",
            env={"account": "123456789012", "region": "us-east-1"},
        )
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=layer_names,
                environment=environment,
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        assert matrix.project_count == len(layer_names) * 2


# =============================================================================
# Project Access Tests
# =============================================================================


class TestProjectAccess:
    """Test project access methods."""

    def test_get_project_returns_correct_project(self, app: App):
        """get_project returns the correct project."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        project = matrix.get_project("test-layer", "3.13", "arm64")
        assert project is not None

    def test_get_project_returns_none_for_invalid(self, app: App):
        """get_project returns None for invalid combination."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        project = matrix.get_project("nonexistent", "3.13", "arm64")
        assert project is None

    def test_get_projects_for_layer(self, app: App):
        """get_projects_for_layer returns all projects for a layer."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["layer-a", "layer-b"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        layer_a_projects = matrix.get_projects_for_layer("layer-a")
        assert len(layer_a_projects) == 2

        layer_b_projects = matrix.get_projects_for_layer("layer-b")
        assert len(layer_b_projects) == 2

    def test_get_config_returns_correct_config(self, app: App):
        """get_config returns the correct configuration."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        config = matrix.get_config("test-layer", "3.13", "x86_64")
        assert config is not None
        assert config.layer_name == "test-layer"
        assert config.python_version == "3.13"
        assert config.architecture == "x86_64"
        assert config.environment == "dev"


# =============================================================================
# CloudFormation Template Tests
# =============================================================================


class TestCloudFormationTemplate:
    """Test CloudFormation template generation."""

    def test_creates_codebuild_projects(self, app: App):
        """Creates correct number of CodeBuild projects in template."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::CodeBuild::Project", 2)

    def test_multiple_layers_create_correct_projects(self, app: App):
        """Multiple layers create correct number of projects."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["layer-a", "layer-b"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::CodeBuild::Project", 4)

    def test_all_projects_use_lambda_compute(self, app: App):
        """All projects use Lambda compute type."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # All projects should use Lambda compute
        projects = template.find_resources("AWS::CodeBuild::Project")
        for project_id, project in projects.items():
            compute_type = project["Properties"]["Environment"]["ComputeType"]
            assert compute_type == "BUILD_LAMBDA_1GB", (
                f"Project {project_id} not using Lambda compute"
            )


# =============================================================================
# Project Names Tests
# =============================================================================


class TestProjectNames:
    """Test project name generation."""

    def test_get_project_names_returns_all_names(self, app: App):
        """get_project_names returns all project names."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["test-layer"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        names = matrix.get_project_names()
        assert len(names) == 2

        # All names should follow the pattern
        for name in names:
            assert "test-layer" in name
            assert "dev" in name

    def test_project_names_are_unique(self, app: App):
        """All project names are unique."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        matrix = LayerBuildMatrixConstruct(
            stack,
            "Matrix",
            LayerBuildMatrixProps(
                layer_names=["layer-a", "layer-b"],
                environment="dev",
                artifact_bucket=bucket,
                resource_prefix="ml2",
            ),
        )

        names = matrix.get_project_names()
        assert len(names) == len(set(names)), "Project names are not unique"
