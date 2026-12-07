"""AuthStack: the agents resource server, machine clients and secrets.

Covers the Cognito resource server and three client-credentials clients, the three
platform client secrets in Secrets Manager, and the client-secret copy function and its role.
"""

from __future__ import annotations

import os
import sys

import aws_cdk as cdk
import pytest
from aws_cdk import assertions

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from stacks.auth_stack import AuthStack, AuthStackProps  # noqa: E402

KEYS = ("runtime", "gateway", "external-gateway")


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    app = cdk.App()
    stack = AuthStack(
        app,
        "m2-dev-AuthStack",
        props=AuthStackProps(environment="dev", resource_prefix="m2", include_localhost_urls=True),
        env=cdk.Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _resources(template, kind):
    return template.find_resources(kind)


def _agents_clients(template) -> dict[str, dict]:
    out = {}
    for res in _resources(template, "AWS::Cognito::UserPoolClient").values():
        name = res["Properties"].get("ClientName", "")
        if name.startswith("m2-dev-agents-"):
            out[name.removeprefix("m2-dev-agents-")] = res["Properties"]
    return out


def test_one_resource_server_with_three_scopes(template) -> None:
    (server,) = _resources(template, "AWS::Cognito::UserPoolResourceServer").values()
    props = server["Properties"]
    assert props["Identifier"] == "m2-dev-agents"
    assert sorted(s["ScopeName"] for s in props["Scopes"]) == sorted(KEYS)


def test_three_client_credentials_clients(template) -> None:
    clients = _agents_clients(template)
    assert sorted(clients) == sorted(KEYS)
    for key, props in clients.items():
        assert props["GenerateSecret"] is True
        assert props["AllowedOAuthFlows"] == ["client_credentials"]
        assert props["AllowedOAuthFlowsUserPoolClient"] is True
        assert props["AccessTokenValidity"] == 60
        assert props["TokenValidityUnits"]["AccessToken"] == "minutes"
        assert "CallbackURLs" not in props
        (scope,) = props["AllowedOAuthScopes"]
        joined = "".join(p if isinstance(p, str) else "<ref>" for p in scope["Fn::Join"][1])
        assert joined.endswith(f"/{key}"), key


def test_three_fixed_name_secrets_with_a_placeholder(template) -> None:
    secrets = {
        r["Properties"]["Name"]: r
        for r in _resources(template, "AWS::SecretsManager::Secret").values()
        if r["Properties"].get("Name", "").startswith("m2-dev-agents-")
    }
    assert sorted(secrets) == sorted(f"m2-dev-agents-{k}-client" for k in KEYS)
    for secret in secrets.values():
        props = secret["Properties"]
        assert "SecretString" not in props
        assert props["GenerateSecretString"] == {"ExcludePunctuation": True, "PasswordLength": 32}
        assert secret["DeletionPolicy"] == "Delete"


def test_one_copy_per_client(template) -> None:
    copies = _resources(template, "Custom::AgentsClientSecretCopy")
    assert len(copies) == 3
    for res in copies.values():
        props = res["Properties"]
        # The gateway clients' copies also name the jsonKey.
        assert set(props) - {"JsonKey"} == {"ServiceToken", "UserPoolId", "ClientId", "SecretArn"}
        assert props.get("JsonKey") in (None, "clientSecret")


def test_the_copy_role_holds_only_describe_and_put(template) -> None:
    statements = [
        s
        for p in _resources(template, "AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
        if s.get("Sid") in {"DescribeAgentsClients", "WriteAgentsClientSecrets"}
    ]
    by_sid = {s["Sid"]: s for s in statements}
    assert by_sid["DescribeAgentsClients"]["Action"] == "cognito-idp:DescribeUserPoolClient"
    assert by_sid["WriteAgentsClientSecrets"]["Action"] == "secretsmanager:PutSecretValue"
    assert len(by_sid["WriteAgentsClientSecrets"]["Resource"]) == 3
    every_action = {
        a
        for p in _resources(template, "AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
        for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    }
    assert "secretsmanager:GetSecretValue" not in every_action


def test_ids_and_arns_in_ssm(template) -> None:
    names = {r["Properties"]["Name"] for r in _resources(template, "AWS::SSM::Parameter").values()}
    for key in KEYS:
        assert f"/m2/dev/agents/clients/{key}/client-id" in names
        assert f"/m2/dev/agents/clients/{key}/secret-arn" in names


def test_the_browser_client_is_unchanged(template) -> None:
    others = [
        r["Properties"]
        for r in _resources(template, "AWS::Cognito::UserPoolClient").values()
        if not r["Properties"].get("ClientName", "").startswith("m2-dev-agents-")
        # The external MCP clients' public client has its own tests.
        and not r["Properties"].get("ClientName", "").endswith("-external-mcp-client")
    ]
    assert len(others) == 1
    assert "client_credentials" not in others[0].get("AllowedOAuthFlows", [])
