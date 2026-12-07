"""Dev-only live-check fixtures wiring.

Nothing is built when the switch is off; when it is on, two fixture functions
with function URLs, capped concurrency, no alarms, and exactly one
GetSecretValue each, on the fixture key. The switch is published either way.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from constants import AgentsServiceConstants
from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps

from ..stacks.test_agents_service_hardening import (
    _REPO_ROOT,
    ENVIRONMENT,
    PREFIX,
    _absolute_from_asset,
)

FIXTURE_NAMES = (
    f"{PREFIX}-{ENVIRONMENT}-agents-live-check-mcp",
    f"{PREFIX}-{ENVIRONMENT}-agents-live-check-mcp-fault",
)


def _synth(enabled: bool) -> Template:
    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                    live_check_fixtures_enabled=enabled,
                ),
                env=env,
            )
            _LAST_NESTED[enabled] = [
                Template.from_stack(c)
                for c in stack.node.find_all()
                if type(c).__name__ == "AgentsLiveCheckFixturesStack"
            ]
            return Template.from_stack(stack)
    finally:
        os.chdir(previous)


#: The nested fixtures stack's template from the last ``_synth(enabled)``.
_LAST_NESTED: dict[bool, list[Template]] = {}


class _WithNested:
    """The agents stack and its nested fixtures stack, read as one."""

    def __init__(self, parent: Template, nested: list[Template]) -> None:
        self._all = [parent, *nested]

    def find_resources(self, type_: str) -> dict:
        found: dict = {}
        for t in self._all:
            found.update(t.find_resources(type_))
        return found


@pytest.fixture(scope="module")
def off() -> _WithNested:
    parent = _synth(False)
    return _WithNested(parent, _LAST_NESTED[False])


@pytest.fixture(scope="module")
def on() -> _WithNested:
    parent = _synth(True)
    nested = _LAST_NESTED[True]
    assert len(nested) == 1, "the fixtures live in their own nested stack"
    return _WithNested(parent, nested)


def _fixture_functions(template: Template) -> dict[str, dict]:
    return {
        r["Properties"]["FunctionName"]: (lid, r["Properties"])
        for lid, r in template.find_resources("AWS::Lambda::Function").items()
        if r["Properties"].get("FunctionName") in FIXTURE_NAMES
    }


def _switch(template: Template) -> str:
    (value,) = [
        r["Properties"]["Value"]
        for r in template.find_resources("AWS::SSM::Parameter").values()
        if r["Properties"]["Name"] == f"/{PREFIX}/{ENVIRONMENT}/agents/live-check/fixtures-enabled"
    ]
    return value


class TestSwitchedOff:
    def test_nothing_is_built(self, off) -> None:
        assert _fixture_functions(off) == {}
        assert off.find_resources("AWS::Lambda::Url") == {}
        names = json.dumps(off.find_resources("AWS::Cognito::UserPoolClient"))
        assert "live-check-3lo" not in names

    def test_the_switch_reads_false(self, off) -> None:
        assert _switch(off) == "false"


class TestSwitchedOn:
    def test_two_functions_with_urls(self, on) -> None:
        functions = _fixture_functions(on)
        assert sorted(functions) == sorted(FIXTURE_NAMES)
        urls = on.find_resources("AWS::Lambda::Url")
        assert len(urls) == 2
        targets = {json.dumps(u["Properties"]["TargetFunctionArn"]) for u in urls.values()}
        for lid, _ in functions.values():
            assert any(lid in t for t in targets)
        for url in urls.values():
            assert url["Properties"]["AuthType"] == "NONE"

    def test_the_concurrency_cap(self, on) -> None:
        for _, props in _fixture_functions(on).values():
            assert props["ReservedConcurrentExecutions"] == (
                AgentsServiceConstants.LIVE_CHECK_FIXTURE_RESERVED_CONCURRENCY
            )

    def test_no_alarms_on_the_fixtures(self, on) -> None:
        alarms = json.dumps(on.find_resources("AWS::CloudWatch::Alarm"))
        assert "live-check-mcp" not in alarms

    def test_each_reads_only_the_fixture_key(self, on) -> None:
        functions = _fixture_functions(on)
        (secret_lid,) = [
            lid for lid in on.find_resources("AWS::SecretsManager::Secret") if "FixtureKey" in lid
        ]
        policies = on.find_resources("AWS::IAM::Policy")
        for lid, props in functions.values():
            role = props["Role"]["Fn::GetAtt"][0]
            reads = [
                s
                for p in policies.values()
                if {"Ref": role} in p["Properties"].get("Roles", [])
                for s in p["Properties"]["PolicyDocument"]["Statement"]
                if "secretsmanager:GetSecretValue"
                in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
            ]
            assert len(reads) == 1, lid
            assert reads[0]["Resource"] == {"Ref": secret_lid}

    def test_the_key_never_reaches_an_environment(self, on) -> None:
        for _, props in _fixture_functions(on).values():
            env = props["Environment"]["Variables"]
            assert "LIVE_CHECK_FIXTURE_KEY_SECRET_ARN" in env
            assert not any("SecretString" in json.dumps(v) for v in env.values())

    def test_the_oauth_client_is_code_grant_only(self, on) -> None:
        (client,) = [
            r["Properties"]
            for r in on.find_resources("AWS::Cognito::UserPoolClient").values()
            if r["Properties"].get("ClientName") == f"{PREFIX}-{ENVIRONMENT}-agents-live-check-3lo"
        ]
        assert client["AllowedOAuthFlows"] == ["code"]
        assert client["CallbackURLs"] == ["http://localhost/agents-live-check"]

    def test_the_switch_reads_true_and_the_values_are_in_ssm(self, on) -> None:
        assert _switch(on) == "true"
        names = {r["Properties"]["Name"] for r in on.find_resources("AWS::SSM::Parameter").values()}
        for key in ("echo-url", "fault-url", "key-secret-arn", "oauth-client-id"):
            assert f"/{PREFIX}/{ENVIRONMENT}/agents/live-check/{key}" in names
