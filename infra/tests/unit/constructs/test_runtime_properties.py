"""Property-based tests for runtime isolation and environment variable inheritance.

Runtime isolation — PythonLambdaConstruct always produces Python
runtime, NodeLambdaConstruct always produces Node.js runtime. The two
subclasses never produce the other's runtime.

Environment variable inheritance — Node.js Lambdas always include
NODE_OPTIONS, POWERTOOLS_SERVICE_NAME, ENVIRONMENT, EVENT_BUS_NAME (when
created via factory).

"""

from aws_cdk import App, Stack, assertions
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from hypothesis import given, settings
from hypothesis import strategies as st

from constructs.compute.node_lambda import NodeLambdaConstruct, NodeLambdaProps
from constructs.compute.python_lambda import PythonLambdaConstruct, PythonLambdaProps

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Valid function names: lowercase alphanumeric + hyphens, 1-30 chars
_function_names = st.from_regex(r"[a-z][a-z0-9\-]{0,29}", fullmatch=True)

# Valid environments
_environments = st.sampled_from(["dev", "staging", "prod", "qa", "sandbox"])

# Debug mode flag
_debug_modes = st.booleans()

# Test fixture constants
_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "ml"

# Inline code stub to avoid filesystem path resolution (Python only)
_PYTHON_CODE = lambda_.Code.from_inline("# test handler stub")


def _get_lambda_runtime(template: assertions.Template) -> str:
    """Extract the Runtime value from the single Lambda function in a template."""
    template_json = template.to_json()
    fn_resources = {
        k: v for k, v in template_json["Resources"].items() if v["Type"] == "AWS::Lambda::Function"
    }
    assert len(fn_resources) == 1, f"Expected 1 Lambda, found {len(fn_resources)}"
    return list(fn_resources.values())[0]["Properties"]["Runtime"]


def _get_lambda_env_vars(template: assertions.Template) -> dict[str, str]:
    """Extract Environment.Variables from the single Lambda function in a template."""
    template_json = template.to_json()
    fn_resources = {
        k: v for k, v in template_json["Resources"].items() if v["Type"] == "AWS::Lambda::Function"
    }
    assert len(fn_resources) == 1, f"Expected 1 Lambda, found {len(fn_resources)}"
    return list(fn_resources.values())[0]["Properties"]["Environment"]["Variables"]


# =============================================================================
# Runtime isolation
# =============================================================================


class TestRuntimeIsolation:
    """Runtime isolation.

    For any valid function name and environment, PythonLambdaConstruct
    always produces a Python runtime and NodeLambdaConstruct always
    produces a Node.js runtime. The two subclasses never produce the
    other's runtime.

    """

    @settings(max_examples=30, deadline=None)  # CDK synth time varies per example
    @given(
        func_name=_function_names,
        environment=_environments,
    )
    def test_python_construct_always_produces_python_runtime(
        self, func_name: str, environment: str
    ):
        """PythonLambdaConstruct._get_runtime() always returns a Python runtime."""
        app = App()
        stack = Stack(app, "TestStack")

        PythonLambdaConstruct(
            stack,
            "PyLambda",
            props=PythonLambdaProps(
                function_name=func_name,
                entry="backend/src/_examples",
                code=_PYTHON_CODE,
                environment=environment,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        runtime = _get_lambda_runtime(template)

        # Must be a Python runtime — never Node.js
        assert runtime.startswith("python"), (
            f"PythonLambdaConstruct produced non-Python runtime: {runtime}"
        )
        assert not runtime.startswith("nodejs"), (
            f"PythonLambdaConstruct produced Node.js runtime: {runtime}"
        )

    @settings(max_examples=30, deadline=None)  # CDK synth time varies per example
    @given(
        func_name=_function_names,
        environment=_environments,
    )
    def test_node_construct_always_produces_nodejs_runtime(self, func_name: str, environment: str):
        """NodeLambdaConstruct._get_runtime() always returns a Node.js runtime."""
        app = App()
        stack = Stack(app, "TestStack")

        # NodeLambdaProps uses artifact_bucket+artifact_key or entry (no 'code' field)
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "NodeLambda",
            props=NodeLambdaProps(
                function_name=func_name,
                artifact_bucket=bucket,
                artifact_key="node-lambdas/test/test-fn/abc123/lambda.zip",
                environment=environment,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        runtime = _get_lambda_runtime(template)

        # Must be a Node.js runtime — never Python
        assert runtime.startswith("nodejs"), (
            f"NodeLambdaConstruct produced non-Node.js runtime: {runtime}"
        )
        assert not runtime.startswith("python"), (
            f"NodeLambdaConstruct produced Python runtime: {runtime}"
        )


# =============================================================================
# Environment variable inheritance
# =============================================================================


class TestEnvironmentVariableInheritance:
    """Environment variable inheritance.

    For any NodeLambdaConstruct, the synthesized template always includes
    NODE_OPTIONS, POWERTOOLS_SERVICE_NAME, and ENVIRONMENT in env vars.
    When created via LambdaFactory, EVENT_BUS_NAME is also present.

    """

    @settings(max_examples=30, deadline=None)  # CDK synth time varies per example
    @given(
        func_name=_function_names,
        environment=_environments,
        debug_mode=_debug_modes,
    )
    def test_node_lambda_always_has_required_env_vars(
        self, func_name: str, environment: str, debug_mode: bool
    ):
        """NodeLambdaConstruct always includes NODE_OPTIONS, POWERTOOLS_SERVICE_NAME, ENVIRONMENT."""
        app = App()
        stack = Stack(app, "TestStack")

        # NodeLambdaProps uses artifact_bucket+artifact_key or entry (no 'code' field)
        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "NodeLambda",
            props=NodeLambdaProps(
                function_name=func_name,
                artifact_bucket=bucket,
                artifact_key="node-lambdas/test/test-fn/abc123/lambda.zip",
                environment=environment,
                debug_mode=debug_mode,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        env_vars = _get_lambda_env_vars(template)

        # NODE_OPTIONS must always be "--enable-source-maps"
        assert env_vars.get("NODE_OPTIONS") == "--enable-source-maps", (
            f"NODE_OPTIONS missing or wrong: {env_vars.get('NODE_OPTIONS')}"
        )

        # POWERTOOLS_SERVICE_NAME must be present
        assert "POWERTOOLS_SERVICE_NAME" in env_vars, (
            "POWERTOOLS_SERVICE_NAME missing from Node.js Lambda env vars"
        )

        # ENVIRONMENT must match the provided environment
        assert env_vars.get("ENVIRONMENT") == environment, (
            f"ENVIRONMENT mismatch: expected {environment}, got {env_vars.get('ENVIRONMENT')}"
        )

        # POWERTOOLS_LOGGER_LOG_EVENT must reflect debug_mode
        expected_log_event = str(debug_mode).lower()
        assert env_vars.get("POWERTOOLS_LOGGER_LOG_EVENT") == expected_log_event, (
            f"POWERTOOLS_LOGGER_LOG_EVENT: expected {expected_log_event}, "
            f"got {env_vars.get('POWERTOOLS_LOGGER_LOG_EVENT')}"
        )

    @settings(max_examples=30, deadline=None)  # CDK synth time varies per example
    @given(
        func_name=_function_names,
        environment=_environments,
    )
    def test_node_lambda_via_factory_has_event_bus_name(self, func_name: str, environment: str):
        """Node.js Lambdas created via factory-style env injection include EVENT_BUS_NAME.

        This simulates the LambdaFactory._inject_env() pattern by passing
        EVENT_BUS_NAME and ENVIRONMENT in environment_variables, matching
        what the factory does before constructing NodeLambdaProps.
        """
        app = App()
        stack = Stack(app, "TestStack")

        # Simulate factory env injection (LambdaFactory._inject_env)
        factory_env = {
            "EVENT_BUS_NAME": f"{_TEST_RESOURCE_PREFIX}-{environment}-events",
            "ENVIRONMENT": environment,
        }

        bucket = s3.Bucket(stack, "ArtifactBucket")
        NodeLambdaConstruct(
            stack,
            "NodeLambda",
            props=NodeLambdaProps(
                function_name=func_name,
                artifact_bucket=bucket,
                artifact_key="node-lambdas/test/test-fn/abc123/lambda.zip",
                environment=environment,
                environment_variables=factory_env,
                metrics_namespace=_TEST_METRICS_NAMESPACE,
                resource_prefix=_TEST_RESOURCE_PREFIX,
            ),
        )

        template = assertions.Template.from_stack(stack)
        env_vars = _get_lambda_env_vars(template)

        # EVENT_BUS_NAME must be present when injected via factory pattern
        assert "EVENT_BUS_NAME" in env_vars, (
            "EVENT_BUS_NAME missing from Node.js Lambda env vars (factory pattern)"
        )

        # All base required vars must still be present
        assert env_vars.get("NODE_OPTIONS") == "--enable-source-maps"
        assert "POWERTOOLS_SERVICE_NAME" in env_vars
        assert env_vars.get("ENVIRONMENT") == environment
