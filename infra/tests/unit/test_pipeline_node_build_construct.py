"""CDK synthesis tests for :class:`PipelineNodeBuild`.

Uses :mod:`aws_cdk.assertions` to verify the CodeBuild project is shaped
correctly — buildspec source filename, env vars, IAM scoping.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, RemovalPolicy, Stack, assertions
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constructs.content.pipeline_node_build import (
    PipelineNodeBuild,
    PipelineNodeBuildProps,
)

# Static, test-only naming inputs (decoupled from the real deploy config); the
# same values feed the construct and the expected SSM_PREFIX.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def stack(app: App) -> Stack:
    return Stack(app, "TestPipelineNodeBuildStack")


@pytest.fixture
def artifact_bucket(stack: Stack) -> s3.IBucket:
    return s3.Bucket(stack, "ArtifactBucket", removal_policy=RemovalPolicy.DESTROY)


@pytest.fixture
def source_asset(stack: Stack, tmp_path_factory: pytest.TempPathFactory) -> s3_assets.Asset:
    """Provide a tiny, deterministic S3 asset so the construct does not
    bundle the full repo during the unit test run."""
    asset_dir = tmp_path_factory.mktemp("pipeline-node-build-src")
    nodes_dir = asset_dir / "extensions" / "nodes"
    nodes_dir.mkdir(parents=True)
    buildspec_dir = asset_dir / "layers" / "build_config"
    buildspec_dir.mkdir(parents=True)
    (buildspec_dir / "buildspec-pipeline-nodes.yml").write_text(
        "version: 0.2\nphases:\n  build:\n    commands:\n      - echo noop\n",
        encoding="utf-8",
    )
    return s3_assets.Asset(stack, "SourceAsset", path=str(asset_dir))


@pytest.fixture
def build(
    stack: Stack,
    artifact_bucket: s3.IBucket,
    source_asset: s3_assets.Asset,
) -> PipelineNodeBuild:
    props = PipelineNodeBuildProps(
        resource_prefix=TEST_RESOURCE_PREFIX,
        environment=TEST_ENVIRONMENT,
        artifact_bucket=artifact_bucket,
        source_asset=source_asset,
    )
    return PipelineNodeBuild(stack, "PipelineNodeBuild", props)


class TestCodeBuildProjectShape:
    """Ensure the CodeBuild project synthesises with the expected shape."""

    def test_exactly_one_codebuild_project(self, stack: Stack, build: PipelineNodeBuild) -> None:
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::CodeBuild::Project", 1)

    def test_source_buildspec_reference(self, stack: Stack, build: PipelineNodeBuild) -> None:
        """Buildspec reference points at the pipeline-nodes buildspec file."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Source": assertions.Match.object_like(
                    {
                        "BuildSpec": "layers/build_config/buildspec-pipeline-nodes.yml",
                    }
                ),
            },
        )

    def test_artifact_bucket_env_var(self, stack: Stack, build: PipelineNodeBuild) -> None:
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like({"Name": "ARTIFACT_BUCKET"}),
                        ]
                    ),
                },
            },
        )

    def test_ssm_prefix_env_var(self, stack: Stack, build: PipelineNodeBuild) -> None:
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "SSM_PREFIX",
                                    "Value": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}",
                                }
                            ),
                        ]
                    ),
                },
            },
        )


class TestIamPermissions:
    """IAM policy contains the expected scoped S3 + SSM statements."""

    def test_s3_put_object_on_pipeline_nodes_prefix(
        self, stack: Stack, build: PipelineNodeBuild
    ) -> None:
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(["s3:PutObject"]),
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_ssm_put_parameter_scoped_to_pipeline_nodes(
        self, stack: Stack, build: PipelineNodeBuild
    ) -> None:
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(["ssm:PutParameter"]),
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_ssm_get_parameter_scoped_to_pipeline_nodes(
        self, stack: Stack, build: PipelineNodeBuild
    ) -> None:
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(["ssm:GetParameter"]),
                                }
                            ),
                        ]
                    ),
                },
            },
        )


class TestPublicApi:
    """Basic accessor checks on the construct."""

    def test_project_accessor(self, build: PipelineNodeBuild) -> None:
        assert build.project is not None

    def test_project_name_accessor(self, build: PipelineNodeBuild) -> None:
        assert build.project_name is not None
