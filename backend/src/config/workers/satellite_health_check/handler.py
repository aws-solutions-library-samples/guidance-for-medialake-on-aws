"""Satellite Health Check Worker.

Scheduled Lambda (invoked by EventBridge Scheduler every 5 minutes).
For each active satellite: run health checks (S3 access, EventBridge bus, Lambda).
If any check fails: set status to ``degraded``, emit ``SatelliteDegraded`` event.
If all checks pass and status was ``degraded``: set status back to ``active``.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import SatelliteDegraded
from domain.satellite_models import SatelliteStatus
from infra.satellite_repository import SatelliteRepository

from shared_utilities import background_middleware
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

CONFIG_TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)


def _satellite_name(purpose: str, account_id: str, region: str) -> str:
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{purpose}-{account_id}-{region}"


def _get_repository() -> SatelliteRepository:
    return SatelliteRepository(CONFIG_TABLE_NAME)


def _get_credentials(
    provisioning_role_arn: str | None,
    external_id: str | None,
    satellite_id: str,
) -> dict[str, str] | None:
    if not provisioning_role_arn:
        return None
    sts = boto3.client("sts")
    kwargs: dict[str, Any] = {
        "RoleArn": provisioning_role_arn,
        "RoleSessionName": f"ml-healthcheck-{satellite_id}",
        "DurationSeconds": 900,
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
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


@tracer.capture_method
def run_health_checks(
    region: str,
    account_id: str,
    satellite: dict[str, Any],
    credentials: dict[str, str] | None,
) -> dict[str, bool]:
    """Run health checks for a single satellite.

    Checks S3 access, EventBridge bus existence, and Lambda availability.
    Returns dict mapping check name to pass/fail.
    """
    results: dict[str, bool] = {
        "s3_access": False,
        "eventbridge_forward": False,
        "lambda_invoke": False,
    }

    artifact_bucket = satellite.get("artifact_bucket", "")
    if artifact_bucket:
        s3 = _boto_client("s3", region, credentials)
        try:
            s3.head_bucket(Bucket=artifact_bucket)
            results["s3_access"] = True
        except ClientError:
            logger.warning("S3 health check failed", extra={"bucket": artifact_bucket})

    bus_arn = satellite.get("event_bus_arn", "")
    if bus_arn:
        events = _boto_client("events", region, credentials)
        bus_name = bus_arn.split("/")[-1]
        try:
            events.describe_event_bus(Name=bus_name)
            results["eventbridge_forward"] = True
        except ClientError:
            logger.warning("EventBridge health check failed", extra={"bus": bus_name})

    redrive_name = _satellite_name("satellite-redrive", account_id, region)
    sat_lambda = _boto_client("lambda", region, credentials)
    try:
        sat_lambda.get_function(FunctionName=redrive_name)
        results["lambda_invoke"] = True
    except ClientError:
        logger.warning("Lambda health check failed", extra={"function": redrive_name})

    return results


@tracer.capture_method
def check_satellite(satellite: dict[str, Any], repo: SatelliteRepository) -> dict[str, Any]:
    """Run health checks for one satellite and update status accordingly."""
    satellite_id = satellite.get("satellite_id", "")
    tenant_id = satellite.get("tenant_id", "")
    region = satellite.get("region", "")
    account_id = satellite.get("account_id", "")
    current_status = satellite.get("status", "")

    credentials = _get_credentials(
        satellite.get("provisioning_role_arn"),
        satellite.get("external_id"),
        satellite_id,
    )

    health = run_health_checks(region, account_id, satellite, credentials)
    all_passed = all(health.values())
    failed_checks = [k for k, v in health.items() if not v]

    if not all_passed:
        if current_status != SatelliteStatus.DEGRADED.value:
            repo.update_satellite(
                tenant_id,
                region,
                account_id,
                {"status": SatelliteStatus.DEGRADED.value},
            )
        publish_event(
            SatelliteDegraded(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
                failed_checks=failed_checks,
            )
        )
        metrics.add_metric(name="SatelliteDegraded", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Satellite degraded",
            extra={"satellite_id": satellite_id, "failed_checks": failed_checks},
        )
    elif current_status == SatelliteStatus.DEGRADED.value:
        repo.update_satellite(
            tenant_id,
            region,
            account_id,
            {"status": SatelliteStatus.ACTIVE.value},
        )
        logger.info("Satellite recovered", extra={"satellite_id": satellite_id})

    return {"satellite_id": satellite_id, "healthy": all_passed, "checks": health}


@tracer.capture_method
def check_all_satellites(tenant_id: str) -> list[dict[str, Any]]:
    """Run health checks for all active/degraded satellites of a tenant."""
    repo = _get_repository()
    active = repo.query_by_status(tenant_id, SatelliteStatus.ACTIVE.value)
    degraded = repo.query_by_status(tenant_id, SatelliteStatus.DEGRADED.value)
    satellites = active + degraded

    results = []
    for sat in satellites:
        try:
            result = check_satellite(sat, repo)
            results.append(result)
        except Exception:
            logger.exception(
                "Health check failed for satellite",
                extra={"satellite_id": sat.get("satellite_id")},
            )
    return results


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Lambda entry point for scheduled satellite health checks.

    Expected event shape (from EventBridge Scheduler):
    {
        "tenant_id": "t-..."   // or iterate all tenants
    }
    """
    tenant_id = event.get("tenant_id", "")
    if not tenant_id:
        logger.info("No tenant_id provided, skipping")
        return {"status": "skipped", "reason": "no tenant_id"}

    results = check_all_satellites(tenant_id)
    return {"status": "completed", "checked": len(results), "results": results}
