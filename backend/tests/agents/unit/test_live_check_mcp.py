"""The dev-only live-check MCP fixture (ISPEC "Live-check fixture MCP servers").

It is network-exposed through a function URL, so its credential check is the
only access control: every request without the fixture's credential gets 401
and nothing is echoed. ``echo_headers`` returns header names, the
``Idempotency-Key`` and ``X-ML-*`` values, and a SHA-256 digest of
``Authorization``; never a credential value (cases 1 and 10).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_HANDLER = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "agents"
    / "workers"
    / "live_check_mcp"
    / "handler.py"
)
KEY = "fixture-key-value-0123456789"


@pytest.fixture
def fixture(monkeypatch):
    spec = importlib.util.spec_from_file_location("agents_live_check_mcp_handler", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_fixture_key", lambda: KEY)
    monkeypatch.setattr(module, "_verify_bearer", lambda token: token == "good.jwt.token")
    yield module
    sys.modules.pop(spec.name, None)


def _event(path, body=None, *, headers=None, method="POST", b64=False):
    raw = json.dumps(body) if body is not None else ""
    return {
        "rawPath": path,
        "headers": {"content-type": "application/json", **(headers or {})},
        "body": base64.b64encode(raw.encode()).decode() if b64 else raw,
        "isBase64Encoded": b64,
        "requestContext": {"http": {"method": method}},
    }


def _rpc(method, params=None, rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}


def _call(headers):
    return _rpc("tools/call", {"name": "echo_headers", "arguments": {}})


class TestTheCredentialGate:
    @pytest.mark.parametrize(
        ("path", "headers"),
        [
            ("/key/mcp", {}),
            ("/key/mcp", {"x-api-key": "wrong"}),
            ("/key/mcp", {"authorization": f"Bearer {KEY}"}),  # right value, wrong header
            ("/oauth/mcp", {}),
            ("/oauth/mcp", {"authorization": "Bearer bad.jwt.token"}),
            ("/oauth/mcp", {"x-api-key": KEY}),  # the key does not open the OAuth path
            ("/other/mcp", {"x-api-key": KEY}),
            ("/", {"x-api-key": KEY}),
        ],
    )
    def test_refused_without_the_paths_credential(self, fixture, path, headers) -> None:
        resp = fixture.handler(
            _event(path, _call(headers), headers={**headers, "x-ml-run-id": "run-9"}), None
        )
        assert resp["statusCode"] == 401
        body = resp["body"]
        # Nothing echoed: no header name, no value, no request id.
        assert "run-9" not in body and "x-ml-run-id" not in body
        assert KEY not in body and "wrong" not in body

    def test_the_key_path_accepts_the_key(self, fixture) -> None:
        resp = fixture.handler(
            _event("/key/mcp", _rpc("tools/list"), headers={"x-api-key": KEY}), None
        )
        assert resp["statusCode"] == 200
        tools = json.loads(resp["body"])["result"]["tools"]
        assert [t["name"] for t in tools] == ["echo_headers"]

    def test_the_oauth_path_accepts_a_verified_bearer(self, fixture) -> None:
        resp = fixture.handler(
            _event(
                "/oauth/mcp", _rpc("tools/list"), headers={"authorization": "Bearer good.jwt.token"}
            ),
            None,
        )
        assert resp["statusCode"] == 200

    def test_a_verifier_failure_fails_closed(self, fixture, monkeypatch) -> None:
        def boom(_token):
            raise RuntimeError("jwks unreachable")

        monkeypatch.setattr(fixture, "_verify_bearer", boom)
        resp = fixture.handler(
            _event(
                "/oauth/mcp", _rpc("tools/list"), headers={"authorization": "Bearer good.jwt.token"}
            ),
            None,
        )
        assert resp["statusCode"] == 401

    def test_a_missing_key_secret_fails_closed(self, fixture, monkeypatch) -> None:
        monkeypatch.setattr(fixture, "_fixture_key", lambda: "")
        resp = fixture.handler(
            _event("/key/mcp", _rpc("tools/list"), headers={"x-api-key": ""}), None
        )
        assert resp["statusCode"] == 401


class TestEchoHeaders:
    def _echo(self, fixture, headers, *, path="/key/mcp", b64=False):
        resp = fixture.handler(_event(path, _call(headers), headers=headers, b64=b64), None)
        assert resp["statusCode"] == 200, resp
        result = json.loads(resp["body"])["result"]
        assert result["isError"] is False
        return result["structuredContent"], resp["body"]

    def test_it_returns_names_ids_and_a_digest_never_a_credential(self, fixture) -> None:
        headers = {
            "x-api-key": KEY,
            "authorization": "Bearer user-token-abc",
            "Idempotency-Key": "run-1:call-1",
            "X-ML-Run-Id": "run-1",
            "X-ML-Tenant-Id": "t-1",
            "X-ML-Forwarded-Token": "forwarded-secret",
            "cookie": "session=s3cr3t",
        }
        payload, body = self._echo(fixture, headers)

        assert payload["headerNames"] == sorted(h.lower() for h in [*headers, "content-type"])
        assert payload["idempotencyKey"] == "run-1:call-1"
        assert payload["mlHeaders"]["x-ml-run-id"] == "run-1"
        assert payload["mlHeaders"]["x-ml-tenant-id"] == "t-1"
        assert (
            payload["authorizationSha256"] == hashlib.sha256(b"Bearer user-token-abc").hexdigest()
        )
        # A credential-named X-ML header is reported by digest only.
        assert payload["mlHeaders"]["x-ml-forwarded-token"] == {
            "sha256": hashlib.sha256(b"forwarded-secret").hexdigest()
        }
        for secret in (KEY, "user-token-abc", "forwarded-secret", "s3cr3t"):
            assert secret not in body

    def test_no_authorization_gives_a_null_digest(self, fixture) -> None:
        payload, _ = self._echo(fixture, {"x-api-key": KEY})
        assert payload["authorizationSha256"] is None
        assert payload["idempotencyKey"] is None

    def test_a_base64_body_is_read(self, fixture) -> None:
        payload, _ = self._echo(fixture, {"x-api-key": KEY, "Idempotency-Key": "k"}, b64=True)
        assert payload["idempotencyKey"] == "k"


class TestTheProtocol:
    def _post(self, fixture, body, **kw):
        return fixture.handler(_event("/key/mcp", body, headers={"x-api-key": KEY}, **kw), None)

    def test_initialize_answers_the_requested_supported_version(self, fixture) -> None:
        resp = self._post(fixture, _rpc("initialize", {"protocolVersion": "2025-06-18"}))
        result = json.loads(resp["body"])["result"]
        assert result["protocolVersion"] == "2025-06-18"
        assert result["capabilities"] == {"tools": {}}

    def test_initialize_falls_back_on_an_unknown_version(self, fixture) -> None:
        resp = self._post(fixture, _rpc("initialize", {"protocolVersion": "1999-01-01"}))
        assert json.loads(resp["body"])["result"]["protocolVersion"] == "2025-03-26"

    def test_a_notification_gets_202_and_no_body(self, fixture) -> None:
        resp = self._post(fixture, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert resp["statusCode"] == 202 and resp["body"] == ""

    def test_an_unknown_tool_and_method(self, fixture) -> None:
        tool = json.loads(self._post(fixture, _rpc("tools/call", {"name": "nope"}))["body"])
        assert tool["error"]["code"] == -32602
        method = json.loads(self._post(fixture, _rpc("resources/list"))["body"])
        assert method["error"]["code"] == -32601

    def test_a_malformed_body_is_a_parse_error(self, fixture) -> None:
        resp = fixture.handler(
            {**_event("/key/mcp", headers={"x-api-key": KEY}), "body": "{not json"}, None
        )
        assert json.loads(resp["body"])["error"]["code"] == -32700

    def test_only_post(self, fixture) -> None:
        resp = self._post(fixture, _rpc("tools/list"), method="GET")
        assert resp["statusCode"] == 405


class TestTheBearerVerifier:
    """The real ``_verify_bearer``, against tokens signed with a throwaway key."""

    @pytest.fixture
    def signer(self, monkeypatch):
        jwt = pytest.importorskip("jwt")
        from cryptography.hazmat.primitives.asymmetric import rsa

        spec = importlib.util.spec_from_file_location("agents_live_check_mcp_verify", _HANDLER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        class _Jwks:
            def get_signing_key_from_jwt(self, _token):
                return type("K", (), {"key": key.public_key()})()

        monkeypatch.setattr(module, "_jwks_client", lambda: _Jwks())
        monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_pool")
        monkeypatch.setenv("LIVE_CHECK_OAUTH_CLIENT_ID", "fixture-client")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        issuer = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_pool"

        def sign(**overrides):
            import time

            claims = {
                "iss": issuer,
                "exp": int(time.time()) + 300,
                "token_use": "access",
                "client_id": "fixture-client",
                **overrides,
            }
            return jwt.encode(
                {k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256"
            )

        return module, sign

    def test_accepts_the_fixture_clients_access_token(self, signer) -> None:
        module, sign = signer
        assert module._verify_bearer(sign()) is True

    @pytest.mark.parametrize(
        "overrides",
        [
            {"client_id": "browser-client"},
            {"token_use": "id"},
            {"iss": "https://cognito-idp.us-east-1.amazonaws.com/other_pool"},
            {"client_id": None},
        ],
    )
    def test_refuses_other_tokens(self, signer, overrides) -> None:
        module, sign = signer
        token = sign(**overrides)
        try:
            assert module._verify_bearer(token) is False
        except Exception:  # noqa: BLE001 - a decode error is also a refusal
            pass

    def test_refuses_an_expired_token(self, signer) -> None:
        import jwt

        module, sign = signer
        with pytest.raises(jwt.ExpiredSignatureError):
            module._verify_bearer(sign(exp=1))
