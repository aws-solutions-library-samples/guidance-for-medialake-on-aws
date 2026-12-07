"""The OAuth landing route's URL: UIStack owns the CloudFront
domain and writes the URL to SSM; the agents API reads it at run time, because
the agents stack deploys before UIStack and cannot read it at deploy time."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws


@pytest.fixture
def ssm(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        client = boto3.client("ssm", region_name="us-east-1")
        client.put_parameter(
            Name="/m2/dev/agents/oauth/return-url",
            Value="https://ui.example.com/oauth/callback",
            Type="String",
        )
        yield client


def test_the_url_is_read_from_its_parameter(ssm, monkeypatch):
    from infra import oauth_settings

    oauth_settings.reset_cache()
    monkeypatch.delenv("AGENTS_OAUTH_RETURN_URL", raising=False)
    monkeypatch.setenv("AGENTS_OAUTH_RETURN_URL_PARAM", "/m2/dev/agents/oauth/return-url")
    assert oauth_settings.return_url() == "https://ui.example.com/oauth/callback"


def test_an_explicit_url_wins(monkeypatch):
    from infra import oauth_settings

    oauth_settings.reset_cache()
    monkeypatch.setenv("AGENTS_OAUTH_RETURN_URL", "https://other.example.com/oauth/callback")
    assert oauth_settings.return_url() == "https://other.example.com/oauth/callback"


def test_no_url_configured_is_empty(monkeypatch):
    from infra import oauth_settings

    oauth_settings.reset_cache()
    monkeypatch.delenv("AGENTS_OAUTH_RETURN_URL", raising=False)
    monkeypatch.delenv("AGENTS_OAUTH_RETURN_URL_PARAM", raising=False)
    assert oauth_settings.return_url() == ""


def test_the_token_vault_starts_a_session_with_the_return_url(monkeypatch):
    """POST /agents/connections must not answer 502 ("'property' object
    is not callable"), which happens when the client property loses its
    decorator. The vault binds the session with the landing route."""
    import boto3
    from botocore.stub import Stubber
    from infra import oauth_settings
    from infra.oauth_ports import TokenVault

    oauth_settings.reset_cache()
    monkeypatch.setenv("AGENTS_OAUTH_RETURN_URL", "https://ui.example.com/oauth/callback")
    client = boto3.client("bedrock-agentcore", region_name="us-east-1")
    stub = Stubber(client)
    stub.add_response(
        "get_workload_access_token_for_user_id",
        {"workloadAccessToken": "wat"},
        {"workloadName": "m2-dev-agents-oauth", "userId": "u-1"},
    )
    stub.add_response(
        "get_resource_oauth2_token",
        {"authorizationUrl": "https://provider.example.com/a", "sessionUri": "sess"},
        {
            "workloadIdentityToken": "wat",
            "resourceCredentialProviderName": "m2-dev-cp-1",
            "scopes": ["read"],
            "oauth2Flow": "USER_FEDERATION",
            "resourceOauth2ReturnUrl": "https://ui.example.com/oauth/callback",
            "forceAuthentication": False,
            "customState": "att.nonce",
        },
    )
    with stub:
        got = TokenVault(workload_name="m2-dev-agents-oauth", client=client).start(
            provider_name="m2-dev-cp-1",
            scopes=["read"],
            user_id="u-1",
            state="att.nonce",
            force=False,
        )
    assert got == {"authorizationUrl": "https://provider.example.com/a", "sessionUri": "sess"}
