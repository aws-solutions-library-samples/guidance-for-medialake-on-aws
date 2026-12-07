"""Satellite Artifact Sync Worker.

Syncs connector artifacts (prefix ``connectors/``) and node packages
(prefix ``nodes/``) from the primary artifact bucket to each active
satellite's artifact bucket.  On success the worker sets
``SatelliteRecord.artifactSyncStatus`` to ``current``; on failure it
sets the status to ``failed`` and emits a
``SatelliteArtifactSyncFailed`` event.

Triggered by:
  - Satellite Region Manager SYNC action (``sync_type`` in
    ``["artifacts", "all"]``)
  - Direct invocation from the ``POST /settings/regions/{id}/sync``
    endpoint

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import SatelliteArtifactSyncFailed
from domain.satellite_models import SatelliteStatus, SyncStatus
from infra.satellite_repository import SatelliteRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

CONFIG_TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
PRIMARY_ARTIFACT_BUCKET = os.environ.get("PRIMARY_ARTIFACT_BUCKET", "")

ARTIFACT_PREFIXES = ("connectors/", "nodes/")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_repository() -> SatelliteRepository:
    return SatelliteRepository(CONFIG_TABLE_NAME)


def _get_credentials(
    provisioning_role_arn: str | None,
    external_id: str | None,
    satellite_id: str,
) -> dict[str, str] | None:
    """Acquire cross-account credentials via STS AssumeRole, or None for same-account."""
    if not provisioning_role_arn:
        return None

    sts = boto3.client("sts")
    kwargs: dict[str, Any] = {
        "RoleArn": provisioning_role_arn,
        "RoleSessionName": f"ml-artifact-sync-{satellite_id}",
        "DurationSeconds": 3600,
    }
    if external_id:
        kwargs["ExternalId"] = external_id

    response = sts.assume_role(**kwargs)
    creds = response["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


def _boto_client(service: str, region: str, credentials: dict[str, str] | None = None):
    """Create a boto3 client, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


# ---------------------------------------------------------------------------
# Core sync logic
# ---------------------------------------------------------------------------


@tracer.capture_method
def _list_primary_objects(prefix: str) -> list[dict[str, Any]]:
    """List all objects under *prefix* in the primary artifact bucket."""
    primary_s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    objects: list[dict[str, Any]] = []
    paginator = primary_s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=PRIMARY_ARTIFACT_BUCKET, Prefix=prefix):
        objects.extend(page.get("Contents", []))
    return objects


@tracer.capture_method
def _copy_object_to_satellite(
    key: str,
    artifact_bucket: str,
    region: str,
    credentials: dict[str, str] | None,
) -> None:
    """Copy a single object from the primary artifact bucket to a satellite bucket."""
    primary_s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    sat_s3 = _boto_client("s3", region, credentials)

    response = primary_s3.get_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=key)
    body = response["Body"].read()

    sat_s3.put_object(Bucket=artifact_bucket, Key=key, Body=body)


@tracer.capture_method
def _sync_prefix_to_satellite(
    prefix: str,
    artifact_bucket: str,
    region: str,
    credentials: dict[str, str] | None,
) -> int:
    """Sync all objects under *prefix* to the satellite artifact bucket.

    Returns the number of objects copied.
    """
    objects = _list_primary_objects(prefix)
    copied = 0
    for obj in objects:
        key = obj["Key"]
        _copy_object_to_satellite(key, artifact_bucket, region, credentials)
        copied += 1
    return copied


# ---------------------------------------------------------------------------
# Per-satellite sync orchestrator
# ---------------------------------------------------------------------------


@tracer.capture_method
def sync_artifacts_to_satellite(
    satellite: dict[str, Any],
    repo: SatelliteRepository,
) -> dict[str, Any]:
    """Sync connector artifacts and node packages to a single satellite.

    Steps:
      1. Copy all objects under ``connectors/`` and ``nodes/`` prefixes.
      2. Update ``SatelliteRecord.artifactSyncStatus`` to ``current``.

    On failure, sets ``artifactSyncStatus`` to ``failed`` and emits
    ``SatelliteArtifactSyncFailed``.

    Returns a summary dict.
    """
    satellite_id = satellite.get("satellite_id", "")
    tenant_id = satellite.get("tenant_id", "")
    region = satellite.get("region", "")
    account_id = satellite.get("account_id", "")
    artifact_bucket = satellite.get("artifact_bucket", "")
    provisioning_role_arn = satellite.get("provisioning_role_arn")
    external_id = satellite.get("external_id")

    try:
        credentials = _get_credentials(provisioning_role_arn, external_id, satellite_id)

        total_copied = 0
        for prefix in ARTIFACT_PREFIXES:
            copied = _sync_prefix_to_satellite(prefix, artifact_bucket, region, credentials)
            total_copied += copied
            logger.info(
                "Synced prefix to satellite",
                extra={
                    "satellite_id": satellite_id,
                    "prefix": prefix,
                    "objects_copied": copied,
                },
            )

        # Update artifactSyncStatus to current
        repo.update_satellite(
            tenant_id,
            region,
            account_id,
            {"artifact_sync_status": SyncStatus.CURRENT.value},
        )

        logger.info(
            "Artifact sync succeeded for satellite",
            extra={"satellite_id": satellite_id, "total_copied": total_copied},
        )

        return {
            "satellite_id": satellite_id,
            "status": "success",
            "objects_copied": total_copied,
        }

    except Exception as exc:
        error_msg = str(exc)
        logger.exception(
            "Artifact sync failed for satellite",
            extra={"satellite_id": satellite_id, "error": error_msg},
        )

        # Set artifactSyncStatus to failed
        try:
            repo.update_satellite(
                tenant_id,
                region,
                account_id,
                {"artifact_sync_status": SyncStatus.FAILED.value},
            )
        except Exception:
            logger.exception("Failed to update artifactSyncStatus to failed")

        # Emit SatelliteArtifactSyncFailed event
        publish_event(
            SatelliteArtifactSyncFailed(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
                error=error_msg,
            )
        )

        return {
            "satellite_id": satellite_id,
            "status": "failed",
            "error": error_msg,
        }


# ===========================================================================
# Lambda Handler
# ===========================================================================


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Sync connector artifacts and node packages to active satellites.

    Expected event shapes:

    1. Direct / Step Functions invocation (single satellite):
    {
        "satelliteId": "sat-abc123",
        "tenantId": "t-456"
    }

    2. Broadcast (all active satellites):
    {
        "syncType": "artifacts",
        "tenantId": "system"
    }

    Failures are isolated per-satellite — a failure in one satellite
    does not block others.
    """
    satellite_id = event.get("satelliteId")
    tenant_id = event.get("tenantId", "system")

    repo = _get_repository()

    # Determine target satellites
    active_satellites: list[dict[str, Any]] = []

    if satellite_id and tenant_id and tenant_id != "system":
        # Single satellite sync
        sat = repo.get_satellite_by_id(tenant_id, satellite_id)
        if sat and sat.get("status") == SatelliteStatus.ACTIVE.value:
            active_satellites = [sat]
        else:
            logger.warning(
                "Satellite not found or not active",
                extra={"satellite_id": satellite_id, "tenant_id": tenant_id},
            )
    elif tenant_id and tenant_id != "system":
        active_satellites = repo.query_by_status(tenant_id, SatelliteStatus.ACTIVE.value)
    else:
        # System-level — scan all active satellites
        active_satellites = _scan_all_active_satellites(repo)

    if not active_satellites:
        logger.info("No active satellites found, nothing to sync")
        return {"status": "ok", "synced": 0, "failed": 0}

    # Sync to each satellite independently
    results: list[dict[str, Any]] = []
    for satellite in active_satellites:
        result = sync_artifacts_to_satellite(satellite, repo)
        results.append(result)

    synced = sum(1 for r in results if r["status"] == "success")
    failed = sum(1 for r in results if r["status"] == "failed")

    metrics.add_metric(name="SatelliteArtifactSyncSuccess", unit=MetricUnit.Count, value=synced)
    metrics.add_metric(name="SatelliteArtifactSyncFailed", unit=MetricUnit.Count, value=failed)

    logger.info(
        "Artifact sync complete",
        extra={"synced": synced, "failed": failed},
    )

    return {
        "status": "ok" if failed == 0 else "partial_failure",
        "synced": synced,
        "failed": failed,
        "results": results,
    }


def _scan_all_active_satellites(repo: SatelliteRepository) -> list[dict[str, Any]]:
    """Scan the config table for all active satellite records.

    Uses a DynamoDB scan filtered by entity_type=SATELLITE and status=active:
    ``SatelliteRepository`` writes the snake_case ``entity_type`` column, so a
    filter on ``entityType`` matched no record and no satellite was ever synced.
    Acceptable because the number of satellites is small (tens, not thousands).
    """
    try:
        table = repo._table  # noqa: SLF001
        from boto3.dynamodb.conditions import Attr

        response = table.scan(
            FilterExpression=Attr("entity_type").eq("SATELLITE")
            & Attr("status").eq(SatelliteStatus.ACTIVE.value),
        )
        items = response.get("Items", [])

        while response.get("LastEvaluatedKey"):
            response = table.scan(
                FilterExpression=Attr("entity_type").eq("SATELLITE")
                & Attr("status").eq(SatelliteStatus.ACTIVE.value),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))

        return items
    except Exception:
        # Fail CLOSED: an empty list is indistinguishable from "no
        # satellites", and the caller would report {status: ok, synced: 0} so the
        # scheduler never retries. Raise so the invocation fails and retry / DLQ
        # engage; every satellite would otherwise silently miss these artifacts.
        logger.exception("Failed to scan for active satellites; failing the sync run")
        metrics.add_metric(name="SatelliteInventoryReadFailed", unit=MetricUnit.Count, value=1)
        raise
