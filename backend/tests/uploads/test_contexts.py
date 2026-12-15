"""Tests for the upload context registry, destination resolver, and general validator.

Covers contexts-as-config: the ``asset`` context (server-authoritative, tenant-
then user-scoped key), the ephemeral ``scratch`` context (tenant-scoped key, no
registrant, configurable TTL) and the generated-media contexts.
"""

from __future__ import annotations

import os

import pytest

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.config import SCRATCH_TTL, UPLOAD_SESSION_TTL  # noqa: E402
from uploads.contexts import (  # noqa: E402
    ContextSpec,
    UploadContext,
    get_context_spec,
)
from uploads.destination import resolve_destination  # noqa: E402
from uploads.utils.validation import ValidationError, validate_upload  # noqa: E402

ONE_MB = 1024 * 1024


class TestContextRegistry:
    def test_default_is_asset(self):
        assert get_context_spec(None).context is UploadContext.ASSET
        assert get_context_spec("").context is UploadContext.ASSET

    def test_named_contexts(self):
        assert get_context_spec("asset").context is UploadContext.ASSET
        assert get_context_spec("scratch").context is UploadContext.SCRATCH

    def test_unknown_context_raises(self):
        with pytest.raises(ValueError, match="Unknown upload context"):
            get_context_spec("bogus")

    def test_asset_spec_policy(self):
        spec: ContextSpec = get_context_spec("asset")
        assert spec.key_prefix == "user"
        assert spec.mints_asset is True
        # The connector watching the uploads bucket registers it; Uploads never does.
        assert spec.registrant == "connector"
        assert spec.tenant_scoped_key is True
        assert spec.retention_ttl == UPLOAD_SESSION_TTL
        assert spec.allowed_type_prefixes  # non-empty media allow-list

    def test_scratch_spec_policy(self):
        spec: ContextSpec = get_context_spec("scratch")
        assert spec.mints_asset is False
        assert spec.registrant == "none"
        assert spec.tenant_scoped_key is True
        assert spec.retention_ttl == SCRATCH_TTL
        assert spec.allowed_type_prefixes == ()  # any type accepted


class TestDestinationResolver:
    def test_asset_key_is_tenant_then_user_scoped(self):
        spec = get_context_spec("asset")
        dest = resolve_destination(spec, user_id="u-123", tenant_id="t-abc", file_name="clip.mp4")
        # user/{tenant}/{user}/…, the person's own root in the uploads bucket.
        assert dest.s3_key.startswith("user/t-abc/u-123/")
        assert dest.mints_asset is True
        assert dest.registrant == "connector"
        assert dest.s3_key.endswith("clip.mp4")

    def test_scratch_key_is_tenant_scoped(self):
        spec = get_context_spec("scratch")
        dest = resolve_destination(spec, user_id="u-123", tenant_id="t-abc", file_name="drop.bin")
        assert dest.s3_key.startswith("scratch/t-abc/u-123/")
        assert dest.mints_asset is False
        assert dest.registrant == "none"
        assert dest.retention_ttl == SCRATCH_TTL

    def test_filenames_are_sanitized_into_the_key(self):
        spec = get_context_spec("scratch")
        dest = resolve_destination(
            spec, user_id="u-1", tenant_id="t-1", file_name="../../etc/passwd"
        )
        # No path traversal survives into the key.
        assert "../" not in dest.s3_key
        assert dest.s3_key.startswith("scratch/t-1/u-1/")


class TestGeneralValidator:
    def test_scratch_accepts_any_type(self):
        # Empty allow-list => any type accepted, but size/name still enforced.
        validate_upload(
            "notes.pdf", "application/pdf", ONE_MB, allowed_type_prefixes=(), max_size=ONE_MB * 10
        )

    def test_scratch_still_enforces_size(self):
        with pytest.raises(ValidationError) as exc:
            validate_upload(
                "big.pdf",
                "application/pdf",
                ONE_MB * 11,
                allowed_type_prefixes=(),
                max_size=ONE_MB * 10,
            )
        assert exc.value.code == "INVALID_FILE_SIZE"

    def test_scratch_still_enforces_zero_size(self):
        with pytest.raises(ValidationError) as exc:
            validate_upload(
                "empty.pdf", "application/pdf", 0, allowed_type_prefixes=(), max_size=ONE_MB
            )
        assert exc.value.code == "INVALID_FILE_SIZE"

    def test_scratch_requires_a_declared_type(self):
        with pytest.raises(ValidationError) as exc:
            validate_upload("x.bin", None, ONE_MB, allowed_type_prefixes=(), max_size=ONE_MB * 10)
        assert exc.value.code == "INVALID_FILE_TYPE"

    def test_type_allow_list_enforced_when_present(self):
        with pytest.raises(ValidationError) as exc:
            validate_upload(
                "notes.pdf",
                "application/pdf",
                ONE_MB,
                allowed_type_prefixes=("image/", "audio/", "video/"),
                max_size=ONE_MB * 10,
            )
        assert exc.value.code == "INVALID_FILE_TYPE"

    def test_missing_name_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_upload(None, "image/jpeg", ONE_MB, allowed_type_prefixes=(), max_size=ONE_MB)
        assert exc.value.code == "INVALID_FILE_NAME"


class TestGeneratedMediaContexts:
    """Media kept out of a generative workflow — two owners, both tenant-first."""

    def test_shared_media_key_omits_the_user(self):
        # The tenant owns it. A key carrying {userId} would assert that shared
        # library content belongs to whoever clicked save, and once the access
        # envelope is enforced that assertion becomes load-bearing.
        spec = get_context_spec("shared_media")
        dest = resolve_destination(spec, user_id="u-123", tenant_id="t-abc", file_name="clip.mp4")
        assert dest.s3_key.startswith("shared/t-abc/")
        assert "u-123" not in dest.s3_key
        assert dest.s3_key.endswith("clip.mp4")

    def test_user_media_key_is_tenant_then_user(self):
        spec = get_context_spec("user_media")
        dest = resolve_destination(spec, user_id="u-123", tenant_id="t-abc", file_name="clip.mp4")
        assert dest.s3_key.startswith("user/t-abc/u-123/")

    def test_both_mint_an_asset_through_the_connector(self):
        # Saving means it stops being a working artifact: indexed, searchable and
        # pipeline-processed like any upload. The connector watching the uploads
        # bucket is the one registrant; a core call as well would register twice.
        for name in ("shared_media", "user_media"):
            spec = get_context_spec(name)
            assert spec.mints_asset is True
            assert spec.registrant == "connector"

    def test_neither_is_directly_selectable(self):
        # Reached through the models save route, which resolves the destination.
        # Open on the generic presign route, a caller could mint tenant-owned
        # content directly.
        for name in ("shared_media", "user_media"):
            assert get_context_spec(name).direct_selectable is False

    def test_the_asset_context_lands_in_the_users_own_root(self):
        spec = get_context_spec("asset")
        dest = resolve_destination(spec, user_id="u-123", tenant_id="t-abc", file_name="clip.mp4")
        assert dest.s3_key.split("/")[:3] == ["user", "t-abc", "u-123"]
