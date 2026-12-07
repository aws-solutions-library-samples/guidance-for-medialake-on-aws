"""Tests for the registration-core handoff (asset context) and its wiring in complete."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads import registration  # noqa: E402
from uploads.registration import (  # noqa: E402
    build_origin_tags,
    derive_media_type,
    register_uploaded_asset,
)

USER = "u-1"
TENANT = "t-1"
SESSION = {
    "uploadId": "up-1",
    "userId": USER,
    "fileName": "clip.mp4",
    "fileType": "video/mp4",
    "fileSize": 1234,
    "s3Key": "assets/t-1/u-1/abcd1234/clip.mp4",
    "context": "asset",
    "eTag": "etag-1",
}


class TestDeriveMediaType:
    def test_known_prefixes(self):
        assert derive_media_type("image/jpeg") == "image"
        assert derive_media_type("video/mp4") == "video"
        assert derive_media_type("audio/wav") == "audio"

    def test_unknown_is_other(self):
        assert derive_media_type("application/pdf") == "other"
        assert derive_media_type("") == "other"
        assert derive_media_type(None) == "other"


class TestOriginTags:
    def test_tag_set(self):
        tags = build_origin_tags(upload_id="up-1", user_id=USER, context="asset")
        assert tags["medialake-upload-session"] == "up-1"
        assert tags["medialake-uploaded-by"] == USER
        assert tags["medialake-context"] == "asset"


class TestRegisterUploadedAsset:
    def test_disabled_when_no_service_url(self):
        with patch.object(registration, "base_url_configured", lambda: False):
            asset_id, decision = register_uploaded_asset(SESSION, tenant_id=TENANT, object_tags={})
        assert asset_id is None
        assert decision == "disabled"

    def test_success_returns_asset_id_and_builds_upload_source_body(self):
        captured: dict = {}

        def fake_req(method, path, tenant_id, body=None, timeout=10):
            captured["method"] = method
            captured["path"] = path
            captured["tenant_id"] = tenant_id
            captured["body"] = body
            return 201, {"data": {"assetId": "a-9", "decision": "new_asset"}}

        with (
            patch.object(registration, "base_url_configured", lambda: True),
            patch.object(registration, "_asset_service_request", fake_req),
        ):
            asset_id, decision = register_uploaded_asset(
                SESSION, tenant_id=TENANT, object_tags={"medialake-uploaded-by": USER}
            )

        assert (asset_id, decision) == ("a-9", "new_asset")
        assert captured["method"] == "POST" and captured["path"] == "/assets"
        assert captured["tenant_id"] == TENANT
        body = captured["body"]
        assert body["source"] == "upload"
        # The platform upload bucket is a reserved storage root; no bucket or URI is sent.
        assert body["storageLocation"]["rootId"] == "managed:media-assets"
        assert body["storageLocation"]["key"] == "assets/t-1/u-1/abcd1234/clip.mp4"
        assert "uri" not in body["storageLocation"]
        assert body["classification"]["mediaType"] == "video"
        assert body["objectTags"] == {"medialake-uploaded-by": USER}
        assert body["size"] == 1234 and body["eTag"] == "etag-1"
        assert body["contentType"] == "video/mp4"

    def test_failure_returns_no_asset_id(self):
        with (
            patch.object(registration, "base_url_configured", lambda: True),
            patch.object(registration, "_asset_service_request", lambda *a, **k: (500, {})),
        ):
            asset_id, decision = register_uploaded_asset(SESSION, tenant_id=TENANT, object_tags={})
        assert asset_id is None
        assert decision == "failed"


class _CompleteBody:
    upload_id = "up-1"
    s3_key = SESSION["s3Key"]
    is_multipart = False
    parts: list = []
    e_tag = "etag-1"


def _complete_mod():
    from api import handler as mod

    return mod


class TestCompleteHandlerHandoff:
    def _run(self, session, register_calls, tag_calls):
        mod = _complete_mod()
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: _CompleteBody(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
            get_upload_session=lambda *_a, **_k: session,
            update_upload_status=lambda *a, **k: None,
            head_object=lambda *_a, **_k: {
                "eTag": "etag-1",
                "contentLength": 1234,
                "contentType": "video/mp4",
            },
            put_object_tags=lambda key, tags, **_kw: tag_calls.append((key, tags)),
            register_uploaded_asset=lambda *a, **k: (
                register_calls.append(k) or ("a-9", "new_asset")
            ),
        ):
            resp = mod.complete_upload()
        payload = getattr(resp, "body", resp)
        if isinstance(payload, bytes):
            payload = payload.decode()
        return str(payload)

    def test_asset_context_registers_and_returns_resource_id(self):
        register_calls: list = []
        tag_calls: list = []
        body = self._run(dict(SESSION, status="pending"), register_calls, tag_calls)
        assert "a-9" in body and "resourceId" in body
        assert len(register_calls) == 1
        assert len(tag_calls) == 1  # origin tags stamped

    def test_scratch_context_does_not_register(self):
        register_calls: list = []
        tag_calls: list = []
        scratch_session = dict(SESSION, status="pending", context="scratch")
        body = self._run(scratch_session, register_calls, tag_calls)
        assert register_calls == []  # no registration-core handoff for scratch
        assert tag_calls == []
        assert "resourceId" not in body
