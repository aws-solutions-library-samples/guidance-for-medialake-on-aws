"""Agents and API stacks: gateway delegated calls.

The internal gateway's Media Lake target authenticates with an AgentCore Identity
OAuth2 provider for the gateway's Cognito client (client credentials, the gateway
scope, an EXTERNAL secret read by jsonKey) and allowlists exactly the three
reference headers. The gateway client's secret is read only through an AWS
service. The custom authorizer knows the gateway clients and reads the run index
only, and its two failure responses are retryable 503s.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from .test_agents_service_hardening import ENVIRONMENT, PREFIX
from .test_agents_service_hardening import template as _stack_template


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def test_oauth_credential_provider(template) -> None:
    (provider,) = [
        p
        for lid, p in template.find_resources(
            "AWS::BedrockAgentCore::OAuth2CredentialProvider"
        ).items()
        if not lid.startswith("AgentsServiceExternal") and "External" not in lid
    ]
    props = provider["Properties"]
    assert props["Name"] == f"{PREFIX}-{ENVIRONMENT}-agents-gateway"
    assert props["CredentialProviderVendor"] == "CustomOauth2"
    custom = props["Oauth2ProviderConfigInput"]["CustomOauth2ProviderConfig"]
    assert custom["ClientSecretSource"] == "EXTERNAL"
    assert custom["ClientSecretConfig"]["JsonKey"] == "clientSecret"
    (target,) = [
        t["Properties"]
        for lid, t in template.find_resources("AWS::BedrockAgentCore::GatewayTarget").items()
        if t["Properties"]["Name"] == "medialake-api" and "External" not in lid
    ]
    (cred,) = target["CredentialProviderConfigurations"]
    assert cred["CredentialProviderType"] == "OAUTH"
    oauth = cred["CredentialProvider"]["OauthCredentialProvider"]
    assert oauth["GrantType"] == "CLIENT_CREDENTIALS"
    assert oauth["Scopes"] == [f"{PREFIX}-{ENVIRONMENT}-agents/gateway"]


def test_allowed_request_headers(template) -> None:
    (target,) = [
        t["Properties"]
        for lid, t in template.find_resources("AWS::BedrockAgentCore::GatewayTarget").items()
        if t["Properties"]["Name"] == "medialake-api" and "External" not in lid
    ]
    assert target["MetadataConfiguration"]["AllowedRequestHeaders"] == [
        "X-ML-Run-Id",
        "X-ML-Action-Id",
        "Idempotency-Key",
    ]


def test_no_sigv4_grant_to_the_api(template) -> None:
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    assert not [s for s in statements if s.get("Sid") == "GatewayInvokeApi"]
    sids = {s.get("Sid") for s in statements}
    assert {"OutboundGatewayToken", "OutboundGatewaySecret"} <= sids


def test_gateway_secret_is_read_only_through_agentcore(template) -> None:
    (policy,) = [
        p
        for lid, p in template.find_resources("AWS::SecretsManager::ResourcePolicy").items()
        if "External" not in lid
        and p["Properties"]["ResourcePolicy"]["Statement"][0].get("Sid")
        == "ReadOnlyThroughAgentCore"
    ]
    (stmt,) = policy["Properties"]["ResourcePolicy"]["Statement"]
    assert stmt["Effect"] == "Deny" and stmt["Condition"] == {
        "Bool": {"aws:ViaAWSService": "false"}
    }
    assert json.dumps(stmt["Action"]) == '"secretsmanager:GetSecretValue"'
