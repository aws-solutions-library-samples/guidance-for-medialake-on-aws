"""Tests for the media gate Lambda: ALB event in, ALB reply out, S3 and CloudFront stubbed."""

from __future__ import annotations

import base64
import importlib.util
import io
import os
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from domain import access_session as sess
from domain import media_gate as gate

SITE = "medialake.example.com"
KEY_ID = "K123"
_SRC = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "media"
    / "workers"
    / "media_gate"
    / "media_gate_handler.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("media_gate_handler_under_test", _SRC)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeS3:
    def __init__(self, objects):
        self.objects = objects  # (bucket, key) -> (bytes, content_type)
        self.gets = []

    def head_object(self, Bucket, Key):  # noqa: N803
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        data, ctype = self.objects[(Bucket, Key)]
        return {"ContentLength": len(data), "ContentType": ctype, "ETag": '"e1"'}

    def get_object(self, Bucket, Key, Range=None):  # noqa: N803
        self.gets.append((Bucket, Key, Range))
        data, _ = self.objects[(Bucket, Key)]
        if Range:
            start, end = (int(x) for x in Range.removeprefix("bytes=").split("-"))
            data = data[start : end + 1]
        return {"Body": io.BytesIO(data)}


class FakeSsm:
    def get_parameter(self, Name):  # noqa: N803
        return {"Parameter": {"Value": KEY_ID}}


class FakeCloudFront:
    def __init__(self, key):
        self.pem = (
            key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode("ascii")
        )
        self.calls = 0

    def get_public_key(self, Id):  # noqa: N803
        self.calls += 1
        assert Id == KEY_ID
        return {"PublicKey": {"PublicKeyConfig": {"EncodedKey": self.pem}}}


VIDEO = bytes(range(256)) * 8000  # 2,048,000 bytes, larger than one reply
THUMB = b"\xff\xd8thumb"


@pytest.fixture
def mod(key, monkeypatch):
    monkeypatch.setenv("SITE_DOMAIN", SITE)
    monkeypatch.setenv("KEY_PAIR_ID_SSM_PARAM", "/p/key")
    monkeypatch.setenv("DERIVED_BUCKET", "derived")
    monkeypatch.setenv("DISPLAY_BUCKET", "display")
    m = _load()
    s3 = FakeS3(
        {
            ("derived", "tenant/t1/assets/a/v1/proxy.mp4"): (VIDEO, "video/mp4"),
            ("derived", "tenant/t1/assets/a/v1/poster.jpg"): (THUMB, "image/jpeg"),
            ("display", "tenant/t1/art.png"): (b"png", "image/png"),
            ("derived", "tenant/t2/assets/b/v1/poster.jpg"): (b"other", "image/jpeg"),
        }
    )
    cf = FakeCloudFront(key)
    m._clients.update(s3=s3, ssm=FakeSsm(), cloudfront=cf)
    m.s3, m.cf = s3, cf
    return m


def _cookie_header(key, tenant="t1", expires_in=600):
    import time

    jar = sess.mint_access_cookies(
        tenant_id=tenant,
        media_domain=SITE,
        key_pair_id=KEY_ID,
        private_key_pem=key,
        expires_epoch=int(time.time()) + expires_in,
    )
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def _event(path, cookie=None, method="GET", rng=None, multi=False):
    headers = {"host": SITE}
    if cookie:
        headers["cookie"] = cookie
    if rng:
        headers["range"] = rng
    if multi:
        return {
            "httpMethod": method,
            "path": path,
            "multiValueHeaders": {k: [v] for k, v in headers.items()},
        }
    return {"httpMethod": method, "path": path, "headers": headers}


def _body(reply):
    assert reply["isBase64Encoded"] is True
    return base64.b64decode(reply["body"])


def test_thumbnail_is_returned_whole(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key)), None
    )
    assert r["statusCode"] == 200
    assert _body(r) == THUMB
    assert r["headers"]["Content-Type"] == "image/jpeg"
    # A privately cached answer is keyed to the caller in the browser's cache.
    assert r["headers"]["Cache-Control"].startswith("private")
    assert set(r["headers"]["Vary"].replace(" ", "").split(",")) == {"Cookie", "Authorization"}


def test_reply_headers_are_also_multi_value(mod, key):
    """With multi-value headers on, the ALB reads only multiValueHeaders. Found live:
    a 206 lost its Content-Range and the player refused the video."""
    r = mod.handler(
        _event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4", _cookie_header(key), rng="bytes=0-"),
        None,
    )
    mv = r["multiValueHeaders"]
    assert mv["Content-Range"] == [r["headers"]["Content-Range"]]
    assert mv["Content-Type"] == ["video/mp4"]
    assert set(mv) == set(r["headers"])
    denied = mod.handler(_event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4"), None)
    assert denied["multiValueHeaders"]["Cache-Control"] == ["private, no-store"]


def test_display_art_reads_the_display_bucket(mod, key):
    r = mod.handler(_event("/media/display/tenant/t1/art.png", _cookie_header(key)), None)
    assert r["statusCode"] == 200 and _body(r) == b"png"


def test_video_range_is_a_capped_206(mod, key):
    r = mod.handler(
        _event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4", _cookie_header(key), rng="bytes=0-"),
        None,
    )
    assert r["statusCode"] == 206
    body = _body(r)
    assert len(body) == gate.MAX_CHUNK_BYTES and body == VIDEO[: gate.MAX_CHUNK_BYTES]
    assert r["headers"]["Content-Range"] == f"bytes 0-{gate.MAX_CHUNK_BYTES - 1}/{len(VIDEO)}"
    # The reply fits the ALB's 1 MB Lambda limit.
    assert len(r["body"]) < 1_000_000


def test_video_read_piece_by_piece_gives_the_whole_file(mod, key):
    cookie, got, start = _cookie_header(key), b"", 0
    while start < len(VIDEO):
        r = mod.handler(
            _event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4", cookie, rng=f"bytes={start}-"),
            None,
        )
        assert r["statusCode"] == 206
        got += _body(r)
        start = len(got)
    assert got == VIDEO


def test_large_object_without_range_gets_first_chunk(mod, key):
    r = mod.handler(
        _event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4", _cookie_header(key)), None
    )
    assert r["statusCode"] == 206 and len(_body(r)) == gate.MAX_CHUNK_BYTES


def test_multi_value_headers_work(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key), multi=True),
        None,
    )
    assert r["statusCode"] == 200


def test_no_cookie_is_403_and_reads_nothing(mod):
    r = mod.handler(_event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg"), None)
    assert r["statusCode"] == 403 and mod.s3.gets == []


def test_other_tenant_is_403(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t2/assets/b/v1/poster.jpg", _cookie_header(key, tenant="t1")),
        None,
    )
    assert r["statusCode"] == 403 and mod.s3.gets == []


def test_expired_cookie_is_403(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key, expires_in=-1)),
        None,
    )
    assert r["statusCode"] == 403


def test_path_climbing_is_403(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t1/../t2/assets/b/v1/poster.jpg", _cookie_header(key)), None
    )
    assert r["statusCode"] == 403


def test_missing_object_is_404(mod, key):
    r = mod.handler(_event("/media/thumb/tenant/t1/assets/none.jpg", _cookie_header(key)), None)
    assert r["statusCode"] == 404


def test_s3_access_denied_on_missing_key_is_404(mod, key):
    # Without s3:ListBucket, S3 answers a missing key with 403.
    def denied(Bucket, Key):  # noqa: N803
        raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

    mod.s3.head_object = denied
    r = mod.handler(_event("/media/thumb/tenant/t1/assets/gone.jpg", _cookie_header(key)), None)
    assert r["statusCode"] == 404


def test_bad_range_is_416(mod, key):
    r = mod.handler(
        _event(
            "/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key), rng="bytes=999-"
        ),
        None,
    )
    assert r["statusCode"] == 416


def test_post_is_405(mod, key):
    r = mod.handler(
        _event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key), method="POST"),
        None,
    )
    assert r["statusCode"] == 405


def test_head_sends_no_body(mod, key):
    r = mod.handler(
        _event("/media/proxy/tenant/t1/assets/a/v1/proxy.mp4", _cookie_header(key), method="HEAD"),
        None,
    )
    assert r["statusCode"] == 200 and _body(r) == b""
    assert r["headers"]["Content-Length"] == str(len(VIDEO))


def test_public_key_is_cached(mod, key):
    for _ in range(3):
        mod.handler(
            _event("/media/thumb/tenant/t1/assets/a/v1/poster.jpg", _cookie_header(key)), None
        )
    assert mod.cf.calls == 1


def test_handler_never_needs_the_private_key():
    assert "secretsmanager" not in _SRC.read_text()
    assert "MEDIA_SIGNING_KEY_SECRET" not in _SRC.read_text() and os.sep
