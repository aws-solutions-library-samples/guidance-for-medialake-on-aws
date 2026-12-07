"""Tests for s3_utils module — key generation, presigned URLs, batch ops.

Uses moto for S3 mocking.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.s3_utils import (
    build_s3_arn,
    copy_object,
    delete_objects,
    generate_presigned_url,
    generate_upload_key,
    get_object_metadata,
    parse_s3_event_key,
)


@pytest.fixture(autouse=True)
def _reset_s3_client():
    """Reset module-level S3 client between tests."""
    import shared_utilities.s3_utils as su

    su._s3_client = None
    yield
    su._s3_client = None


class TestGenerateUploadKey:
    """Test S3 upload key generation."""

    def test_format(self):
        key = generate_upload_key("uploads", "user-1", "photo.jpg")
        parts = key.split("/")
        assert parts[0] == "uploads"
        assert parts[1] == "user-1"
        assert len(parts[2]) == 8  # short_id
        assert parts[3] == "photo.jpg"

    def test_sanitizes_filename(self):
        key = generate_upload_key("uploads", "u1", "bad/file:name.jpg")
        filename = key.split("/")[-1]
        assert "/" not in filename
        assert ":" not in filename

    def test_empty_filename(self):
        key = generate_upload_key("uploads", "u1", "")
        assert key.endswith("unnamed")


class TestBuildS3Arn:
    """Test S3 ARN construction."""

    def test_bucket_only(self):
        assert build_s3_arn("my-bucket") == "arn:aws:s3:::my-bucket"

    def test_bucket_and_key(self):
        assert build_s3_arn("my-bucket", "path/to/obj") == "arn:aws:s3:::my-bucket/path/to/obj"

    def test_bucket_and_prefix(self):
        assert build_s3_arn("b", "prefix/*") == "arn:aws:s3:::b/prefix/*"


class TestParseS3EventKey:
    """Test S3 event notification parsing."""

    def test_extracts_bucket_and_key(self):
        record = {
            "s3": {
                "bucket": {"name": "my-bucket"},
                "object": {"key": "uploads/photo.jpg"},
            }
        }
        bucket, key = parse_s3_event_key(record)
        assert bucket == "my-bucket"
        assert key == "uploads/photo.jpg"

    def test_url_decodes_key(self):
        record = {
            "s3": {
                "bucket": {"name": "b"},
                "object": {"key": "path/my+file+name.jpg"},
            }
        }
        _, key = parse_s3_event_key(record)
        assert key == "path/my file name.jpg"


# ---------------------------------------------------------------------------
# Moto integration tests
# ---------------------------------------------------------------------------


def _create_test_bucket(name: str = "test-bucket"):
    """Create an S3 bucket for testing."""
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=name)
    return s3


@mock_aws
class TestGeneratePresignedUrl:
    """Test presigned URL generation with moto."""

    def test_get_object_url(self):
        _create_test_bucket("my-bucket")
        url = generate_presigned_url("my-bucket", "test.jpg")
        assert "my-bucket" in url
        assert "test.jpg" in url

    def test_put_object_url(self):
        _create_test_bucket("my-bucket")
        url = generate_presigned_url(
            "my-bucket", "upload.jpg", method="put_object", content_type="image/jpeg"
        )
        assert "my-bucket" in url


@mock_aws
class TestGetObjectMetadata:
    """Test S3 HEAD object with moto."""

    def test_existing_object(self):
        s3 = _create_test_bucket("my-bucket")
        s3.put_object(Bucket="my-bucket", Key="test.txt", Body=b"hello", ContentType="text/plain")
        meta = get_object_metadata("my-bucket", "test.txt")
        assert meta is not None
        assert meta["content_type"] == "text/plain"
        assert meta["content_length"] == 5

    def test_missing_object(self):
        _create_test_bucket("my-bucket")
        assert get_object_metadata("my-bucket", "nonexistent.txt") is None


@mock_aws
class TestCopyObject:
    """Test S3 copy with moto."""

    def test_copy_between_keys(self):
        s3 = _create_test_bucket("my-bucket")
        s3.put_object(Bucket="my-bucket", Key="src.txt", Body=b"data")
        result = copy_object("my-bucket", "src.txt", "my-bucket", "dst.txt")
        assert result is True
        obj = s3.get_object(Bucket="my-bucket", Key="dst.txt")
        assert obj["Body"].read() == b"data"


@mock_aws
class TestDeleteObjects:
    """Test batch S3 delete with moto."""

    def test_deletes_objects(self):
        s3 = _create_test_bucket("my-bucket")
        for i in range(3):
            s3.put_object(Bucket="my-bucket", Key=f"file-{i}.txt", Body=b"x")
        result = delete_objects("my-bucket", [f"file-{i}.txt" for i in range(3)])
        assert result["deleted"] == 3
        assert result["errors"] == []

    def test_empty_keys(self):
        _create_test_bucket("my-bucket")
        result = delete_objects("my-bucket", [])
        assert result["deleted"] == 0


def test_presigned_urls_use_sigv4(monkeypatch):
    """S3 refuses a SigV2 presigned URL for an SSE-KMS object; the uploads bucket is one."""
    import shared_utilities.s3_utils as s3u

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setattr(s3u, "_s3_client", None)
    url = s3u.generate_presigned_url("bucket", "a/b.jpg", expires_in=60)
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "AWSAccessKeyId=" not in url
