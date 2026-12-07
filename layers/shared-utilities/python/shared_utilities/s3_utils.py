"""S3 utilities for Media Lake Lambda functions.

Provides common S3 operations for a media asset management platform:
key generation, presigned URLs, metadata retrieval, and batch operations.

Usage:
    from shared_utilities.s3_utils import generate_upload_key, generate_presigned_url
"""

from typing import Any

import boto3
from botocore.exceptions import ClientError

from shared_utilities.id_utils import new_short_id
from shared_utilities.string_utils import sanitize_filename

# Module-level S3 client cache
_s3_client: Any = None


def _get_s3_client() -> Any:
    """Get or create the module-level S3 client."""
    global _s3_client
    if _s3_client is None:
        # SigV4, always. botocore's default presigns with SigV2 on this client, and S3
        # refuses a SigV2 URL for an SSE-KMS object (400 "Requests specifying Server Side
        # Encryption with AWS KMS managed keys require AWS Signature Version 4"). The
        # uploads bucket is SSE-KMS, so every presigned read of an intake upload failed
        # (found on a test deployment through analyze-image).
        from botocore.config import Config

        _s3_client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _s3_client


def generate_upload_key(
    prefix: str,
    user_id: str,
    filename: str,
) -> str:
    """Generate a standardized S3 key for uploads.

    Format: {prefix}/{user_id}/{short_id}/{sanitized_filename}

    Args:
        prefix: Key prefix (e.g., "uploads", "assets").
        user_id: User ID for namespacing.
        filename: Original filename (will be sanitized).

    Returns:
        S3 key string.
    """
    safe_name = sanitize_filename(filename)
    unique_id = new_short_id()
    return f"{prefix}/{user_id}/{unique_id}/{safe_name}"


def generate_presigned_url(
    bucket: str,
    key: str,
    expires_in: int = 3600,
    method: str = "get_object",
    content_type: str | None = None,
    version_id: str | None = None,
) -> str:
    """Generate a presigned URL for S3 operations.

    Args:
        bucket: S3 bucket name.
        key: S3 object key.
        expires_in: URL expiration in seconds (default 1 hour).
        method: S3 operation ("get_object" or "put_object").
        content_type: Content-Type for put_object operations.
        version_id: S3 object version to sign for (``get_object`` only). Without it the
            URL serves whatever version is current when it is fetched.

    Returns:
        Presigned URL string.

    Raises:
        ClientError: If URL generation fails.
    """
    client = _get_s3_client()
    params: dict[str, Any] = {"Bucket": bucket, "Key": key}

    if content_type and method == "put_object":
        params["ContentType"] = content_type
    if version_id and method == "get_object":
        params["VersionId"] = version_id

    return client.generate_presigned_url(
        ClientMethod=method,
        Params=params,
        ExpiresIn=expires_in,
    )


def get_object_metadata(bucket: str, key: str) -> dict[str, Any] | None:
    """Get S3 object metadata via HEAD request.

    Args:
        bucket: S3 bucket name.
        key: S3 object key.

    Returns:
        Dict with content_type, content_length, last_modified, and metadata,
        or None if object doesn't exist.
    """
    client = _get_s3_client()
    try:
        response = client.head_object(Bucket=bucket, Key=key)
        return {
            "content_type": response.get("ContentType", ""),
            "content_length": response.get("ContentLength", 0),
            "last_modified": response.get("LastModified"),
            "etag": response.get("ETag", "").strip('"'),
            "metadata": response.get("Metadata", {}),
        }
    except ClientError as e:
        if e.response["Error"]["Code"] == "404":
            return None
        raise


def copy_object(
    source_bucket: str,
    source_key: str,
    dest_bucket: str,
    dest_key: str,
    metadata: dict[str, str] | None = None,
) -> bool:
    """Copy an S3 object between buckets or keys.

    Args:
        source_bucket: Source bucket name.
        source_key: Source object key.
        dest_bucket: Destination bucket name.
        dest_key: Destination object key.
        metadata: Optional metadata to set on the copy.

    Returns:
        True if copy succeeded.
    """
    client = _get_s3_client()
    params: dict[str, Any] = {
        "Bucket": dest_bucket,
        "Key": dest_key,
        "CopySource": {"Bucket": source_bucket, "Key": source_key},
    }
    if metadata:
        params["Metadata"] = metadata
        params["MetadataDirective"] = "REPLACE"

    client.copy_object(**params)
    return True


def delete_objects(bucket: str, keys: list[str]) -> dict[str, Any]:
    """Batch delete S3 objects with automatic chunking.

    S3 DeleteObjects supports max 1000 keys per request.

    Args:
        bucket: S3 bucket name.
        keys: List of object keys to delete.

    Returns:
        Dict with "deleted" count and "errors" list.
    """
    client = _get_s3_client()
    deleted = 0
    errors: list[dict[str, Any]] = []

    for i in range(0, len(keys), 1000):
        chunk = keys[i : i + 1000]
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True},
        )
        deleted += len(chunk) - len(response.get("Errors", []))
        errors.extend(response.get("Errors", []))

    return {"deleted": deleted, "errors": errors}


def parse_s3_event_key(record: dict[str, Any]) -> tuple[str, str]:
    """Extract bucket and key from an S3 event notification record.

    Args:
        record: Single record from S3 event notification.

    Returns:
        Tuple of (bucket_name, object_key).
    """
    import urllib.parse

    bucket = record["s3"]["bucket"]["name"]
    key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
    return bucket, key


def build_s3_arn(bucket: str, key: str | None = None) -> str:
    """Build an S3 ARN for IAM policy generation.

    Args:
        bucket: S3 bucket name.
        key: Optional object key or prefix.

    Returns:
        S3 ARN string.
    """
    if key:
        return f"arn:aws:s3:::{bucket}/{key}"
    return f"arn:aws:s3:::{bucket}"
