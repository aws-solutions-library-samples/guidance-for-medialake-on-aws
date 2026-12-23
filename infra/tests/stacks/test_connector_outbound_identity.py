"""ConnectorServiceStack: the deployment switch for AWS outbound identity federation.

Off (the default): no custom resource, no function, no IAM grant, and no issuer parameter.
On: one custom resource that turns the feature on and reads the issuer address, a function
whose role holds exactly the two IAM actions it calls, and one SSM parameter holding the
resource's answer for the connectors API to read. The address is never a function
environment variable in either case (the API function's environment is at Lambda's limit).
"""

import json
import os

import pytest
from aws_cdk import App, Environment, assertions

from config.models.yaml_models import ConnectorsConfig
from constants import ConnectorService
from stacks.connector_service_stack import ConnectorServiceStack, ConnectorServiceStackProps

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")

ISSUER_ENV = "OUTBOUND_OIDC_ISSUER_URL"
TWO_ACTIONS = {
    "iam:EnableOutboundWebIdentityFederation",
    "iam:GetOutboundWebIdentityFederationInfo",
}


def _synth(*, federation: bool | None):
    app = App(context={"environment": "dev"})
    kwargs = {}
    if federation is not None:
        kwargs["connectors"] = ConnectorsConfig(outbound_identity_federation=federation)
    stack = ConnectorServiceStack(
        app,
        "TestConnectorFederationStack",
        props=ConnectorServiceStackProps(
            environment="dev", event_bus_name="test-events", resource_prefix="ml2", **kwargs
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def off():
    return _synth(federation=None)


@pytest.fixture(scope="module")
def explicitly_off():
    return _synth(federation=False)


@pytest.fixture(scope="module")
def on():
    return _synth(federation=True)


def _federation_resources(template):
    return {
        lid: r
        for lid, r in template.to_json()["Resources"].items()
        if "OutboundIdentity" in lid and not lid.startswith("OutboundIdentityProvider")
    }


ISSUER_PARAMETER = "/ml2/dev/connectors/outbound-oidc-issuer"


def _issuer_variables(template):
    found = []
    for fn in template.find_resources("AWS::Lambda::Function").values():
        env = fn["Properties"].get("Environment", {}).get("Variables", {})
        if ISSUER_ENV in env:
            found.append(env[ISSUER_ENV])
    return found


def _issuer_parameters(template):
    return [
        p["Properties"]
        for p in template.find_resources("AWS::SSM::Parameter").values()
        if p["Properties"].get("Name") == ISSUER_PARAMETER
    ]


def _api_role(template) -> str:
    (role,) = {
        f["Properties"]["Role"]["Fn::GetAtt"][0]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if "Connector Service API" in str(f["Properties"].get("Description", ""))
    }
    return role


def _federation_actions(template) -> set[str]:
    actions: set[str] = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for st in policy["Properties"]["PolicyDocument"]["Statement"]:
            for action in [st["Action"]] if isinstance(st["Action"], str) else st["Action"]:
                if "OutboundWebIdentityFederation" in action:
                    actions.add(action)
    return actions


def test_the_names_are_the_ones_the_api_reads():
    assert ConnectorService.OUTBOUND_OIDC_ISSUER_ENV == ISSUER_ENV
    assert ConnectorService.SSMPaths.outbound_oidc_issuer("ml2", "dev") == ISSUER_PARAMETER


@pytest.mark.parametrize("template_name", ["off", "explicitly_off"])
class TestOff:
    def test_nothing_is_created(self, template_name, request):
        template = request.getfixturevalue(template_name)

        assert _federation_resources(template) == {}
        assert _federation_actions(template) == set()
        assert not [
            f
            for f in template.find_resources("AWS::Lambda::Function").values()
            if "outbound-identity" in str(f["Properties"].get("FunctionName", ""))
        ]

    def test_there_is_no_issuer_parameter_and_no_variable(self, template_name, request):
        template = request.getfixturevalue(template_name)

        assert _issuer_parameters(template) == []
        assert _issuer_variables(template) == []


class TestOn:
    def test_there_is_one_custom_resource_asking_for_the_issuer(self, on):
        custom = [
            r
            for r in on.to_json()["Resources"].values()
            if r["Type"].startswith("Custom::")
            or r["Type"] == "AWS::CloudFormation::CustomResource"
        ]
        resources = [r for r in custom if set(r["Properties"]) == {"ServiceToken", "Revision"}]

        assert len(resources) == 1

    def test_the_function_runs_the_handler_with_its_own_role(self, on):
        (fn,) = [
            f
            for f in on.find_resources("AWS::Lambda::Function").values()
            if "outbound-identity" in str(f["Properties"].get("FunctionName", ""))
        ]

        assert fn["Properties"]["Handler"] == "handler.handler"
        assert fn["Properties"]["Runtime"] == "python3.13"
        assert fn["Properties"]["Role"]["Fn::GetAtt"][0] != _api_role(on)

    def test_the_role_holds_exactly_the_two_iam_actions(self, on):
        assert _federation_actions(on) == TWO_ACTIONS
        statements = [
            st
            for p in on.find_resources("AWS::IAM::Policy").values()
            for st in p["Properties"]["PolicyDocument"]["Statement"]
            if st.get("Sid") == "OutboundIdentityFederation"
        ]
        assert len(statements) == 1
        assert set(statements[0]["Action"]) == TWO_ACTIONS
        assert statements[0]["Effect"] == "Allow"

    def test_no_role_may_turn_the_feature_off(self, on):
        text = json.dumps(on.to_json())

        assert "DisableOutboundWebIdentityFederation" not in text
        assert "iam:*" not in text

    def test_one_parameter_holds_the_resources_answer(self, on):
        (parameter,) = _issuer_parameters(on)

        assert parameter["Type"] == "String"
        assert parameter["Value"]["Fn::GetAtt"][1] == "IssuerUrl"
        assert "OutboundIdentity" in parameter["Value"]["Fn::GetAtt"][0]

    def test_the_address_is_in_no_function_environment(self, on):
        assert _issuer_variables(on) == []

    def test_the_api_environment_is_the_same_size_on_and_off(self, on, off):
        """Turning the feature on must not cost the API function's environment a byte."""

        def size(template):
            (env,) = [
                f["Properties"]["Environment"]["Variables"]
                for f in template.find_resources("AWS::Lambda::Function").values()
                if "Connector Service API" in str(f["Properties"].get("Description", ""))
            ]
            return sum(
                len(k) + len(v if isinstance(v, str) else json.dumps(v)) for k, v in env.items()
            )

        assert size(on) == size(off)
