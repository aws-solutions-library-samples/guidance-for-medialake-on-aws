"""CDK synthesis tests for :class:`PipelineNodeImageBuild`'s SSM grant.

The buildspec this construct runs writes to TWO SSM path segments, and shipping a grant
for only one of them is a failure mode that costs the whole stack: pass 1 builds and pushes
the base container image to ECR — minutes of ARM64 docker work — and only then calls
``PutParameter`` to record the digest. An AccessDenied there fails the custom resource,
which rolls the stack back having already done the expensive half. Found on the first real
deploy of this stack, against a live account.

Covers: the `pipeline-images` + `pipeline-nodes` SSM scoping documented in
``layers/build_config/buildspec-pipeline-node-images.yml``.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_s3_assets as s3_assets

from constructs.content.pipeline_node_image_build import (
    PipelineNodeImageBuild,
    PipelineNodeImageBuildProps,
)

TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"


@pytest.fixture
def stack() -> Stack:
    return Stack(App(), "TestPipelineNodeImageBuildStack")


@pytest.fixture
def source_asset(stack: Stack, tmp_path_factory: pytest.TempPathFactory) -> s3_assets.Asset:
    """A tiny deterministic asset, so the unit test does not bundle the whole repo."""
    asset_dir = tmp_path_factory.mktemp("pipeline-node-image-build-src")
    buildspec_dir = asset_dir / "layers" / "build_config"
    buildspec_dir.mkdir(parents=True)
    (buildspec_dir / "buildspec-pipeline-node-images.yml").write_text(
        "version: 0.2\nphases:\n  build:\n    commands:\n      - echo noop\n",
        encoding="utf-8",
    )
    return s3_assets.Asset(stack, "SourceAsset", path=str(asset_dir))


@pytest.fixture
def build(stack: Stack, source_asset: s3_assets.Asset) -> PipelineNodeImageBuild:
    return PipelineNodeImageBuild(
        stack,
        "PipelineNodeImageBuild",
        props=PipelineNodeImageBuildProps(
            resource_prefix=TEST_RESOURCE_PREFIX,
            environment=TEST_ENVIRONMENT,
            repository=ecr.Repository(stack, "Repo"),
            source_asset=source_asset,
        ),
    )


def _ssm_write_resources(stack: Stack, build: PipelineNodeImageBuild) -> str:
    """The rendered resource list of the statement granting ssm:PutParameter."""
    template = assertions.Template.from_stack(stack)
    policies = template.find_resources("AWS::IAM::Policy")
    for policy in policies.values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement.get("Action")
            actions = actions if isinstance(actions, list) else [actions]
            if "ssm:PutParameter" in actions:
                return json.dumps(statement.get("Resource"))
    raise AssertionError("no statement grants ssm:PutParameter")


class TestTheSsmGrantCoversEveryPathTheBuildspecWrites:
    def test_the_base_image_path_is_granted(
        self, stack: Stack, build: PipelineNodeImageBuild
    ) -> None:
        """Pass 1 records each BASE image's digest under `pipeline-images/`. Without this
        the ARM64 build succeeds, the push succeeds, and the stack rolls back on the
        parameter write — the most expensive possible way to fail."""
        resources = _ssm_write_resources(stack, build)
        assert f"{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipeline-images/*" in resources

    def test_the_node_image_path_is_granted(
        self, stack: Stack, build: PipelineNodeImageBuild
    ) -> None:
        resources = _ssm_write_resources(stack, build)
        assert f"{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipeline-nodes/*" in resources

    def test_the_two_paths_stay_separate_rather_than_one_wildcard(
        self, stack: Stack, build: PipelineNodeImageBuild
    ) -> None:
        """Deliberately NOT `/{prefix}/{env}/*`. The two segments are kept apart so a base
        image whose id matched a node id cannot overwrite that node's image-uri — the same
        separation `test_base_ssm_paths_do_not_collide_with_node_paths` enforces in the
        buildspec. Widening to one wildcard would fix the AccessDenied and reintroduce the
        collision."""
        resources = _ssm_write_resources(stack, build)
        assert f"parameter/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/*" not in resources
