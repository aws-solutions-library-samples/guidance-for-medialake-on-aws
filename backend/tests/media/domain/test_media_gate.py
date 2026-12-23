"""Tests for the media gate: the signed-cookie check the private UI's ALB relies on."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from domain import access_session as sess
from domain import media_gate as gate

DOMAIN = "medialake.example.com"
KEY_ID = "K123"
NOW = 1_800_000_000


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cookies(key, tenant="t1", expires=NOW + 600):
    return sess.mint_access_cookies(
        tenant_id=tenant,
        media_domain=DOMAIN,
        key_pair_id=KEY_ID,
        private_key_pem=key,
        expires_epoch=expires,
    )


def _url(tenant="t1", kind="proxy", rest="assets/a1/representations/r1/v1/proxy.mp4"):
    return f"https://{DOMAIN}/media/{kind}/tenant/{tenant}/{rest}"


def _verify(cookies, key, url=None, now=NOW):
    gate.verify(
        cookies, url=url or _url(), key_pair_id=KEY_ID, public_key=key.public_key(), now_epoch=now
    )


class TestVerify:
    def test_minted_cookie_grants_its_tenant(self, key):
        _verify(_cookies(key), key)

    def test_grants_every_media_kind_of_the_tenant(self, key):
        for kind in ("proxy", "thumb", "tiles", "display"):
            _verify(_cookies(key), key, url=_url(kind=kind))

    def test_other_tenant_is_denied(self, key):
        with pytest.raises(gate.Denied):
            _verify(_cookies(key, tenant="t1"), key, url=_url(tenant="t2"))

    def test_tenant_prefix_is_not_a_tenant(self, key):
        # A cookie for tenant t1 must not cover tenant t10.
        with pytest.raises(gate.Denied):
            _verify(_cookies(key, tenant="t1"), key, url=_url(tenant="t10"))

    def test_expired_is_denied(self, key):
        with pytest.raises(gate.Denied):
            _verify(_cookies(key, expires=NOW), key, now=NOW)

    def test_signature_from_another_key_is_denied(self, key, other_key):
        with pytest.raises(gate.Denied):
            _verify(_cookies(other_key), key)

    def test_tampered_policy_is_denied(self, key):
        good = _cookies(key, tenant="t1")
        forged = _cookies(key, tenant="t2")
        forged[gate.COOKIE_SIGNATURE] = good[gate.COOKIE_SIGNATURE]
        with pytest.raises(gate.Denied):
            _verify(forged, key, url=_url(tenant="t2"))

    def test_wrong_key_pair_id_is_denied(self, key):
        cookies = _cookies(key)
        cookies[gate.COOKIE_KEY_PAIR_ID] = "KOTHER"
        with pytest.raises(gate.Denied):
            _verify(cookies, key)

    @pytest.mark.parametrize(
        "missing", [gate.COOKIE_POLICY, gate.COOKIE_SIGNATURE, gate.COOKIE_KEY_PAIR_ID]
    )
    def test_missing_cookie_is_denied(self, key, missing):
        cookies = _cookies(key)
        del cookies[missing]
        with pytest.raises(gate.Denied):
            _verify(cookies, key)

    def test_garbage_cookie_is_denied(self, key):
        cookies = _cookies(key)
        cookies[gate.COOKIE_POLICY] = "!!!not base64!!!"
        with pytest.raises(gate.Denied):
            _verify(cookies, key)

    def test_other_host_is_denied(self, key):
        with pytest.raises(gate.Denied):
            _verify(_cookies(key), key, url=_url().replace(DOMAIN, "evil.example.com"))


class TestParseCookies:
    def test_several_headers_and_spacing(self):
        jar = gate.parse_cookies(["a=1; b=2", "CloudFront-Policy=x~y_"])
        assert jar == {"a": "1", "b": "2", "CloudFront-Policy": "x~y_"}

    def test_value_with_equals_sign(self):
        assert gate.parse_cookies(["k=ab=="]) == {"k": "ab=="}


class TestTargetFor:
    @pytest.mark.parametrize("kind", ["proxy", "thumb", "tiles"])
    def test_derived_kinds(self, kind):
        assert gate.target_for(f"/media/{kind}/tenant/t1/a/b.mp4") == gate.Target(
            "derived", "tenant/t1/a/b.mp4"
        )

    def test_display(self):
        assert gate.target_for("/media/display/tenant/t1/art.png") == gate.Target(
            "display", "tenant/t1/art.png"
        )

    @pytest.mark.parametrize(
        "path",
        [
            "/media/proxy/tenant/t1/../t2/x.mp4",
            "/media/proxy/tenant/t1/./x.mp4",
            "/media/proxy/tenant//x.mp4",
            "/media/source/tenant/t1/x.mp4",
            "/media/proxy/",
            "/assets/x.js",
        ],
    )
    def test_refused_paths(self, path):
        with pytest.raises(gate.Denied):
            gate.target_for(path)


class TestByteRange:
    def test_small_object_no_range_is_whole(self):
        assert gate.byte_range(None, 1000) is None

    def test_large_object_no_range_is_first_chunk(self):
        r = gate.byte_range(None, 5_000_000)
        assert (r.start, r.end, r.size) == (0, gate.MAX_CHUNK_BYTES - 1, 5_000_000)

    def test_open_range_is_capped(self):
        r = gate.byte_range("bytes=0-", 5_000_000)
        assert r.length == gate.MAX_CHUNK_BYTES
        assert r.content_range() == f"bytes 0-{gate.MAX_CHUNK_BYTES - 1}/5000000"

    def test_closed_range_inside_cap(self):
        r = gate.byte_range("bytes=100-199", 1000)
        assert (r.start, r.end) == (100, 199)

    def test_range_past_end_is_clipped(self):
        r = gate.byte_range("bytes=900-5000", 1000)
        assert (r.start, r.end) == (900, 999)

    def test_suffix_range(self):
        r = gate.byte_range("bytes=-100", 1000)
        assert (r.start, r.end) == (900, 999)

    @pytest.mark.parametrize("header", ["bytes=2000-", "bytes=-", "items=0-1", "bytes=5-2"])
    def test_unsatisfiable(self, header):
        with pytest.raises(ValueError):
            gate.byte_range(header, 1000)
