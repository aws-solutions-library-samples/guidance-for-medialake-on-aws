"""S3 utilities for upload handlers."""

import uuid
from typing import Any

import boto3
from botocore.config import Config

from config import (
    PRESIGNED_URL_EXPIRY,
    PRESIGNED_URL_EXPIRY_SINGLE,
    S3_BUCKET,
    S3_REGION,
)

# Initialize S3 client with signature v4
s3_client = boto3.client(
    "s3",
    region_name=S3_REGION,
    config=Config(signature_version="s3v4"),
)

# Region-aware clients for connector buckets: a presigned URL
# signed against the wrong regional endpoint fails SigV4 on redirect. Cached
# per region for warm reuse.
_regional_clients: dict[str, object] = {}


def _client(region: str | None = None):
    """The S3 client for a bucket's region (default: the managed bucket's).

    An EMPTY region resolves to the managed bucket's region deliberately: it is
    the only safe default, and a presign against the wrong regional endpoint
    fails at SigV4 rather than silently writing somewhere unexpected. Callers
    that know a bucket's region must pass it (connector records carry
    bucket_region).
    """
    if not region or region == S3_REGION:
        return s3_client
    client = _regional_clients.get(region)
    if client is None:
        client = boto3.client(
            "s3",
            region_name=region,
            config=Config(signature_version="s3v4"),
        )
        _regional_clients[region] = client
    return client


def sanitize_filename(file_name: str) -> str:
    """Sanitize a filename for safe S3 storage.

    Removes or replaces potentially dangerous characters that could:
    - Cause path traversal attacks
    - Break S3 key parsing
    - Cause issues with downstream systems

    Args:
        file_name: Original file name

    Returns:
        Sanitized file name safe for S3 storage
    """
    import re

    # Remove null bytes and control characters
    safe_name = re.sub(r"[\x00-\x1f\x7f]", "", file_name)

    # Replace path separators
    safe_name = safe_name.replace("/", "_").replace("\\", "_")

    # Restrict to ASCII alphanumeric, dots, hyphens, underscores only.
    # Unicode homoglyphs and RTL overrides could confuse downstream consumers.
    safe_name = re.sub(r"[^a-zA-Z0-9_.\-]", "_", safe_name)

    # Remove leading/trailing dots and spaces (security issue on some systems)
    safe_name = safe_name.strip(". ")

    # Collapse multiple underscores/spaces
    safe_name = re.sub(r"[_\s]+", "_", safe_name)

    # Ensure the name isn't empty after sanitization
    if not safe_name:
        safe_name = "unnamed_file"

    # Limit length to prevent issues
    max_length = 200
    if len(safe_name) > max_length:
        # Preserve extension if present
        parts = safe_name.rsplit(".", 1)
        if len(parts) == 2 and len(parts[1]) <= 10:
            ext = parts[1]
            base = parts[0][: max_length - len(ext) - 1]
            safe_name = f"{base}.{ext}"
        else:
            safe_name = safe_name[:max_length]

    return safe_name


def generate_s3_key(prefix: str, user_id: str, file_name: str) -> str:
    """Generate a unique S3 key with user partitioning.

    Args:
        prefix: Key prefix (e.g., 'assets')
        user_id: User ID for partitioning
        file_name: Original file name

    Returns:
        S3 key in format: {prefix}/{user_id}/{unique_id}/{safe_name}

    """
    unique_id = uuid.uuid4().hex[:8]
    # Sanitize file name using comprehensive sanitization
    safe_name = sanitize_filename(file_name)
    return f"{prefix}/{user_id}/{unique_id}/{safe_name}"


def generate_tenant_s3_key(prefix: str, tenant_id: str, user_id: str, file_name: str) -> str:
    """Generate a unique, tenant-scoped S3 key.

    Like :func:`generate_s3_key` but embeds the tenant id ahead of the user id, so
    the object path is jailed to the caller's tenant. Used by contexts whose keys
    must be tenant-partitioned (e.g. scratch), so a per-tenant S3 lifecycle rule
    and tenant isolation both hold at the key level.

    Args:
        prefix: Key prefix (e.g. 'scratch').
        tenant_id: Tenant ID for partitioning.
        user_id: User ID for partitioning.
        file_name: Original file name.

    Returns:
        S3 key in format: {prefix}/{tenant_id}/{user_id}/{unique_id}/{safe_name}
    """
    unique_id = uuid.uuid4().hex[:8]
    safe_name = sanitize_filename(file_name)
    return f"{prefix}/{tenant_id}/{user_id}/{unique_id}/{safe_name}"


def generate_shared_s3_key(prefix: str, tenant_id: str, file_name: str) -> str:
    """Generate a unique, tenant-scoped S3 key with **no user segment**.

    For objects the TENANT owns rather than a person: media saved from a shared
    workflow, where the uploader is attribution and not ownership. Omitting the
    user segment is the point — a key carrying ``{userId}`` asserts personal
    ownership in the storage layout, and once the access envelope is enforced
    (today it is written and not filtered on) that assertion becomes load-bearing
    and wrong for shared content.

    Args:
        prefix: Key prefix (e.g. 'shared').
        tenant_id: Tenant ID for partitioning.
        file_name: Original file name.

    Returns:
        S3 key in format: {prefix}/{tenant_id}/{unique_id}/{safe_name}
    """
    unique_id = uuid.uuid4().hex[:8]
    safe_name = sanitize_filename(file_name)
    return f"{prefix}/{tenant_id}/{unique_id}/{safe_name}"


def generate_presigned_put_url(
    s3_key: str,
    file_type: str,
    file_size: int | None = None,
    expiry: int = PRESIGNED_URL_EXPIRY_SINGLE,
    bucket: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Generate presigned URL for single-part upload.

    Args:
        s3_key: S3 object key
        file_type: Content type of the file
        file_size: Expected file size in bytes (enforced via Content-Length)
        expiry: URL expiry time in seconds

    Returns:
        Dict with 'url' and 'headers'

    """
    params: dict[str, Any] = {
        "Bucket": bucket or S3_BUCKET,
        "Key": s3_key,
        "ContentType": file_type,
    }
    headers: dict[str, str] = {"Content-Type": file_type}

    # Enforce Content-Length so clients cannot upload files larger than declared.
    # S3 will reject PUT requests where the header doesn't match the signed value.
    if file_size is not None and file_size > 0:
        params["ContentLength"] = file_size
        headers["Content-Length"] = str(file_size)

    url = _client(region).generate_presigned_url(
        "put_object",
        Params=params,
        ExpiresIn=expiry,
    )
    return {
        "url": url,
        "headers": headers,
    }


def create_multipart_upload(
    s3_key: str, file_type: str, bucket: str | None = None, region: str | None = None
) -> str:
    """Initiate a multipart upload and return the upload ID.

    Args:
        s3_key: S3 object key
        file_type: Content type of the file

    Returns:
        S3 multipart upload ID

    """
    response = _client(region).create_multipart_upload(
        Bucket=bucket or S3_BUCKET,
        Key=s3_key,
        ContentType=file_type,
    )
    return response["UploadId"]


def generate_presigned_part_url(
    s3_key: str,
    upload_id: str,
    part_number: int,
    expiry: int = PRESIGNED_URL_EXPIRY,
    bucket: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Generate presigned URL for uploading a single part.

    Args:
        s3_key: S3 object key
        upload_id: S3 multipart upload ID
        part_number: Part number (1-indexed)
        expiry: URL expiry time in seconds

    Returns:
        Dict with 'url' and 'headers'

    """
    url = _client(region).generate_presigned_url(
        "upload_part",
        Params={
            "Bucket": bucket or S3_BUCKET,
            "Key": s3_key,
            "UploadId": upload_id,
            "PartNumber": part_number,
        },
        ExpiresIn=expiry,
    )
    return {"url": url, "headers": {}}


def complete_multipart_upload(
    s3_key: str,
    upload_id: str,
    parts: list[dict[str, Any]],
    bucket: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Complete a multipart upload.

    Args:
        s3_key: S3 object key
        upload_id: S3 multipart upload ID
        parts: List of parts with 'partNumber' and 'eTag'

    Returns:
        Dict with 'location', 'eTag', and 'key'

    """
    response = _client(region).complete_multipart_upload(
        Bucket=bucket or S3_BUCKET,
        Key=s3_key,
        UploadId=upload_id,
        MultipartUpload={
            "Parts": [
                {
                    "ETag": part["eTag"],
                    "PartNumber": part["partNumber"],
                }
                for part in sorted(parts, key=lambda p: p["partNumber"])
            ]
        },
    )
    return {
        "location": response.get("Location"),
        "eTag": response.get("ETag"),
        "key": response.get("Key"),
    }


def abort_multipart_upload(
    s3_key: str, upload_id: str, bucket: str | None = None, region: str | None = None
) -> None:
    """Abort a multipart upload.

    Args:
        s3_key: S3 object key
        upload_id: S3 multipart upload ID

    """
    try:
        _client(region).abort_multipart_upload(
            Bucket=bucket or S3_BUCKET,
            Key=s3_key,
            UploadId=upload_id,
        )
    except s3_client.exceptions.ClientError as e:
        # Log the error but don't raise - lifecycle rules will clean up orphaned uploads
        # This is intentional: abort failures shouldn't block the main flow
        import logging

        logging.warning(f"Failed to abort multipart upload {upload_id}: {e}")


def delete_object(s3_key: str, bucket: str | None = None, region: str | None = None) -> None:
    """Delete an object, swallowing a not-found.

    Used to remove an upload that failed post-hoc validation. Without this the
    declared-size contract is unenforceable: a client that uploads more than it
    declared would simply leave the oversized object in place, and the only
    consequence of the rejection would be a 400 it can ignore.
    """
    try:
        _client(region).delete_object(Bucket=bucket or S3_BUCKET, Key=s3_key)
    except s3_client.exceptions.ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code not in ("404", "NoSuchKey"):
            raise


def put_object_tags(
    s3_key: str, tags: dict[str, str], bucket: str | None = None, region: str | None = None
) -> None:
    """Stamp S3 object tags (provenance / routing) on an object.

    Used to write the small fixed provenance set — ``medialake-upload-session``,
    ``medialake-uploaded-by``, ``medialake-context`` — that the registration core
    (and, for connector uploads, the connector worker) read back at registration.
    Rich metadata does NOT go here (S3 caps object tags at 10 keys / 256-char
    values); it lives on the session row.

    Best-effort: a tagging failure is logged, not raised, so it never blocks a
    completed upload. The tags are provenance enrichment, not a correctness gate.
    """
    if not tags:
        return
    try:
        _client(region).put_object_tagging(
            Bucket=bucket or S3_BUCKET,
            Key=s3_key,
            Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]},
        )
    except s3_client.exceptions.ClientError as e:
        import logging

        logging.warning(f"Failed to tag object {s3_key}: {e}")


def head_object(
    s3_key: str, bucket: str | None = None, region: str | None = None
) -> dict[str, Any] | None:
    """Get object metadata.

    Args:
        s3_key: S3 object key

    Returns:
        Dict with 'eTag', 'contentLength', 'contentType' or None if not found
    """
    try:
        response = _client(region).head_object(Bucket=bucket or S3_BUCKET, Key=s3_key)
        return {
            "eTag": response.get("ETag", "").strip('"'),
            "contentLength": response.get("ContentLength"),
            "contentType": response.get("ContentType"),
        }
    except s3_client.exceptions.ClientError as e:
        if e.response["Error"]["Code"] == "404":
            return None
        raise
