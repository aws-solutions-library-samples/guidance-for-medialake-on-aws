"""Unit tests for NodeLambdaConstruct.

Tests verify NodeLambdaConstruct produces correct CloudFormation output
for all Node.js Lambda configurations:
- Node.js runtime (nodejs24.x)
- index.handler handler
- Powertools TS layer attached when include_powertools_layer=True
- NODE_OPTIONS env var set to "--enable-source-maps"
- Code.from_bucket code source when artifact_bucket + artifact_key provided
- ValueError when neither artifact_bucket+key nor entry is provided
- POWERTOOLS_LOGGER_LOG_EVENT is set based on debug_mode
- No Powertools layer when include_powertools_layer=False

"""

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_s3 as s3

from constructs.compute.node_lambda import NodeLambdaConstruct, NodeLambdaProps

# Test fixture constants
_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "ml"


class TestNodeLambdaRuntime:
    """Tests for Node.js runtime selection."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_nodejs_runtime(self, stack: Stack) -> None:
        """Test NodeLambdaConstruct uses Node.js 24 or 22 runtime."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="node-function",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Runtime": assertions.Match.any_value(),
            },
        )
        # Verify the runtime is the standardized Node.js version
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        assert len(fn_resources) == 1
        fn_props = list(fn_resources.values())[0]["Properties"]
        assert fn_props["Runtime"] == "nodejs24.x"


class TestNodeLambdaHandler:
    """Tests for Node.js handler configuration."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_default_handler_is_index_handler(self, stack: Stack) -> None:
        """Test default handler is 'index.handler'."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="node-handler-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "index.handler",
            },
        )


class TestNodeLambdaPowertoolsLayer:
    """Tests for Powertools TypeScript layer attachment."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_powertools_ts_layer_attached(self, stack: Stack) -> None:
        """Test Powertools TS layer is attached when include_powertools_layer=True."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="layered-node-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
                include_powertools_layer=True,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Layers": assertions.Match.any_value(),
            },
        )
        # Verify exactly 1 layer (Powertools TS)
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        assert len(fn_resources) == 1
        fn_props = list(fn_resources.values())[0]["Properties"]
        assert len(fn_props["Layers"]) == 1

    def test_no_powertools_layer_when_disabled(self, stack: Stack) -> None:
        """Test no Powertools layer when include_powertools_layer=False."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="no-layer-node-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
                include_powertools_layer=False,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        # With no Powertools layer and no additional layers, Layers should be absent
        # or an empty list. CDK omits the property when the list is empty.
        template_json = template.to_json()
        fn_resources = {
            k: v
            for k, v in template_json["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function"
        }
        assert len(fn_resources) == 1
        fn_props = list(fn_resources.values())[0]["Properties"]
        # Either no Layers key or empty list
        assert "Layers" not in fn_props or len(fn_props["Layers"]) == 0


class TestNodeLambdaEnvironmentVariables:
    """Tests for Node.js-specific environment variables."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_node_options_env_var(self, stack: Stack) -> None:
        """Test NODE_OPTIONS is set to '--enable-source-maps'."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="node-env-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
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
                        "NODE_OPTIONS": "--enable-source-maps",
                    }
                }
            },
        )

    def test_debug_mode_true_sets_log_event_true(self, stack: Stack) -> None:
        """Test POWERTOOLS_LOGGER_LOG_EVENT is 'true' when debug_mode=True."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="debug-node-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="dev",
                debug_mode=True,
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
                        "POWERTOOLS_LOGGER_LOG_EVENT": "true",
                    }
                }
            },
        )

    def test_debug_mode_false_sets_log_event_false(self, stack: Stack) -> None:
        """Test POWERTOOLS_LOGGER_LOG_EVENT is 'false' when debug_mode=False."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="prod-node-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/svc/fn/abc123/lambda.zip",
                environment="prod",
                debug_mode=False,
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
                        "POWERTOOLS_LOGGER_LOG_EVENT": "false",
                    }
                }
            },
        )


class TestNodeLambdaCodeSource:
    """Tests for code source resolution (S3 artifact vs entry path)."""

    @pytest.fixture
    def stack(self) -> Stack:
        """Create a test stack."""
        app = App()
        return Stack(app, "TestStack")

    def test_code_from_bucket(self, stack: Stack) -> None:
        """Test Code.from_bucket when artifact_bucket + artifact_key provided."""
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "TestLambda",
            props=NodeLambdaProps(
                function_name="s3-code-fn",
                artifact_bucket=bucket,
                artifact_key="node-lambdas/models/models-api/abc123/lambda.zip",
                environment="dev",
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        # Code.from_bucket produces S3Bucket + S3Key in the CloudFormation template
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Code": {
                    "S3Bucket": assertions.Match.any_value(),
                    "S3Key": "node-lambdas/models/models-api/abc123/lambda.zip",
                }
            },
        )

    def test_raises_when_no_code_source(self, stack: Stack) -> None:
        """Test ValueError when neither artifact_bucket+key nor entry is provided."""
        with pytest.raises(ValueError, match="requires either"):
            NodeLambdaConstruct(
                stack,
                "TestLambda",
                props=NodeLambdaProps(
                    function_name="no-code-fn",
                    environment="dev",
                    metrics_namespace=_TEST_METRICS_NAMESPACE,
                    resource_prefix=_TEST_RESOURCE_PREFIX,
                ),
            )
