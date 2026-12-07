"""Property tests for upload file validation.

**File Validation Correctness**

For any file metadata (name, type, size), the validation function SHALL accept
the file if and only if the type matches allowed types (image/*, audio/*, video/*)
AND the size is between 1 byte and MAX_ASSET_SIZE inclusive.
"""

import os

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# uploads.utils creates boto3 clients at import time and uploads.config reads
# required env vars; set safe test defaults first. CI may export AWS_REGION /
# AWS_DEFAULT_REGION as empty strings, so coerce (not setdefault) to a real region.
os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.config import MAX_ASSET_SIZE, MAX_FILE_NAME_LENGTH  # noqa: E402
from uploads.utils.validation import ValidationError, validate_asset_upload  # noqa: E402

# Valid MIME types that should be accepted
VALID_MIME_TYPES = [
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
    "image/svg+xml",
    "audio/mpeg",
    "audio/wav",
    "audio/ogg",
    "audio/mp3",
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-msvideo",
]

# Invalid MIME types that should be rejected
INVALID_MIME_TYPES = [
    "application/pdf",
    "application/json",
    "text/plain",
    "text/html",
    "application/zip",
    "application/octet-stream",
]


class TestFileValidationProperty:
    """File Validation Correctness"""

    @settings(max_examples=100)
    @given(
        file_name=st.text(min_size=1, max_size=MAX_FILE_NAME_LENGTH),
        file_type=st.sampled_from(VALID_MIME_TYPES),
        file_size=st.integers(min_value=1, max_value=MAX_ASSET_SIZE),
    )
    def test_accepts_valid_files(self, file_name: str, file_type: str, file_size: int) -> None:
        """Should accept files with valid types and sizes."""
        # Should not raise
        validate_asset_upload(file_name, file_type, file_size)

    @settings(max_examples=100)
    @given(
        file_name=st.text(min_size=1, max_size=MAX_FILE_NAME_LENGTH),
        file_type=st.sampled_from(INVALID_MIME_TYPES),
        file_size=st.integers(min_value=1, max_value=MAX_ASSET_SIZE),
    )
    def test_rejects_invalid_types(self, file_name: str, file_type: str, file_size: int) -> None:
        """Should reject files with invalid types."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload(file_name, file_type, file_size)
        assert exc_info.value.code == "INVALID_FILE_TYPE"

    @settings(max_examples=100)
    @given(
        file_name=st.text(min_size=1, max_size=MAX_FILE_NAME_LENGTH),
        file_type=st.sampled_from(VALID_MIME_TYPES),
        file_size=st.integers(min_value=MAX_ASSET_SIZE + 1, max_value=MAX_ASSET_SIZE * 2),
    )
    def test_rejects_oversized_files(self, file_name: str, file_type: str, file_size: int) -> None:
        """Should reject files that exceed size limit."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload(file_name, file_type, file_size)
        assert exc_info.value.code == "INVALID_FILE_SIZE"

    @settings(max_examples=100)
    @given(
        file_name=st.text(min_size=1, max_size=MAX_FILE_NAME_LENGTH),
        file_type=st.sampled_from(VALID_MIME_TYPES),
    )
    def test_rejects_empty_files(self, file_name: str, file_type: str) -> None:
        """Should reject files with size 0."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload(file_name, file_type, 0)
        assert exc_info.value.code == "INVALID_FILE_SIZE"

    def test_rejects_missing_file_name(self) -> None:
        """Should reject when file name is missing."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload(None, "image/jpeg", 1000)
        assert exc_info.value.code == "INVALID_FILE_NAME"

    def test_rejects_missing_file_type(self) -> None:
        """Should reject when file type is missing."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload("test.jpg", None, 1000)
        assert exc_info.value.code == "INVALID_FILE_TYPE"

    def test_accepts_at_size_limit(self) -> None:
        """Should accept files at exactly the size limit."""
        validate_asset_upload("test.jpg", "image/jpeg", MAX_ASSET_SIZE)

    def test_rejects_one_byte_over_limit(self) -> None:
        """Should reject files one byte over the limit."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload("test.jpg", "image/jpeg", MAX_ASSET_SIZE + 1)
        assert exc_info.value.code == "INVALID_FILE_SIZE"

    @settings(max_examples=100)
    @given(
        file_name=st.text(min_size=MAX_FILE_NAME_LENGTH + 1, max_size=MAX_FILE_NAME_LENGTH + 100),
        file_type=st.sampled_from(VALID_MIME_TYPES),
        file_size=st.integers(min_value=1, max_value=MAX_ASSET_SIZE),
    )
    def test_rejects_long_file_names(self, file_name: str, file_type: str, file_size: int) -> None:
        """Should reject files with names exceeding max length."""
        with pytest.raises(ValidationError) as exc_info:
            validate_asset_upload(file_name, file_type, file_size)
        assert exc_info.value.code == "INVALID_FILE_NAME"
