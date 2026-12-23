"""Residue sweep wiring in the pre-deployment validation construct.

Covers the synthesized IAM of the residue Lambda, the state machine (ResidueCheck after
CleanupLogGroups, a Fail state that carries the cause) and the provider handler's
Delete path, which must never raise.
"""

from __future__ import annotations

import json
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aws_cdk import App, Environment, Stack, assertions

from constructs.compute.pre_deployment_validation import (
    PreDeploymentValidationConstruct,
    PreDeploymentValidationProps,
)

PREFIX = "ml2"
ENV = "dev"


@pytest.fixture(scope="module")
def construct_and_template() -> tuple[PreDeploymentValidationConstruct, assertions.Template]:
    stack = Stack(App(), "TestStack", env=Environment(account="111122223333", region="eu-west-1"))
    construct = PreDeploymentValidationConstruct(
        stack,
        "Validation",
        props=PreDeploymentValidationProps(environment=ENV, resource_prefix=PREFIX),
    )
    return construct, assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def template(construct_and_template) -> assertions.Template:
    return construct_and_template[1]


def _residue_statements(template: assertions.Template) -> list[dict[str, Any]]:
    """Statements of the policy attached to the residue Lambda's role."""
    roles = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"FunctionName": f"{PREFIX}-{ENV}-validation-residue"}},
    )
    assert len(roles) == 1
    role_ref = next(iter(roles.values()))["Properties"]["Role"]["Fn::GetAtt"][0]
    statements: list[dict[str, Any]] = []
    # An overflow ManagedPolicy carries the statements that do not fit the inline policy.
    for kind in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
        for policy in template.find_resources(kind).values():
            if any(r.get("Ref") == role_ref for r in policy["Properties"]["Roles"]):
                statements += policy["Properties"]["PolicyDocument"]["Statement"]
    assert statements, "residue role has no policy"
    return statements


def _resources(stmt: dict[str, Any]) -> list[str]:
    """Resource ARNs as strings, with intrinsic functions rendered as ``${...}``."""

    def render(value: Any) -> str:
        if isinstance(value, str):
            return value
        if "Fn::Join" in value:
            return "".join(render(v) for v in value["Fn::Join"][1])
        if "Ref" in value:
            return "${" + value["Ref"] + "}"
        return "${" + json.dumps(value) + "}"

    return [render(r) for r in _as_list(stmt["Resource"])]


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


# A wildcard resource is only allowed on actions the service cannot scope: list and
# describe calls. Anything else with ``Resource: *`` is an unexplained grant.
_LIST_PREFIXES = ("List", "Describe", "GetResources")


class TestResidueRoleIam:
    def test_wildcard_resource_only_on_list_actions(self, template):
        offenders = []
        for stmt in _residue_statements(template):
            if "*" not in _as_list(stmt["Resource"]):
                continue
            for action in _as_list(stmt["Action"]):
                if not action.split(":")[1].startswith(_LIST_PREFIXES):
                    offenders.append((stmt.get("Sid"), action))
        assert offenders == []

    def test_every_wildcard_statement_has_a_sid(self, template):
        for stmt in _residue_statements(template):
            assert stmt.get("Sid"), stmt

    def test_acm_delete_requires_prefix_tag(self, template):
        stmt = next(s for s in _residue_statements(template) if s.get("Sid") == "AcmDelete")
        assert _as_list(stmt["Action"]) == ["acm:DeleteCertificate"]
        assert stmt["Condition"] == {
            "StringEquals": {"aws:ResourceTag/media_lake_resource_prefix": PREFIX}
        }

    def test_kms_alias_delete_is_name_scoped_and_key_side_alias_conditioned(self, template):
        stmts = {s["Sid"]: s for s in _residue_statements(template) if "Sid" in s}
        alias = stmts["KmsAlias"]
        assert _resources(alias)[0].endswith(f":alias/{PREFIX}-{ENV}-*")
        key_side = stmts["KmsAliasTargetKey"]
        assert key_side["Condition"] == {
            "ForAnyValue:StringLike": {"kms:ResourceAliases": f"alias/{PREFIX}-{ENV}-*"}
        }

    def test_key_scheduling_is_tag_gated(self, template):
        stmt = next(
            s for s in _residue_statements(template) if s.get("Sid") == "KmsScheduleDeletion"
        )
        assert "kms:ScheduleKeyDeletion" in _as_list(stmt["Action"])
        assert stmt["Condition"]["StringEquals"] == {
            "aws:ResourceTag/media_lake_resource_prefix": PREFIX
        }

    def test_deletes_are_named_for_this_environment(self, template):
        stmts = {s["Sid"]: s for s in _residue_statements(template) if "Sid" in s}
        for sid in ("CfnStacks", "WafManage", "WafLogGroups"):
            resources = _resources(stmts[sid])
            assert resources and all(f"{PREFIX}-{ENV}-*" in r for r in resources), sid
        assert any(
            r.endswith("log-group:aws-waf-logs-ml2-dev-*")
            for r in _resources(stmts["WafLogGroups"])
        )

    def test_edge_region_is_covered_for_a_non_edge_home(self, template):
        stmts = {s["Sid"]: s for s in _residue_statements(template) if "Sid" in s}
        stacks = _resources(stmts["CfnStacks"])
        assert any(":eu-west-1:" in r for r in stacks)
        assert any(":us-east-1:" in r for r in stacks)

    def test_s3_grants_name_each_platform_bucket(self, template):
        stmt = next(s for s in _residue_statements(template) if s.get("Sid") == "S3PlatformBuckets")
        resources = _resources(stmt)
        assert f"arn:${{AWS::Partition}}:s3:::{PREFIX}-{ENV}-uploads-1111222-eu-west-1" in resources
        assert all(not r.endswith(":::*") and not r.endswith(":::*/*") for r in resources)

    def test_provider_may_invoke_residue_lambda(self, template):
        provider = next(
            r
            for r in template.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("Description")
            == "Custom Resource provider for pre-deployment validation"
        )
        assert "RESIDUE_FUNCTION_NAME" in provider["Properties"]["Environment"]["Variables"]
        policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
        assert "lambda:InvokeFunction" in policies


class TestStateMachineAndTimeouts:
    @staticmethod
    def _definition(template: assertions.Template) -> dict[str, Any]:
        machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
        parts = machine["Properties"]["DefinitionString"]["Fn::Join"][1]
        text = "".join(p if isinstance(p, str) else "ARN" for p in parts)
        return json.loads(text)

    def test_residue_check_follows_cleanup(self, template):
        definition = self._definition(template)
        states = definition["States"]
        assert definition["StartAt"] == "CleanupLogGroups"
        assert states["CleanupLogGroups"]["Next"] == "ResidueCheck"
        assert states["ResidueCheck"]["Next"] == "ValidationComplete"

    def test_residue_check_runs_deploy_start(self, template):
        task = self._definition(template)["States"]["ResidueCheck"]
        assert task["Parameters"]["Payload"] == {"phase": "deploy_start"}

    def test_fail_state_carries_the_cause(self, template):
        states = self._definition(template)["States"]
        fail = states["ValidationFailed"]
        assert fail["Type"] == "Fail"
        assert fail["CausePath"] == "$.error.Cause"
        assert fail["ErrorPath"] == "$.error.Error"
        for name in ("CleanupLogGroups", "ResidueCheck"):
            assert states[name]["Catch"][0]["Next"] == "ValidationFailed"

    def test_timeouts(self, template):
        machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
        assert machine["Properties"]["DefinitionString"]  # synthesized
        definition = self._definition(template)
        assert definition["TimeoutSeconds"] == 12 * 60
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Description": "Custom Resource provider for pre-deployment validation",
                "Timeout": 13 * 60,
            },
        )
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": f"{PREFIX}-{ENV}-validation-residue",
                "Timeout": 10 * 60,
            },
        )

    def test_residue_environment(self, template):
        fn = next(
            r
            for r in template.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("FunctionName") == f"{PREFIX}-{ENV}-validation-residue"
        )
        env = fn["Properties"]["Environment"]["Variables"]
        for key in (
            "RESOURCE_PREFIX",
            "ENVIRONMENT",
            "HOME_REGION",
            "EDGE_REGION",
            "PLATFORM_BUCKET_NAMES",
            "TABLE_BUCKET_NAME",
            "VECTOR_BUCKET_NAME",
            "BUS_NAME",
            "OWN_STACK_NAME",
        ):
            assert env.get(key), key
        assert env["EDGE_REGION"] == "us-east-1"
        assert env["BUS_NAME"] == f"{PREFIX}-{ENV}-events"
        assert len(fn["Properties"]["Layers"]) == 1


# ---------------------------------------------------------------------------
# Provider handler: Delete never raises
# ---------------------------------------------------------------------------


@pytest.fixture
def provider(construct_and_template):
    """The inline provider handler, loaded as a module with boto3 mocked."""
    construct, _ = construct_and_template
    module = types.ModuleType("provider_handler")
    fake_boto3 = MagicMock()
    with patch.dict("sys.modules", {"boto3": fake_boto3}):
        exec(construct._get_provider_handler_code(), module.__dict__)  # noqa: S102
    module.boto3 = fake_boto3
    return module


def _event(request_type: str) -> dict[str, Any]:
    return {
        "RequestType": request_type,
        "ResourceProperties": {"Environment": ENV, "ResourcePrefix": PREFIX},
    }


class TestProviderDelete:
    def test_delete_returns_summary(self, provider, monkeypatch):
        monkeypatch.setenv("RESIDUE_FUNCTION_NAME", "fn")
        payload = MagicMock()
        payload.read.return_value = json.dumps({"status": "success", "removed_count": 3}).encode()
        provider.boto3.client.return_value.invoke.return_value = {"Payload": payload}

        out = provider.handler(_event("Delete"), None)

        call = provider.boto3.client.return_value.invoke.call_args.kwargs
        assert json.loads(call["Payload"]) == {"phase": "teardown_end"}
        assert out["PhysicalResourceId"] == f"validation-{ENV}"
        assert json.loads(out["Data"]["ResidueSummary"])["removed_count"] == 3

    @pytest.mark.parametrize(
        "failure",
        [
            RuntimeError("boom"),
            TimeoutError("read timeout"),
            KeyError("anything"),
        ],
    )
    def test_delete_never_raises_when_the_client_errors(self, provider, monkeypatch, failure):
        monkeypatch.setenv("RESIDUE_FUNCTION_NAME", "fn")
        provider.boto3.client.return_value.invoke.side_effect = failure

        out = provider.handler(_event("Delete"), None)

        assert out["PhysicalResourceId"] == f"validation-{ENV}"
        assert json.loads(out["Data"]["ResidueSummary"])["status"] == "error"

    def test_delete_never_raises_when_the_lambda_errors(self, provider, monkeypatch):
        monkeypatch.setenv("RESIDUE_FUNCTION_NAME", "fn")
        payload = MagicMock()
        payload.read.return_value = json.dumps({"errorMessage": "kaput"}).encode()
        provider.boto3.client.return_value.invoke.return_value = {
            "Payload": payload,
            "FunctionError": "Unhandled",
        }

        out = provider.handler(_event("Delete"), None)

        summary = json.loads(out["Data"]["ResidueSummary"])
        assert summary == {"status": "error", "error": "kaput"}

    def test_delete_never_raises_when_the_function_name_is_missing(self, provider, monkeypatch):
        monkeypatch.delenv("RESIDUE_FUNCTION_NAME", raising=False)

        out = provider.handler(_event("Delete"), None)

        assert json.loads(out["Data"]["ResidueSummary"])["status"] == "error"

    def test_delete_uses_a_read_timeout_below_the_provider_timeout(self, provider, monkeypatch):
        monkeypatch.setenv("RESIDUE_FUNCTION_NAME", "fn")
        provider.boto3.client.return_value.invoke.side_effect = RuntimeError("x")
        with patch.object(provider, "Config") as config:
            provider.handler(_event("Delete"), None)
        assert config.call_args.kwargs["read_timeout"] < 13 * 60
        assert config.call_args.kwargs["retries"] == {"max_attempts": 0}

    def test_data_stays_within_the_response_budget(self, provider, monkeypatch):
        monkeypatch.setenv("RESIDUE_FUNCTION_NAME", "fn")
        payload = MagicMock()
        payload.read.return_value = json.dumps({"removed": ["x" * 100] * 200}).encode()
        provider.boto3.client.return_value.invoke.return_value = {"Payload": payload}

        out = provider.handler(_event("Delete"), None)

        assert len(out["Data"]["ResidueSummary"]) <= 900


class TestProviderOtherEvents:
    def test_update_is_a_noop(self, provider):
        out = provider.handler(_event("Update"), None)
        assert out == {"PhysicalResourceId": f"validation-{ENV}"}
        provider.boto3.client.return_value.invoke.assert_not_called()

    def test_failed_execution_reports_the_lambda_message(self, provider, monkeypatch):
        monkeypatch.setenv("STATE_MACHINE_ARN", "arn")
        sfn = provider.sfn
        sfn.start_execution.return_value = {"executionArn": "exec"}
        sfn.describe_execution.return_value = {
            "status": "FAILED",
            "error": "ResidueBlocked",
            "cause": json.dumps({"errorMessage": "1 resource(s) of ml2-dev must be dealt with"}),
        }
        with pytest.raises(Exception, match="1 resource.s. of ml2-dev must be dealt with") as exc:
            provider.handler(_event("Create"), None)
        assert "errorMessage" not in str(exc.value)
