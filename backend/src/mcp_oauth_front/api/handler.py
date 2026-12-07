"""Lambda handler for the OAuth front (API Gateway REST proxy events).

Reachable only through the deployment's CloudFront distribution: every request must carry
the ``X-Origin-Verify`` header CloudFront adds (``shared_utilities.origin_verify``), so the
API's own URL is not a second front door.

Environment:
    MCP_FRONT_HOST_SSM_PARAM   SSM path of the public host (the UI domain), read at runtime
    MCP_FRONT_HOST             optional fixed host (tests, or a dedicated custom domain)
    MCP_FRONT_CALLBACK_HOST    host (optionally with a path prefix, e.g. ``<api>/prod``)
                               registered with Cognito as the callback; defaults to the
                               public host
    COGNITO_DOMAIN             <prefix>.auth.<region>.amazoncognito.com
    COGNITO_CLIENT_IDS         JSON {family: cognito app client id}
    ENABLED_FAMILIES           comma-separated family names
    KMS_MAC_KEY_ID             HMAC_256 key
    KMS_WRAP_KEY_ID            symmetric key
    DEPLOYMENT_NAME            shown on the consent page
    X_ORIGIN_VERIFY_SECRET_ARN see shared_utilities.origin_verify
"""

from __future__ import annotations

import base64
import json
import os
import urllib.parse
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit

from shared_utilities.origin_verify import validate_origin_verify

try:  # package import (tests) vs Lambda-flat (bundled with the function)
    from mcp_oauth_front.domain.flow import TXN_COOKIE_PREFIX, Flow, FrontConfig, Response
    from mcp_oauth_front.domain.tokens import Tokens
    from mcp_oauth_front.infra.adapters import (
        CimdFetcher,
        CognitoOAuth,
        KmsSealer,
        KmsSigner,
        load_pinned,
    )
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.flow import TXN_COOKIE_PREFIX, Flow, FrontConfig, Response
    from domain.tokens import Tokens
    from infra.adapters import CimdFetcher, CognitoOAuth, KmsSealer, KmsSigner, load_pinned

logger = Logger(service="mcp-oauth-front")
metrics = Metrics(namespace="MediaLake/McpOAuthFront", service="mcp-oauth-front")

_flow: Flow | None = None
_host_cache: tuple[float, str] | None = None


def _host() -> str:
    """The public host. Fixed by env for tests, else the UI domain from SSM (cached 5 min)."""
    global _host_cache
    import time

    fixed = os.environ.get("MCP_FRONT_HOST")
    if fixed:
        return fixed
    if _host_cache and _host_cache[0] > time.time():
        return _host_cache[1]
    param = os.environ["MCP_FRONT_HOST_SSM_PARAM"]
    value = boto3.client("ssm").get_parameter(Name=param)["Parameter"]["Value"]
    _host_cache = (time.time() + 300, value)
    return value


def _get_flow() -> Flow:
    global _flow
    host = _host()
    if _flow is not None and _flow.cfg.host == host:
        return _flow
    kms = boto3.client("kms")
    cfg = FrontConfig(
        host=host,
        cognito_domain=os.environ["COGNITO_DOMAIN"],
        cognito_client_ids=json.loads(os.environ["COGNITO_CLIENT_IDS"]),
        enabled_families=frozenset(
            f for f in os.environ.get("ENABLED_FAMILIES", "").split(",") if f
        ),
        deployment_name=os.environ.get("DEPLOYMENT_NAME", "Media Lake"),
        callback_host=os.environ.get("MCP_FRONT_CALLBACK_HOST") or None,
    )
    pinned_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "infra", "pinned_cimd"
    )

    def on_fallback(url: str, why: str) -> None:
        metrics.add_metric(name="CimdFetchFallback", unit=MetricUnit.Count, value=1)
        logger.warning(
            "CIMD live fetch failed; using pinned copy", extra={"cimd_url": url, "reason": why}
        )

    _flow = Flow(
        cfg,
        Tokens(
            KmsSigner(kms, os.environ["KMS_MAC_KEY_ID"]),
            KmsSealer(kms, os.environ["KMS_WRAP_KEY_ID"]),
        ),
        CimdFetcher(load_pinned(pinned_dir), on_fallback=on_fallback),
        CognitoOAuth(cfg.cognito_domain),
    )
    return _flow


# --- event helpers -------------------------------------------------------------


def _headers(event: dict) -> dict[str, str]:
    return {k.lower(): v for k, v in (event.get("headers") or {}).items() if v is not None}


def _query(event: dict) -> dict[str, str]:
    return {k: v for k, v in (event.get("queryStringParameters") or {}).items() if v is not None}


def _body_text(event: dict) -> str:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8", "replace")
    return body


def _form(event: dict) -> dict[str, str]:
    return {
        k: v[0] for k, v in urllib.parse.parse_qs(_body_text(event), keep_blank_values=True).items()
    }


def _json(event: dict) -> dict[str, Any]:
    # RFC 7591 registration bodies are JSON; the only JSON request this front accepts.
    return _parse_json_object(_body_text(event))


def _parse_json_object(text: str) -> dict[str, Any]:
    try:
        obj = json.loads(text or "{}")
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _cookies(event: dict) -> dict[str, str]:
    """The front's own transaction cookies (``__Host-mlo_txn_<id>``), name → value."""
    out: dict[str, str] = {}
    for part in _headers(event).get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k.startswith(TXN_COOKIE_PREFIX) and v:
            out[k] = v
    return out


def _to_apigw(r: Response) -> dict[str, Any]:
    out: dict[str, Any] = {"statusCode": r.status, "headers": dict(r.headers), "body": r.body}
    if r.cookies:
        out["multiValueHeaders"] = {"Set-Cookie": list(r.cookies)}
    return out


# --- routing ------------------------------------------------------------------


@logger.inject_lambda_context(clear_state=True)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict, _context: Any) -> dict[str, Any]:
    method = (event.get("httpMethod") or "GET").upper()
    path = event.get("path") or "/"

    # Cognito redirects the browser to /oauth/callback on the API's own URL, so that one
    # route cannot carry CloudFront's header. It is safe without it: it accepts nothing
    # but a MACed state that this front minted plus the matching browser cookie.
    if path != "/oauth/callback" and not validate_origin_verify(event):
        # Not via CloudFront. No details: this is the API's own URL being probed.
        return {"statusCode": 403, "headers": {"cache-control": "no-store"}, "body": ""}
    flow = _get_flow()

    r: Response
    if method == "GET" and path in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    ):
        r = flow.protected_resource()
    elif method == "GET" and path == "/.well-known/oauth-authorization-server":
        r = flow.authorization_server()
    elif method == "POST" and path == "/oauth/register":
        r = flow.register(_json(event))
    elif method == "GET" and path == "/oauth/authorize":
        r = flow.authorize(_query(event))
    elif method == "GET" and path == "/oauth/callback":
        r = flow.callback(_query(event), _cookies(event))
    elif method == "POST" and path == "/oauth/consent":
        r = flow.consent(_form(event), _cookies(event))
    elif method == "POST" and path == "/oauth/token":
        r = flow.token(_form(event))
    elif method == "POST" and path == "/oauth/revoke":
        r = flow.revoke(_form(event))
    else:
        r = Response.json(404, {"error": "not_found"}, outcome="not_found")

    # Never log codes, tokens, state, cookies or verifiers: only what the route decided.
    logger.info(
        "oauth-front",
        extra={
            "path": path,
            "method": method,
            "status": r.status,
            "outcome": r.outcome,
            "family": r.family,
        },
    )
    metrics.add_dimension(name="family", value=r.family or "none")
    metrics.add_metric(name=f"Outcome_{r.outcome or 'none'}", unit=MetricUnit.Count, value=1)
    return _to_apigw(r)
