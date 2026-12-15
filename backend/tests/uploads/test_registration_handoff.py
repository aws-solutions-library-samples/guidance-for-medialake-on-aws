"""Completion stamps provenance tags and never registers: the connector is the registrant."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.registration import build_origin_tags  # noqa: E402

USER = "u-1"
TENANT = "t-1"
SESSION = {
    "uploadId": "up-1",
    "userId": USER,
    "fileName": "clip.mp4",
    "fileType": "video/mp4",
    "fileSize": 1234,
    "s3Key": "user/t-1/u-1/abcd1234/clip.mp4",
    "context": "asset",
    "eTag": "etag-1",
}


class TestOriginTags:
    def test_tag_set(self):
        tags = build_origin_tags(upload_id="up-1", user_id=USER, context="asset")
        assert tags["medialake-upload-session"] == "up-1"
        assert tags["medialake-uploaded-by"] == USER
        assert tags["medialake-context"] == "asset"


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
    def _run(self, session, tag_calls):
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
        ):
            resp = mod.complete_upload()
        payload = getattr(resp, "body", resp)
        if isinstance(payload, bytes):
            payload = payload.decode()
        return str(payload)

    def test_asset_context_does_not_register_or_tag_at_completion(self):
        mod = _complete_mod()
        body = self._run(dict(SESSION, status="pending"), [])
        # One registrant per object: the connector watching the bucket, not Uploads.
        assert not hasattr(mod, "register_uploaded_asset")
        # Tags travel with the upload itself now; completion writes none.
        assert not hasattr(mod, "put_object_tags")
        assert "resourceId" not in body

    def test_scratch_context_does_not_register(self):
        body = self._run(dict(SESSION, status="pending", context="scratch"), [])
        assert "resourceId" not in body
