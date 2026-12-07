"""Handler-level tests for POST /media/access-session.

These invoke the real ``APIGatewayRestResolver`` (``enable_validation=True``),
which is what catches resolver-registration bugs the domain tests can't — e.g.
a route annotated ``-> Response`` that makes Powertools try (and fail) to build
a Pydantic schema for the Powertools ``Response`` type.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _private_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


def _event() -> dict:
    return {
        "httpMethod": "POST",
        "path": "/media/access-session",
        "resource": "/media/{proxy+}",
        "pathParameters": {"proxy": "access-session"},
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": "{}",
        "isBase64Encoded": False,
    }


def _all_set_cookies(resp: dict) -> list[str]:
    """Collect Set-Cookie values from headers + multiValueHeaders (case-insensitive)."""
    out: list[str] = []
    for k, v in (resp.get("headers") or {}).items():
        if k.lower() == "set-cookie":
            out.append(v)
    for k, v in (resp.get("multiValueHeaders") or {}).items():
        if k.lower() == "set-cookie":
            out.extend(v)
    return out


@patch("routes.access_session.get_signing_material")
@patch("routes.access_session.get_current_context")
def test_access_session_mints_cloudfront_cookies(mock_ctx, mock_material):
    import handler as h
    from domain.cloudfront_signer import load_private_key
    from signing import SigningMaterial

    mock_ctx.return_value = MagicMock(tenant_id="t1")
    mock_material.return_value = SigningMaterial(
        media_domain="media.test.invalid",
        key_pair_id="TESTKEYPAIRID",
        private_key=load_private_key(_private_pem()),
    )

    resp = h.handler(_event(), MagicMock())

    assert resp["statusCode"] == 200, resp
    body = json.loads(resp["body"])
    # Twelve hours by default: one working day per mint.
    assert body["ttlSeconds"] == 43200
    assert body["expiresAt"] > 0

    cookies = " ".join(_all_set_cookies(resp))
    for name in ("CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id"):
        assert name in cookies, f"missing {name} in Set-Cookie: {cookies[:200]}"
    # Cookie is scoped to the tenant's media path and first-party (no Domain).
    assert "Path=/media" in cookies


@patch("routes.access_session.get_signing_material", return_value=None)
@patch("routes.access_session.get_current_context")
def test_an_unconfigured_plane_is_a_503(mock_ctx, _mock_material):
    """The SPA reads 503 as "no media plane here" and stops minting."""
    import handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1")

    resp = h.handler(_event(), MagicMock())

    assert resp["statusCode"] == 503
    assert json.loads(resp["body"])["error"]["code"] == "MEDIA_DELIVERY_NOT_CONFIGURED"


@patch("routes.access_session.get_signing_material")
@patch("routes.access_session.get_current_context")
def test_delete_expires_every_media_cookie_on_the_same_path(mock_ctx, mock_material):
    """Sign-out: the cookies are HttpOnly, so only the server can remove them."""
    import handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1")
    resp = h.handler({**_event(), "httpMethod": "DELETE", "body": None}, MagicMock())

    assert resp["statusCode"] == 200, resp
    cookies = _all_set_cookies(resp)
    for name in ("CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id"):
        [header] = [c for c in cookies if c.startswith(f"{name}=")]
        assert header.startswith(f"{name}=;")
        assert "Max-Age=0" in header and "Path=/media" in header
        assert "HttpOnly" in header and "Secure" in header
    # Ending a session needs no signing key (works without a media plane).
    mock_material.assert_not_called()
