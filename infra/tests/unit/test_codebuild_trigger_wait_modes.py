"""Synthesis tests for :class:`CodeBuildTriggerConstruct`'s two waiting modes.

The asynchronous mode exists because of a real deploy failure: the
container-image build trigger reported

    Timed out waiting for build …; last known status IN_PROGRESS

after 15 minutes and rolled back ``PipelineNodeBuildStack`` while the build
itself went on to succeed. A synchronous trigger polls inside one Lambda
invocation, so Lambda's 900 s ceiling is also a ceiling on the build — and a
cold, uncached ``docker build`` per base image and per container node exceeds
it.

These tests pin the parts of that fix that are invisible at runtime until a
deploy is already 15 minutes in: that async mode really wires the framework's
is-complete waiter (a state machine, not a longer Lambda timeout), that the two
entry points are distinct, and that the poller cannot start a build.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk.assertions import Template

from constructs.edge.codebuild_trigger import (
    ASYNC_HANDLER_TIMEOUT_MINUTES,
    ASYNC_WAIT_MAX_MINUTES,
    CodeBuildTriggerConstruct,
    CodeBuildTriggerProps,
)


def _stack() -> Stack:
    return Stack(
        App(),
        "TriggerWaitModesStack",
        env=Environment(account="123456789012", region="us-east-1"),
    )


def _trigger(stack: Stack, **overrides) -> CodeBuildTriggerConstruct:
    project = codebuild.Project(
        stack,
        "Project",
        project_name="ml2-dev-images",
        build_spec=codebuild.BuildSpec.from_object({"version": "0.2"}),
    )
    props_kwargs = {
        "project_name": project.project_name,
        "environment": "dev",
        "resource_prefix": "ml2",
    }
    props_kwargs.update(overrides)
    return CodeBuildTriggerConstruct(stack, "Trigger", props=CodeBuildTriggerProps(**props_kwargs))


def _functions_by_handler(template: Template) -> dict[str, dict]:
    return {
        resource["Properties"]["Handler"]: resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if "Handler" in resource.get("Properties", {})
    }


class TestSynchronousMode:
    """Default behaviour is unchanged: one Lambda, no waiter."""

    def test_it_uses_the_polling_entry_point_with_the_callers_timeout(self):
        stack = _stack()
        _trigger(stack, timeout_minutes=15)
        handlers = _functions_by_handler(Template.from_stack(stack))

        assert handlers["index.handler"]["Timeout"] == 15 * 60
        assert "index.on_event" not in handlers
        assert "index.is_complete" not in handlers

    def test_it_creates_no_waiter_state_machine(self):
        stack = _stack()
        _trigger(stack)

        Template.from_stack(stack).resource_count_is("AWS::StepFunctions::StateMachine", 0)


class TestAsynchronousMode:
    """``wait_timeout_minutes`` moves the waiting out of the Lambda."""

    def test_it_splits_start_from_poll_across_two_entry_points(self):
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)
        handlers = _functions_by_handler(Template.from_stack(stack))

        assert "index.on_event" in handlers
        assert "index.is_complete" in handlers
        # The polling entry point must NOT be wired up in async mode: it blocks
        # for the whole build, which is exactly what we are moving off Lambda.
        assert "index.handler" not in handlers

    def test_neither_lambda_carries_the_build_wait(self):
        """Both functions make one API call, so neither needs a long timeout.

        A long timeout here would be the tell that the wait is still happening
        inside a Lambda.
        """
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)
        handlers = _functions_by_handler(Template.from_stack(stack))

        expected = ASYNC_HANDLER_TIMEOUT_MINUTES * 60
        assert handlers["index.on_event"]["Timeout"] == expected
        assert handlers["index.is_complete"]["Timeout"] == expected

    def test_the_framework_waiter_is_a_state_machine(self):
        """The wait is bounded by Step Functions, not by Lambda's 900 s."""
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)

        Template.from_stack(stack).resource_count_is("AWS::StepFunctions::StateMachine", 1)

    def test_the_waiter_covers_the_full_requested_window(self):
        """Retry attempts × interval must span ``wait_timeout_minutes``.

        The framework encodes ``total_timeout`` as a retry count on the
        is-complete task, so an interval/attempts pair that stops short would
        silently reintroduce a premature "timed out" — the failure this whole
        mode exists to remove.
        """
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)
        template = Template.from_stack(stack)

        (machine,) = template.find_resources("AWS::StepFunctions::StateMachine").values()
        definition = str(machine["Properties"].get("DefinitionString"))

        # Rendered as {"IntervalSeconds": N, "MaxAttempts": M, "BackoffRate": 1}
        interval = int(definition.split('"IntervalSeconds":')[1].split(",")[0])
        max_attempts = int(definition.split('"MaxAttempts":')[1].split(",")[0])

        assert interval * max_attempts >= ASYNC_WAIT_MAX_MINUTES * 60

    def test_the_poller_cannot_start_a_build(self):
        """Least privilege, and a duplicate-build guard.

        The framework re-invokes the is-complete handler many times. If it could
        call StartBuild, one retry would launch a second build racing the first
        for the same ECR tags and SSM parameters.
        """
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)
        template = Template.from_stack(stack)

        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        poll_only = [
            statement
            for statement in statements
            if statement.get("Action") == "codebuild:BatchGetBuilds"
        ]
        assert poll_only, f"Expected a BatchGetBuilds-only statement; got {statements}"

    def test_the_two_lambdas_get_distinct_names(self):
        """Distinct names, or the second function collides with the first.

        The shared functions are named after the stack (which already carries the
        ``{prefix}-{env}-`` stem), so the suffix is what tells them apart.
        """
        stack = _stack()
        _trigger(stack, wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES)
        handlers = _functions_by_handler(Template.from_stack(stack))

        start = handlers["index.on_event"]["FunctionName"]
        poll = handlers["index.is_complete"]["FunctionName"]
        assert start == f"TriggerWaitModesStack-cb-trigger-async{ASYNC_WAIT_MAX_MINUTES}"
        assert poll == f"TriggerWaitModesStack-cb-poll-async{ASYNC_WAIT_MAX_MINUTES}"

    def test_a_resolved_project_name_keeps_the_prefix_leading(self):
        """The deprovision sweeper globs ``{prefix}-{env}-*``, so suffix, never prefix."""
        assert (
            CodeBuildTriggerConstruct._trigger_function_name("ml2-dev-images", suffix="cb-poll")
            == "ml2-dev-images-cb-poll"
        )


class TestPropValidation:
    """Both ceilings are enforced at synth, where the message can name the prop."""

    def test_wait_timeout_above_the_provider_ceiling_is_rejected(self):
        with pytest.raises(ValueError, match="wait_timeout_minutes must be 1..60"):
            CodeBuildTriggerProps(
                project_name="ml2-dev-images",
                environment="dev",
                resource_prefix="ml2",
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES + 1,
            )

    def test_synchronous_timeout_above_the_lambda_ceiling_is_rejected(self):
        with pytest.raises(ValueError, match="timeout_minutes must be 1..15"):
            CodeBuildTriggerProps(
                project_name="ml2-dev-images",
                environment="dev",
                resource_prefix="ml2",
                timeout_minutes=25,
            )


def _project(stack: Stack, cid: str, name: str | None) -> codebuild.Project:
    return codebuild.Project(
        stack,
        cid,
        project_name=name,
        build_spec=codebuild.BuildSpec.from_object({"version": "0.2"}),
    )


def _props(project: codebuild.Project, **overrides) -> CodeBuildTriggerProps:
    kwargs = {"project_name": project.project_name, "environment": "dev", "resource_prefix": "ml2"}
    kwargs.update(overrides)
    return CodeBuildTriggerProps(**kwargs)


class TestSharedProvider:
    """Every trigger in a stack with the same settings shares one set of Lambdas.

    The handler reads ``ProjectName`` from the event, so a Lambda, role and Provider
    per build were duplication — LayerBuildStack alone had 32 trigger roles.
    """

    def test_triggers_with_the_same_mode_share_one_handler_and_provider(self):
        stack = _stack()
        for i in range(3):
            CodeBuildTriggerConstruct(
                stack, f"T{i}", props=_props(_project(stack, f"P{i}", f"ml2-dev-p{i}"))
            )
        template = Template.from_stack(stack)

        assert list(_functions_by_handler(template)).count("index.handler") == 1
        tokens = {
            str(r["Properties"]["ServiceToken"])
            for r in template.find_resources("AWS::CloudFormation::CustomResource").values()
        }
        assert len(template.find_resources("AWS::CloudFormation::CustomResource")) == 3
        assert len(tokens) == 1

    def test_sync_and_async_triggers_get_separate_providers(self):
        stack = _stack()
        CodeBuildTriggerConstruct(stack, "Sync", props=_props(_project(stack, "A", "ml2-dev-a")))
        CodeBuildTriggerConstruct(
            stack,
            "Async",
            props=_props(
                _project(stack, "B", "ml2-dev-b"), wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES
            ),
        )
        handlers = _functions_by_handler(Template.from_stack(stack))
        assert {"index.handler", "index.on_event", "index.is_complete"} <= set(handlers)

    def test_prefixed_projects_are_covered_by_one_prefix_scoped_statement(self):
        """No per-project grant for a project that carries the ``{prefix}-{env}-`` stem."""
        stack = _stack()
        for i in range(3):
            CodeBuildTriggerConstruct(
                stack, f"T{i}", props=_props(_project(stack, f"P{i}", f"ml2-dev-p{i}"))
            )
        resources = [
            str(s["Resource"])
            for p in Template.from_stack(stack).find_resources("AWS::IAM::Policy").values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if "codebuild:StartBuild" in s["Action"]
        ]
        assert resources == ["arn:aws:codebuild:us-east-1:123456789012:project/ml2-dev-*"], (
            resources
        )

    def test_an_unprefixed_project_gets_an_exact_grant_its_trigger_waits_for(self):
        """A CDK-generated name escapes the prefix statement, so it is granted by ARN,
        and the custom resource must not run before that grant exists."""
        stack = _stack()
        CodeBuildTriggerConstruct(stack, "T", props=_props(_project(stack, "P", None)))
        template = Template.from_stack(stack)

        grants = {
            lid: p
            for lid, p in template.find_resources("AWS::IAM::Policy").items()
            if "ProjectGrant" in lid
        }
        assert len(grants) == 1
        (cr,) = template.find_resources("AWS::CloudFormation::CustomResource").values()
        assert set(grants) <= set(cr.get("DependsOn", []))


class TestBuildOverrides:
    """``EnvironmentVariables`` / ``SourceLocation`` reach StartBuild unchanged.

    Connector version builds (VERSION, SOURCE_HASH, per-version S3 source) and the UI
    build (its config env) depend on this, now that they use the shared handler.
    """

    @staticmethod
    def _module():
        namespace: dict = {}
        exec(compile(CodeBuildTriggerConstruct._get_handler_code(), "index", "exec"), namespace)
        return namespace

    def test_no_overrides_by_default(self):
        assert self._module()["_build_overrides"]({"ProjectName": "p"}) == {}

    def test_environment_and_source_overrides(self):
        overrides = self._module()["_build_overrides"](
            {
                "ProjectName": "p",
                "EnvironmentVariables": {"VERSION": "3.3.0", "SOURCE_HASH": "abc"},
                "SourceLocation": "bucket/key.zip",
            }
        )
        assert overrides == {
            "environmentVariablesOverride": [
                {"name": "SOURCE_HASH", "value": "abc", "type": "PLAINTEXT"},
                {"name": "VERSION", "value": "3.3.0", "type": "PLAINTEXT"},
            ],
            "sourceTypeOverride": "S3",
            "sourceLocationOverride": "bucket/key.zip",
        }

    def test_the_properties_are_rendered_on_the_resource(self):
        stack = _stack()
        project = _project(stack, "P", "ml2-dev-p")
        CodeBuildTriggerConstruct(
            stack,
            "T",
            props=_props(
                project,
                environment_variables={"VERSION": "1.0.0"},
                source_location="b/k.zip",
                extra_properties={"Version": "1.0.0"},
            ),
        )
        (cr,) = (
            Template.from_stack(stack)
            .find_resources("AWS::CloudFormation::CustomResource")
            .values()
        )
        assert cr["Properties"]["EnvironmentVariables"] == {"VERSION": "1.0.0"}
        assert cr["Properties"]["SourceLocation"] == "b/k.zip"
        assert cr["Properties"]["Version"] == "1.0.0"


class TestNestedStackNames:
    """A nested stack's ``stack_name`` is a token that resolves to
    ``{parent}-{nestedLogicalId}-{random}``, well past 64 characters; using it for the
    shared functions' names failed the LangGraph runtime's first deploy with
    "Member must have length less than or equal to 64"."""

    def _nested_template(self) -> Template:
        from aws_cdk import NestedStack

        parent = _stack()
        nested = NestedStack(parent, "AVeryLongNestedStackNameThatResolvesPastTheLimit")
        _trigger(nested, wait_timeout_minutes=60)
        return Template.from_stack(nested)

    def test_every_function_name_is_a_literal_within_64_characters(self) -> None:
        for fn in self._nested_template().find_resources("AWS::Lambda::Function").values():
            name = fn["Properties"].get("FunctionName")
            if name is None:
                continue  # CDK-generated provider framework functions
            assert isinstance(name, str), name
            assert len(name) <= 64, name
            # Led by the root stack name, which carries {prefix}-{env}- in real stacks.
            assert name.startswith("TriggerWaitModesStack-"), name

    def test_the_names_differ_per_nested_stack(self) -> None:
        from aws_cdk import NestedStack

        parent = _stack()
        nested = [NestedStack(parent, nid) for nid in ("NestedOne", "NestedTwo")]
        for n in nested:
            _trigger(n, wait_timeout_minutes=60)
        names = [
            {
                json.dumps(f["Properties"].get("FunctionName"))
                for f in Template.from_stack(n).find_resources("AWS::Lambda::Function").values()
                if f["Properties"].get("FunctionName") is not None
            }
            for n in nested
        ]
        assert names[0] and not names[0] & names[1]
