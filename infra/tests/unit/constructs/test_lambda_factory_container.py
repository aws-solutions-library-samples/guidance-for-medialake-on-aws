"""Unit tests for LambdaFactory.container_function().

Verifies the container-image factory method produces a valid image-packaged
Lambda that references a pre-built ECR image (never a local build), inherits
the factory's env injection + profile handling, and omits the zip-only
Runtime/Handler-string/Layers properties.
"""

import pytest
from aws_cdk import App, Duration, Stack, assertions
from aws_cdk import aws_ecr as ecr

from constructs.compute.container_lambda import ContainerLambdaConstruct
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps

_TEST_METRICS_NAMESPACE = "MediaLake"
_TEST_RESOURCE_PREFIX = "medialake"
_TEST_EVENT_BUS_NAME = "ml-dev-events"
_TEST_ENVIRONMENT = "dev"


def _factory(stack: Stack) -> LambdaFactory:
    return LambdaFactory(
        stack,
        "LambdaFactory",
        props=LambdaFactoryProps(
            environment=_TEST_ENVIRONMENT,
            resource_prefix=_TEST_RESOURCE_PREFIX,
            event_bus_name=_TEST_EVENT_BUS_NAME,
            metrics_namespace=_TEST_METRICS_NAMESPACE,
        ),
    )


class TestContainerFunction:
    """Tests for LambdaFactory.container_function()."""

    @pytest.fixture
    def stack_with_factory(self):
        app = App()
        stack = Stack(app, "TestStack")
        repo = ecr.Repository(
            stack, "NodeImageRepo", repository_name="medialake-dev-pipeline-nodes"
        )
        factory = _factory(stack)
        return stack, factory, repo

    def test_returns_container_lambda_construct(self, stack_with_factory) -> None:
        stack, factory, repo = stack_with_factory

        result = factory.container_function(
            "OfficeToPdf",
            repository=repo,
            image_tag="1.0.0",
            function_name="pipe-office-to-pdf",
        )

        assert isinstance(result, ContainerLambdaConstruct)

    def test_creates_image_packaged_lambda(self, stack_with_factory) -> None:
        """Image functions carry PackageType=Image and no Runtime/Handler string."""
        stack, factory, repo = stack_with_factory

        factory.container_function(
            "OfficeToPdf",
            repository=repo,
            image_tag="1.0.0",
            function_name="pipe-office-to-pdf",
        )

        template = assertions.Template.from_stack(stack)
        fns = template.find_resources("AWS::Lambda::Function")
        image_fns = [v for v in fns.values() if v["Properties"].get("PackageType") == "Image"]
        assert len(image_fns) == 1
        props = image_fns[0]["Properties"]
        # Image functions must not carry a zip Runtime, a string Handler, or Layers.
        assert "Runtime" not in props
        assert "Handler" not in props
        assert "Layers" not in props
        # Code references an ECR image URI (not an S3 zip).
        assert "ImageUri" in props["Code"]

    def test_defaults_to_heavy_profile(self, stack_with_factory) -> None:
        """Container functions default to the HEAVY profile (4096 MB / 15 min)."""
        stack, factory, repo = stack_with_factory

        factory.container_function(
            "OfficeToPdf",
            repository=repo,
            image_tag="1.0.0",
            function_name="pipe-office-to-pdf",
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"PackageType": "Image", "MemorySize": 4096, "Timeout": 900},
        )

    def test_injects_event_bus_name_and_environment(self, stack_with_factory) -> None:
        stack, factory, repo = stack_with_factory

        factory.container_function(
            "OfficeToPdf",
            repository=repo,
            image_tag="1.0.0",
            function_name="pipe-office-to-pdf",
            environment_variables={"FOO": "bar"},
        )

        template = assertions.Template.from_stack(stack)
        fns = template.find_resources("AWS::Lambda::Function")
        image_fn = next(v for v in fns.values() if v["Properties"].get("PackageType") == "Image")
        env_vars = image_fn["Properties"]["Environment"]["Variables"]
        assert env_vars["EVENT_BUS_NAME"] == _TEST_EVENT_BUS_NAME
        assert env_vars["ENVIRONMENT"] == _TEST_ENVIRONMENT
        assert env_vars["FOO"] == "bar"

    def test_memory_and_timeout_override(self, stack_with_factory) -> None:
        stack, factory, repo = stack_with_factory

        factory.container_function(
            "ThreeDThumb",
            repository=repo,
            image_tag="1.2.0",
            function_name="pipe-3d-thumbnail",
            memory_size_mb=3008,
            timeout=Duration.minutes(10),
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"PackageType": "Image", "MemorySize": 3008, "Timeout": 600},
        )

    def test_image_command_override_sets_image_config(self, stack_with_factory) -> None:
        stack, factory, repo = stack_with_factory

        factory.container_function(
            "OfficeToPdf",
            repository=repo,
            image_tag="1.0.0",
            function_name="pipe-office-to-pdf",
            image_command=["handler.handler"],
        )

        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"PackageType": "Image", "ImageConfig": {"Command": ["handler.handler"]}},
        )

    def test_requires_repository(self) -> None:
        app = App()
        stack = Stack(app, "TestStack")
        factory = _factory(stack)

        with pytest.raises(ValueError, match="requires 'repository'"):
            factory.container_function(
                "NoRepo",
                repository=None,  # type: ignore[arg-type]
                image_tag="1.0.0",
                function_name="no-repo",
            )
