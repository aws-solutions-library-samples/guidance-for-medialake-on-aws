"""Provenance tags are part of the upload, not a later write.

The connector that watches the bucket registers an object from its S3 event and reads
the object's tags to attribute the uploader and correlate the session. Tags written at
completion, after the bytes landed, lost that race. So the presigned PUT signs
``x-amz-tagging`` and CreateMultipartUpload sets ``Tagging``.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs

import pytest

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

from uploads.utils import s3 as s3_utils  # noqa: E402

USER = "u-1"
TENANT = "t-1"
TAGS = {
    "medialake-upload-session": "up-1",
    "medialake-uploaded-by": USER,
    "medialake-context": "asset",
}


def _handler():
    from api import handler as mod

    return mod


class TestPresignedPut:
    def test_the_tagging_header_is_signed_and_returned_for_the_client_to_send(self):
        presigned = s3_utils.generate_presigned_put_url(
            "user/t/u/k.mp4", "video/mp4", 10, tags=TAGS
        )
        assert presigned["headers"]["x-amz-tagging"] == s3_utils.encode_tagging(TAGS)
        signed = parse_qs(presigned["url"].split("?", 1)[1])["X-Amz-SignedHeaders"][0]
        assert "x-amz-tagging" in signed.split(";")

    def test_no_tags_means_no_header(self):
        presigned = s3_utils.generate_presigned_put_url("scratch/t/u/k.bin", "video/mp4", 10)
        assert "x-amz-tagging" not in presigned["headers"]
        signed = parse_qs(presigned["url"].split("?", 1)[1])["X-Amz-SignedHeaders"][0]
        assert "x-amz-tagging" not in signed

    def test_values_are_url_encoded(self):
        assert s3_utils.encode_tagging({"a": "b c", "d": "e/f"}) == "a=b%20c&d=e/f".replace(
            "/", "%2F"
        )


class TestMultipart:
    def test_tagging_is_set_when_the_upload_is_created(self):
        calls: list = []

        class _Client:
            def create_multipart_upload(self, **kwargs):
                calls.append(kwargs)
                return {"UploadId": "s3-up"}

        with patch.object(s3_utils, "_client", lambda _region=None: _Client()):
            assert s3_utils.create_multipart_upload("k", "video/mp4", tags=TAGS) == "s3-up"
            s3_utils.create_multipart_upload("k", "video/mp4")
        assert calls[0]["Tagging"] == s3_utils.encode_tagging(TAGS)
        assert "Tagging" not in calls[1]


class _Body:
    file_name = "clip.mp4"
    file_type = "video/mp4"
    file_size = 10
    metadata = None
    destination_prefix = None

    def __init__(self, context, multipart=False):
        self.context = context
        self.is_multipart = multipart


def _presign(context, multipart=False):
    mod = _handler()
    seen: dict = {}

    def put(*_a, tags=None, **_k):
        seen["put"] = tags
        return {"url": "https://s3/x", "headers": {}}

    def create(*_a, tags=None, **_k):
        seen["multipart"] = tags
        return "s3-up"

    with patch.multiple(
        mod,
        parse_request_body=lambda *_a, **_k: _Body(context, multipart),
        get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
        create_upload_session=lambda **_k: None,
        generate_presigned_put_url=put,
        create_multipart_upload=create,
    ):
        mod.create_presigned_url()
    return seen


class TestHandlerPresign:
    @pytest.mark.parametrize("multipart", [False, True])
    def test_an_asset_upload_carries_the_origin_tags(self, multipart):
        seen = _presign("asset", multipart)
        tags = seen["multipart" if multipart else "put"]
        assert tags["medialake-uploaded-by"] == USER
        assert tags["medialake-context"] == "asset"
        assert tags["medialake-upload-session"]

    def test_scratch_is_never_registered_so_it_carries_none(self):
        assert _presign("scratch")["put"] is None

    def test_a_targeted_upload_carries_the_origin_tags(self):
        mod = _handler()
        seen: dict = {}

        def put(*_a, tags=None, **_k):
            seen["put"] = tags
            return {"url": "u", "headers": {"x-amz-tagging": "t"}}

        with patch.multiple(
            mod,
            create_upload_session=lambda **_k: None,
            record_recent=lambda *a, **k: None,
            generate_presigned_put_url=put,
        ):
            out = mod._mint_targeted_upload(
                _Body("alias"),
                s3_key="drops/clip.mp4",
                bucket="b",
                context_name="alias",
                target_type="alias",
                target_id="a-1",
                user_id=USER,
                tenant_id=TENANT,
            )
        assert seen["put"]["medialake-context"] == "alias"
        assert out["headers"] == {"x-amz-tagging": "t"}
