"""Agents stack: ToolRegistry's grants.

The agents API creates and deletes MCP server targets on its own gateway,
credential providers named ``{prefix}-{env}-cp-*`` and BYOS secrets under
``agents-cred-*`` without ever reading a secret value. The health worker reads
target status and the machine client's secret, which stays denied to every
other principal. The gateway role gets the outbound token actions for those
providers only.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from .test_agents_fabric_workers import _actions, _fn_logical_id
from .test_agents_service_hardening import ENVIRONMENT, PREFIX
from .test_agents_service_hardening import template as _stack_template

API = "agents-api"
HEALTH = "agents-deployment-health"


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def _all_statements(template) -> list[dict]:
    return [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]


def _by_sid(template, fn, sid):
    # The agents API runs on an imported role, so its statements are matched by Sid.
    found = [s for s in _all_statements(template) if s.get("Sid") == sid]
    (stmt,) = found
    return stmt


def test_api_secret_rights_are_exactly_six_and_never_read(template) -> None:
    stmt = _by_sid(template, API, "ToolRegistryCredentialSecrets")
    assert sorted(_actions(stmt)) == sorted(
        [
            "secretsmanager:CreateSecret",
            "secretsmanager:DescribeSecret",
            "secretsmanager:PutSecretValue",
            "secretsmanager:PutResourcePolicy",
            "secretsmanager:TagResource",
            "secretsmanager:DeleteSecret",
        ]
    )
    assert f"secret:{PREFIX}-{ENVIRONMENT}-agents-cred-*" in json.dumps(stmt["Resource"])
    # A direct read is never allowed: every GetSecretValue on agents-cred-*
    # needs aws:ViaAWSService (test_secret_reads_only_through_agentcore).
    for s in _all_statements(template):
        if "secretsmanager:GetSecretValue" in _actions(s) and "agents-cred" in json.dumps(
            s["Resource"]
        ):
            assert s.get("Condition") == {"Bool": {"aws:ViaAWSService": "true"}}


def test_api_target_and_provider_rights_are_scoped(template) -> None:
    targets = _by_sid(template, API, "ToolRegistryGatewayTargets")
    assert "bedrock-agentcore:CreateGatewayTarget" in _actions(targets)
    assert "bedrock-agentcore:DeleteGatewayTarget" in _actions(targets)
    assert "GatewayArn" in json.dumps(targets["Resource"])
    providers = _by_sid(template, API, "ToolRegistryCredentialProviders")
    resource = json.dumps(providers["Resource"])
    assert f"apikeycredentialprovider/{PREFIX}-{ENVIRONMENT}-cp-*" in resource
    assert f"oauth2credentialprovider/{PREFIX}-{ENVIRONMENT}-cp-*" in resource


def test_api_knows_the_gateway_and_starts_the_health_worker(template) -> None:
    fn = template.find_resources("AWS::Lambda::Function")[_fn_logical_id(template, API)]
    env = fn["Properties"]["Environment"]["Variables"]
    assert {"AGENTS_GATEWAY_ID", "AGENTS_GATEWAY_URL", "AGENTS_SERVER_HEALTH_FUNCTION"} <= set(env)
    assert any(
        "lambda:InvokeFunction" in _actions(s) and "DeploymentHealth" in json.dumps(s["Resource"])
        for s in _all_statements(template)
    )


def test_health_worker_has_the_machine_client_and_its_secret(template) -> None:
    fn = template.find_resources("AWS::Lambda::Function")[_fn_logical_id(template, HEALTH)]
    env = fn["Properties"]["Environment"]["Variables"]
    assert {"AGENTS_GATEWAY_URL", "AGENTS_RUNTIME_CLIENT_ID", "AGENTS_TOKEN_URL"} <= set(env)
    readers = [s for s in _all_statements(template) if s.get("Sid") == "ReadMachineClientSecret"]
    assert len(readers) == 2  # the IAM-inbound runtime and the health worker
    assert all(_actions(s) == ["secretsmanager:GetSecretValue"] for s in readers)


def test_machine_secret_stays_denied_to_everyone_else(template) -> None:
    (policy,) = [
        p
        for p in template.find_resources("AWS::SecretsManager::ResourcePolicy").values()
        if p["Properties"]["ResourcePolicy"]["Statement"][0].get("Sid")
        == "OnlyTheIamInboundRuntimeReads"
    ]
    (stmt,) = policy["Properties"]["ResourcePolicy"]["Statement"]
    assert stmt["Effect"] == "Deny" and stmt["Principal"] == "*"
    allowed = stmt["Condition"]["StringNotEquals"]["aws:PrincipalArn"]
    # The two IAM-inbound runtimes (Strands and LangGraph) and the health worker.
    assert isinstance(allowed, list) and len(allowed) == 3


def test_gateway_role_gets_outbound_token_actions_for_our_providers(template) -> None:
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
        if s.get("Sid") in ("OutboundWorkloadToken", "OutboundServerCredentials")
    ]
    assert {s["Sid"] for s in statements} == {"OutboundWorkloadToken", "OutboundServerCredentials"}
    creds = next(s for s in statements if s["Sid"] == "OutboundServerCredentials")
    assert "-cp-*" in json.dumps(creds["Resource"])
    assert "secretsmanager:GetSecretValue" not in _actions(creds)


def test_secret_reads_only_through_agentcore(template) -> None:
    """Live: CreateApiKeyCredentialProvider with an EXTERNAL secret reads
    it with the caller's credentials through AgentCore (CloudTrail invokedBy
    bedrock-agentcore.amazonaws.com), and the gateway reads it at call time.
    Both may do so only through an AWS service, never directly."""
    reads = [
        s
        for s in _all_statements(template)
        if "secretsmanager:GetSecretValue" in _actions(s)
        and "agents-cred" in json.dumps(s["Resource"])
    ]
    assert {s["Sid"] for s in reads} == {"ToolRegistryProviderReadsSecret", "OutboundServerSecrets"}
    for s in reads:
        assert _actions(s) == ["secretsmanager:GetSecretValue"]
        assert s["Condition"] == {"Bool": {"aws:ViaAWSService": "true"}}


def test_outbound_credential_reads_cover_the_workload_identity(template) -> None:
    """Live: GetResourceApiKey was denied on
    workload-identity-directory/default, so every MCP server tool call failed."""
    (creds,) = [s for s in _all_statements(template) if s.get("Sid") == "OutboundServerCredentials"]
    resource = json.dumps(creds["Resource"])
    assert "workload-identity-directory/default" in resource
    assert "workload-identity/" in resource
    # And on the token vault itself (live: denied on token-vault/default next).
    assert any(json.dumps(r).endswith('token-vault/default"]]}') for r in creds["Resource"]), (
        resource
    )


def test_target_creation_fetches_credentials_only_through_agentcore(template) -> None:
    """Live, Group 6 (2026-11-23): creating an API-key MCP server's target made
    AgentCore call GetWorkloadAccessToken as the agents API role (CloudTrail
    invokedBy bedrock-agentcore.amazonaws.com) and it was denied once
    bedrock-agentcore:* was narrowed. The grant covers the gateway's workload
    identity and our providers, and only through an AWS service."""
    stmt = _by_sid(template, API, "ToolRegistryTargetCredentialFetch")
    assert sorted(_actions(stmt)) == [
        "bedrock-agentcore:GetResourceApiKey",
        "bedrock-agentcore:GetResourceOauth2Token",
        "bedrock-agentcore:GetWorkloadAccessToken",
    ]
    assert stmt["Condition"] == {"Bool": {"aws:ViaAWSService": "true"}}
    resource = json.dumps(stmt["Resource"])
    assert f"workload-identity/{PREFIX}-{ENVIRONMENT}-interface-agent-gw-*" in resource
    assert f"apikeycredentialprovider/{PREFIX}-{ENVIRONMENT}-cp-*" in resource
    assert "*" not in [r for r in stmt["Resource"] if isinstance(r, str)]


def test_oauth_session_binding_grants(template) -> None:
    """The API binds sessions through {p}-{e}-agents-oauth, which
    UIStack creates; the agents stack reads the return URL at run time from
    SSM (it deploys before UIStack), so it creates no workload identity."""
    assert not template.find_resources("AWS::BedrockAgentCore::WorkloadIdentity")
    stmt = _by_sid(template, API, "OAuthSessionBinding")
    assert set(_actions(stmt)) == {
        "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
        "bedrock-agentcore:GetResourceOauth2Token",
        "bedrock-agentcore:CompleteResourceTokenAuth",
    }
    assert f"workload-identity/{PREFIX}-{ENVIRONMENT}-agents-oauth" in json.dumps(stmt["Resource"])
    read = _by_sid(template, API, "ReadOAuthReturnUrl")
    assert f"/{PREFIX}/{ENVIRONMENT}/agents/oauth/return-url" in json.dumps(read["Resource"])


def test_the_health_worker_may_retry_a_retire_teardown(template) -> None:
    """Finding: a retire that could not delete its target is retried by
    the health cycle, with deletes only."""
    stmt = _by_sid(template, HEALTH, "RetryServerTeardown")
    assert set(_actions(stmt)) == {
        "bedrock-agentcore:DeleteGatewayTarget",
        "bedrock-agentcore:ListGatewayTargets",
        "bedrock-agentcore:DeleteApiKeyCredentialProvider",
        "bedrock-agentcore:DeleteOauth2CredentialProvider",
    }
    secret = _by_sid(template, HEALTH, "RetryServerSecretDelete")
    assert _actions(secret) == ["secretsmanager:DeleteSecret"]
    assert "agents-cred-" in json.dumps(secret["Resource"])


def test_the_api_completes_a_target_first_sign_in(template) -> None:
    """A user-delegated server's first sign-in completes on the gateway's workload identity."""
    stmt = _by_sid(template, API, "TargetFirstSignIn")
    assert _actions(stmt) == ["bedrock-agentcore:CompleteResourceTokenAuth"]
    assert "interface-agent-gw-*" in json.dumps(stmt["Resource"])
