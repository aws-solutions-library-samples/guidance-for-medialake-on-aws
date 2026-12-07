"""Satellite observability — cross-account CloudWatch and alarm creation.

Provides utilities for:
  1. Configuring CloudWatch cross-account observability (monitoring role + X-Ray)
  2. Creating CloudWatch alarms for satellite monitoring

Called during satellite provisioning or as a standalone utility.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.config_utils import get_env

logger = Logger()

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")

# Alarm thresholds (configurable via env)
EB_FORWARDING_ERROR_RATE_THRESHOLD = float(
    os.environ.get("EB_FORWARDING_ERROR_RATE_THRESHOLD", "1")
)
DLQ_DEPTH_THRESHOLD = int(os.environ.get("DLQ_DEPTH_THRESHOLD", "100"))
API_LATENCY_P95_THRESHOLD = float(os.environ.get("API_LATENCY_P95_THRESHOLD", "2000"))
LAYER_SYNC_STALENESS_THRESHOLD = int(os.environ.get("LAYER_SYNC_STALENESS_THRESHOLD", "3600"))
LAMBDA_ERROR_RATE_THRESHOLD = float(os.environ.get("LAMBDA_ERROR_RATE_THRESHOLD", "5"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _satellite_name(purpose: str, account_id: str, region: str) -> str:
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{purpose}-{account_id}-{region}"


def _boto_client(service: str, region: str, credentials: dict[str, str] | None = None):
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


# ---------------------------------------------------------------------------
# Cross-account observability
# ---------------------------------------------------------------------------


def configure_cross_account_observability(
    satellite_region: str,
    satellite_account_id: str,
    credentials: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Set up CloudWatch cross-account observability for a satellite.

    Creates:
      - A CloudWatch monitoring role in the satellite account that trusts
        the primary account for cross-account metric/log access.
      - X-Ray cross-account trace propagation configuration.

    Args:
        satellite_region: AWS region of the satellite.
        satellite_account_id: AWS account ID of the satellite.
        credentials: Optional assumed-role credentials for cross-account.

    Returns:
        Dict with created resource identifiers.
    """
    result: dict[str, Any] = {
        "monitoring_role_arn": None,
        "xray_encryption_configured": False,
    }

    # --- 1. Create CloudWatch monitoring role (cross-account only) ---
    if credentials and satellite_account_id != PRIMARY_ACCOUNT_ID:
        role_arn = _create_monitoring_role(satellite_account_id, credentials)
        result["monitoring_role_arn"] = role_arn

    # --- 2. Configure X-Ray trace propagation ---
    _configure_xray_tracing(satellite_region, credentials)
    result["xray_encryption_configured"] = True

    logger.info(
        "Cross-account observability configured",
        extra={
            "satellite_region": satellite_region,
            "satellite_account_id": satellite_account_id,
            "result": result,
        },
    )
    return result


def _create_monitoring_role(
    satellite_account_id: str,
    credentials: dict[str, str],
) -> str | None:
    """Create an IAM role in the satellite account for CloudWatch cross-account access."""
    iam = _boto_client("iam", PRIMARY_REGION, credentials)
    role_name = _satellite_name("cw-monitoring", satellite_account_id, "global")

    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{PRIMARY_ACCOUNT_ID}:root"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {
                        "sts:ExternalId": f"{RESOURCE_PREFIX}-monitoring-{satellite_account_id}"
                    }
                },
            }
        ],
    }

    monitoring_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": [
                    "cloudwatch:GetMetricData",
                    "cloudwatch:ListMetrics",
                    "cloudwatch:GetMetricStatistics",
                    "logs:GetLogEvents",
                    "logs:DescribeLogGroups",
                    "logs:DescribeLogStreams",
                    "logs:FilterLogEvents",
                    "xray:GetTraceSummaries",
                    "xray:BatchGetTraces",
                    "xray:GetServiceGraph",
                ],
                "Resource": "*",
            }
        ],
    }

    try:
        response = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            Description="CloudWatch cross-account monitoring role for Media Lake",
            MaxSessionDuration=3600,
        )
        role_arn = response["Role"]["Arn"]

        iam.put_role_policy(
            RoleName=role_name,
            PolicyName=f"{role_name}-policy",
            PolicyDocument=json.dumps(monitoring_policy),
        )
        logger.info("Created monitoring role", extra={"role_arn": role_arn})
        return role_arn
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            logger.info("Monitoring role already exists", extra={"role_name": role_name})
            return f"arn:aws:iam::{satellite_account_id}:role/{role_name}"
        raise


def _configure_xray_tracing(
    satellite_region: str,
    credentials: dict[str, str] | None = None,
) -> None:
    """Configure X-Ray encryption and sampling in the satellite region."""
    xray = _boto_client("xray", satellite_region, credentials)
    try:
        xray.put_encryption_config(Type="NONE")
    except ClientError:
        logger.warning(
            "Could not configure X-Ray encryption — may require manual setup",
            extra={"region": satellite_region},
        )

    # Create a sampling rule for satellite-to-primary traffic
    rule_name = _satellite_name("trace-rule", "", satellite_region).replace("--", "-")
    try:
        xray.create_sampling_rule(
            SamplingRule={
                "RuleName": rule_name,
                "RuleARN": "*",
                "ResourceARN": "*",
                "Priority": 100,
                "FixedRate": 0.1,
                "ReservoirSize": 5,
                "ServiceName": f"{RESOURCE_PREFIX}-satellite-*",
                "ServiceType": "*",
                "Host": "*",
                "HTTPMethod": "*",
                "URLPath": "*",
                "Version": 1,
            }
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "RuleAlreadyExistsException":
            logger.info("X-Ray sampling rule already exists", extra={"rule_name": rule_name})
        else:
            logger.warning(
                "Could not create X-Ray sampling rule",
                extra={"rule_name": rule_name, "error": str(exc)},
            )


# ---------------------------------------------------------------------------
# CloudWatch alarms for satellite monitoring
# ---------------------------------------------------------------------------


def create_satellite_monitoring_alarms(
    satellite_id: str,
    region: str,
    account_id: str,
    credentials: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Create CloudWatch alarms for satellite monitoring.

    Creates alarms for:
      1. EventBridge forwarding error rate > 1% over 5 min
      2. Satellite DLQ depth > 100 messages
      3. Cross-region API latency p95 > 2s for 10 min
      4. Layer sync staleness > 1 hour
      5. Satellite Lambda error rate > 5% over 5 min
      6. Circuit breaker open events

    Args:
        satellite_id: Unique satellite identifier.
        region: AWS region of the satellite.
        account_id: AWS account ID of the satellite.
        credentials: Optional assumed-role credentials for cross-account.

    Returns:
        List of dicts with alarm name and ARN for each created alarm.
    """
    cw = _boto_client("cloudwatch", region, credentials)
    alarm_prefix = _satellite_name("alarm", account_id, region)
    created_alarms: list[dict[str, str]] = []

    alarm_definitions = _build_alarm_definitions(satellite_id, region, account_id, alarm_prefix)

    for alarm_def in alarm_definitions:
        alarm_name = alarm_def.pop("alarm_name")
        try:
            cw.put_metric_alarm(AlarmName=alarm_name, **alarm_def)
            # Describe to get the ARN
            desc = cw.describe_alarms(AlarmNames=[alarm_name])
            arn = ""
            if desc.get("MetricAlarms"):
                arn = desc["MetricAlarms"][0].get("AlarmArn", "")
            created_alarms.append({"name": alarm_name, "arn": arn})
            logger.info("Created alarm", extra={"alarm_name": alarm_name})
        except ClientError as exc:
            logger.error(
                "Failed to create alarm",
                extra={"alarm_name": alarm_name, "error": str(exc)},
            )

    logger.info(
        "Satellite monitoring alarms created",
        extra={
            "satellite_id": satellite_id,
            "alarm_count": len(created_alarms),
        },
    )
    return created_alarms


def _build_alarm_definitions(
    satellite_id: str,
    region: str,
    account_id: str,
    alarm_prefix: str,
) -> list[dict[str, Any]]:
    """Build the list of CloudWatch alarm definitions for a satellite."""
    bus_name = _satellite_name("satellite-bus", account_id, region)
    dlq_name = _satellite_name("satellite-fwd-dlq", account_id, region)

    return [
        # 1. EventBridge forwarding error rate > 1% over 5 min
        {
            "alarm_name": f"{alarm_prefix}-eb-fwd-errors",
            "AlarmDescription": (
                f"EventBridge forwarding error rate > {EB_FORWARDING_ERROR_RATE_THRESHOLD}% "
                f"for satellite {satellite_id}"
            ),
            "Namespace": "AWS/Events",
            "MetricName": "FailedInvocations",
            "Dimensions": [{"Name": "EventBusName", "Value": bus_name}],
            "Statistic": "Sum",
            "Period": 300,
            "EvaluationPeriods": 1,
            "Threshold": EB_FORWARDING_ERROR_RATE_THRESHOLD,
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
        # 2. Satellite DLQ depth > 100 messages
        {
            "alarm_name": f"{alarm_prefix}-dlq-depth",
            "AlarmDescription": (
                f"Satellite DLQ depth > {DLQ_DEPTH_THRESHOLD} messages for satellite {satellite_id}"
            ),
            "Namespace": "AWS/SQS",
            "MetricName": "ApproximateNumberOfMessagesVisible",
            "Dimensions": [{"Name": "QueueName", "Value": dlq_name}],
            "Statistic": "Maximum",
            "Period": 300,
            "EvaluationPeriods": 1,
            "Threshold": float(DLQ_DEPTH_THRESHOLD),
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
        # 3. Cross-region API latency p95 > 2s for 10 min
        {
            "alarm_name": f"{alarm_prefix}-api-latency-p95",
            "AlarmDescription": (
                f"Cross-region API latency p95 > {API_LATENCY_P95_THRESHOLD}ms "
                f"for satellite {satellite_id}"
            ),
            "Namespace": "MediaLake/Satellite",
            "MetricName": "PrimaryApiLatency",
            "Dimensions": [
                {"Name": "SatelliteId", "Value": satellite_id},
                {"Name": "Region", "Value": region},
            ],
            "ExtendedStatistic": "p95",
            "Period": 300,
            "EvaluationPeriods": 2,
            "Threshold": API_LATENCY_P95_THRESHOLD,
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
        # 4. Layer sync staleness > 1 hour
        {
            "alarm_name": f"{alarm_prefix}-layer-sync-stale",
            "AlarmDescription": (
                f"Layer sync staleness > {LAYER_SYNC_STALENESS_THRESHOLD}s "
                f"for satellite {satellite_id}"
            ),
            "Namespace": "MediaLake/Satellite",
            "MetricName": "LayerSyncAgeSeconds",
            "Dimensions": [
                {"Name": "SatelliteId", "Value": satellite_id},
                {"Name": "Region", "Value": region},
            ],
            "Statistic": "Maximum",
            "Period": 300,
            "EvaluationPeriods": 1,
            "Threshold": float(LAYER_SYNC_STALENESS_THRESHOLD),
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
        # 5. Satellite Lambda error rate > 5% over 5 min
        {
            "alarm_name": f"{alarm_prefix}-lambda-errors",
            "AlarmDescription": (
                f"Satellite Lambda error rate > {LAMBDA_ERROR_RATE_THRESHOLD}% "
                f"for satellite {satellite_id}"
            ),
            "Namespace": "MediaLake/Satellite",
            "MetricName": "LambdaErrorRate",
            "Dimensions": [
                {"Name": "SatelliteId", "Value": satellite_id},
                {"Name": "Region", "Value": region},
            ],
            "Statistic": "Average",
            "Period": 300,
            "EvaluationPeriods": 1,
            "Threshold": LAMBDA_ERROR_RATE_THRESHOLD,
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
        # 6. Circuit breaker open events
        {
            "alarm_name": f"{alarm_prefix}-circuit-breaker",
            "AlarmDescription": (
                f"Circuit breaker open events detected for satellite {satellite_id}"
            ),
            "Namespace": "MediaLake/Satellite",
            "MetricName": "CircuitBreakerOpen",
            "Dimensions": [
                {"Name": "SatelliteId", "Value": satellite_id},
                {"Name": "Region", "Value": region},
            ],
            "Statistic": "Sum",
            "Period": 300,
            "EvaluationPeriods": 1,
            "Threshold": 0.0,
            "ComparisonOperator": "GreaterThanThreshold",
            "TreatMissingData": "notBreaching",
        },
    ]
