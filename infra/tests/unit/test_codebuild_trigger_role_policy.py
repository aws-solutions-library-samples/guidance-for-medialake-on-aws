"""Every CodeBuild trigger waits for its project's role policy.

A source-asset change rewrites the project role's DefaultPolicy (the asset read grant)
in the same deployment as the trigger's re-run. A build started first fails
DOWNLOAD_SOURCE with AccessDenied (seen on OnnxRuntimeStack) and rolls the stack back.
"""

from __future__ import annotations

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constructs.edge.codebuild_trigger import CodeBuildTriggerConstruct, CodeBuildTriggerProps

ENV = Environment(account="123456789012", region="us-east-1")


def _project(stack: Stack, name: str, *, role: iam.IRole | None = None) -> codebuild.Project:
    bucket = s3.Bucket.from_bucket_name(stack, f"{name}Source", "source-bucket")
    return codebuild.Project(
        stack,
        name,
        source=codebuild.Source.s3(bucket=bucket, path="source.zip"),
        role=role,
        build_spec=codebuild.BuildSpec.from_object({"version": "0.2"}),
    )


def _trigger(stack: Stack, cid: str, project: codebuild.Project) -> CodeBuildTriggerConstruct:
    return CodeBuildTriggerConstruct(
        stack,
        cid,
        props=CodeBuildTriggerProps(
            project_name=project.project_name, environment="dev", resource_prefix="ml2"
        ),
    )


def _depends_on(template: dict, trigger: CodeBuildTriggerConstruct) -> set[str]:
    logical = Stack.of(trigger).get_logical_id(trigger.resource.node.default_child)
    return set(template["Resources"][logical].get("DependsOn", []))


def _policy_ids(template: dict) -> set[str]:
    return {rid for rid, r in template["Resources"].items() if r["Type"] == "AWS::IAM::Policy"}


def test_a_trigger_waits_for_its_projects_role_policy() -> None:
    stack = Stack(App(), "TriggerRolePolicy", env=ENV)
    project = _project(stack, "Project")
    trigger = _trigger(stack, "Trigger", project)

    template = Template.from_stack(stack).to_json()

    policy = Stack.of(project).get_logical_id(
        project.role.node.find_child("DefaultPolicy").node.default_child  # type: ignore[union-attr]
    )
    assert policy in _policy_ids(template)
    assert policy in _depends_on(template, trigger)


def test_a_shared_role_policy_is_waited_for_by_every_trigger() -> None:
    stack = Stack(App(), "TriggerSharedRolePolicy", env=ENV)
    role = iam.Role(stack, "Shared", assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"))
    first = _trigger(stack, "First", _project(stack, "A", role=role))
    second = _trigger(stack, "Second", _project(stack, "B", role=role))

    template = Template.from_stack(stack).to_json()

    policy = stack.get_logical_id(role.node.find_child("DefaultPolicy").node.default_child)
    assert policy in _depends_on(template, first)
    assert policy in _depends_on(template, second)


def test_a_project_in_another_stack_adds_no_cross_stack_dependency() -> None:
    app = App()
    builds = Stack(app, "Builds", env=ENV)
    project = _project(builds, "Project")
    consumer = Stack(app, "Consumer", env=ENV)
    _trigger(consumer, "Trigger", project)

    assert builds not in consumer.dependencies
