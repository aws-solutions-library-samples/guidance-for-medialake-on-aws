"""A build trigger reads back what its build was supposed to write.

A CodeBuild run can report SUCCEEDED and still leave its SSM output on the seeded
placeholder (it skipped the publish step, wrote another path, or CloudFormation re-seeded
the parameter after the build). The deploy then goes green and the first consumer fails
far away: ``CreateFunction`` rejects ``arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1``,
or a container node is created from ``IMAGE-NOT-YET-PUBLISHED-BY-BUILD:...``.

So a trigger given ``postcondition_parameters`` reads each one after the build succeeds
and fails the custom resource when one is missing or still starts with a value in
``BuildPlaceholders.FORBIDDEN_PREFIXES``. These tests pin the synthesized wiring and run
the handler's check against stub clients.
"""

from __future__ import annotations

import sys
import types

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk.assertions import Template
from botocore.exceptions import ClientError

from constants import BuildPlaceholders
from constructs.edge.codebuild_trigger import CodeBuildTriggerConstruct, CodeBuildTriggerProps

_PARAM = "/ml2/dev/layers/shared-utilities/python3.13/arm64/arn"
_REAL_ARN = "arn:aws:lambda:us-east-1:123456789012:layer:ml2-dev-shared-utilities:7"


def _stack() -> Stack:
    return Stack(
        App(),
        "TriggerPostconditionStack",
        env=Environment(account="123456789012", region="us-east-1"),
    )


def _trigger(stack: Stack, **overrides) -> CodeBuildTriggerConstruct:
    project = codebuild.Project(
        stack,
        "Project",
        project_name="ml2-dev-layer",
        build_spec=codebuild.BuildSpec.from_object({"version": "0.2"}),
    )
    kwargs = {"project_name": project.project_name, "environment": "dev", "resource_prefix": "ml2"}
    kwargs.update(overrides)
    return CodeBuildTriggerConstruct(stack, "Trigger", props=CodeBuildTriggerProps(**kwargs))


def _trigger_properties(template: Template) -> dict:
    (resource,) = [
        r
        for r in template.to_json()["Resources"].values()
        if "ProjectName" in (r.get("Properties") or {})
    ]
    return resource["Properties"]


def _statements_with(template: Template, action: str) -> list[dict]:
    found = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for st in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            if action in actions:
                found.append(st)
    return found


# --- synthesized wiring ------------------------------------------------------------


class TestSynth:
    def test_postconditions_and_prefixes_are_rendered(self):
        stack = _stack()
        _trigger(stack, postcondition_parameters=[_PARAM])
        props = _trigger_properties(Template.from_stack(stack))
        assert props["PostconditionParameters"] == [_PARAM]
        assert props["PlaceholderPrefixes"] == list(BuildPlaceholders.FORBIDDEN_PREFIXES)

    def test_no_postconditions_renders_nothing_new(self):
        """A trigger without postconditions keeps its old properties (no re-trigger)."""
        stack = _stack()
        _trigger(stack)
        props = _trigger_properties(Template.from_stack(stack))
        assert "PostconditionParameters" not in props
        assert "PlaceholderPrefixes" not in props

    def test_parameters_can_be_added_after_construction(self):
        stack = _stack()
        trigger = _trigger(stack, postcondition_parameters=[_PARAM])
        trigger.require_written(["/ml2/dev/other/arn", _PARAM])
        props = _trigger_properties(Template.from_stack(stack))
        assert props["PostconditionParameters"] == [_PARAM, "/ml2/dev/other/arn"]

    @pytest.mark.parametrize("wait", [None, 30])
    def test_the_reading_lambda_may_get_the_deployments_own_parameters(self, wait):
        stack = _stack()
        _trigger(stack, postcondition_parameters=[_PARAM], wait_timeout_minutes=wait)
        statements = _statements_with(Template.from_stack(stack), "ssm:GetParameter")
        # sync: the one handler reads; async: only the poller reads (it sees SUCCEEDED).
        assert len(statements) == 1
        resource = statements[0]["Resource"]
        rendered = str(resource)
        assert "parameter/ml2/dev/*" in rendered
        assert statements[0]["Action"] == "ssm:GetParameter"


# --- the handler's check -----------------------------------------------------------


class _Ssm:
    def __init__(self, values: dict[str, str]):
        self.values = values

    def get_parameter(self, Name):
        if Name not in self.values:
            raise ClientError({"Error": {"Code": "ParameterNotFound"}}, "GetParameter")
        return {"Parameter": {"Name": Name, "Value": self.values[Name]}}


class _CodeBuild:
    def __init__(self, status="SUCCEEDED"):
        self.status = status

    def batch_get_builds(self, ids):
        return {"builds": [{"id": ids[0], "buildStatus": self.status}]}

    def start_build(self, **kw):
        return {"build": {"id": "b-1"}}


def _handler_ns(ssm_values: dict[str, str], status="SUCCEEDED") -> dict:
    clients = {"codebuild": _CodeBuild(status), "ssm": _Ssm(ssm_values)}
    fake = types.ModuleType("boto3")
    fake.client = lambda service, **kw: clients[service]
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(CodeBuildTriggerConstruct._get_handler_code(), "index", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    return ns


_PREFIXES = list(BuildPlaceholders.FORBIDDEN_PREFIXES)


def _event(names, request="Create"):
    return {
        "RequestType": request,
        "PhysicalResourceId": "b-1",
        "ResourceProperties": {
            "ProjectName": "ml2-dev-layer",
            "PostconditionParameters": names,
            "PlaceholderPrefixes": _PREFIXES,
        },
    }


class TestPlaceholderViolations:
    def test_real_values_pass(self):
        check = _handler_ns({})["placeholder_violations"]
        assert check({_PARAM: _REAL_ARN}, _PREFIXES) == []

    def test_a_layer_placeholder_is_reported(self):
        check = _handler_ns({})["placeholder_violations"]
        out = check({_PARAM: BuildPlaceholders.LAYER_ARN}, _PREFIXES)
        assert len(out) == 1 and _PARAM in out[0]

    def test_an_image_placeholder_is_reported(self):
        check = _handler_ns({})["placeholder_violations"]
        value = f"{BuildPlaceholders.IMAGE_URI_PREFIX}onnx@1.0"
        assert check({"/ml2/dev/pipeline-images/onnx/1.0/image-uri": value}, _PREFIXES)

    def test_a_missing_parameter_is_reported(self):
        check = _handler_ns({})["placeholder_violations"]
        out = check({_PARAM: None}, _PREFIXES)
        assert out == [f"{_PARAM} (missing)"]


class TestAfterTheBuild:
    def test_async_complete_passes_when_written(self):
        ns = _handler_ns({_PARAM: _REAL_ARN})
        assert ns["is_complete"](_event([_PARAM]), None)["IsComplete"] is True

    def test_async_complete_fails_on_a_placeholder(self):
        ns = _handler_ns({_PARAM: BuildPlaceholders.LAYER_ARN})
        with pytest.raises(Exception, match="placeholder"):
            ns["is_complete"](_event([_PARAM]), None)

    def test_async_complete_fails_on_a_missing_parameter(self):
        ns = _handler_ns({})
        with pytest.raises(Exception, match="missing"):
            ns["is_complete"](_event([_PARAM]), None)

    def test_sync_handler_fails_on_a_placeholder(self):
        ns = _handler_ns({_PARAM: BuildPlaceholders.LAYER_ARN})
        ns["time"] = types.SimpleNamespace(sleep=lambda s: None)
        context = types.SimpleNamespace(get_remaining_time_in_millis=lambda: 900_000)
        with pytest.raises(Exception, match="placeholder"):
            ns["handler"](_event([_PARAM]), context)

    def test_sync_handler_passes_when_written(self):
        ns = _handler_ns({_PARAM: _REAL_ARN})
        ns["time"] = types.SimpleNamespace(sleep=lambda s: None)
        context = types.SimpleNamespace(get_remaining_time_in_millis=lambda: 900_000)
        assert ns["handler"](_event([_PARAM]), context)["Data"]["BuildStatus"] == "SUCCEEDED"

    def test_no_postconditions_reads_nothing(self):
        ns = _handler_ns({})
        event = _event([])
        del event["ResourceProperties"]["PostconditionParameters"]
        assert ns["is_complete"](event, None)["IsComplete"] is True

    def test_a_failed_build_is_reported_as_the_build_failure(self):
        ns = _handler_ns({_PARAM: BuildPlaceholders.LAYER_ARN}, status="FAILED")
        with pytest.raises(Exception, match="failed with status FAILED"):
            ns["is_complete"](_event([_PARAM]), None)
