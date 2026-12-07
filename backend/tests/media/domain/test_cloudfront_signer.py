"""Tests for the CloudFront signed-cookie / signed-URL generator.

We generate a throwaway RSA key, sign, then **verify the signature with the
public key** over the exact policy bytes — proving the signer produces a
CloudFront-valid RSA-SHA1 signature over the right (tenant-scoped) policy. This
is the deploy-independent correctness check; CloudFront acceptance is verified
later against a real distribution.

"""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from domain import cloudfront_signer as sgn


@pytest.fixture(scope="module")
def keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return pem, private_key.public_key()


def _cf_b64_decode(value: str) -> bytes:
    """Reverse CloudFront's URL-safe base64 (-_~ → +=/) and decode."""
    std = value.translate(str.maketrans({"-": "+", "_": "=", "~": "/"}))
    return base64.b64decode(std)


def _verify(public_key, signature: bytes, message: bytes) -> None:
    # Raises InvalidSignature if the signature does not match — RSA-SHA1 PKCS#1 v1.5.
    public_key.verify(signature, message, padding.PKCS1v15(), hashes.SHA1())


class TestBuildCustomPolicy:
    def test_policy_is_compact_and_well_formed(self):
        policy = sgn.build_custom_policy("https://d/media/*/tenant/t1/*", 1_900_000_000)
        assert " " not in policy  # compact (signed verbatim)
        doc = json.loads(policy)
        stmt = doc["Statement"][0]
        assert stmt["Resource"] == "https://d/media/*/tenant/t1/*"
        assert stmt["Condition"]["DateLessThan"]["AWS:EpochTime"] == 1_900_000_000


class TestSignedCookies:
    def test_three_cookies_with_valid_signature_over_the_policy(self, keypair):
        pem, public_key = keypair
        resource = "https://d123.cloudfront.net/media/*/tenant/t1/*"
        cookies = sgn.signed_cookies(
            resource=resource,
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=pem,
        )
        assert set(cookies) == {
            sgn.COOKIE_POLICY,
            sgn.COOKIE_SIGNATURE,
            sgn.COOKIE_KEY_PAIR_ID,
        }
        assert cookies[sgn.COOKIE_KEY_PAIR_ID] == "K123"

        policy_bytes = _cf_b64_decode(cookies[sgn.COOKIE_POLICY])
        signature = _cf_b64_decode(cookies[sgn.COOKIE_SIGNATURE])
        # The policy scopes the session to this tenant only.
        assert json.loads(policy_bytes)["Statement"][0]["Resource"] == resource
        # The signature validates against the public key over the policy bytes.
        _verify(public_key, signature, policy_bytes)

    def test_cookie_values_use_cloudfront_url_safe_alphabet(self, keypair):
        pem, _ = keypair
        cookies = sgn.signed_cookies(
            resource="https://d/media/*/tenant/t1/*",
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=pem,
        )
        for name in (sgn.COOKIE_POLICY, sgn.COOKIE_SIGNATURE):
            val = cookies[name]
            assert "+" not in val and "/" not in val and "=" not in val

    def test_tampered_policy_fails_verification(self, keypair):
        pem, public_key = keypair
        cookies = sgn.signed_cookies(
            resource="https://d/media/*/tenant/t1/*",
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=pem,
        )
        signature = _cf_b64_decode(cookies[sgn.COOKIE_SIGNATURE])
        # An attacker swapping in a different-tenant policy must not verify.
        forged = sgn.build_custom_policy("https://d/media/*/tenant/t2/*", 1_900_000_000)
        with pytest.raises(Exception):  # noqa: B017,PT011 — InvalidSignature
            _verify(public_key, signature, forged.encode("utf-8"))


class TestSignedUrl:
    def test_a_parsed_key_signs_exactly_like_its_pem(self, keypair):
        """The fast path: a caller that parsed the key once passes the key itself."""
        pem, public_key = keypair
        resource = "https://d123.cloudfront.net/media/*/tenant/t1/*"
        cookies = sgn.signed_cookies(
            resource=resource,
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=sgn.load_private_key(pem),
        )
        policy_bytes = _cf_b64_decode(cookies[sgn.COOKIE_POLICY])
        _verify(public_key, _cf_b64_decode(cookies[sgn.COOKIE_SIGNATURE]), policy_bytes)

    def test_a_non_rsa_key_is_refused(self):
        from cryptography.hazmat.primitives.asymmetric import ec

        pem = (
            ec.generate_private_key(ec.SECP256R1())
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            .decode("ascii")
        )
        with pytest.raises(ValueError, match="RSA"):
            sgn.load_private_key(pem)

    def test_signed_url_has_valid_policy_signature_keypair(self, keypair):
        pem, public_key = keypair
        base = "https://d123.cloudfront.net/media/proxy/tenant/t1/assets/a1/representations/rep-1/v1/proxy.mp4"
        url = sgn.signed_url(
            url=base,
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=pem,
        )
        assert url.startswith(base + "?")
        q = parse_qs(urlsplit(url).query)
        assert q["Key-Pair-Id"] == ["K123"]
        policy_bytes = _cf_b64_decode(q["Policy"][0])
        signature = _cf_b64_decode(q["Signature"][0])
        assert json.loads(policy_bytes)["Statement"][0]["Resource"] == base
        _verify(public_key, signature, policy_bytes)

    def test_content_disposition_is_baked_into_the_signed_resource(self, keypair):
        pem, public_key = keypair
        base = "https://d123.cloudfront.net/media/proxy/tenant/t1/assets/a1/x.mp4"
        url = sgn.signed_url(
            url=base,
            expires_epoch=1_900_000_000,
            key_pair_id="K123",
            private_key_pem=pem,
            content_disposition='attachment; filename="clip.mp4"',
        )
        q = parse_qs(urlsplit(url).query)
        policy_bytes = _cf_b64_decode(q["Policy"][0])
        resource = json.loads(policy_bytes)["Statement"][0]["Resource"]
        # The disposition is part of the signed resource (so it can't be altered).
        assert "response-content-disposition" in resource
        signature = _cf_b64_decode(q["Signature"][0])
        _verify(public_key, signature, policy_bytes)
