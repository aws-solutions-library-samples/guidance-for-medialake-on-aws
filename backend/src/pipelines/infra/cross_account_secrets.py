"""Cross-account secret replication for pipelines.

Replicates integration secrets from the primary Secrets Manager to satellite
accounts so that cross-account pipeline node Lambdas can access third-party
API keys and credentials locally.

Operations:
  - replicate_secret: reads from primary, writes to satellite via AssumeRole
  - delete_replicated_secret: removes the replicated copy on pipeline deletion

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.config_utils import get_env

logger = Logger(child=True)

PRIMARY_REGION = os.environ.get("PRIMARY_REGION", os.environ.get("AWS_REGION", "us-east-1"))


def _replicated_secret_name(secret_name: str) -> str:
    """Build the satellite-side name for a replicated secret.

    ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` are REQUIRED (no fallback) — a wrong
    prefix would replicate/delete secrets under names nothing else references.

    Raises:
        ValueError: If ``RESOURCE_PREFIX`` or ``ENVIRONMENT`` is unset.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    return f"{resource_prefix}-{environment}-replicated-{secret_name}"


def _assume_role(
    role_arn: str,
    external_id: str,
    session_name: str = "cross-account-secrets",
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


def _boto_client(
    service: str,
    region: str,
    credentials: dict[str, str] | None = None,
) -> Any:
    """Create a boto3 client, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


def replicate_secret(
    secret_name: str,
    source_region: str,
    target_account_id: str,
    target_region: str,
    trust_role_arn: str,
    external_id: str,
) -> dict[str, str]:
    """Replicate a secret from primary Secrets Manager to a satellite account.

    Reads the secret value from the primary account and writes (or updates)
    it in the target satellite account via AssumeRole into the TrustRole.

    This is called:
      - When a pipeline is deployed to a cross-account satellite (Req 28.1)
      - When a secret is rotated in the primary account (Req 28.2)

    Args:
        secret_name: Name of the secret in the primary account.
        source_region: Region of the primary Secrets Manager.
        target_account_id: 12-digit AWS account ID of the satellite.
        target_region: Region in the satellite account to replicate to.
        trust_role_arn: TrustRole ARN in the satellite account.
        external_id: External ID for the AssumeRole call.

    Returns:
        Dict with replicated secret ARN and name.
    """
    # Resolve required naming configuration FIRST — a missing
    # RESOURCE_PREFIX/ENVIRONMENT must fail before any secret read or
    # cross-account AssumeRole activity.
    replicated_name = _replicated_secret_name(secret_name)

    # Read secret from primary account
    primary_sm = _boto_client("secretsmanager", source_region)
    secret_resp = primary_sm.get_secret_value(SecretId=secret_name)
    secret_value = secret_resp["SecretString"]

    # Assume role into satellite account
    credentials = _assume_role(
        role_arn=trust_role_arn,
        external_id=external_id,
        session_name="ml-secret-replication",
        region=target_region,
    )

    # Write secret to satellite account
    satellite_sm = _boto_client("secretsmanager", target_region, credentials)

    try:
        # Try to update existing secret
        satellite_sm.put_secret_value(
            SecretId=replicated_name,
            SecretString=secret_value,
        )
        # Fetch ARN of existing secret
        desc = satellite_sm.describe_secret(SecretId=replicated_name)
        secret_arn = desc["ARN"]
    except satellite_sm.exceptions.ResourceNotFoundException:
        # Create new secret
        create_resp = satellite_sm.create_secret(
            Name=replicated_name,
            SecretString=secret_value,
            Description=f"Replicated from primary for pipeline integration: {secret_name}",
        )
        secret_arn = create_resp["ARN"]

    logger.info(
        "Secret replicated to satellite account",
        extra={
            "secret_name": secret_name,
            "replicated_name": replicated_name,
            "target_account": target_account_id,
            "target_region": target_region,
        },
    )
    return {"secret_arn": secret_arn, "replicated_name": replicated_name}


def delete_replicated_secret(
    secret_name: str,
    target_account_id: str,
    target_region: str,
    trust_role_arn: str,
    external_id: str,
) -> dict[str, Any]:
    """Delete a replicated secret from a satellite account.

    Called when a pipeline is deleted from a cross-account satellite (Req 28.3).
    Idempotent — handles ResourceNotFoundException gracefully.

    Args:
        secret_name: Original secret name (used to derive replicated name).
        target_account_id: 12-digit AWS account ID of the satellite.
        target_region: Region in the satellite account.
        trust_role_arn: TrustRole ARN in the satellite account.
        external_id: External ID for the AssumeRole call.

    Returns:
        Dict summarising what was deleted.
    """
    # Resolve required naming configuration FIRST — a missing
    # RESOURCE_PREFIX/ENVIRONMENT must fail before cross-account
    # AssumeRole activity.
    replicated_name = _replicated_secret_name(secret_name)

    credentials = _assume_role(
        role_arn=trust_role_arn,
        external_id=external_id,
        session_name="ml-secret-cleanup",
        region=target_region,
    )

    satellite_sm = _boto_client("secretsmanager", target_region, credentials)

    result: dict[str, Any] = {
        "secret_name": secret_name,
        "replicated_name": replicated_name,
        "target_account": target_account_id,
        "deleted": False,
    }

    try:
        satellite_sm.delete_secret(
            SecretId=replicated_name,
            ForceDeleteWithoutRecovery=True,
        )
        result["deleted"] = True
        logger.info(
            "Replicated secret deleted from satellite account",
            extra={
                "replicated_name": replicated_name,
                "target_account": target_account_id,
                "target_region": target_region,
            },
        )
    except Exception as e:
        error_code = _extract_error_code(e)
        if error_code == "ResourceNotFoundException":
            logger.info(
                "Replicated secret already absent in satellite account",
                extra={"replicated_name": replicated_name},
            )
        else:
            logger.warning(
                "Failed to delete replicated secret",
                extra={"replicated_name": replicated_name, "error": str(e)},
            )
            raise

    return result


def _extract_error_code(exc: Exception) -> str:
    """Extract AWS error code from a botocore exception."""
    response = getattr(exc, "response", None)
    if response and isinstance(response, dict):
        return response.get("Error", {}).get("Code", "")
    return ""
