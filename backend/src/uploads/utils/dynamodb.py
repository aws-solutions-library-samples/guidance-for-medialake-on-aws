"""DynamoDB utilities for upload handlers."""

from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

from config import UPLOAD_SESSION_TTL

dynamodb = boto3.resource("dynamodb")


def session_key(tenant_id: str, upload_id: str) -> dict[str, str]:
    """Tenant-partitioned session key: PK=TENANT#{t}#UPLOAD#{id}, SK=METADATA.

    Tenant-in-key means a cross-tenant upload id reads as not-found — tenant
    isolation by construction, replacing the attribute-only tenancy the previous
    uploadId-keyed table had. An empty tenant would collapse every caller into a
    shared ``TENANT##`` partition, so it is rejected outright.
    """
    if not (tenant_id or "").strip():
        raise ValueError("tenant_id is required for upload-session access")
    return {"PK": f"TENANT#{tenant_id}#UPLOAD#{upload_id}", "SK": "METADATA"}


def create_upload_session(
    table_name: str,
    upload_id: str,
    user_id: str,
    file_name: str,
    file_size: int,
    file_type: str,
    s3_key: str,
    is_multipart: bool,
    s3_upload_id: str | None = None,
    tenant_id: str = "",  # validated non-empty by session_key
    context: str | None = None,
    ttl_seconds: int | None = None,
    metadata: dict[str, Any] | None = None,
    s3_bucket: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    s3_region: str | None = None,
) -> dict[str, Any]:
    """Create an upload session record.

    Args:
        table_name: DynamoDB table name
        upload_id: Unique upload session ID
        user_id: User ID from Cognito
        file_name: Original file name
        file_size: File size in bytes
        file_type: MIME type
        s3_key: S3 object key
        is_multipart: Whether using multipart upload
        s3_upload_id: S3 multipart upload ID (if multipart)
        tenant_id: Tenant ID — persisted so the record is tenant-attributed
            (a prerequisite for tenant isolation on the session table).
        context: Upload context name (``asset``, ``scratch``, …); defaults to
            ``asset`` when omitted.
        ttl_seconds: Per-context session TTL override; defaults to
            ``UPLOAD_SESSION_TTL`` when omitted.
        metadata: Optional context metadata (e.g. portal/collection payload); the
            rich payload lives here rather than in S3 object tags.

    Returns:
        Created item

    """
    table = dynamodb.Table(table_name)
    now = datetime.now(UTC)
    ttl = ttl_seconds if ttl_seconds is not None else UPLOAD_SESSION_TTL
    expires_at = now + timedelta(seconds=ttl)

    # The table key is PK/SK (session_key). ``userId`` and ``createdAt`` MUST
    # stay camelCase: they are the ``userId-createdAt-index`` GSI keys, and a
    # snake_case item drops out of the index.
    item: dict[str, Any] = {
        **session_key(tenant_id, upload_id),
        "uploadId": upload_id,
        "userId": user_id,
        "fileName": file_name,
        "fileSize": file_size,
        "fileType": file_type,
        "s3Key": s3_key,
        "isMultipart": is_multipart,
        "status": "pending",
        "context": context or "asset",
        "createdAt": now.isoformat(),
        "expiresAt": expires_at.isoformat(),
        "ttl": int(expires_at.timestamp()),
    }

    # Tenant attribution on the item as well as in the key, so the tenant fence
    # on the user-keyed GSI read (list_upload_sessions) can filter on it.
    if tenant_id:
        item["tenantId"] = tenant_id

    if s3_upload_id:
        item["s3UploadId"] = s3_upload_id

    # Connector/alias-targeted uploads land outside the managed bucket; the
    # session records WHERE so complete/sign-part/abort act on the right bucket
    # (server-authoritative, like s3Key).
    if s3_bucket:
        item["s3Bucket"] = s3_bucket
    if s3_region:
        item["s3Region"] = s3_region
    if target_type:
        item["targetType"] = target_type
    if target_id:
        item["targetId"] = target_id

    # Rich context metadata (portal/collection payload) lives on the session row,
    # NOT in S3 object tags (which are capped at 10 tags / 256 chars).
    if metadata:
        item["metadata"] = metadata

    table.put_item(Item=item)
    return item


def get_upload_session(table_name: str, upload_id: str, tenant_id: str) -> dict[str, Any] | None:
    """Get an upload session by ID (tenant-partitioned point read).

    Args:
        table_name: DynamoDB table name
        upload_id: Upload session ID
        tenant_id: Caller tenant — part of the partition key, so a cross-tenant
            id reads as not-found (fail-closed isolation).

    Returns:
        Session item or None if not found

    """
    table = dynamodb.Table(table_name)
    response = table.get_item(Key=session_key(tenant_id, upload_id))
    return response.get("Item")


class UploadStateConflict(Exception):
    """A status transition lost to a concurrent one.

    Raised when ``update_upload_status`` was told the session must currently be
    in one of ``expected_status`` and it was not — another request already
    claimed a terminal transition. ``current_status`` is the status that won.
    """

    def __init__(self, upload_id: str, current_status: str | None) -> None:
        super().__init__(f"Upload {upload_id} is {current_status or 'unknown'}")
        self.upload_id = upload_id
        self.current_status = current_status


def update_upload_status(
    table_name: str,
    upload_id: str,
    status: str,
    tenant_id: str,
    *,
    expected_status: str | tuple[str, ...] | None = None,
    **extra_attrs: Any,
) -> None:
    """Update upload session status, optionally as an atomic state claim.

    Args:
        table_name: DynamoDB table name
        upload_id: Upload session ID
        status: New status (``pending``, ``completing``, ``completed``,
            ``aborting``, ``aborted``, ``failed``)
        expected_status: When given, the write is conditioned on the CURRENT
            status being one of these values, so complete and abort cannot both
            win the same session. The loser gets
            :class:`UploadStateConflict` carrying the status that won.
        **extra_attrs: Additional attributes to update

    """
    table = dynamodb.Table(table_name)

    update_expr = "SET #status = :status, updatedAt = :now"
    expr_names = {"#status": "status"}
    expr_values: dict[str, Any] = {
        ":status": status,
        ":now": datetime.now(UTC).isoformat(),
    }

    for key, value in extra_attrs.items():
        update_expr += f", {key} = :{key}"
        expr_values[f":{key}"] = value

    kwargs: dict[str, Any] = {
        "Key": session_key(tenant_id, upload_id),
        "UpdateExpression": update_expr,
        "ExpressionAttributeNames": expr_names,
        "ExpressionAttributeValues": expr_values,
    }
    if expected_status is not None:
        expected = (
            (expected_status,) if isinstance(expected_status, str) else tuple(expected_status)
        )
        for i, value in enumerate(expected):
            expr_values[f":expected{i}"] = value
        placeholders = ", ".join(f":expected{i}" for i in range(len(expected)))
        kwargs["ConditionExpression"] = f"#status IN ({placeholders})"
        kwargs["ReturnValuesOnConditionCheckFailure"] = "ALL_OLD"

    try:
        table.update_item(**kwargs)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        current = (exc.response.get("Item") or {}).get("status")
        if isinstance(current, dict):  # low-level shape {"S": "..."}
            current = current.get("S")
        raise UploadStateConflict(upload_id, current) from exc


def list_upload_sessions(
    table_name: str, user_id: str, tenant_id: str, limit: int = 50
) -> list[dict[str, Any]]:
    """The caller's sessions, newest first (userId-createdAt-index GSI).

    Fenced to the caller's tenant: the GSI is user-keyed, so a (theoretically)
    reused user id across tenants is filtered out by the tenantId attribute.
    """
    from boto3.dynamodb.conditions import Attr, Key

    table = dynamodb.Table(table_name)
    # The tenant filter runs AFTER the key read, so a single page can return
    # fewer than ``limit`` matches while more exist: paginate with
    # ExclusiveStartKey until the limit is met or the index is exhausted.
    items: list[dict[str, Any]] = []
    params: dict[str, Any] = {
        "IndexName": "userId-createdAt-index",
        "KeyConditionExpression": Key("userId").eq(user_id),
        "FilterExpression": Attr("tenantId").eq(tenant_id),
        "ScanIndexForward": False,
        "Limit": limit,
    }
    while len(items) < limit:
        resp = table.query(**params)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        params["ExclusiveStartKey"] = last
    return items[:limit]
