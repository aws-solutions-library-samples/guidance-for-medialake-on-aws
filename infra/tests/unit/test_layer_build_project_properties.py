"""Property-based tests for LayerBuildProjectConstruct.

Tests the correctness properties of the LayerBuildProjectConstruct,
including IAM least privilege and Lambda compute image selection.

**IAM Least Privilege**
"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_s3 as s3
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import LambdaLayers
from constructs.compute.layer_build_config import LayerBuildConfig
from constructs.compute.layer_build_project import (
    LayerBuildProjectConstruct,
    LayerBuildProjectProps,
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


@pytest.fixture
def artifact_bucket(stack: Stack) -> s3.Bucket:
    """Create test artifact bucket."""
    return s3.Bucket(stack, "ArtifactBucket")


# =============================================================================
# IAM Least Privilege
# =============================================================================


class TestIAMLeastPrivilege:
    """IAM Least Privilege.

    For any CodeBuild project created by LayerBuildProjectConstruct,
    the IAM role SHALL NOT have permissions to invoke Lambda functions,
    access DynamoDB, or access services other than Lambda (PublishLayerVersion),
    SSM (PutParameter), S3 (artifact bucket), and CloudWatch Logs.

    """

    # Forbidden IAM actions that should never be granted
    FORBIDDEN_ACTIONS = [
        "lambda:InvokeFunction",
        "lambda:InvokeAsync",
        "lambda:CreateFunction",
        "lambda:DeleteFunction",
        "lambda:UpdateFunctionCode",
        "dynamodb:*",
        "ec2:*",
        "rds:*",
        "secretsmanager:*",
        "kms:Decrypt",
        "iam:*",
        "sts:AssumeRole",
    ]

    # Required actions that must be present
    REQUIRED_ACTIONS = [
        "lambda:PublishLayerVersion",
        "lambda:GetLayerVersion",
        "ssm:PutParameter",
        "ssm:GetParameter",
    ]

    def test_no_forbidden_permissions(self, app: App):
        """CodeBuild project does not have forbidden permissions."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Get all IAM policy statements
        policies = template.find_resources("AWS::IAM::Policy")

        for policy_id, policy in policies.items():
            statements = policy.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for statement in statements:
                actions = statement.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]

                for action in actions:
                    for forbidden in self.FORBIDDEN_ACTIONS:
                        if forbidden.endswith("*"):
                            # Wildcard check
                            prefix = forbidden[:-1]
                            assert not action.startswith(prefix), (
                                f"Forbidden action pattern '{forbidden}' matched by '{action}'"
                            )
                        else:
                            assert action != forbidden, f"Forbidden action '{forbidden}' found"

    def test_has_required_lambda_permissions(self, app: App):
        """CodeBuild project has required Lambda layer permissions."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="arm64",
            environment="prod",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify Lambda permissions exist
        template.has_resource_properties(
            "AWS::IAM::Policy",
            assertions.Match.object_like(
                {
                    "PolicyDocument": assertions.Match.object_like(
                        {
                            "Statement": assertions.Match.array_with(
                                [
                                    assertions.Match.object_like(
                                        {
                                            "Action": assertions.Match.array_with(
                                                [
                                                    "lambda:PublishLayerVersion",
                                                    "lambda:GetLayerVersion",
                                                ]
                                            ),
                                        }
                                    )
                                ]
                            )
                        }
                    )
                }
            ),
        )

    def test_has_required_ssm_permissions(self, app: App):
        """CodeBuild project has required SSM permissions."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="arm64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify SSM permissions exist
        template.has_resource_properties(
            "AWS::IAM::Policy",
            assertions.Match.object_like(
                {
                    "PolicyDocument": assertions.Match.object_like(
                        {
                            "Statement": assertions.Match.array_with(
                                [
                                    assertions.Match.object_like(
                                        {
                                            "Action": assertions.Match.array_with(
                                                [
                                                    "ssm:PutParameter",
                                                    "ssm:GetParameter",
                                                ]
                                            ),
                                        }
                                    )
                                ]
                            )
                        }
                    )
                }
            ),
        )

    def test_ssm_permissions_scoped_to_layers(self, app: App):
        """SSM permissions are scoped to /*/layers/* path."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify SSM resource is scoped to layers path
        template.has_resource_properties(
            "AWS::IAM::Policy",
            assertions.Match.object_like(
                {
                    "PolicyDocument": assertions.Match.object_like(
                        {
                            "Statement": assertions.Match.array_with(
                                [
                                    assertions.Match.object_like(
                                        {
                                            "Action": assertions.Match.array_with(
                                                ["ssm:PutParameter", "ssm:GetParameter"]
                                            ),
                                            "Resource": assertions.Match.string_like_regexp(
                                                r".*parameter/\*/layers/\*"
                                            ),
                                        }
                                    )
                                ]
                            )
                        }
                    )
                }
            ),
        )


# =============================================================================
# Lambda Compute Image Selection Tests
# =============================================================================


class TestLambdaComputeImageSelection:
    """Test that correct Lambda compute images are selected."""

    def test_uses_lambda_compute_type(self, app: App):
        """CodeBuild project uses LAMBDA_1GB compute type."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify Lambda compute type
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            assertions.Match.object_like(
                {
                    "Environment": assertions.Match.object_like(
                        {
                            "ComputeType": "BUILD_LAMBDA_1GB",
                        }
                    )
                }
            ),
        )

    @pytest.mark.parametrize(
        "python_version,architecture,expected_image_part",
        [
            ("3.13", "x86_64", "x86_64-lambda-standard:python3.13"),
            ("3.13", "arm64", "aarch64-lambda-standard:python3.13"),
        ],
    )
    def test_correct_image_for_config(
        self,
        app: App,
        python_version: str,
        architecture: str,
        expected_image_part: str,
    ):
        """Correct Lambda compute image is selected for each configuration."""
        # Use valid stack name (no dots or underscores allowed)
        py_ver = python_version.replace(".", "")
        arch = architecture.replace("_", "")
        stack = Stack(
            app,
            f"TestStack-py{py_ver}-{arch}",
            env={"account": "123456789012", "region": "us-east-1"},
        )
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify correct image
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            assertions.Match.object_like(
                {
                    "Environment": assertions.Match.object_like(
                        {
                            "Image": assertions.Match.string_like_regexp(
                                f".*{expected_image_part}"
                            ),
                        }
                    )
                }
            ),
        )


# =============================================================================
# Environment Variables Tests
# =============================================================================


class TestEnvironmentVariables:
    """Test that environment variables are correctly set."""

    def test_all_required_env_vars_present(self, app: App):
        """All required environment variables are set."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="my-layer",
            python_version="3.13",
            architecture="arm64",
            environment="prod",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify all required environment variables
        required_vars = [
            "LAYER_NAME",
            "PYTHON_VERSION",
            "ARCHITECTURE",
            "ENVIRONMENT",
            "ARTIFACT_BUCKET",
            "SITE_PACKAGES_PATH",
            "SSM_PATH_PREFIX",
            "LAYER_FULL_NAME",
        ]

        for var_name in required_vars:
            template.has_resource_properties(
                "AWS::CodeBuild::Project",
                assertions.Match.object_like(
                    {
                        "Environment": assertions.Match.object_like(
                            {
                                "EnvironmentVariables": assertions.Match.array_with(
                                    [assertions.Match.object_like({"Name": var_name})]
                                )
                            }
                        )
                    }
                ),
            )

    def test_env_var_values_match_config(self, app: App):
        """Environment variable values match configuration."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify specific values
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            assertions.Match.object_like(
                {
                    "Environment": assertions.Match.object_like(
                        {
                            "EnvironmentVariables": assertions.Match.array_with(
                                [
                                    assertions.Match.object_like(
                                        {"Name": "LAYER_NAME", "Value": "test-layer"}
                                    ),
                                    assertions.Match.object_like(
                                        {"Name": "PYTHON_VERSION", "Value": "3.13"}
                                    ),
                                    assertions.Match.object_like(
                                        {"Name": "ARCHITECTURE", "Value": "x86_64"}
                                    ),
                                    assertions.Match.object_like(
                                        {"Name": "ENVIRONMENT", "Value": "dev"}
                                    ),
                                    assertions.Match.object_like(
                                        {
                                            "Name": "SITE_PACKAGES_PATH",
                                            "Value": "python/lib/python3.13/site-packages",
                                        }
                                    ),
                                ]
                            )
                        }
                    )
                }
            ),
        )


# =============================================================================
# Lambda Compute Configuration Tests
# =============================================================================


class TestLambdaComputeConfiguration:
    """Test Lambda compute configuration."""

    def test_uses_lambda_compute_type(self, app: App):
        """CodeBuild project uses LAMBDA_1GB compute type."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Verify Lambda compute type
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            assertions.Match.object_like(
                {
                    "Environment": assertions.Match.object_like(
                        {
                            "ComputeType": "BUILD_LAMBDA_1GB",
                        }
                    )
                }
            ),
        )

    def test_no_timeout_specified_for_lambda_compute(self, app: App):
        """Lambda compute projects should not have timeout specified."""
        stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix="ml2",
        )

        LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Lambda compute doesn't support timeout - verify it's not set
        # The template should not have TimeoutInMinutes property
        projects = template.find_resources("AWS::CodeBuild::Project")
        for project_id, project in projects.items():
            # TimeoutInMinutes should not be present for Lambda compute
            assert "TimeoutInMinutes" not in project.get("Properties", {}), (
                f"Project {project_id} should not have TimeoutInMinutes for Lambda compute"
            )


# =============================================================================
# Property-Based Tests
# =============================================================================


class TestPropertyBased:
    """Property-based tests using hypothesis."""

    @settings(max_examples=20)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_construct_creates_valid_project(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """Construct creates valid CodeBuild project for any valid config."""
        app = App()
        stack = Stack(
            app,
            f"TestStack-{layer_name[:10]}",
            env={"account": "123456789012", "region": "us-east-1"},
        )
        bucket = s3.Bucket(stack, "Bucket")

        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix="ml2",
        )

        construct = LayerBuildProjectConstruct(
            stack,
            "LayerBuild",
            LayerBuildProjectProps(config=config, artifact_bucket=bucket),
        )

        # Verify construct properties
        assert construct.layer_name == layer_name
        assert construct.python_version == python_version
        assert construct.architecture == architecture
        assert construct.project is not None

        # Verify template synthesizes without errors
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::CodeBuild::Project", 1)
