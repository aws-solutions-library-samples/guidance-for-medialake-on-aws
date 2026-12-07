"""Python package builds fall back to EC2 compute where CodeBuild has no Lambda compute.

Found live: a ca-central-1 deploy rolled back the whole LayerBuildStack because every
layer project asked for BUILD_LAMBDA_1GB, which CodeBuild refuses at create time there
("LambdaCompute feature is not supported in region: ca-central-1").
"""

from __future__ import annotations

import aws_cdk as cdk
import pytest
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Match, Template

from constants import Regions
from constructs.compute.python_build_environment import (
    lambda_compute_available,
    pin_python_runtime,
)
from constructs.domain.connector_build_project import (
    ConnectorBuildProjectConstruct,
    ConnectorBuildProjectProps,
)


def _connector_template(region: str | None) -> dict:
    app = cdk.App()
    env = cdk.Environment(account="111111111111", region=region) if region else None
    stack = cdk.Stack(app, "TestStack", env=env)
    table = dynamodb.Table(
        stack,
        "Versions",
        partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
        sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
    )
    ConnectorBuildProjectConstruct(
        stack,
        "Build",
        ConnectorBuildProjectProps(
            connector_type="s3",
            environment="dev",
            resource_prefix="ml2",
            artifact_bucket=s3.Bucket(stack, "Artifacts"),
            version_table=table,
            python_version="3.13",
            architecture="arm64",
        ),
    )
    return Template.from_stack(stack)


def test_lambda_compute_regions_keep_lambda_compute():
    template = _connector_template("us-east-1")
    template.has_resource_properties(
        "AWS::CodeBuild::Project",
        {"Environment": Match.object_like({"ComputeType": "BUILD_LAMBDA_1GB"})},
    )


def test_other_regions_build_on_ec2_with_python_pinned():
    template = _connector_template("ca-central-1")
    projects = template.find_resources("AWS::CodeBuild::Project")
    assert projects
    for project in projects.values():
        env = project["Properties"]["Environment"]
        assert env["ComputeType"] == "BUILD_GENERAL1_SMALL"
        assert env["Type"] == "ARM_CONTAINER"
        spec = project["Properties"]["Source"]["BuildSpec"]
        # The standard image's default Python is not 3.13; wheels built under it
        # would not import in a python3.13 Lambda.
        assert '"runtime-versions": {\n      "python": "3.13"' in spec or (
            '"runtime-versions"' in spec and '"python": "3.13"' in spec
        )


def test_env_agnostic_stacks_keep_lambda_compute():
    app = cdk.App()
    assert lambda_compute_available(cdk.Stack(app, "Agnostic")) is True


@pytest.mark.parametrize("region", ["ca-central-1", "eu-west-2", "ap-northeast-2"])
def test_known_unsupported_regions_are_not_listed(region):
    assert region not in Regions.CODEBUILD_LAMBDA_COMPUTE


def test_pin_does_not_mutate_the_shared_spec():
    spec = {"version": "0.2", "phases": {"install": {"commands": ["python --version"]}}}
    pinned = pin_python_runtime(spec, "3.13")
    assert pinned["phases"]["install"]["runtime-versions"] == {"python": "3.13"}
    assert "runtime-versions" not in spec["phases"]["install"]
