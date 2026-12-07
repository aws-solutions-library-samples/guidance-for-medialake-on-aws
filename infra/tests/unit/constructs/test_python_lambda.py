"""Unit tests for PythonLambdaConstruct.

Tests verify PythonLambdaConstruct produces correct CloudFormation output
for all existing configurations:
- API profile (512 MB, 35s timeout)
- BACKGROUND profile (1024 MB, 5 min timeout)
- HEAVY profile (4096 MB, 15 min timeout)
- VPC configuration (vpc_config prop)
- Custom environment variables
- Tracing on/off
- With and without shared-utilities layer
- With explicit code override vs entry path
- debug_mode flag affects POWERTOOLS_DEV env var

"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_lambda as lambda_

from constructs import LambdaProfiles, VpcConfig
from constructs.compute.python_lambda import PythonLambdaConstruct, PythonLambdaProps

# Use inline code to avoid Code.from_asset() path resolution issues
_TEST_CODE = lambda_.Code.from_inline("# test handler stub")
_TEST_ENTRY = "backend/src/_examples"

# Test fixture constants
_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "ml"


class TestPythonLambdaProfiles:
    """Tests for PythonLambdaConstruct with different Lambda profiles."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_api_profile(self, stack: Stack) -> None:
        """Test API profile: 512 MB memory, 35s timeout."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="api-function",
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.API,
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "ml-dev-api-function",
                "Runtime": "python3.13",
                "Handler": "handler.handler",
                "MemorySize": 512,
                "Timeout": 35,
                "Architectures": ["arm64"],
            },
        )

    def test_background_profile(self, stack: Stack) -> None:
        """Test BACKGROUND profile: 1024 MB memory, 5 min timeout."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="background-function",
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.BACKGROUND,
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 1024,
                "Timeout": 300,
            },
        )

    def test_heavy_profile(self, stack: Stack) -> None:
        """Test HEAVY profile: 4096 MB memory, 15 min timeout."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="heavy-function",
                code=_TEST_CODE,
                environment="dev",
                profile=LambdaProfiles.HEAVY,
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 4096,
                "Timeout": 900,
            },
        )


class TestPythonLambdaEnvironmentVariables:
    """Tests for environment variable configuration."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_powertools_env_vars(self, stack: Stack) -> None:
        """Test Powertools environment variables are set correctly."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                code=_TEST_CODE,
                environment="dev",
                service_name="my-service",
                log_level="DEBUG",
                metrics_namespace="MyApp",
                include_shared_utilities_layer=False,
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
                    }
                }
            },
        )

    def test_debug_mode_true_sets_powertools_dev(self, stack: Stack) -> None:
        """Test debug_mode=True sets POWERTOOLS_DEV to 'true'."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="debug-function",
                code=_TEST_CODE,
                environment="dev",
                debug_mode=True,
                include_shared_utilities_layer=False,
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
                        "POWERTOOLS_DEV": "true",
                    }
                }
            },
        )

    def test_debug_mode_false_sets_powertools_dev_false(self, stack: Stack) -> None:
        """Test debug_mode=False sets POWERTOOLS_DEV to 'false'."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="prod-function",
                code=_TEST_CODE,
                environment="prod",
                debug_mode=False,
                include_shared_utilities_layer=False,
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
        """Test custom environment variables are merged with defaults."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="test-function",
                code=_TEST_CODE,
                environment="dev",
                environment_variables={
                    "TABLE_NAME": "my-table",
                    "QUEUE_URL": "https://sqs.example.com/queue",
                },
                include_shared_utilities_layer=False,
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
                        # Powertools defaults should also be present
                        "POWERTOOLS_SERVICE_NAME": "test-function",
                        "ENVIRONMENT": "dev",
                    }
                }
            },
        )


class TestPythonLambdaTracing:
    """Tests for X-Ray tracing configuration."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_tracing_enabled_by_default(self, stack: Stack) -> None:
        """Test X-Ray tracing is enabled by default."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="traced-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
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

    def test_tracing_disabled(self, stack: Stack) -> None:
        """Test X-Ray tracing can be disabled."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="untraced-function",
                code=_TEST_CODE,
                environment="dev",
                enable_tracing=False,
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "TracingConfig": assertions.Match.absent(),
            },
        )


class TestPythonLambdaLayers:
    """Tests for layer attachment (Powertools + shared-utilities)."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_powertools_layer_attached(self, stack: Stack) -> None:
        """Test Powertools Python managed layer is always attached."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="layered-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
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

    def test_shared_utilities_layer_included(self, stack: Stack) -> None:
        """Test shared-utilities layer is attached when include_shared_utilities_layer=True."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="full-layers-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=True,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        # With shared-utilities enabled, should have layers attached
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Layers": assertions.Match.any_value(),
            },
        )
        # Verify the template has an SSM parameter reference for shared-utils layer
        # (the SSM lookup creates an AWS::SSM::Parameter::Value reference)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        # There should be exactly one Lambda function
        assert len(fn_resources) == 1
        fn_props = list(fn_resources.values())[0]["Properties"]
        # Layers list should have 2 entries (Powertools ARN + SSM-resolved shared-utils)
        assert len(fn_props["Layers"]) == 2

    def test_without_shared_utilities_layer(self, stack: Stack) -> None:
        """Test only Powertools layer when shared-utilities is disabled."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="minimal-layers-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        # Only Powertools layer
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Layers": assertions.Match.any_value(),
            },
        )
        # Verify the template has exactly 1 layer (Powertools only)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        assert len(fn_resources) == 1
        fn_props = list(fn_resources.values())[0]["Properties"]
        assert len(fn_props["Layers"]) == 1


class TestPythonLambdaCodeSource:
    """Tests for code source resolution (explicit code vs entry path)."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_explicit_code_override(self, stack: Stack) -> None:
        """Test Lambda is created with explicit code override."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="code-override-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        # Verify Lambda function is created (code is inline)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "ml-dev-code-override-function",
                "Runtime": "python3.13",
                "Handler": "handler.handler",
            },
        )

    def test_raises_when_no_code_source(self, stack: Stack) -> None:
        """Test ValueError is raised when neither entry nor code is provided."""
        with pytest.raises(ValueError, match="requires either 'entry' or 'code'"):
            PythonLambdaConstruct(
                stack,
                "TestLambda",
                props=PythonLambdaProps(
                    function_name="no-code-function",
                    environment="dev",
                    include_shared_utilities_layer=False,
                    metrics_namespace=_TEST_METRICS_NAMESPACE,
                    resource_prefix=_TEST_RESOURCE_PREFIX,
                ),
            )


class TestPythonLambdaVpcConfig:
    """Tests for VPC configuration via vpc_config prop."""

    @pytest.fixture
    def stack_with_vpc(self) -> tuple[Stack, ec2.Vpc]:
        """Create a test stack with VPC."""
        app = App()
        stack = Stack(app, "TestStack")
        vpc = ec2.Vpc(stack, "TestVpc", max_azs=2)
        return stack, vpc

    def test_vpc_configuration(self, stack_with_vpc: tuple[Stack, ec2.Vpc]) -> None:
        """Test Lambda is created with VPC configuration via vpc_config prop."""
        stack, vpc = stack_with_vpc
        sg = ec2.SecurityGroup(stack, "TestSG", vpc=vpc)

        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="private-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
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
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "VpcConfig": {
                    "SecurityGroupIds": assertions.Match.any_value(),
                    "SubnetIds": assertions.Match.any_value(),
                }
            },
        )

    def test_no_vpc_by_default(self, stack_with_vpc: tuple[Stack, ec2.Vpc]) -> None:
        """Test Lambda has no VPC config when vpc_config is not provided."""
        stack, _ = stack_with_vpc

        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="public-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "VpcConfig": assertions.Match.absent(),
            },
        )


class TestPythonLambdaLogGroup:
    """Tests for CloudWatch log group creation."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_log_group_created(self, stack: Stack) -> None:
        """Test CloudWatch log group is created with correct retention."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="logged-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {
                "LogGroupName": "/aws/lambda/ml-dev-logged-function",
                "RetentionInDays": 30,
            },
        )


class TestPythonLambdaRuntime:
    """Tests for Python runtime selection."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_python_313_runtime(self, stack: Stack) -> None:
        """Test PythonLambdaConstruct always uses Python 3.13 runtime."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="runtime-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Runtime": "python3.13",
            },
        )

    def test_default_handler(self, stack: Stack) -> None:
        """Test default handler is 'handler.handler'."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="handler-function",
                code=_TEST_CODE,
                environment="dev",
                include_shared_utilities_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
            },
        )

    def test_reserved_concurrency(self, stack: Stack) -> None:
        """Test reserved concurrent executions can be set."""
        PythonLambdaConstruct(
            stack,
            "TestLambda",
            props=PythonLambdaProps(
                function_name="concurrent-function",
                code=_TEST_CODE,
                environment="dev",
                reserved_concurrent_executions=10,
                include_shared_utilities_layer=False,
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
