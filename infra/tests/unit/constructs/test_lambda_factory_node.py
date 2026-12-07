"""Unit tests for LambdaFactory Node.js methods.

Tests verify LambdaFactory Node.js factory methods create correct construct
types with proper configuration:
- node_api_function() creates ApiLambdaConstruct wrapping NodeLambdaConstruct
- node_worker_function() creates NodeLambdaConstruct with BACKGROUND profile
- node_worker_function(vpc=True) creates NodeLambdaConstruct with VPC config
- _node_layer_guard() raises ValueError when layer count exceeded
- EVENT_BUS_NAME and ENVIRONMENT are injected into all Node.js Lambdas

"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_s3 as s3

from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps
from constructs.compute.node_lambda import NodeLambdaConstruct

# Test fixture constants
_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "medialake"
_TEST_EVENT_BUS_NAME = "ml-dev-events"
_TEST_ENVIRONMENT = "dev"
_TEST_ARTIFACT_KEY = "node-lambdas/models/models-api/abc123/lambda.zip"


class TestNodeApiFunction:
    """Tests for LambdaFactory.node_api_function()."""

    @pytest.fixture
    def stack_with_factory(self):
        """Create a test stack with LambdaFactory and required resources."""
        app = App()
        stack = Stack(app, "TestStack")
        bucket = s3.Bucket(stack, "ArtifactBucket")
        rest_api = apigw.RestApi(stack, "TestApi")

        factory = LambdaFactory(
            stack,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=_TEST_ENVIRONMENT,
                resource_prefix=_TEST_RESOURCE_PREFIX,
                event_bus_name=_TEST_EVENT_BUS_NAME,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
            ),
        )
        return stack, factory, bucket, rest_api

    def test_returns_api_lambda_construct(self, stack_with_factory) -> None:
        """Test node_api_function returns an ApiLambdaConstruct."""
        stack, factory, bucket, rest_api = stack_with_factory

        result = factory.node_api_function(
            "ModelsApi",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            resource_path="models",
            rest_api=rest_api,
            authorizer_id="auth-123",
        )

        assert isinstance(result, ApiLambdaConstruct)

    def test_creates_lambda_with_node_runtime(self, stack_with_factory) -> None:
        """Test node_api_function creates a Lambda with Node.js runtime."""
        stack, factory, bucket, rest_api = stack_with_factory

        factory.node_api_function(
            "ModelsApi",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            resource_path="models",
            rest_api=rest_api,
            authorizer_id="auth-123",
        )

        template = assertions.Template.from_stack(stack)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        # At least one Lambda should have a Node.js runtime
        node_fns = [
            v
            for v in fn_resources.values()
            if v["Properties"].get("Runtime", "").startswith("nodejs")
        ]
        assert len(node_fns) >= 1

    def test_injects_event_bus_name_and_environment(self, stack_with_factory) -> None:
        """Test EVENT_BUS_NAME and ENVIRONMENT are injected."""
        stack, factory, bucket, rest_api = stack_with_factory

        factory.node_api_function(
            "ModelsApi",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            resource_path="models",
            rest_api=rest_api,
            authorizer_id="auth-123",
        )

        template = assertions.Template.from_stack(stack)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        node_fns = [
            v
            for v in fn_resources.values()
            if v["Properties"].get("Runtime", "").startswith("nodejs")
        ]
        assert len(node_fns) >= 1
        env_vars = node_fns[0]["Properties"]["Environment"]["Variables"]
        assert env_vars["EVENT_BUS_NAME"] == _TEST_EVENT_BUS_NAME
        assert env_vars["ENVIRONMENT"] == _TEST_ENVIRONMENT

    def test_uses_index_handler(self, stack_with_factory) -> None:
        """Test node_api_function uses index.handler."""
        stack, factory, bucket, rest_api = stack_with_factory

        factory.node_api_function(
            "ModelsApi",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            resource_path="models",
            rest_api=rest_api,
            authorizer_id="auth-123",
        )

        template = assertions.Template.from_stack(stack)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        node_fns = [
            v
            for v in fn_resources.values()
            if v["Properties"].get("Runtime", "").startswith("nodejs")
        ]
        assert len(node_fns) >= 1
        assert node_fns[0]["Properties"]["Handler"] == "index.handler"


class TestNodeWorkerFunction:
    """Tests for LambdaFactory.node_worker_function()."""

    @pytest.fixture
    def stack_with_factory(self):
        """Create a test stack with LambdaFactory."""
        app = App()
        stack = Stack(app, "TestStack")
        bucket = s3.Bucket(stack, "ArtifactBucket")

        factory = LambdaFactory(
            stack,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=_TEST_ENVIRONMENT,
                resource_prefix=_TEST_RESOURCE_PREFIX,
                event_bus_name=_TEST_EVENT_BUS_NAME,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
            ),
        )
        return stack, factory, bucket

    def test_returns_node_lambda_construct(self, stack_with_factory) -> None:
        """Test node_worker_function returns a NodeLambdaConstruct."""
        stack, factory, bucket = stack_with_factory

        result = factory.node_worker_function(
            "SyncWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="sync-worker",
        )

        assert isinstance(result, NodeLambdaConstruct)

    def test_uses_background_profile(self, stack_with_factory) -> None:
        """Test node_worker_function creates Lambda with BACKGROUND profile sizing."""
        stack, factory, bucket = stack_with_factory

        factory.node_worker_function(
            "SyncWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="sync-worker",
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 1024,
                "Timeout": 300,
            },
        )

    def test_injects_event_bus_name_and_environment(self, stack_with_factory) -> None:
        """Test EVENT_BUS_NAME and ENVIRONMENT are injected into worker."""
        stack, factory, bucket = stack_with_factory

        factory.node_worker_function(
            "SyncWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="sync-worker",
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "EVENT_BUS_NAME": _TEST_EVENT_BUS_NAME,
                        "ENVIRONMENT": _TEST_ENVIRONMENT,
                    }
                }
            },
        )


class TestNodeWorkerFunctionVpc:
    """Tests for LambdaFactory.node_worker_function(..., vpc=True)."""

    @pytest.fixture
    def stack_with_vpc_factory(self):
        """Create a test stack with LambdaFactory and VPC."""
        app = App()
        stack = Stack(app, "TestStack")
        vpc = ec2.Vpc(stack, "TestVpc", max_azs=2)
        sg = ec2.SecurityGroup(stack, "LambdaSG", vpc=vpc)
        bucket = s3.Bucket(stack, "ArtifactBucket")

        factory = LambdaFactory(
            stack,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=_TEST_ENVIRONMENT,
                resource_prefix=_TEST_RESOURCE_PREFIX,
                event_bus_name=_TEST_EVENT_BUS_NAME,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                vpc=vpc,
                lambda_sg=sg,
            ),
        )
        return stack, factory, bucket

    def test_returns_node_lambda_construct(self, stack_with_vpc_factory) -> None:
        """Test node_worker_function(vpc=True) returns a NodeLambdaConstruct."""
        stack, factory, bucket = stack_with_vpc_factory

        result = factory.node_worker_function(
            "PrivateWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="private-worker",
            vpc=True,
        )

        assert isinstance(result, NodeLambdaConstruct)

    def test_creates_lambda_with_vpc_config(self, stack_with_vpc_factory) -> None:
        """Test node_worker_function(vpc=True) creates Lambda with VPC configuration."""
        stack, factory, bucket = stack_with_vpc_factory

        factory.node_worker_function(
            "PrivateWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="private-worker",
            vpc=True,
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

    def test_raises_without_vpc(self) -> None:
        """Test node_worker_function(vpc=True) raises when VPC not configured."""
        app = App()
        stack = Stack(app, "TestStack")
        bucket = s3.Bucket(stack, "ArtifactBucket")

        factory = LambdaFactory(
            stack,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=_TEST_ENVIRONMENT,
                resource_prefix=_TEST_RESOURCE_PREFIX,
                event_bus_name=_TEST_EVENT_BUS_NAME,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                # No vpc or lambda_sg
            ),
        )

        with pytest.raises(ValueError, match="vpc and lambda_sg must be set"):
            factory.node_worker_function(
                "PrivateWorker",
                artifact_bucket=bucket,
                artifact_key=_TEST_ARTIFACT_KEY,
                function_name="private-worker",
                vpc=True,
            )

    def test_injects_event_bus_name_and_environment(self, stack_with_vpc_factory) -> None:
        """Test EVENT_BUS_NAME and ENVIRONMENT are injected into private function."""
        stack, factory, bucket = stack_with_vpc_factory

        factory.node_worker_function(
            "PrivateWorker",
            artifact_bucket=bucket,
            artifact_key=_TEST_ARTIFACT_KEY,
            function_name="private-worker",
            vpc=True,
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "EVENT_BUS_NAME": _TEST_EVENT_BUS_NAME,
                        "ENVIRONMENT": _TEST_ENVIRONMENT,
                    }
                }
            },
        )


class TestNodeLayerGuard:
    """Tests for LambdaFactory._node_layer_guard() method."""

    def test_allows_max_extra_layers_with_powertools(self) -> None:
        """Test 4 extra layers allowed when Powertools TS is included (1 base + 4 = 5)."""
        # Should not raise — 4 extra + 1 base (Powertools) = 5 total
        LambdaFactory._node_layer_guard(
            ["layer"] * 4,
            include_powertools_layer=True,
        )

    def test_raises_when_exceeding_with_powertools(self) -> None:
        """Test ValueError raised when >4 extra layers with Powertools TS included."""
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._node_layer_guard(
                ["layer"] * 5,
                include_powertools_layer=True,
            )

    def test_allows_max_extra_layers_without_powertools(self) -> None:
        """Test 5 extra layers allowed when Powertools TS is excluded (0 base + 5 = 5)."""
        # Should not raise — 5 extra + 0 base = 5 total
        LambdaFactory._node_layer_guard(
            ["layer"] * 5,
            include_powertools_layer=False,
        )

    def test_raises_when_exceeding_without_powertools(self) -> None:
        """Test ValueError raised when >5 extra layers without Powertools TS."""
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._node_layer_guard(
                ["layer"] * 6,
                include_powertools_layer=False,
            )

    def test_allows_zero_extra_layers(self) -> None:
        """Test zero extra layers is always valid."""
        LambdaFactory._node_layer_guard([], include_powertools_layer=True)
        LambdaFactory._node_layer_guard([], include_powertools_layer=False)

    def test_error_message_includes_counts(self) -> None:
        """Test error message includes layer count details."""
        with pytest.raises(ValueError, match="Lambda limit is 5"):
            LambdaFactory._node_layer_guard(
                ["layer"] * 5,
                include_powertools_layer=True,
            )
