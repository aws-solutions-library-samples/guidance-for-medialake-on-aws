"""Unit tests for NodeBuildStack.

Tests stack assembly, construct creation, and manifest generation.

"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack, assertions
from aws_cdk import aws_s3 as s3

from stacks.node_build_stack import (
    NodeBuildStack,
    NodeBuildStackProps,
    NodeLambdaBuildDef,
)

# Static, test-only naming inputs (decoupled from the real deploy config) so the
# expected SSM path derives from the same prefix the stack receives.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def env():
    """Create CDK environment for testing."""
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture
def artifact_bucket(app, env):
    """Create a mock S3 bucket to pass as artifact_bucket prop."""
    helper_stack = Stack(app, "HelperStack", env=env)
    return s3.Bucket(helper_stack, "ArtifactBucket")


@pytest.fixture
def sample_builds():
    """Sample NodeLambdaBuildDef entries for testing."""
    return [
        NodeLambdaBuildDef(
            service_name="models",
            function_name="models-api",
            source_path="backend/src/models",
            entry_point="api/index",
        ),
        NodeLambdaBuildDef(
            service_name="models",
            function_name="models-sync-worker",
            source_path="backend/src/models",
            entry_point="workers/sync/index",
        ),
    ]


@pytest.fixture
def stack_no_triggers(app, env, artifact_bucket):
    """Create NodeBuildStack with triggers disabled and empty builds."""
    props = NodeBuildStackProps(
        environment=TEST_ENVIRONMENT,
        resource_prefix=TEST_RESOURCE_PREFIX,
        artifact_bucket=artifact_bucket,
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=False,
        lambda_builds=[],
    )
    return NodeBuildStack(app, "TestNodeBuildStack", props=props, env=env)


@pytest.fixture
def stack_with_builds(app, env, artifact_bucket, sample_builds):
    """Create NodeBuildStack with triggers disabled and sample builds."""
    props = NodeBuildStackProps(
        environment=TEST_ENVIRONMENT,
        resource_prefix=TEST_RESOURCE_PREFIX,
        artifact_bucket=artifact_bucket,
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=False,
        lambda_builds=sample_builds,
    )
    return NodeBuildStack(app, "TestNodeBuildStackBuilds", props=props, env=env)


# ---------------------------------------------------------------------------
# TestCodeBuildProject —
# ---------------------------------------------------------------------------


class TestCodeBuildProject:
    """Tests for CodeBuild project creation."""

    def test_creates_codebuild_project(self, stack_no_triggers):
        """Stack creates exactly one CodeBuild project."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.resource_count_is("AWS::CodeBuild::Project", 1)

    def test_codebuild_compute_type_medium(self, stack_no_triggers):
        """CodeBuild project uses BUILD_GENERAL1_MEDIUM compute type."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": assertions.Match.object_like(
                    {"ComputeType": "BUILD_GENERAL1_MEDIUM"}
                ),
            },
        )

    def test_codebuild_arm64_architecture(self, stack_no_triggers):
        """CodeBuild project uses ARM64 (Linux ARM) build image."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": assertions.Match.object_like({"Type": "ARM_CONTAINER"}),
            },
        )

    def test_codebuild_timeout(self, stack_no_triggers):
        """CodeBuild project has 15-minute timeout."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {"TimeoutInMinutes": 15},
        )


# ---------------------------------------------------------------------------
# TestCustomResourceTrigger —
# ---------------------------------------------------------------------------


class TestCustomResourceTrigger:
    """Tests for custom resource build trigger."""

    def test_no_trigger_when_disabled(self, stack_no_triggers):
        """No custom resource trigger when trigger_builds is False."""
        template = assertions.Template.from_stack(stack_no_triggers)
        # Custom resources show up as AWS::CloudFormation::CustomResource
        template.resource_count_is("AWS::CloudFormation::CustomResource", 0)

    def test_no_trigger_lambda_when_disabled(self, stack_no_triggers):
        """No trigger Lambda function when trigger_builds is False."""
        template = assertions.Template.from_stack(stack_no_triggers)
        # Only the CodeBuild project should exist, no Lambda for trigger
        template.resource_count_is("AWS::Lambda::Function", 0)


# ---------------------------------------------------------------------------
# TestSSMParameters —
# ---------------------------------------------------------------------------


class TestSSMParameters:
    """Tests for SSM parameter creation."""

    def test_creates_ssm_parameter(self, stack_no_triggers):
        """Stack creates SSM parameter for artifact bucket name."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.resource_count_is("AWS::SSM::Parameter", 1)

    def test_ssm_parameter_path(self, stack_no_triggers):
        """SSM parameter uses correct path convention."""
        template = assertions.Template.from_stack(stack_no_triggers)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/node-lambdas/bucket-name",
                "Type": "String",
            },
        )


# ---------------------------------------------------------------------------
# TestManifestGeneration —
# ---------------------------------------------------------------------------


class TestManifestGeneration:
    """Tests for _generate_build_manifest() method."""

    def test_empty_builds_produces_empty_functions(self, stack_no_triggers):
        """Empty lambda_builds list produces manifest with empty functions array."""
        manifest = stack_no_triggers._manifest
        assert manifest == {"functions": []}

    def test_manifest_entry_count_matches_builds(self, stack_with_builds):
        """Manifest contains exactly one entry per NodeLambdaBuildDef."""
        manifest = stack_with_builds._manifest
        assert len(manifest["functions"]) == 2

    def test_manifest_entry_fields(self, stack_with_builds):
        """Each manifest entry has correct service, name, entry, handler fields."""
        manifest = stack_with_builds._manifest
        first = manifest["functions"][0]
        assert first == {
            "service": "models",
            "name": "models-api",
            "sourcePath": "backend/src/models",
            "entry": "api/index",
            "handler": "index.handler",
        }

    def test_manifest_second_entry(self, stack_with_builds):
        """Second manifest entry maps correctly from NodeLambdaBuildDef."""
        manifest = stack_with_builds._manifest
        second = manifest["functions"][1]
        assert second == {
            "service": "models",
            "name": "models-sync-worker",
            "sourcePath": "backend/src/models",
            "entry": "workers/sync/index",
            "handler": "index.handler",
        }

    def test_manifest_handler_always_index_handler(self, stack_with_builds):
        """All manifest entries use 'index.handler' as handler."""
        manifest = stack_with_builds._manifest
        for entry in manifest["functions"]:
            assert entry["handler"] == "index.handler"


# ---------------------------------------------------------------------------
# TestStackValidation
# ---------------------------------------------------------------------------


class TestStackValidation:
    """Tests for stack validation."""

    def test_requires_props(self, app, env):
        """Stack requires props to be provided."""
        with pytest.raises(ValueError, match="NodeBuildStackProps is required"):
            NodeBuildStack(app, "TestStack", props=None, env=env)


# ---------------------------------------------------------------------------
# TestStackProperties
# ---------------------------------------------------------------------------


class TestStackProperties:
    """Tests for stack property accessors."""

    def test_artifact_bucket_property(self, stack_no_triggers, artifact_bucket):
        """artifact_bucket property returns the provided bucket."""
        assert stack_no_triggers.artifact_bucket is artifact_bucket

    def test_project_name_property(self, stack_no_triggers):
        """project_name property returns a non-empty string."""
        assert stack_no_triggers.project_name
        assert isinstance(stack_no_triggers.project_name, str)

    def test_source_asset_hash_none_when_no_triggers(self, stack_no_triggers):
        """source_asset_hash is None when trigger_builds is False."""
        assert stack_no_triggers.source_asset_hash is None
