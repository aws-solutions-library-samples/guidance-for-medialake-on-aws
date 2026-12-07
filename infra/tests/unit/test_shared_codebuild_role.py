"""Builds that share a key share one CodeBuild service role.

Pins the shape behind the S3/TAMS connector, arm64/x86 image, node/trigger zip and
ONNX/audio staging pairs: one role per stack per key, each project's grants still
landing on it, and a different key getting a different role.
"""

from __future__ import annotations

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk.assertions import Template

from constructs.compute.shared_codebuild_role import shared_codebuild_role


def _project(stack: Stack, cid: str, key: str) -> codebuild.Project:
    project = codebuild.Project(
        stack,
        cid,
        build_spec=codebuild.BuildSpec.from_object({"version": "0.2"}),
        role=shared_codebuild_role(stack, key, "test"),
    )
    project.add_to_role_policy(
        iam.PolicyStatement(
            actions=["ssm:GetParameter"], resources=[f"arn:aws:ssm:::parameter/{cid}"]
        )
    )
    return project


def _stack() -> Stack:
    return Stack(App(), "S", env=Environment(account="123456789012", region="us-east-1"))


def test_projects_with_one_key_share_a_role_and_its_policy_holds_both_grants():
    stack = _stack()
    _project(stack, "A", "K")
    _project(stack, "B", "K")
    template = Template.from_stack(stack)

    template.resource_count_is("AWS::IAM::Role", 1)
    resources = str(template.find_resources("AWS::IAM::Policy"))
    assert "parameter/A" in resources and "parameter/B" in resources


def test_a_different_key_gets_a_different_role():
    stack = _stack()
    _project(stack, "A", "K1")
    _project(stack, "B", "K2")
    Template.from_stack(stack).resource_count_is("AWS::IAM::Role", 2)
