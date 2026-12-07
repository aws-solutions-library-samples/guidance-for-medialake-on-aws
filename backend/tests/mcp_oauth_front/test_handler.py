"""The Lambda handler: origin gate, routing, cookies, and that nothing secret is logged."""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from .conftest import (
    CLIENT_IDS,
    COGNITO_DOMAIN,
    HOST,
    LocalSealer,
    LocalSigner,
)

SECRET_VALUE = "cf-origin-secret-value"


@pytest.fixture
def handler_module(monkeypatch, cognito, cimd):
    with mock_aws():
        sm = boto3.client("secretsmanager", region_name="us-east-1")
        arn = sm.create_secret(
            Name="x-origin", SecretString=json.dumps({"headerValue": SECRET_VALUE})
        )["ARN"]
        monkeypatch.setenv("X_ORIGIN_VERIFY_SECRET_ARN", arn)
        monkeypatch.setenv("MCP_FRONT_HOST", HOST)
        monkeypatch.setenv("COGNITO_DOMAIN", COGNITO_DOMAIN)
        monkeypatch.setenv("COGNITO_CLIENT_IDS", json.dumps(CLIENT_IDS))
        monkeypatch.setenv("ENABLED_FAMILIES", "claude,claude-code")
        monkeypatch.setenv("KMS_MAC_KEY_ID", "unused")
        monkeypatch.setenv("KMS_WRAP_KEY_ID", "unused")
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        import shared_utilities.origin_verify as ov

        ov._get_origin_verify_secret.cache_clear()

        from mcp_oauth_front.api import handler as h
        from mcp_oauth_front.domain.flow import Flow, FrontConfig
        from mcp_oauth_front.domain.tokens import Tokens

        cfg = FrontConfig(HOST, COGNITO_DOMAIN, CLIENT_IDS, frozenset({"claude", "claude-code"}))
        h._flow = Flow(cfg, Tokens(LocalSigner(), LocalSealer()), cimd, cognito)
        yield h
        h._flow = None


def _event(method="GET", path="/", query=None, body=None, headers=None, origin=True):
    hdrs = {"Host": HOST}
    if origin:
        hdrs["X-Origin-Verify"] = SECRET_VALUE
    hdrs.update(headers or {})
    return {
        "httpMethod": method,
        "path": path,
        "queryStringParameters": query,
        "headers": hdrs,
        "body": body,
        "isBase64Encoded": False,
        "requestContext": {"requestId": "r-1"},
    }


class _Ctx:
    function_name = "f"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:f"
    aws_request_id = "r"


def test_requests_without_the_cloudfront_header_are_refused(handler_module):
    r = handler_module.handler(
        _event(path="/.well-known/oauth-authorization-server", origin=False), _Ctx()
    )
    assert r["statusCode"] == 403 and r["body"] == ""
    r = handler_module.handler(
        _event(
            path="/.well-known/oauth-authorization-server", headers={"X-Origin-Verify": "wrong"}
        ),
        _Ctx(),
    )
    assert r["statusCode"] == 403


def test_metadata_routes(handler_module):
    for p in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        r = handler_module.handler(_event(path=p), _Ctx())
        assert r["statusCode"] == 200 and json.loads(r["body"])["resource"] == f"https://{HOST}/mcp"
    r = handler_module.handler(_event(path="/.well-known/oauth-authorization-server"), _Ctx())
    assert json.loads(r["body"])["issuer"] == f"https://{HOST}"
    assert handler_module.handler(_event(path="/nope"), _Ctx())["statusCode"] == 404


def test_authorize_sets_a_host_cookie_and_redirects_to_cognito(handler_module):
    q = {
        "response_type": "code",
        "client_id": "https://claude.ai/oauth/claude-code-client-metadata",
        "redirect_uri": "http://127.0.0.1:5000/callback",
        "code_challenge": "c" * 43,
        "code_challenge_method": "S256",
        "state": "s",
    }
    r = handler_module.handler(_event(path="/oauth/authorize", query=q), _Ctx())
    assert r["statusCode"] == 302 and COGNITO_DOMAIN in r["headers"]["location"]
    (cookie,) = r["multiValueHeaders"]["Set-Cookie"]
    assert (
        cookie.startswith("__Host-mlo_txn_")  # one cookie per transaction
        and "Secure" in cookie
        and "HttpOnly" in cookie
        and "SameSite=Lax" in cookie
    )


def test_form_bodies_are_parsed_and_errors_are_json(handler_module):
    r = handler_module.handler(
        _event(
            "POST",
            "/oauth/token",
            body="grant_type=client_credentials&client_id=https%3A%2F%2Fclaude.ai%2Foauth%2Fclaude-code-client-metadata",
        ),
        _Ctx(),
    )
    assert r["statusCode"] == 400 and json.loads(r["body"]) == {"error": "unsupported_grant_type"}
    assert r["headers"]["cache-control"] == "no-store"


def test_register_parses_json(handler_module):
    r = handler_module.handler(
        _event(
            "POST", "/oauth/register", body=json.dumps({"redirect_uris": ["https://evil.example/"]})
        ),
        _Ctx(),
    )
    assert r["statusCode"] == 400 and json.loads(r["body"])["error"] == "invalid_redirect_uri"


def test_logs_carry_no_values(handler_module, caplog, cognito):
    """The handler logs path, method, status, outcome, family; never a code, token or state."""
    import logging

    caplog.set_level(logging.INFO)
    cognito.refresh_tokens.add("rt-secret")
    body = "grant_type=refresh_token&client_id=https%3A%2F%2Fclaude.ai%2Foauth%2Fclaude-code-client-metadata&refresh_token=rt-secret"
    r = handler_module.handler(_event("POST", "/oauth/token", body=body), _Ctx())
    assert r["statusCode"] == 200
    text = "\n".join(rec.getMessage() for rec in caplog.records) + json.dumps(
        [getattr(rec, "msg", "") for rec in caplog.records], default=str
    )
    assert "rt-secret" not in text and "at-1" not in text and SECRET_VALUE not in text


def test_the_cognito_callback_route_is_exempt_from_the_origin_check(handler_module):
    """Cognito redirects the browser to the API URL directly, so no CloudFront header."""
    r = handler_module.handler(
        _event(path="/oauth/callback", query={"state": "bogus", "code": "c"}, origin=False), _Ctx()
    )
    assert r["statusCode"] == 400  # refused by state/cookie checks, not by the origin gate
    assert "location" not in r["headers"]


def test_callback_reads_its_own_cookie_out_of_a_crowded_jar(handler_module, cognito):
    """The browser sends every cookie for the host; the handler must find the one
    transaction cookie the state names, ignore the rest, and refuse a jar without it."""
    from urllib.parse import parse_qs, urlsplit

    q = {
        "response_type": "code",
        "client_id": "https://claude.ai/oauth/claude-code-client-metadata",
        "redirect_uri": "http://127.0.0.1:48123/callback",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
        "state": "s",
    }
    r = handler_module.handler(_event(path="/oauth/authorize", query=q), _Ctx())
    (set_cookie,) = r["multiValueHeaders"]["Set-Cookie"]
    name, _, value = set_cookie.split(";")[0].partition("=")
    state = parse_qs(urlsplit(r["headers"]["location"]).query)["state"][0]
    code = cognito.issue_code("v")
    jar = f"theme=dark; {name}={value}; __Host-mlo_txn_other=zzz; session=abc"
    ok = handler_module.handler(
        _event(
            path="/oauth/callback", query={"code": code, "state": state}, headers={"Cookie": jar}
        ),
        _Ctx(),
    )
    assert ok["statusCode"] == 200 and "<form" in ok["body"]
    without = handler_module.handler(
        _event(
            path="/oauth/callback",
            query={"code": code, "state": state},
            headers={"Cookie": "theme=dark; __Host-mlo_txn_other=zzz"},
        ),
        _Ctx(),
    )
    assert without["statusCode"] == 400
