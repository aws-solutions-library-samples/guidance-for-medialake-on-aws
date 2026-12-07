"""Unit tests for PythonLambdaConstruct (formerly BaseLambdaConstruct).

Tests cover:
- Default configuration
- Profile application
- Environment variables
- VPC configuration (via VpcConfig on PythonLambdaProps)
- Layer attachment
- Permissions
"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_lambda as lambda_

from constructs import (
    LambdaProfiles,
    PythonLambdaConstruct,
    PythonLambdaProps,
    VpcConfig,
)

# Use inline code to avoid Code.from_asset() path resolution issues
# when tests run from infra/ instead of the repo root.
_TEST_CODE = lambda_.Code.from_inline("# test handler stub")
_TEST_ENTRY = "backend/src/_examples"

# Test fixture constants (deterministic test inputs, not production defaults)
_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "ml"


class TestPythonLambdaConstruct:
    """Tests for PythonLambdaConstruct."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_creates_lambda_with_defaults(self, stack: Stack) -> None:
        """Test that Lambda is created with default settings."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify Lambda function is created
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "ml-dev-test-function",
                "Runtime": assertions.Match.string_like_regexp("python3\\.1[0-9]"),
                "Handler": "handler.handler",
                "MemorySize": 512,  # API profile default
                "Timeout": 35,
            },
        )

    def test_applies_api_profile(self, stack: Stack) -> None:
        """Test API profile settings are applied."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="api-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.API,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Timeout": 35,
            },
        )

    def test_applies_background_profile(self, stack: Stack) -> None:
        """Test BACKGROUND profile settings are applied."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="background-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.BACKGROUND,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 1024,
                "Timeout": 300,  # 5 minutes
            },
        )

    def test_applies_heavy_profile(self, stack: Stack) -> None:
        """Test HEAVY profile settings are applied."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="heavy-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.HEAVY,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 4096,
                "Timeout": 900,  # 15 minutes
            },
        )

    def test_sets_powertools_environment_variables(self, stack: Stack) -> None:
        """Test Powertools environment variables are set."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                service_name="my-service",
                log_level="DEBUG",
                debug_mode=True,
                metrics_namespace="MyApp",
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "POWERTOOLS_SERVICE_NAME": "my-service",
                        "POWERTOOLS_LOG_LEVEL": "DEBUG",
                        "POWERTOOLS_METRICS_NAMESPACE": "MyApp",
                        "LOG_LEVEL": "DEBUG",
                        "ENVIRONMENT": "dev",
                        "POWERTOOLS_DEV": "true",
                    }
                }
            },
        )

    def test_production_disables_powertools_dev(self, stack: Stack) -> None:
        """Test POWERTOOLS_DEV is false in production."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="prod-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="prod",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "POWERTOOLS_DEV": "false",
                    }
                }
            },
        )

    def test_custom_environment_variables(self, stack: Stack) -> None:
        """Test custom environment variables are added."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                environment_variables={
                    "TABLE_NAME": "my-table",
                    "QUEUE_URL": "https://sqs.example.com/queue",
                },
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "TABLE_NAME": "my-table",
                        "QUEUE_URL": "https://sqs.example.com/queue",
                    }
                }
            },
        )

    def test_attaches_powertools_layer(self, stack: Stack) -> None:
        """Test Powertools layer is attached."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify at least one layer is attached (Powertools)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Layers": assertions.Match.any_value(),
            },
        )

    def test_enables_xray_tracing(self, stack: Stack) -> None:
        """Test X-Ray tracing is enabled by default."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "TracingConfig": {"Mode": "Active"},
            },
        )

    def test_can_disable_tracing(self, stack: Stack) -> None:
        """Test X-Ray tracing can be disabled."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                enable_tracing=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Should not have tracing config
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "TracingConfig": assertions.Match.absent(),
            },
        )

    def test_creates_log_group(self, stack: Stack) -> None:
        """Test CloudWatch log group is created."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {
                "RetentionInDays": 30,  # ONE_MONTH default
            },
        )

    def test_reserved_concurrency(self, stack: Stack) -> None:
        """Test reserved concurrent executions can be set."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                reserved_concurrent_executions=10,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "ReservedConcurrentExecutions": 10,
            },
        )

    def test_arm64_architecture_default(self, stack: Stack) -> None:
        """Test ARM64 is the default architecture."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Architectures": ["arm64"],
            },
        )

    def test_x86_64_architecture(self, stack: Stack) -> None:
        """Test x86_64 architecture can be specified."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                architecture="x86_64",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Architectures": ["x86_64"],
            },
        )


class TestVpcLambdaConstruct:
    """Tests for PythonLambdaConstruct with VPC configuration via VpcConfig."""

    @pytest.fixture
    def stack_with_vpc(self) -> tuple[Stack, ec2.Vpc]:
        """Create a test stack with VPC."""
        app = App()
        stack = Stack(app, "TestStack")
        vpc = ec2.Vpc(stack, "TestVpc", max_azs=2)
        return stack, vpc

    def test_creates_vpc_enabled_lambda(self, stack_with_vpc: tuple[Stack, ec2.Vpc]) -> None:
        """Test Lambda is created with VPC configuration via VpcConfig."""
        stack, vpc = stack_with_vpc

        sg = ec2.SecurityGroup(stack, "TestSG", vpc=vpc)

        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="private-function",
                entry=_TEST_ENTRY,
                code=_TEST_CODE,
                environment="dev",
                vpc_config=VpcConfig(
                    vpc=vpc,
                    subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
                    security_groups=[sg],
                ),
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify VPC configuration is present
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "VpcConfig": {
                    "SecurityGroupIds": assertions.Match.any_value(),
                    "SubnetIds": assertions.Match.any_value(),
                }
            },
        )


class TestLambdaProfiles:
    """Tests for LambdaProfiles."""

    def test_api_profile_values(self) -> None:
        """Test API profile has correct values."""
        profile = LambdaProfiles.API
        assert profile.memory_size_mb == 512
        assert profile.name == "api"
        assert profile.vcpus == 0.29

    def test_api_parallel_profile_values(self) -> None:
        """Test API_PARALLEL profile has correct values."""
        profile = LambdaProfiles.API_PARALLEL
        assert profile.memory_size_mb == 1769
        assert profile.name == "api_parallel"
        assert profile.vcpus == 1.0

    def test_background_profile_values(self) -> None:
        """Test BACKGROUND profile has correct values."""
        profile = LambdaProfiles.BACKGROUND
        assert profile.memory_size_mb == 1024
        assert profile.name == "background"

    def test_heavy_profile_values(self) -> None:
        """Test HEAVY profile has correct values."""
        profile = LambdaProfiles.HEAVY
        assert profile.memory_size_mb == 4096
        assert profile.name == "heavy"

    def test_custom_profile(self) -> None:
        """Test custom profile creation."""
        profile = LambdaProfiles.custom(
            name="ml-inference",
            memory_size_mb=8192,
            timeout_seconds=600,
            description="ML inference profile",
        )

        assert profile.name == "ml-inference"
        assert profile.memory_size_mb == 8192
        assert profile.description == "ML inference profile"
        # vCPUs should be calculated
        assert profile.vcpus == round(8192 / 1769, 2)
