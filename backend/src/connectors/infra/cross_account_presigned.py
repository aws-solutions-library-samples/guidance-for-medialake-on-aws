"""Cross-account pre-signed URL generation.

Generates S3 pre-signed URLs for objects in customer accounts by assuming
the appropriate execution role in the bucket account and using the regional
S3 endpoint.

"""

from __future__ import annotations

import os

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config

logger = Logger(child=True)

PRIMARY_REGION = os.environ.get("PRIMARY_REGION", os.environ.get("AWS_REGION", "us-east-1"))

DEFAULT_EXPIRY_SECONDS = 3600  # 1 hour


def _assume_role(
    role_arn: str,
    external_id: str,
    session_name: str = "cross-account-presigned",
    region: str | None = None,
) -> dict[str, str]:
    """Assume an IAM role and return temporary credentials dict."""
    sts = boto3.client("sts", region_name=region or PRIMARY_REGION)
    resp = sts.assume_role(
        RoleArn=role_arn,
        RoleSessionName=session_name,
        ExternalId=external_id,
    )
    creds = resp["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


def generate_cross_account_presigned_url(
    bucket_name: str,
    object_key: str,
    bucket_account_id: str,
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
    expiry_seconds: int = DEFAULT_EXPIRY_SECONDS,
) -> str:
    """Generate a pre-signed URL for an S3 object in a customer account.

    Assumes the ExecutionRole in the bucket account and uses the regional
    S3 endpoint to generate the URL, ensuring the pre-signed URL resolves
    to the correct region without redirect overhead.

    Args:
        bucket_name: S3 bucket name in the customer account.
        object_key: S3 object key.
        bucket_account_id: 12-digit AWS account ID owning the bucket.
        bucket_region: AWS region where the bucket resides.
        execution_role_arn: MediaLakeExecutionRole ARN in the customer account.
        external_id: External ID for the AssumeRole call.
        expiry_seconds: URL expiry in seconds (default 3600).

    Returns:
        Pre-signed URL string using the regional S3 endpoint.
    """
    # Assume ExecutionRole in the bucket account
    credentials = _assume_role(
        role_arn=execution_role_arn,
        external_id=external_id,
        session_name="ml-presigned-url",
        region=bucket_region,
    )

    # Create S3 client with regional endpoint (path-style not needed for
    # virtual-hosted style, but we force the regional endpoint to avoid
    # global endpoint redirects).
    s3_config = Config(
        region_name=bucket_region,
        s3={"addressing_style": "virtual"},
    )
    s3_client = boto3.client(
        "s3",
        region_name=bucket_region,
        config=s3_config,
        **credentials,
    )

    url = s3_client.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket_name, "Key": object_key},
        ExpiresIn=expiry_seconds,
    )

    logger.info(
        "Cross-account pre-signed URL generated",
        extra={
            "bucket": bucket_name,
            "key": object_key,
            "bucket_account": bucket_account_id,
            "bucket_region": bucket_region,
            "expiry_seconds": expiry_seconds,
        },
    )
    return url


def _cross_account_s3_client(
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
):
    """Regional S3 client on the customer-account ExecutionRole (shared helper)."""
    credentials = _assume_role(
        role_arn=execution_role_arn,
        external_id=external_id,
        session_name="ml-upload-presign",
        region=bucket_region,
    )
    s3_config = Config(
        region_name=bucket_region,
        s3={"addressing_style": "virtual"},
    )
    return boto3.client(
        "s3",
        region_name=bucket_region,
        config=s3_config,
        **credentials,
    )


def generate_cross_account_presigned_put(
    bucket_name: str,
    object_key: str,
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
    content_type: str = "",
    content_length: int | None = None,
    expiry_seconds: int = DEFAULT_EXPIRY_SECONDS,
) -> str:
    """Pre-signed single-part PUT into a customer-account bucket.

    The upload half of connector-targeted uploads for cross-account connectors:
    mirrors :func:`generate_cross_account_presigned_url` (AssumeRole + ExternalId
    + regional endpoint), signing ``put_object`` instead of ``get_object``. The
    customer-side ExecutionRole must carry the uploads-enabled write statement
    (see the CF template generator's ``S3UploadWrite``).
    """
    s3_client = _cross_account_s3_client(bucket_region, execution_role_arn, external_id)
    params: dict = {"Bucket": bucket_name, "Key": object_key}
    if content_type:
        params["ContentType"] = content_type
    if content_length is not None and content_length > 0:
        params["ContentLength"] = content_length
    return s3_client.generate_presigned_url(
        ClientMethod="put_object",
        Params=params,
        ExpiresIn=expiry_seconds,
    )


def create_cross_account_multipart_upload(
    bucket_name: str,
    object_key: str,
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
    content_type: str = "",
) -> str:
    """Initiate a multipart upload in a customer-account bucket; returns UploadId."""
    s3_client = _cross_account_s3_client(bucket_region, execution_role_arn, external_id)
    kwargs: dict = {"Bucket": bucket_name, "Key": object_key}
    if content_type:
        kwargs["ContentType"] = content_type
    return s3_client.create_multipart_upload(**kwargs)["UploadId"]


def generate_cross_account_presigned_part(
    bucket_name: str,
    object_key: str,
    upload_id: str,
    part_number: int,
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
    expiry_seconds: int = DEFAULT_EXPIRY_SECONDS,
) -> str:
    """Pre-signed ``upload_part`` URL for a customer-account multipart upload."""
    s3_client = _cross_account_s3_client(bucket_region, execution_role_arn, external_id)
    return s3_client.generate_presigned_url(
        ClientMethod="upload_part",
        Params={
            "Bucket": bucket_name,
            "Key": object_key,
            "UploadId": upload_id,
            "PartNumber": part_number,
        },
        ExpiresIn=expiry_seconds,
    )


def complete_cross_account_multipart_upload(
    bucket_name: str,
    object_key: str,
    upload_id: str,
    parts: list[dict],
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
) -> dict:
    """Complete a customer-account multipart upload; returns {eTag, key}."""
    s3_client = _cross_account_s3_client(bucket_region, execution_role_arn, external_id)
    response = s3_client.complete_multipart_upload(
        Bucket=bucket_name,
        Key=object_key,
        UploadId=upload_id,
        MultipartUpload={
            "Parts": [
                {"ETag": p["eTag"], "PartNumber": p["partNumber"]}
                for p in sorted(parts, key=lambda p: p["partNumber"])
            ]
        },
    )
    return {"eTag": response.get("ETag"), "key": response.get("Key")}


def abort_cross_account_multipart_upload(
    bucket_name: str,
    object_key: str,
    upload_id: str,
    bucket_region: str,
    execution_role_arn: str,
    external_id: str,
) -> None:
    """Abort a customer-account multipart upload (best-effort)."""
    s3_client = _cross_account_s3_client(bucket_region, execution_role_arn, external_id)
    try:
        s3_client.abort_multipart_upload(Bucket=bucket_name, Key=object_key, UploadId=upload_id)
    except Exception as e:  # noqa: BLE001 — abort failures must not block the flow
        # upload_id included so a failed abort is retryable from logs; the
        # customer bucket should also carry an AbortIncompleteMultipartUpload
        # lifecycle rule as the backstop (see cf_template_generator docs).
        logger.warning(
            "Failed to abort cross-account multipart upload",
            extra={
                "bucket": bucket_name,
                "key": object_key,
                "upload_id": upload_id,
                "error": str(e),
            },
        )
