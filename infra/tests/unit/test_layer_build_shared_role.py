"""Python layer-build CodeBuild projects in a stack share one service role.

LayerBuildStack builds ~39 Python layers and each project used to mint its own
role with the same statements. These tests pin the shared shape: one role, no
per-project policy growth (the IAM inline-policy size limit), project ordered
after the role's policy, and logs/report groups scoped to the deployment prefix.
"""

from __future__ import annotations

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constructs.compute.layer_build_config import LayerBuildConfig
from constructs.compute.layer_build_project import (
    LayerBuildProjectConstruct,
    LayerBuildProjectProps,
)


def _template(n: int) -> Template:
    stack = Stack(
        App(), "LayerRoleStack", env=Environment(account="123456789012", region="us-east-1")
    )
    bucket = s3.Bucket(stack, "Artifacts")
    for i in range(n):
        LayerBuildProjectConstruct(
            stack,
            f"Layer{i}",
            props=LayerBuildProjectProps(
                config=LayerBuildConfig(
                    layer_name=f"layer{i}",
                    python_version="3.13",
                    architecture="arm64",
                    environment="dev",
                    resource_prefix="ml2",
                ),
                artifact_bucket=bucket,
            ),
        )
    return Template.from_stack(stack)


def test_many_layer_projects_share_one_role():
    template = _template(5)
    roles = {
        p["Properties"]["ServiceRole"]["Fn::GetAtt"][0]
        for p in template.find_resources("AWS::CodeBuild::Project").values()
    }
    assert len(roles) == 1
    template.resource_count_is("AWS::IAM::Role", 1)


def test_the_role_policy_does_not_grow_per_project():
    """Per-project logs/report statements would hit the 10 KB inline limit at ~40 projects."""

    def size(t: Template) -> int:
        return sum(len(str(p)) for p in t.find_resources("AWS::IAM::Policy").values())

    assert size(_template(10)) == size(_template(2))


def test_logs_and_reports_are_scoped_to_the_deployment_prefix():
    statements = [
        s
        for p in _template(1).find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    by_sid = {s.get("Sid"): s for s in statements}
    assert by_sid["CodeBuildLogs"]["Resource"].endswith(":log-group:/aws/codebuild/ml2-dev-*")
    assert by_sid["CodeBuildReports"]["Resource"].endswith(":report-group/ml2-dev-*")


def test_projects_wait_for_the_role_policy():
    template = _template(2)
    policy = next(iter(template.find_resources("AWS::IAM::Policy")))
    for project in template.find_resources("AWS::CodeBuild::Project").values():
        assert policy in project.get("DependsOn", [])
