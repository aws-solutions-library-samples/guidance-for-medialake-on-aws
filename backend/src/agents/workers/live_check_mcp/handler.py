"""Dev-only live-check MCP fixture server.

A minimal stateless MCP server over Streamable HTTP with JSON responses, behind
a Lambda function URL. It exists only when ``agents.live_check_fixtures_enabled``
is true, and the switch is off in every committed environment file.

ACCESS CONTROL. The function URL has no AWS auth (a gateway MCP server target
calls with an API key or an OAuth bearer, not SigV4), so the credential check
here is the only gate, and it fails closed:

* ``/key/mcp`` admits only a request whose ``x-api-key`` equals the fixture key
  secret's value, compared in constant time. A missing or unreadable secret
  admits nothing.
* ``/oauth/mcp`` admits only a bearer JWT that verifies against the Media Lake
  user pool's keys and was issued to the fixture OAuth client. Any verifier
  error admits nothing.
* Every other path and every refusal is ``401`` with a fixed body that echoes
  nothing from the request.

WHAT IT REVEALS. ``echo_headers`` returns the lowercased header names, the
``Idempotency-Key`` value, the ``X-ML-*`` values (a credential-named one only as
a SHA-256 digest), and a SHA-256 digest of ``Authorization``. It never returns
the value of ``Authorization``, the API-key header, or any other header
("the MCP server target gets only the digest").
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from functools import lru_cache
from typing import Any

#: The API-key header the gateway's API-key credential provider sends.
API_KEY_HEADER = "x-api-key"
#: Versions this fixture speaks; 2025-03-26 is the default.
SUPPORTED_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28")
DEFAULT_VERSION = "2025-03-26"
#: X-ML-* headers whose names say they carry a credential: digests only.
_CREDENTIAL_WORDS = ("token", "secret", "key", "password", "credential", "authorization")

_ECHO_TOOL = {
    "name": "echo_headers",
    "description": "Returns the names of the headers this server received, the Idempotency-Key and "
    "X-ML-* values, and a SHA-256 digest of Authorization. Never a credential value.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True},
}

_UNAUTHORIZED = {
    "statusCode": 401,
    "headers": {"content-type": "application/json", "www-authenticate": "Bearer"},
    "body": json.dumps({"error": "unauthorized"}),
}


# ---------------------------------------------------------------------------
# Credentials (each replaced in unit tests)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _fixture_key() -> str:
    """The fixture key secret's value, read once per container; '' on any error."""
    arn = os.environ.get("LIVE_CHECK_FIXTURE_KEY_SECRET_ARN", "")
    if not arn:
        return ""
    try:
        import boto3

        return (
            boto3.client("secretsmanager").get_secret_value(SecretId=arn).get("SecretString", "")
            or ""
        )
    except Exception:  # noqa: BLE001 - fail closed: no key, no admission
        return ""


@lru_cache(maxsize=1)
def _jwks_client() -> Any:
    import jwt

    region = os.environ.get("AWS_REGION", "us-east-1")
    pool = os.environ["COGNITO_USER_POOL_ID"]
    return jwt.PyJWKClient(
        f"https://cognito-idp.{region}.amazonaws.com/{pool}/.well-known/jwks.json"
    )


def _verify_bearer(token: str) -> bool:
    """True only for a pool-signed access token issued to the fixture client."""
    import jwt

    client_id = os.environ.get("LIVE_CHECK_OAUTH_CLIENT_ID", "")
    pool = os.environ.get("COGNITO_USER_POOL_ID", "")
    if not client_id or not pool:
        return False
    region = os.environ.get("AWS_REGION", "us-east-1")
    key = _jwks_client().get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        issuer=f"https://cognito-idp.{region}.amazonaws.com/{pool}",
        options={"require": ["exp", "iss", "token_use", "client_id"]},
    )
    return claims.get("token_use") == "access" and claims.get("client_id") == client_id


def _admitted(path: str, headers: dict[str, str]) -> bool:
    try:
        if path == "/key/mcp":
            expected = _fixture_key()
            presented = headers.get(API_KEY_HEADER, "")
            return bool(expected) and hmac.compare_digest(presented.encode(), expected.encode())
        if path == "/oauth/mcp":
            auth = headers.get("authorization", "")
            scheme, _, token = auth.partition(" ")
            return scheme.lower() == "bearer" and bool(token) and _verify_bearer(token)
    except Exception:  # noqa: BLE001 - fail closed on any verifier error
        return False
    return False


# ---------------------------------------------------------------------------
# echo_headers
# ---------------------------------------------------------------------------


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def echo_headers(headers: dict[str, str]) -> dict[str, Any]:
    ml: dict[str, Any] = {}
    for name, value in headers.items():
        if not name.startswith("x-ml-"):
            continue
        if any(word in name for word in _CREDENTIAL_WORDS):
            ml[name] = {"sha256": _digest(value)}
        else:
            ml[name] = value
    auth = headers.get("authorization")
    return {
        "headerNames": sorted(headers),
        "idempotencyKey": headers.get("idempotency-key"),
        "mlHeaders": ml,
        "authorizationSha256": _digest(auth) if auth is not None else None,
    }


# ---------------------------------------------------------------------------
# JSON-RPC
# ---------------------------------------------------------------------------


def _result(rid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _dispatch(message: dict[str, Any], headers: dict[str, str]) -> dict[str, Any] | None:
    method = message.get("method")
    rid = message.get("id")
    if rid is None:
        return None  # a notification: no response
    params = message.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _result(
            rid,
            {
                "protocolVersion": asked if asked in SUPPORTED_VERSIONS else DEFAULT_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "medialake-live-check-mcp", "version": "1.0.0"},
            },
        )
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": [_ECHO_TOOL]})
    if method == "tools/call":
        if params.get("name") != _ECHO_TOOL["name"]:
            return _error(rid, -32602, "unknown tool")
        payload = echo_headers(headers)
        return _result(
            rid,
            {
                "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
                "structuredContent": payload,
                "isError": False,
            },
        )
    return _error(rid, -32601, "method not found")


def _json(status: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": "" if body is None else json.dumps(body),
    }


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Lambda function URL entry point (payload format 2.0)."""
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    path = event.get("rawPath") or "/"
    if not _admitted(path, headers):
        return dict(_UNAUTHORIZED)

    method = ((event.get("requestContext") or {}).get("http") or {}).get("method", "POST")
    if method != "POST":
        return {**_json(405, None), "headers": {"allow": "POST"}}

    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        message = json.loads(raw)
    except (TypeError, ValueError):
        return _json(200, _error(None, -32700, "parse error"))
    if not isinstance(message, dict):
        return _json(200, _error(None, -32600, "invalid request"))

    answer = _dispatch(message, headers)
    if answer is None:
        return {"statusCode": 202, "headers": {}, "body": ""}
    return _json(200, answer)
