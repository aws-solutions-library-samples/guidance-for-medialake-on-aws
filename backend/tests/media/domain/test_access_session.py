"""Tests for the media access-session domain (tenant-scoped cookie minting)."""

from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from domain import access_session as sess
from domain import cloudfront_signer as sgn


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode("ascii")
    return pem, key.public_key()


def _cf_b64_decode(value: str) -> bytes:
    return base64.b64decode(value.translate(str.maketrans({"-": "+", "_": "=", "~": "/"})))


class TestTenantResource:
    def test_resource_is_tenant_scoped(self):
        assert (
            sess.tenant_cookie_resource("d.cloudfront.net", "t1")
            == "https://d.cloudfront.net/media/*/tenant/t1/*"
        )

    def test_tenants_get_distinct_resources(self):
        assert sess.tenant_cookie_resource("d", "t1") != sess.tenant_cookie_resource("d", "t2")


class TestMintAccessCookies:
    def test_cookies_scope_session_to_tenant_and_verify(self, keypair):
        pem, public_key = keypair
        cookies = sess.mint_access_cookies(
            tenant_id="t1",
            media_domain="d123.cloudfront.net",
            key_pair_id="K1",
            private_key_pem=pem,
            expires_epoch=1_900_000_000,
        )
        assert set(cookies) == {sgn.COOKIE_POLICY, sgn.COOKIE_SIGNATURE, sgn.COOKIE_KEY_PAIR_ID}
        assert cookies[sgn.COOKIE_KEY_PAIR_ID] == "K1"
        policy = _cf_b64_decode(cookies[sgn.COOKIE_POLICY])
        sig = _cf_b64_decode(cookies[sgn.COOKIE_SIGNATURE])
        assert (
            json.loads(policy)["Statement"][0]["Resource"]
            == "https://d123.cloudfront.net/media/*/tenant/t1/*"
        )
        public_key.verify(sig, policy, padding.PKCS1v15(), hashes.SHA1())  # no raise


class TestBuildSessionPayload:
    def test_payload_has_body_and_three_cookie_headers(self, keypair):
        pem, _ = keypair
        body, headers = sess.build_session_payload(
            tenant_id="t1",
            media_domain="d.cloudfront.net",
            key_pair_id="K1",
            private_key_pem=pem,
            ttl_seconds=3600,
            now_epoch=1_800_000_000,
        )
        assert body == {"expiresAt": 1_800_003_600, "ttlSeconds": 3600}
        assert len(headers) == 3
        assert all("Path=/media" in h and "Max-Age=3600" in h for h in headers)


class TestSetCookieHeaders:
    def test_headers_are_media_scoped_and_secure(self):
        cookies = {
            "CloudFront-Policy": "PPP",
            "CloudFront-Signature": "SSS",
            "CloudFront-Key-Pair-Id": "K1",
        }
        headers = sess.set_cookie_headers(cookies, max_age=3600)
        assert len(headers) == 3
        for h in headers:
            assert "Path=/media" in h
            assert "Max-Age=3600" in h
            assert "Secure" in h
            assert "HttpOnly" in h
            assert "SameSite=Lax" in h
        # cookie name=value preserved (and no Domain → first-party)
        assert any(h.startswith("CloudFront-Policy=PPP;") for h in headers)
        assert all("Domain=" not in h for h in headers)

    def test_cookie_values_are_rfc6265_safe(self, keypair):
        # CloudFront URL-safe base64 (-_~) → valid cookie octets, no quoting needed.
        pem, _ = keypair
        cookies = sess.mint_access_cookies(
            tenant_id="t1",
            media_domain="d",
            key_pair_id="K1",
            private_key_pem=pem,
            expires_epoch=1_900_000_000,
        )
        headers = sess.set_cookie_headers(cookies, max_age=3600)
        for h in headers:
            value = h.split(";", 1)[0].split("=", 1)[1]
            assert all(c not in value for c in ' ",;\\')
