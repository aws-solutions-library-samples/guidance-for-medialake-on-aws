"""Regression tests: target-addressed contexts through the completion path.

Sessions minted by the connector/alias routes carry
``context="connector"|"alias"``. The completion handler must resolve those
contexts (an unguarded lookup against a registry that knew only asset/scratch
raised ValueError). These tests pin:

1. connector/alias are registered contexts with registrant=connector (no
   registration-core call at completion — the worker registers);
2. the generic presign route REJECTS them (they must go through the
   target-addressed, edge-ABAC'd routes);
3. an unknown context on a session row degrades to no-handoff, never a failure.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.contexts import Registrant, get_context_spec  # noqa: E402

USER = "u-1"
TENANT = "t-1"


class TestTargetContextsRegistered:
    @pytest.mark.parametrize("context", ["connector", "alias"])
    def test_target_contexts_resolve(self, context):
        spec = get_context_spec(context)
        assert spec.registrant is Registrant.CONNECTOR
        assert spec.mints_asset is True
        assert spec.direct_selectable is False

    def test_direct_contexts_remain_selectable(self):
        assert get_context_spec("asset").direct_selectable is True
        assert get_context_spec("scratch").direct_selectable is True


def _mod():
    from api import handler as mod

    return mod


class _CompleteBody:
    upload_id = "up-1"
    s3_key = "incoming/clip.mp4"
    is_multipart = False
    parts: list = []
    e_tag = "etag-1"


def _run_complete(session, register_calls, tag_calls=None):
    mod = _mod()
    tags_sink = tag_calls if tag_calls is not None else []
    with patch.multiple(
        mod,
        parse_request_body=lambda *_a, **_k: _CompleteBody(),
        get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
        get_upload_session=lambda *_a, **_k: session,
        update_upload_status=lambda *a, **k: None,
        head_object=lambda *_a, **_k: {
            "eTag": "etag-1",
            "contentLength": 10,
            "contentType": "video/mp4",
        },
        put_object_tags=lambda key, tags, **_kw: tags_sink.append((key, tags)),
        register_uploaded_asset=lambda *a, **k: register_calls.append(1) or ("a-1", "new_asset"),
    ):
        resp = mod.complete_upload()
    status = getattr(resp, "status_code", 200)
    payload = getattr(resp, "body", resp)
    if isinstance(payload, bytes):
        payload = payload.decode()
    return status, str(payload)


def _session(context):
    return {
        "uploadId": "up-1",
        "userId": USER,
        "fileName": "clip.mp4",
        "fileType": "video/mp4",
        "fileSize": 10,
        "s3Key": "incoming/clip.mp4",
        "s3Bucket": "customer-bucket",
        "status": "pending",
        "context": context,
    }


class TestCompletionByContext:
    @pytest.mark.parametrize("context", ["connector", "alias"])
    def test_target_context_completes_without_core_handoff(self, context):
        """The regression: this raised ValueError before the fix."""
        register_calls: list = []
        tag_calls: list = []
        status, body = _run_complete(_session(context), register_calls, tag_calls)
        assert status == 200, body
        assert register_calls == []  # worker registers, not the core
        assert "resourceId" not in body
        # Provenance tags ARE stamped for targeted contexts:
        # the worker reads medialake-uploaded-by / -upload-session for
        # attribution and correlation.
        assert len(tag_calls) == 1
        _key, tags = tag_calls[0]
        assert tags["medialake-uploaded-by"] == USER
        assert tags["medialake-upload-session"] == "up-1"

    def test_unknown_context_degrades_to_no_handoff(self):
        register_calls: list = []
        tag_calls: list = []
        status, body = _run_complete(_session("future-context"), register_calls, tag_calls)
        assert status == 200, body
        assert register_calls == []
        assert tag_calls == []  # unknown context: no spec, no tags


class _PresignBody:
    file_name = "clip.mp4"
    file_type = "video/mp4"
    file_size = 10
    is_multipart = False
    metadata = None
    destination_prefix = None

    def __init__(self, context):
        self.context = context


class TestGenericPresignRejectsTargetContexts:
    @pytest.mark.parametrize("context", ["connector", "alias"])
    def test_target_context_rejected_on_generic_route(self, context):
        """Target-addressed contexts must go through the edge-ABAC'd routes."""
        mod = _mod()
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: _PresignBody(context),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
        ):
            resp = mod.create_presigned_url()
        assert getattr(resp, "status_code", 200) == 400
        payload = getattr(resp, "body", b"")
        if isinstance(payload, bytes):
            payload = payload.decode()
        assert "target-addressed" in str(payload)


class TestAliasGlobAllowedTypes:
    """Alias allowedTypes stored as globs ('image/*') must accept matching files.

    validate_upload matches by PREFIX; before the fix, 'image/jpeg' never
    matched 'image/*' and every type-restricted alias fail-closed.
    """

    def _run_alias_presign(self, allowed_types, file_type):
        mod = _mod()

        class _Body:
            file_name = "poster.jpg"
            file_size = 10
            is_multipart = False
            metadata = None
            destination_prefix = None
            context = None

            def __init__(self):
                self.file_type = file_type

        alias = {
            "aliasId": "a-1",
            "connectorId": "c-1",
            "destinationPrefix": "drops/",
            "allowedTypes": allowed_types,
        }
        minted: list = []
        from utils.validation import ValidationError as DomainValidationError

        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: _Body(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
            get_alias=lambda *_a, **_k: alias,
            get_connector_for_upload=lambda *_a, **_k: {"bucket": "b", "prefix": "", "region": ""},
            _mint_targeted_upload=lambda *a, **k: minted.append(1) or {"uploadId": "u"},
        ):
            try:
                resp = mod.create_alias_presigned_url("a-1")
            except DomainValidationError:
                # Raised through to the app-level exception handler in the real
                # resolver (mapped to a 4xx there); a raise here IS the rejection.
                return 400, minted
        return getattr(resp, "status_code", 200), minted

    def test_glob_allowed_type_accepts_matching_file(self):
        status, minted = self._run_alias_presign(["image/*"], "image/jpeg")
        assert status == 200 and minted, "glob alias allow-list must accept image/jpeg"

    def test_glob_allowed_type_rejects_non_matching_file(self):
        status, minted = self._run_alias_presign(["image/*"], "video/mp4")
        assert status == 400 and not minted


class TestGrantTargetValidation:
    """Grants must reference an existing in-tenant target."""

    def test_grant_for_missing_alias_is_rejected(self):
        mod = _mod()

        class _GrantBody:
            principal_type = "user"
            principal_id = "u-2"

        written: list = []
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: _GrantBody(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
            get_alias=lambda *_a, **_k: None,
            grant_upload=lambda *a, **k: written.append(1),
        ):
            resp = mod.grant_upload_access("alias", "missing-alias")
        assert getattr(resp, "status_code", 200) == 404
        assert written == []  # no dangling grant row

    def test_grant_for_existing_alias_is_written(self):
        mod = _mod()

        class _GrantBody:
            principal_type = "user"
            principal_id = "u-2"

        written: list = []
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: _GrantBody(),
            get_current_context=lambda: SimpleNamespace(user_id=USER, tenant_id=TENANT),
            get_alias=lambda *_a, **_k: {"aliasId": "a-1"},
            grant_upload=lambda *a, **k: written.append(k),
        ):
            resp = mod.grant_upload_access("alias", "a-1")
        assert getattr(resp, "status_code", 200) == 200
        assert len(written) == 1
