"""Satellite Layer Sync Worker.

Triggered by CodeBuild's ``Build State Change`` event on the default bus when a
satellite-synced layer build succeeds (the build has just written
``layers/<name>/latest.zip`` to the primary artifact bucket). It can also be
invoked directly with ``{"layerName": ..., "s3Key": ...}``. For each active
satellite, the worker:

  1. Copies the new layer ZIP from the primary artifact bucket to the
     satellite's artifact bucket.
  2. Publishes the ZIP as a Lambda layer in the satellite region.
  3. Updates all connector and pipeline Lambdas in that satellite to
     reference the new layer version.
  4. Sets ``SatelliteRecord.layerSyncStatus`` to ``current`` on success
     or ``failed`` on error.
  5. Emits ``SatelliteLayerSyncFailed`` on failure.

"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import SatelliteLayerSyncFailed
from domain.satellite_models import SatelliteStatus, SyncStatus
from infra.satellite_repository import SatelliteRepository

from shared_utilities import background_middleware
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

CONFIG_TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
PRIMARY_ARTIFACT_BUCKET = os.environ.get("PRIMARY_ARTIFACT_BUCKET", "")

# Lambda name prefix used to identify connector/pipeline Lambdas in a satellite
SATELLITE_LAMBDA_PREFIX = os.environ.get("SATELLITE_LAMBDA_PREFIX", "")

#: JSON object, CodeBuild project name → layer name, for the layer builds whose
#: success triggers a sync (set by the SatelliteSupport construct).
LAYER_BUILD_PROJECTS_ENV = "SATELLITE_LAYER_BUILD_PROJECTS"


def _latest_s3_key(layer_name: str) -> str:
    """Primary artifact-bucket key the layer build copies its newest ZIP to."""
    return f"layers/{layer_name}/latest.zip"


def _codebuild_layer(event: dict[str, Any]) -> str | None:
    """The layer a CodeBuild state-change event built, or None if not a synced one."""
    project = (event.get("detail") or {}).get("project-name", "")
    projects = json.loads(os.environ.get(LAYER_BUILD_PROJECTS_ENV) or "{}")
    return projects.get(project)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _satellite_name(purpose: str, account_id: str, region: str) -> str:
    """Build a satellite resource name following the project convention."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{purpose}-{account_id}-{region}"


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
        "RoleSessionName": f"ml-layer-sync-{satellite_id}",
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
def _copy_layer_to_satellite(
    layer_name: str,
    s3_key: str,
    artifact_bucket: str,
    region: str,
    credentials: dict[str, str] | None,
) -> bytes:
    """Copy a layer ZIP from the primary artifact bucket to a satellite bucket.

    Returns the layer ZIP bytes (needed for publishing).
    """
    primary_s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    sat_s3 = _boto_client("s3", region, credentials)

    response = primary_s3.get_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=s3_key)
    layer_zip = response["Body"].read()

    sat_s3.put_object(Bucket=artifact_bucket, Key=s3_key, Body=layer_zip)
    logger.info(
        "Copied layer ZIP to satellite",
        extra={"layer": layer_name, "bucket": artifact_bucket, "key": s3_key},
    )
    return layer_zip


@tracer.capture_method
def _publish_layer_version(
    layer_name: str,
    s3_key: str,
    artifact_bucket: str,
    account_id: str,
    region: str,
    credentials: dict[str, str] | None,
) -> str:
    """Publish a new Lambda layer version in the satellite region.

    Returns the new layer version ARN.
    """
    sat_lambda = _boto_client("lambda", region, credentials)
    layer_fn_name = _satellite_name(layer_name, account_id, region)

    resp = sat_lambda.publish_layer_version(
        LayerName=layer_fn_name,
        Content={"S3Bucket": artifact_bucket, "S3Key": s3_key},
        CompatibleRuntimes=["python3.13"],
        Description=f"Media Lake {layer_name} layer (satellite sync)",
    )
    layer_version_arn = resp["LayerVersionArn"]
    logger.info(
        "Published layer version in satellite",
        extra={"layer": layer_name, "arn": layer_version_arn},
    )
    return layer_version_arn


@tracer.capture_method
def _list_satellite_lambdas(
    account_id: str,  # noqa: ARG001
    region: str,
    credentials: dict[str, str] | None,
) -> list[dict[str, Any]]:
    """List all connector/pipeline Lambda functions in a satellite region.

    Identifies satellite Lambdas by the resource prefix naming convention.
    Returns a list of dicts with 'FunctionName' and 'Layers'.
    """
    sat_lambda = _boto_client("lambda", region, credentials)
    prefix = SATELLITE_LAMBDA_PREFIX or f"{RESOURCE_PREFIX}-{ENVIRONMENT}-"
    functions: list[dict[str, Any]] = []

    paginator = sat_lambda.get_paginator("list_functions")
    for page in paginator.paginate():
        for fn in page.get("Functions", []):
            fn_name = fn["FunctionName"]
            if fn_name.startswith(prefix) and fn.get("Layers"):
                functions.append(
                    {
                        "FunctionName": fn_name,
                        "Layers": fn["Layers"],
                    }
                )

    return functions


@tracer.capture_method
def _update_lambda_layers(
    layer_name: str,
    new_layer_version_arn: str,
    account_id: str,
    region: str,
    credentials: dict[str, str] | None,
) -> int:
    """Update all satellite Lambdas that reference the given layer to use the new version.

    Matches layer ARNs by the satellite layer naming convention. Returns the
    number of Lambdas updated.
    """
    sat_lambda = _boto_client("lambda", region, credentials)
    layer_fn_name = _satellite_name(layer_name, account_id, region)
    functions = _list_satellite_lambdas(account_id, region, credentials)
    updated_count = 0

    for fn in functions:
        fn_name = fn["FunctionName"]
        current_layers = fn["Layers"]

        # Check if this function uses the layer we're updating
        new_layers: list[str] = []
        layer_found = False
        for layer_info in current_layers:
            layer_arn = layer_info["Arn"]
            # Match by layer name prefix (ARN without version suffix)
            # e.g. arn:aws:lambda:region:account:layer:<prefix>-<env>-shared-utilities-...:N
            if f":layer:{layer_fn_name}:" in layer_arn or layer_arn.rsplit(":", 1)[0].endswith(
                f":layer:{layer_fn_name}"
            ):
                new_layers.append(new_layer_version_arn)
                layer_found = True
            else:
                new_layers.append(layer_arn)

        if not layer_found:
            continue

        try:
            sat_lambda.update_function_configuration(
                FunctionName=fn_name,
                Layers=new_layers,
            )
            updated_count += 1
            logger.info(
                "Updated Lambda layer reference",
                extra={
                    "function": fn_name,
                    "layer": layer_name,
                    "new_arn": new_layer_version_arn,
                },
            )
        except ClientError:
            logger.exception(
                "Failed to update Lambda layer reference",
                extra={"function": fn_name, "layer": layer_name},
            )
            raise

    return updated_count


# ---------------------------------------------------------------------------
# Per-satellite sync orchestrator
# ---------------------------------------------------------------------------


@tracer.capture_method
def sync_layer_to_satellite(
    satellite: dict[str, Any],
    layer_name: str,
    s3_key: str,
    repo: SatelliteRepository,
) -> dict[str, Any]:
    """Sync a single layer to a single satellite.

    Steps:
      1. Copy layer ZIP to satellite artifact bucket
      2. Publish as Lambda layer in satellite region
      3. Update connector/pipeline Lambdas to reference new version
      4. Update SatelliteRecord.layerSyncStatus to 'current'

    On failure, sets layerSyncStatus to 'failed' and emits
    SatelliteLayerSyncFailed event.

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
        # Acquire credentials for cross-account satellites
        credentials = _get_credentials(provisioning_role_arn, external_id, satellite_id)

        # Copy layer ZIP
        _copy_layer_to_satellite(layer_name, s3_key, artifact_bucket, region, credentials)

        # Publish layer version
        new_layer_arn = _publish_layer_version(
            layer_name, s3_key, artifact_bucket, account_id, region, credentials
        )

        # Update Lambdas referencing this layer
        updated_count = _update_lambda_layers(
            layer_name, new_layer_arn, account_id, region, credentials
        )

        # Update sync status to current and store new layer ARN
        existing_layers = satellite.get("layers", {})
        existing_layers[layer_name] = new_layer_arn
        repo.update_satellite(
            tenant_id,
            region,
            account_id,
            {
                "layer_sync_status": SyncStatus.CURRENT.value,
                "layers": existing_layers,
            },
        )

        logger.info(
            "Layer sync succeeded for satellite",
            extra={
                "satellite_id": satellite_id,
                "layer": layer_name,
                "new_arn": new_layer_arn,
                "lambdas_updated": updated_count,
            },
        )

        return {
            "satellite_id": satellite_id,
            "status": "success",
            "layer_arn": new_layer_arn,
            "lambdas_updated": updated_count,
        }

    except Exception as exc:
        error_msg = str(exc)
        logger.exception(
            "Layer sync failed for satellite",
            extra={
                "satellite_id": satellite_id,
                "layer": layer_name,
                "error": error_msg,
            },
        )

        # Set layerSyncStatus to failed
        try:
            repo.update_satellite(
                tenant_id,
                region,
                account_id,
                {"layer_sync_status": SyncStatus.FAILED.value},
            )
        except Exception:
            logger.exception("Failed to update layerSyncStatus to failed")

        # Emit SatelliteLayerSyncFailed event
        publish_event(
            SatelliteLayerSyncFailed(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
                layer_name=layer_name,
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
    """Sync a newly built layer to every active satellite.

    Accepted event shapes:

    - CodeBuild ``Build State Change`` (``source: aws.codebuild``) for a
      project in ``SATELLITE_LAYER_BUILD_PROJECTS``. The layer name comes from
      that map, the key is ``layers/<name>/latest.zip`` and every tenant's
      satellites are synced. Other projects are ignored.
    - Direct invoke: ``{"layerName": "shared-utilities", "s3Key": "...",
      "tenant_id": "..."}``, optionally wrapped in ``detail``. A missing
      ``s3Key`` defaults to the ``latest.zip`` key.

    The worker iterates over all active satellites, syncing the new layer
    to each one. Failures are isolated per-satellite — a failure in one
    satellite does not block others.
    """
    if event.get("source") == "aws.codebuild":
        layer_name = _codebuild_layer(event)
        if not layer_name:
            logger.info(
                "CodeBuild event for a layer satellites do not use, ignoring",
                extra={"project": (event.get("detail") or {}).get("project-name")},
            )
            return {"status": "ignored"}
        detail: dict[str, Any] = {"tenant_id": "system"}
        s3_key = _latest_s3_key(layer_name)
    else:
        detail = event.get("detail", event)
        layer_name = detail.get("layerName", "")
        s3_key = detail.get("s3Key", "")

    if not layer_name:
        logger.error("Missing layerName in event detail")
        return {"status": "error", "reason": "Missing layerName"}

    if not s3_key:
        # Fall back to convention-based key
        s3_key = _latest_s3_key(layer_name)
        logger.info("No s3Key in event, using default", extra={"s3_key": s3_key})

    logger.info(
        "Starting layer sync across satellites",
        extra={"layer": layer_name, "s3_key": s3_key},
    )

    repo = _get_repository()

    # Collect all active satellites across all tenants.
    # For a system-level layer build, we need to iterate all tenants.
    # The event may carry a tenant_id; if "system", we scan all. Snake_case
    # only — all publishers emit ``tenant_id``.
    tenant_id = detail.get("tenant_id", "system")

    active_satellites: list[dict[str, Any]] = []
    if tenant_id and tenant_id != "system":
        active_satellites = repo.query_by_status(tenant_id, SatelliteStatus.ACTIVE.value)
    else:
        # System-level build — scan for all active satellites.
        # In practice, the repository would need a GSI or scan.
        # For now, we rely on the event carrying a tenantId list or
        # use a scan filtered by status + entityType.
        active_satellites = _scan_all_active_satellites(repo)

    if not active_satellites:
        logger.info("No active satellites found, nothing to sync")
        return {"status": "ok", "synced": 0, "failed": 0}

    # Sync to each satellite independently
    results: list[dict[str, Any]] = []
    for satellite in active_satellites:
        result = sync_layer_to_satellite(satellite, layer_name, s3_key, repo)
        results.append(result)

    synced = sum(1 for r in results if r["status"] == "success")
    failed = sum(1 for r in results if r["status"] == "failed")

    metrics.add_metric(name="SatelliteLayerSyncSuccess", unit=MetricUnit.Count, value=synced)
    metrics.add_metric(name="SatelliteLayerSyncFailed", unit=MetricUnit.Count, value=failed)

    logger.info(
        "Layer sync complete",
        extra={"layer": layer_name, "synced": synced, "failed": failed},
    )

    return {
        "status": "ok" if failed == 0 else "partial_failure",
        "layer": layer_name,
        "synced": synced,
        "failed": failed,
        "results": results,
    }


def _scan_all_active_satellites(repo: SatelliteRepository) -> list[dict[str, Any]]:
    """Scan the config table for all active satellite records.

    Uses a DynamoDB scan filtered by entity_type=SATELLITE and status=active.
    This is acceptable because the number of satellites is small (tens, not
    thousands).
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
        # engage; every satellite would otherwise silently miss this layer.
        logger.exception("Failed to scan for active satellites; failing the sync run")
        metrics.add_metric(name="SatelliteInventoryReadFailed", unit=MetricUnit.Count, value=1)
        raise
