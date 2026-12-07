"""The deployed consolidated upload API enforces size and session ownership.

These tests import ``api.handler``, the exact Lambda entrypoint synthesized by
``UploadsServiceStack``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

DECLARED = 1_000
UPLOAD_ID = "up-1"
USER = "user-1"
SESSION_KEY = f"assets/{USER}/abc123/clip.mp4"


def _session(**overrides):
    base = {
        "uploadId": UPLOAD_ID,
        "userId": USER,
        "status": "pending",
        "s3Key": SESSION_KEY,
        "fileName": "clip.mp4",
        "fileSize": DECLARED,
        "fileType": "video/mp4",
        "isMultipart": False,
    }
    base.update(overrides)
    return base


class _Body:
    """Stand-in for the parsed request model."""

    def __init__(self, *, s3_key=SESSION_KEY, is_multipart=False, parts=None, e_tag=None):
        self.upload_id = UPLOAD_ID
        self.s3_key = s3_key
        self.is_multipart = is_multipart
        self.parts = parts
        self.e_tag = e_tag


@pytest.fixture
def complete_mod():
    from api import handler as mod

    return mod


def _run(mod, body, *, session, head, **extra):
    """Invoke complete_upload with its collaborators stubbed.

    Returns ``(status_code, body_text)``. The handler returns a Powertools
    ``Response``, so the payload has to be read off it rather than treated as a
    dict — asserting against ``str(response)`` only ever matches the repr.
    """
    patches = {
        "parse_request_body": lambda *_a, **_k: body,
        "get_current_context": lambda: SimpleNamespace(user_id=USER, tenant_id="t-1"),
        "get_upload_session": lambda *_a, **_k: session,
        "update_upload_status": lambda *a, **k: None,
        "head_object": lambda *_a, **_k: head,
        "delete_object": lambda *_a, **_k: None,
        "complete_multipart_upload": lambda *_a, **_k: {"eTag": '"multi-etag"'},
        # Registration-core handoff collaborators (asset context): stubbed so these
        # size/key tests exercise only the completion path, not the handoff.
        "put_object_tags": lambda *a, **k: None,
        "register_uploaded_asset": lambda *a, **k: (None, "disabled"),
    }
    patches.update(extra)
    with patch.multiple(mod, **patches):
        response = mod.complete_upload()

    status = getattr(response, "status_code", 200)
    payload = getattr(response, "body", response)
    if isinstance(payload, bytes):
        payload = payload.decode()
    return status, str(payload)


class TestDeclaredSizeIsEnforced:
    def test_exceeding_the_declared_size_is_rejected(self, complete_mod):
        status, body = _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED + 1, "contentType": "video/mp4"},
        )
        assert status == 400 and "SIZE_MISMATCH" in body, (status, body)

    def test_multipart_is_checked_too(self, complete_mod):
        """Multipart is the path with no signed Content-Length to protect it."""
        status, body = _run(
            complete_mod,
            _Body(is_multipart=True, parts=[{"partNumber": 1, "eTag": "x"}]),
            session=_session(isMultipart=True, s3UploadId="s3up-1"),
            head={"eTag": "e", "contentLength": DECLARED * 500, "contentType": "video/mp4"},
        )
        assert status == 400 and "SIZE_MISMATCH" in body, (status, body)

    def test_the_oversized_object_is_deleted(self, complete_mod):
        """Otherwise the rejection is cosmetic — the object stays in the bucket."""
        deleted: list[str] = []
        _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED + 1, "contentType": "video/mp4"},
            delete_object=lambda key, **_kw: deleted.append(key),
        )
        assert deleted == [SESSION_KEY]

    def test_the_session_is_marked_failed_not_completed(self, complete_mod):
        statuses: list[str] = []
        _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED + 1, "contentType": "video/mp4"},
            update_upload_status=lambda _t, _u, status, **_kw: statuses.append(status),
        )
        assert statuses == ["completing", "failed"]

    def test_a_failed_cleanup_still_leaves_the_upload_not_completed(self, complete_mod):
        """Cleanup errors surface instead of being reported as a clean rejection.

        The session must already read ``failed`` before deletion is attempted, so a
        delete error can never leave an oversized upload eligible for ingest.
        """
        statuses: list[str] = []

        def _boom(_key, **_kw):
            raise RuntimeError("s3 delete failed")

        with pytest.raises(RuntimeError):
            _run(
                complete_mod,
                _Body(),
                session=_session(),
                head={"eTag": "e", "contentLength": DECLARED + 1, "contentType": "video/mp4"},
                update_upload_status=lambda _t, _u, status, **_kw: statuses.append(status),
                delete_object=_boom,
            )

        assert statuses == ["completing", "failed"]
        assert "completed" not in statuses

    def test_exactly_the_declared_size_is_accepted(self, complete_mod):
        status, body = _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED, "contentType": "video/mp4"},
        )
        assert "SIZE_MISMATCH" not in body, body

    def test_smaller_than_declared_is_accepted(self, complete_mod):
        """Over-declaring is harmless; only exceeding is a violation."""
        status, body = _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED - 500, "contentType": "video/mp4"},
        )
        assert "SIZE_MISMATCH" not in body, body

    def test_the_response_reports_the_actual_size_not_the_declared_one(self, complete_mod):
        """Echoing the client's own claim back made the response unfalsifiable."""
        actual = DECLARED - 250
        status, body = _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": actual, "contentType": "video/mp4"},
        )
        assert str(actual) in body, body


class TestSessionOwnsTheKey:
    def test_a_mismatched_key_is_rejected(self, complete_mod):
        """The caller must not be able to complete against a key it did not upload."""
        status, body = _run(
            complete_mod,
            _Body(s3_key="assets/someone-else/xyz/secret.mp4"),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED, "contentType": "video/mp4"},
        )
        assert status == 400 and "does not match" in body.lower(), (status, body)

    def test_the_session_key_is_the_one_used(self, complete_mod):
        """Even on the happy path, the key in play is the session's."""
        seen: list[str] = []
        _run(
            complete_mod,
            _Body(),
            session=_session(),
            head={"eTag": "e", "contentLength": DECLARED, "contentType": "video/mp4"},
            head_object=lambda key, **_kw: (
                seen.append(key)
                or {"eTag": "e", "contentLength": DECLARED, "contentType": "video/mp4"}
            ),
        )
        assert seen == [SESSION_KEY]

    def test_a_session_without_a_key_fails_rather_than_guessing(self, complete_mod):
        status, body = _run(
            complete_mod,
            _Body(s3_key=""),
            session=_session(s3Key=""),
            head={"eTag": "e", "contentLength": DECLARED, "contentType": "video/mp4"},
        )
        assert status == 500 and "INTERNAL_ERROR" in body, (status, body)


class _SignBody:
    def __init__(self, *, key: str = SESSION_KEY):
        self.upload_id = UPLOAD_ID
        self.key = key
        self.part_number = 1


class TestDeployedPartSigningOwnsTheKey:
    def test_mismatched_request_key_is_rejected(self, complete_mod):
        generated: list[tuple] = []
        with patch.multiple(
            complete_mod,
            parse_request_body=lambda *_a, **_k: _SignBody(key="assets/other/key.mp4"),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id="t-1"),
            get_upload_session=lambda *_a, **_k: _session(isMultipart=True, s3UploadId="s3up-1"),
            generate_presigned_part_url=lambda *args, **_kw: generated.append(args) or {},
        ):
            response = complete_mod.sign_part()

        assert response.status_code == 400
        assert generated == []

    def test_session_key_is_signed(self, complete_mod):
        generated: list[tuple] = []
        with patch.multiple(
            complete_mod,
            parse_request_body=lambda *_a, **_k: _SignBody(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id="t-1"),
            get_upload_session=lambda *_a, **_k: _session(isMultipart=True, s3UploadId="s3up-1"),
            generate_presigned_part_url=lambda *args, **_kw: (
                generated.append(args) or {"url": "https://example", "headers": {}}
            ),
        ):
            complete_mod.sign_part()

        assert generated == [(SESSION_KEY, "s3up-1", 1)]


class _PresignBody:
    file_name = "clip.mp4"
    file_type = "video/mp4"
    file_size = DECLARED
    is_multipart = False
    context = None
    metadata = None


class TestDeployedPresignBindsDeclaredSize:
    def test_single_part_signature_includes_declared_size(self, complete_mod):
        generated: list[tuple] = []
        with patch.multiple(
            complete_mod,
            parse_request_body=lambda *_a, **_k: _PresignBody(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id="t-1"),
            validate_asset_upload=lambda *_a, **_k: None,
            # The asset key is now produced by the server-authoritative destination
            # resolver; stub it to the fixed session key so the assertion below is
            # about the presign binding the declared size, not key generation.
            resolve_destination=lambda *_a, **_k: SimpleNamespace(
                s3_key=SESSION_KEY, mints_asset=True, registrant="core", retention_ttl=86400
            ),
            generate_presigned_put_url=lambda *args: (
                generated.append(args) or {"url": "https://example", "headers": {}}
            ),
            create_upload_session=lambda **_kwargs: {},
        ):
            complete_mod.create_presigned_url()

        assert generated == [(SESSION_KEY, "video/mp4", DECLARED)]


class TestS3PutSignatureBindsDeclaredSize:
    def test_helper_signs_content_length_and_returns_required_header(self):
        from utils import s3

        with patch.object(
            s3.s3_client,
            "generate_presigned_url",
            return_value="https://example",
        ) as generate:
            result = s3.generate_presigned_put_url(
                SESSION_KEY,
                "video/mp4",
                DECLARED,
            )

        params = generate.call_args.kwargs["Params"]
        assert params["ContentLength"] == DECLARED
        assert result["headers"]["Content-Length"] == str(DECLARED)
