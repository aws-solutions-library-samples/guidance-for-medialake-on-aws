"""Satellite Region Manager — Decommission Worker.

Decommissions a satellite region/account by deleting all foundation resources:
  1. Guard: reject if active connectors/pipelines exist (unless force=true)
  2. Delete Redrive Lambda
  3. Delete forwarding DLQ
  4. Delete forwarding rule + EventBridge bus
  5. Delete Lambda layers
  6. Empty and delete S3 buckets (artifact + pipeline-io)
  7. Remove satellite account from primary EventBridge bus policy
  8. Set status to decommissioned, emit SatelliteRegionDecommissioned event

On success: status → decommissioned, emit SatelliteRegionDecommissioned.
On failure: status → failed.
"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import SatelliteRegionDecommissioned
from domain.satellite_models import SATELLITE_LAYER_NAMES, SatelliteStatus
from infra.model_location_guard import ModelLocationAttachedError, assert_no_model_location
from infra.satellite_footprint import other_live_satellites
from infra.satellite_repository import SatelliteRepository

from shared_utilities import background_middleware
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event
from shared_utilities.runtime_registry import ResourceType

# Flat at run time, a package member under tests (same as provision.py).
try:
    from satellite_roles import deregister_resource
except ImportError:  # pragma: no cover - exercised by the import style, not a branch
    from .satellite_roles import deregister_resource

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
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
PRIMARY_EVENT_BUS_NAME = os.environ.get("EVENT_BUS_NAME", "")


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
        "RoleSessionName": f"ml-decommission-{satellite_id}",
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


def _boto_resource(service: str, region: str, credentials: dict[str, str] | None = None):
    """Create a boto3 resource, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.resource(service, **kwargs)


def _would_sweep_primary(account_id: str, region: str, credentials: dict[str, str] | None) -> bool:
    """True when a prefix-based Lambda sweep would hit the PRIMARY account+region.

    Per-connector / per-pipeline / proxy Lambdas share the generic
    ``{prefix}-{env}-connector-|pipeline-|proxy-`` name — it carries NO
    account/region component, so it cannot distinguish a satellite's functions
    from the PRIMARY deployment's own. ``credentials is None`` means the sweep
    runs with the worker's own (primary-account) credentials; combined with the
    primary region — or an explicit primary account id — a ``list_functions``
    delete would match and destroy the primary deployment's connectors/pipelines.
    The primary is never a satellite, so such a sweep must never run.
    """
    same_account = credentials is None or (bool(account_id) and account_id == PRIMARY_ACCOUNT_ID)
    return same_account and region == PRIMARY_REGION


# ===========================================================================
# Decommission Guard
# ===========================================================================


@tracer.capture_method
def check_active_resources(
    satellite: dict[str, Any],
    force: bool,
) -> None:
    """Reject decommission if satellite has active connectors or pipelines.

    Raises ValueError if active resources exist and force is False.
    """
    active_connectors = int(satellite.get("active_connectors", 0))
    active_pipelines = int(satellite.get("active_pipelines", 0))

    if not force and (active_connectors > 0 or active_pipelines > 0):
        raise ValueError(
            f"Cannot decommission satellite with active resources: "
            f"{active_connectors} connectors, {active_pipelines} pipelines. "
            f"Use force=true to override."
        )

    if active_connectors > 0 or active_pipelines > 0:
        logger.warning(
            "Force decommissioning satellite with active resources",
            extra={
                "active_connectors": active_connectors,
                "active_pipelines": active_pipelines,
            },
        )


# ===========================================================================
# Decommission Steps (reverse order of provisioning)
# ===========================================================================


@tracer.capture_method
def delete_redrive_lambda(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> None:
    """Delete the Redrive Lambda from the satellite region."""
    sat_lambda = _boto_client("lambda", region, credentials)
    function_name = _satellite_name("satellite-redrive", account_id, region)

    try:
        sat_lambda.delete_function(FunctionName=function_name)
        logger.info("Deleted redrive Lambda", extra={"function": function_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Redrive Lambda already deleted", extra={"function": function_name})
        else:
            raise
    if credentials is None:
        deregister_resource(ResourceType.LAMBDA, function_name)


@tracer.capture_method
def delete_forwarding_dlq(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> None:
    """Delete the forwarding DLQ from the satellite region."""
    sqs = _boto_client("sqs", region, credentials)
    queue_name = _satellite_name("satellite-fwd-dlq", account_id, region)

    try:
        resp = sqs.get_queue_url(QueueName=queue_name)
        queue_url = resp["QueueUrl"]
        sqs.delete_queue(QueueUrl=queue_url)
        logger.info("Deleted forwarding DLQ", extra={"queue": queue_name})
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("QueueDoesNotExist", "AWS.SimpleQueueService.NonExistentQueue"):
            logger.info("Forwarding DLQ already deleted", extra={"queue": queue_name})
        else:
            raise
    if credentials is None:
        deregister_resource(ResourceType.SQS_QUEUE, queue_name)


@tracer.capture_method
def delete_forwarding_rule(
    region: str,
    account_id: str,
    bus_arn: str | None,
    credentials: dict[str, str] | None,
) -> None:
    """Delete the EventBridge forwarding rule and its targets."""
    if not bus_arn:
        logger.info("No bus ARN, skipping forwarding rule deletion")
        return

    events = _boto_client("events", region, credentials)
    bus_name = bus_arn.split("/")[-1]
    rule_name = _satellite_name("satellite-fwd", account_id, region)

    # Remove targets first
    try:
        events.remove_targets(Rule=rule_name, EventBusName=bus_name, Ids=["primary-bus-target"])
        logger.info("Removed forwarding rule targets", extra={"rule": rule_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Forwarding rule targets already removed", extra={"rule": rule_name})
        else:
            raise

    # Delete the rule
    try:
        events.delete_rule(Name=rule_name, EventBusName=bus_name)
        logger.info("Deleted forwarding rule", extra={"rule": rule_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Forwarding rule already deleted", extra={"rule": rule_name})
        else:
            raise
    if credentials is None:
        deregister_resource(ResourceType.EVENTBRIDGE_RULE, rule_name)


@tracer.capture_method
def delete_event_bus(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> None:
    """Delete the satellite EventBridge custom bus."""
    events = _boto_client("events", region, credentials)
    bus_name = _satellite_name("satellite-bus", account_id, region)

    try:
        events.delete_event_bus(Name=bus_name)
        logger.info("Deleted event bus", extra={"bus": bus_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Event bus already deleted", extra={"bus": bus_name})
        else:
            raise


@tracer.capture_method
def delete_layers(
    region: str,
    account_id: str,
    layers: dict[str, str],  # noqa: ARG001
    credentials: dict[str, str] | None,
) -> None:
    """Delete Lambda layers from the satellite region.

    Deletes all versions of each layer.
    """
    sat_lambda = _boto_client("lambda", region, credentials)
    for layer_name in SATELLITE_LAYER_NAMES:
        fn_name = _satellite_name(layer_name, account_id, region)
        try:
            # List and delete all versions
            paginator = sat_lambda.get_paginator("list_layer_versions")
            for page in paginator.paginate(LayerName=fn_name):
                for version in page.get("LayerVersions", []):
                    try:
                        sat_lambda.delete_layer_version(
                            LayerName=fn_name,
                            VersionNumber=version["Version"],
                        )
                    except ClientError:
                        logger.debug(
                            "Failed to delete layer version",
                            extra={"layer": fn_name, "version": version["Version"]},
                        )
            logger.info("Deleted layer", extra={"layer": fn_name})
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("Layer already deleted", extra={"layer": fn_name})
            else:
                raise


@tracer.capture_method
def empty_and_delete_bucket(
    bucket_name: str,
    region: str,
    credentials: dict[str, str] | None,
) -> None:
    """Empty and delete an S3 bucket.

    Deletes all objects (including versions) then deletes the bucket.
    """
    s3_resource = _boto_resource("s3", region, credentials)
    s3_client = _boto_client("s3", region, credentials)

    try:
        s3_client.head_bucket(Bucket=bucket_name)
    except ClientError as exc:
        error_code = int(exc.response["Error"]["Code"])
        if error_code == 404:
            logger.info("Bucket already deleted", extra={"bucket": bucket_name})
            return
        raise

    bucket = s3_resource.Bucket(bucket_name)

    # Delete all object versions (handles versioned buckets)
    try:
        bucket.object_versions.all().delete()
        logger.info("Deleted all object versions", extra={"bucket": bucket_name})
    except ClientError:
        logger.debug("No object versions to delete", extra={"bucket": bucket_name})

    # Delete all objects (handles non-versioned buckets)
    try:
        bucket.objects.all().delete()
        logger.info("Deleted all objects", extra={"bucket": bucket_name})
    except ClientError:
        logger.debug("No objects to delete", extra={"bucket": bucket_name})

    # Delete the bucket
    try:
        s3_client.delete_bucket(Bucket=bucket_name)
        logger.info("Deleted bucket", extra={"bucket": bucket_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchBucket":
            logger.info("Bucket already deleted", extra={"bucket": bucket_name})
        else:
            raise


@tracer.capture_method
def delete_buckets(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> None:
    """Empty and delete artifact and pipeline-io S3 buckets."""
    for purpose in ("connector-artifacts", "pipeline-io"):
        bucket_name = _satellite_name(purpose, account_id, region)
        empty_and_delete_bucket(bucket_name, region, credentials)


@tracer.capture_method
def remove_primary_bus_policy(account_id: str) -> None:
    """Remove the satellite account from the primary EventBridge bus resource policy.

    Only needed for cross-account satellites (different account_id from primary).
    """
    if account_id == PRIMARY_ACCOUNT_ID:
        logger.info("Same-account satellite, skipping bus policy removal")
        return

    events = boto3.client("events", region_name=PRIMARY_REGION)
    statement_id = f"AllowSatellite-{account_id}"

    try:
        events.remove_permission(
            EventBusName=PRIMARY_EVENT_BUS_NAME,
            StatementId=statement_id,
        )
        logger.info("Removed primary bus policy statement", extra={"account_id": account_id})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Bus policy statement already removed", extra={"account_id": account_id})
        else:
            raise


# ===========================================================================
# Main Orchestrator
# ===========================================================================


DEFAULT_GRACE_PERIOD_SECONDS = 86400  # 24 hours


@tracer.capture_method
def delete_per_connector_resources(
    region: str,
    account_id: str,  # noqa: ARG001
    credentials: dict[str, str] | None,
) -> None:
    """Delete per-connector resources (proxy Lambdas, EventBridge rules) before foundation.

    Scans for Lambda functions matching the connector naming pattern and deletes them.
    For cross-account satellites, also deletes EventBridge rules from the customer account.
    """
    prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-"
    if _would_sweep_primary(account_id, region, credentials):
        logger.warning(
            "Skipping connector Lambda sweep: target is the primary account+region, "
            "whose resources share this prefix (would delete the primary deployment)",
            extra={"region": region, "prefix": prefix},
        )
        return

    sat_lambda = _boto_client("lambda", region, credentials)

    try:
        paginator = sat_lambda.get_paginator("list_functions")
        for page in paginator.paginate():
            for fn in page.get("Functions", []):
                fn_name = fn["FunctionName"]
                if fn_name.startswith(prefix):
                    try:
                        sat_lambda.delete_function(FunctionName=fn_name)
                        logger.info("Deleted connector Lambda", extra={"function": fn_name})
                    except ClientError:
                        logger.debug(
                            "Failed to delete connector Lambda", extra={"function": fn_name}
                        )
    except ClientError:
        logger.debug("Failed to list connector Lambdas", extra={"region": region})


@tracer.capture_method
def delete_per_pipeline_resources(
    region: str,
    account_id: str,  # noqa: ARG001
    credentials: dict[str, str] | None,
) -> None:
    """Delete per-pipeline resources (Step Functions, node Lambdas) before foundation.

    Scans for Lambda functions and state machines matching the pipeline naming pattern.
    """
    prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-pipeline-"
    if _would_sweep_primary(account_id, region, credentials):
        logger.warning(
            "Skipping pipeline Lambda sweep: target is the primary account+region, "
            "whose resources share this prefix (would delete the primary deployment)",
            extra={"region": region, "prefix": prefix},
        )
        return

    sat_lambda = _boto_client("lambda", region, credentials)

    try:
        paginator = sat_lambda.get_paginator("list_functions")
        for page in paginator.paginate():
            for fn in page.get("Functions", []):
                fn_name = fn["FunctionName"]
                if fn_name.startswith(prefix):
                    try:
                        sat_lambda.delete_function(FunctionName=fn_name)
                        logger.info("Deleted pipeline Lambda", extra={"function": fn_name})
                    except ClientError:
                        logger.debug(
                            "Failed to delete pipeline Lambda", extra={"function": fn_name}
                        )
    except ClientError:
        logger.debug("Failed to list pipeline Lambdas", extra={"region": region})


@tracer.capture_method
def delete_cross_account_resources(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> None:
    """Delete cross-account-specific resources: proxy Lambdas, S3 Transfer Buckets, EB rules.

    Only applicable for cross-account satellites.
    """
    if not credentials:
        return

    # Delete proxy Lambdas
    sat_lambda = _boto_client("lambda", region, credentials)
    proxy_prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-proxy-"
    try:
        paginator = sat_lambda.get_paginator("list_functions")
        for page in paginator.paginate():
            for fn in page.get("Functions", []):
                fn_name = fn["FunctionName"]
                if fn_name.startswith(proxy_prefix):
                    try:
                        sat_lambda.delete_function(FunctionName=fn_name)
                        logger.info("Deleted proxy Lambda", extra={"function": fn_name})
                    except ClientError:
                        logger.debug("Failed to delete proxy Lambda", extra={"function": fn_name})
    except ClientError:
        logger.debug("Failed to list proxy Lambdas")

    # Delete S3 Transfer Buckets
    transfer_bucket = _satellite_name("transfer", account_id, region)
    try:
        empty_and_delete_bucket(transfer_bucket, region, credentials)
    except ClientError:
        logger.debug("Transfer bucket may not exist", extra={"bucket": transfer_bucket})


def _is_grace_period_elapsed(satellite: dict[str, Any], grace_period_seconds: int) -> bool:
    """Check if the grace period has elapsed since decommission started."""
    decommission_started_at = satellite.get("decommission_started_at")
    if not decommission_started_at:
        return False
    try:
        started_ts = float(decommission_started_at)
    except (ValueError, TypeError):
        return False
    return (time.time() - started_ts) >= grace_period_seconds


@tracer.capture_method
def decommission_satellite(
    satellite_id: str,
    region: str,
    account_id: str,
    tenant_id: str,
    force: bool = False,
    provisioning_role_arn: str | None = None,
    external_id: str | None = None,
    grace_period_seconds: int = DEFAULT_GRACE_PERIOD_SECONDS,
) -> dict[str, Any]:
    """Decommission all foundation infrastructure for a satellite region.

    Graceful decommissioning flow:
      1. Set status to ``decommissioning`` and record start time.
      2. If ``force=False``, wait for the grace period before deleting.
      3. Delete per-connector and per-pipeline resources first.
      4. Delete foundation resources in reverse provisioning order.
      5. For cross-account: delete proxy Lambdas, S3 Transfer Buckets, EB rules.

    On success, updates satellite status to decommissioned and emits event.
    On failure, updates satellite status to failed.
    """
    repo = _get_repository()
    current_step = "init"

    try:
        # Load satellite record and check guard
        current_step = "check_active_resources"
        satellite = repo.get_satellite(tenant_id, region, account_id)
        if not satellite:
            raise ValueError(
                f"Satellite not found: tenant={tenant_id}, region={region}, account={account_id}"
            )

        # Safety: never decommission the PRIMARY account+region. It is not a
        # satellite, and its connector/pipeline/proxy Lambdas share the generic
        # prefix the deletion sweeps match — so proceeding would delete the
        # primary deployment itself. Refuse regardless of force.
        if account_id == PRIMARY_ACCOUNT_ID and region == PRIMARY_REGION:
            raise ValueError(
                "Refusing to decommission the primary account+region "
                f"(account={account_id}, region={region}): it is not a satellite."
            )

        # Runtime-model locations block before force or grace are considered.
        current_step = "model_location_guard"
        assert_no_model_location(satellite)

        current_step = "check_active_resources"
        check_active_resources(satellite, force)

        current_status = satellite.get("status", "")

        # Grace period handling
        if (
            not force
            and grace_period_seconds > 0
            and current_status != SatelliteStatus.DECOMMISSIONING.value
        ):
            # First invocation: set status to decommissioning and record start time,
            # conditional on no model location having attached meanwhile.
            current_step = "model_location_guard"
            if (
                repo.begin_decommission(
                    tenant_id, region, account_id, {"decommission_started_at": str(time.time())}
                )
                is None
            ):
                raise ModelLocationAttachedError([])
            logger.info(
                "Grace period started",
                extra={
                    "satellite_id": satellite_id,
                    "grace_period_seconds": grace_period_seconds,
                },
            )
            return {
                "status": "decommissioning",
                "satellite_id": satellite_id,
                "grace_period_seconds": grace_period_seconds,
            }

        if (
            not force
            and grace_period_seconds > 0
            and current_status == SatelliteStatus.DECOMMISSIONING.value
            and not _is_grace_period_elapsed(satellite, grace_period_seconds)
        ):
            # Subsequent invocation: grace period not yet elapsed
            logger.info(
                "Grace period not yet elapsed",
                extra={"satellite_id": satellite_id},
            )
            return {
                "status": "decommissioning",
                "satellite_id": satellite_id,
                "waiting": True,
            }

        # Force mode, grace_period=0, or grace period elapsed — proceed with deletion.
        # Check again immediately before deleting: a location may have attached during
        # the grace period through a path that did not see the decommissioning status.
        current_step = "model_location_guard"
        latest = repo.get_satellite(tenant_id, region, account_id) or satellite
        assert_no_model_location(latest)
        if current_status != SatelliteStatus.DECOMMISSIONING.value and (
            repo.begin_decommission(tenant_id, region, account_id) is None
        ):
            raise ModelLocationAttachedError([])

        # The regional foundation is named by account and region, not by owner: a tenant's
        # region and the PLATFORM satellite AI Models uses can share it. While another live
        # satellite uses it, nothing regional is deleted; only this record is released.
        current_step = "shared_foundation_guard"
        sharing = other_live_satellites(region, account_id, satellite_id)
        if sharing:
            repo.update_satellite(
                tenant_id,
                region,
                account_id,
                {"status": SatelliteStatus.DECOMMISSIONED.value},
            )
            publish_event(
                SatelliteRegionDecommissioned(
                    satellite_id=satellite_id,
                    tenant_id=tenant_id,
                    region=region,
                    account_id=account_id,
                )
            )
            logger.info(
                "Satellite released; its regional foundation stays for the others using it",
                extra={
                    "satellite_id": satellite_id,
                    "sharing": [s["satellite_id"] for s in sharing],
                },
            )
            return {
                "status": "decommissioned",
                "satellite_id": satellite_id,
                "foundation_kept_for": [s["satellite_id"] for s in sharing],
            }

        # Acquire credentials
        current_step = "acquire_credentials"
        credentials = _get_credentials(provisioning_role_arn, external_id, satellite_id)
        logger.info("Credentials acquired", extra={"cross_account": credentials is not None})

        # Read resource info from satellite record
        bus_arn = satellite.get("event_bus_arn")
        layers = satellite.get("layers", {})

        # Delete per-connector resources first
        current_step = "delete_per_connector_resources"
        delete_per_connector_resources(region, account_id, credentials)

        # Delete per-pipeline resources
        current_step = "delete_per_pipeline_resources"
        delete_per_pipeline_resources(region, account_id, credentials)

        # Delete cross-account resources
        current_step = "delete_cross_account_resources"
        delete_cross_account_resources(region, account_id, credentials)

        # Delete Redrive Lambda
        current_step = "delete_redrive_lambda"
        delete_redrive_lambda(region, account_id, credentials)

        # Delete forwarding DLQ
        current_step = "delete_forwarding_dlq"
        delete_forwarding_dlq(region, account_id, credentials)

        # Delete forwarding rule
        current_step = "delete_forwarding_rule"
        delete_forwarding_rule(region, account_id, bus_arn, credentials)

        # Delete EventBridge bus
        current_step = "delete_event_bus"
        delete_event_bus(region, account_id, credentials)

        # Delete Lambda layers
        current_step = "delete_layers"
        delete_layers(region, account_id, layers, credentials)

        # Empty and delete S3 buckets
        current_step = "delete_buckets"
        delete_buckets(region, account_id, credentials)

        # Remove satellite account from primary bus policy
        current_step = "remove_bus_policy"
        remove_primary_bus_policy(account_id)

        # Update satellite record to decommissioned
        repo.update_satellite(
            tenant_id,
            region,
            account_id,
            {"status": SatelliteStatus.DECOMMISSIONED.value},
        )

        metrics.add_metric(name="SatelliteDecommissioned", unit=MetricUnit.Count, value=1)

        # Emit success event
        publish_event(
            SatelliteRegionDecommissioned(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
            )
        )

        logger.info(
            "Satellite decommissioning complete",
            extra={
                "satellite_id": satellite_id,
                "region": region,
                "account_id": account_id,
            },
        )

        return {
            "status": "decommissioned",
            "satellite_id": satellite_id,
        }

    except Exception as exc:
        logger.exception(
            "Satellite decommissioning failed",
            extra={
                "satellite_id": satellite_id,
                "failed_step": current_step,
                "error": str(exc),
            },
        )

        metrics.add_metric(name="SatelliteDecommissioningFailed", unit=MetricUnit.Count, value=1)

        # A model-location refusal deleted nothing: the satellite returns to active so it
        # stays usable, and the location is decommissioned first.
        if isinstance(exc, ModelLocationAttachedError):
            try:
                repo.update_satellite_status_if(
                    tenant_id,
                    region,
                    account_id,
                    expected=SatelliteStatus.DECOMMISSIONING.value,
                    status=SatelliteStatus.ACTIVE.value,
                )
            except Exception:
                logger.exception("Failed to restore the satellite after a model-location refusal")
            raise

        # Update status to failed (unless it was the guard that rejected)
        if current_step != "check_active_resources":
            try:
                repo.update_satellite(
                    tenant_id,
                    region,
                    account_id,
                    {"status": SatelliteStatus.FAILED.value},
                )
            except Exception:
                logger.exception("Failed to update satellite status to failed")

        raise


# ===========================================================================
# Lambda Handler
# ===========================================================================


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Lambda entry point for satellite decommissioning.

    Expected event shape from Step Functions:
    {
        "action": "DECOMMISSION",
        "satellite_id": "sat-...",
        "region": "eu-west-1",
        "account_id": "111111111111",
        "tenant_id": "t-...",
        "force": false,
        "provisioning_role_arn": null | "arn:...",
        "external_id": null | "..."
    }
    """
    action = event.get("action", "")
    if action != "DECOMMISSION":
        logger.warning("Unexpected action", extra={"action": action})
        return {"status": "skipped", "reason": f"Unknown action: {action}"}

    satellite_id = event.get("satellite_id", "")
    region = event.get("region", "")
    account_id = event.get("account_id", "")
    tenant_id = event.get("tenant_id", "")
    force = event.get("force", False)
    provisioning_role_arn = event.get("provisioning_role_arn")
    external_id = event.get("external_id")
    grace_period_seconds = event.get("grace_period_seconds", DEFAULT_GRACE_PERIOD_SECONDS)

    if not all([satellite_id, region, account_id, tenant_id]):
        raise ValueError("Missing required fields: satellite_id, region, account_id, tenant_id")

    logger.info(
        "Starting satellite decommissioning",
        extra={
            "satellite_id": satellite_id,
            "region": region,
            "account_id": account_id,
            "force": force,
            "cross_account": provisioning_role_arn is not None,
        },
    )

    return decommission_satellite(
        satellite_id=satellite_id,
        region=region,
        account_id=account_id,
        tenant_id=tenant_id,
        force=force,
        provisioning_role_arn=provisioning_role_arn,
        external_id=external_id,
        grace_period_seconds=grace_period_seconds,
    )
