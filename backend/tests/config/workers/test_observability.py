"""Unit tests for satellite observability — cross-account CloudWatch and alarms.

Tests:
  - Cross-account observability configuration
  - CloudWatch alarm creation for satellite monitoring

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

SATELLITE_ID = "sat-obs-001"
SATELLITE_REGION = "eu-west-1"
SATELLITE_ACCOUNT_ID = "222222222222"
PRIMARY_ACCOUNT_ID = "999999999999"
PRIMARY_REGION = "us-east-1"
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "dev"

ENV_VARS = {
    "ENVIRONMENT": ENVIRONMENT,
    "RESOURCE_PREFIX": RESOURCE_PREFIX,
    "PRIMARY_ACCOUNT_ID": PRIMARY_ACCOUNT_ID,
    "PRIMARY_REGION": PRIMARY_REGION,
}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k, v in ENV_VARS.items():
        monkeypatch.setenv(k, v)


# ---------------------------------------------------------------------------
# Cross-account observability tests
# ---------------------------------------------------------------------------


class TestCrossAccountObservability:
    """Tests for configure_cross_account_observability."""

    @mock_aws
    def test_same_account_skips_monitoring_role(self):
        """Same-account satellites should not create a monitoring role."""
        from workers.satellite_manager.observability import (
            configure_cross_account_observability,
        )

        result = configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=PRIMARY_ACCOUNT_ID,
            credentials=None,
        )

        assert result["monitoring_role_arn"] is None
        assert result["xray_encryption_configured"] is True

    @mock_aws
    def test_cross_account_creates_monitoring_role(self):
        """Cross-account satellites should create a monitoring role."""
        from workers.satellite_manager.observability import (
            configure_cross_account_observability,
        )

        # Use moto's default credentials (no real cross-account)
        result = configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=SATELLITE_ACCOUNT_ID,
            credentials={
                "aws_access_key_id": "testing",
                "aws_secret_access_key": "testing",
                "aws_session_token": "testing",
            },
        )

        assert result["monitoring_role_arn"] is not None
        assert "cw-monitoring" in result["monitoring_role_arn"]
        assert result["xray_encryption_configured"] is True

    @mock_aws
    def test_cross_account_monitoring_role_idempotent(self):
        """Creating monitoring role twice should not raise."""
        from workers.satellite_manager.observability import (
            configure_cross_account_observability,
        )

        creds = {
            "aws_access_key_id": "testing",
            "aws_secret_access_key": "testing",
            "aws_session_token": "testing",
        }

        result1 = configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=SATELLITE_ACCOUNT_ID,
            credentials=creds,
        )
        result2 = configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=SATELLITE_ACCOUNT_ID,
            credentials=creds,
        )

        assert result1["monitoring_role_arn"] is not None
        assert result2["monitoring_role_arn"] is not None

    @mock_aws
    def test_xray_tracing_configured(self):
        """X-Ray encryption config should be called for any satellite."""
        from workers.satellite_manager.observability import (
            configure_cross_account_observability,
        )

        result = configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert result["xray_encryption_configured"] is True

    @mock_aws
    def test_monitoring_role_trust_policy(self):
        """Monitoring role should trust the primary account."""
        from workers.satellite_manager.observability import (
            configure_cross_account_observability,
        )

        creds = {
            "aws_access_key_id": "testing",
            "aws_secret_access_key": "testing",
            "aws_session_token": "testing",
        }

        configure_cross_account_observability(
            satellite_region=SATELLITE_REGION,
            satellite_account_id=SATELLITE_ACCOUNT_ID,
            credentials=creds,
        )

        # Verify the role was created with correct trust policy
        iam = boto3.client("iam", region_name=PRIMARY_REGION)
        role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-cw-monitoring-{SATELLITE_ACCOUNT_ID}-global"
        role = iam.get_role(RoleName=role_name)["Role"]
        trust = role["AssumeRolePolicyDocument"]

        # moto may return trust policy as dict or string
        if isinstance(trust, str):
            trust = json.loads(trust)

        statements = trust["Statement"]
        assert len(statements) == 1
        assert statements[0]["Principal"]["AWS"] == f"arn:aws:iam::{PRIMARY_ACCOUNT_ID}:root"


# ---------------------------------------------------------------------------
# CloudWatch alarm tests
# ---------------------------------------------------------------------------


class TestSatelliteMonitoringAlarms:
    """Tests for create_satellite_monitoring_alarms."""

    @mock_aws
    def test_creates_all_six_alarms(self):
        """Should create exactly 6 alarms for a satellite."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        alarms = create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert len(alarms) == 6
        alarm_names = [a["name"] for a in alarms]

        # Verify each alarm type is present
        assert any("eb-fwd-errors" in n for n in alarm_names)
        assert any("dlq-depth" in n for n in alarm_names)
        assert any("api-latency-p95" in n for n in alarm_names)
        assert any("layer-sync-stale" in n for n in alarm_names)
        assert any("lambda-errors" in n for n in alarm_names)
        assert any("circuit-breaker" in n for n in alarm_names)

    @mock_aws
    def test_alarm_arns_populated(self):
        """Each alarm should have a non-empty ARN."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        alarms = create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        for alarm in alarms:
            assert alarm["arn"], f"Alarm {alarm['name']} has no ARN"

    @mock_aws
    def test_eb_forwarding_alarm_config(self):
        """EventBridge forwarding alarm should use correct namespace and threshold."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-eb-fwd-errors"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "AWS/Events"
        assert alarm["MetricName"] == "FailedInvocations"
        assert alarm["Threshold"] == 1.0
        assert alarm["Period"] == 300

    @mock_aws
    def test_dlq_depth_alarm_config(self):
        """DLQ depth alarm should use SQS namespace and threshold of 100."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-dlq-depth"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "AWS/SQS"
        assert alarm["MetricName"] == "ApproximateNumberOfMessagesVisible"
        assert alarm["Threshold"] == 100.0

    @mock_aws
    def test_api_latency_alarm_uses_p95(self):
        """API latency alarm should use p95 extended statistic."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-api-latency-p95"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "MediaLake/Satellite"
        assert alarm["ExtendedStatistic"] == "p95"
        assert alarm["Threshold"] == 2000.0
        assert alarm["EvaluationPeriods"] == 2  # 2 × 5min = 10 min

    @mock_aws
    def test_layer_sync_staleness_alarm(self):
        """Layer sync staleness alarm should use 3600s threshold."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-layer-sync-stale"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "MediaLake/Satellite"
        assert alarm["MetricName"] == "LayerSyncAgeSeconds"
        assert alarm["Threshold"] == 3600.0

    @mock_aws
    def test_lambda_error_rate_alarm(self):
        """Lambda error rate alarm should use 5% threshold."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-lambda-errors"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "MediaLake/Satellite"
        assert alarm["MetricName"] == "LambdaErrorRate"
        assert alarm["Threshold"] == 5.0

    @mock_aws
    def test_circuit_breaker_alarm(self):
        """Circuit breaker alarm should trigger on any open event (threshold > 0)."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-alarm-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        resp = cw.describe_alarms(AlarmNames=[f"{prefix}-circuit-breaker"])
        alarm = resp["MetricAlarms"][0]

        assert alarm["Namespace"] == "MediaLake/Satellite"
        assert alarm["MetricName"] == "CircuitBreakerOpen"
        assert alarm["Threshold"] == 0.0
        assert alarm["ComparisonOperator"] == "GreaterThanThreshold"

    @mock_aws
    def test_alarms_idempotent(self):
        """Creating alarms twice should not raise — put_metric_alarm is idempotent."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        alarms1 = create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )
        alarms2 = create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        assert len(alarms1) == 6
        assert len(alarms2) == 6

    @mock_aws
    def test_all_alarms_treat_missing_data_as_not_breaching(self):
        """All alarms should use TreatMissingData=notBreaching."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        resp = cw.describe_alarms()
        for alarm in resp["MetricAlarms"]:
            assert alarm["TreatMissingData"] == "notBreaching", (
                f"Alarm {alarm['AlarmName']} should treat missing data as not breaching"
            )

    @mock_aws
    def test_alarm_descriptions_contain_satellite_id(self):
        """All alarm descriptions should reference the satellite ID."""
        from workers.satellite_manager.observability import (
            create_satellite_monitoring_alarms,
        )

        create_satellite_monitoring_alarms(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
        )

        cw = boto3.client("cloudwatch", region_name=SATELLITE_REGION)
        resp = cw.describe_alarms()
        for alarm in resp["MetricAlarms"]:
            assert SATELLITE_ID in alarm["AlarmDescription"], (
                f"Alarm {alarm['AlarmName']} description should contain satellite ID"
            )


# ---------------------------------------------------------------------------
# Build alarm definitions unit test (no AWS calls)
# ---------------------------------------------------------------------------


class TestBuildAlarmDefinitions:
    """Tests for _build_alarm_definitions (pure logic, no mocking needed)."""

    def test_returns_six_definitions(self):
        from workers.satellite_manager.observability import _build_alarm_definitions

        defs = _build_alarm_definitions(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            alarm_prefix="test-prefix",
        )
        assert len(defs) == 6

    def test_alarm_names_use_prefix(self):
        from workers.satellite_manager.observability import _build_alarm_definitions

        defs = _build_alarm_definitions(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            alarm_prefix="my-prefix",
        )
        for d in defs:
            assert d["alarm_name"].startswith("my-prefix-")

    def test_all_definitions_have_required_fields(self):
        from workers.satellite_manager.observability import _build_alarm_definitions

        defs = _build_alarm_definitions(
            satellite_id=SATELLITE_ID,
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            alarm_prefix="test",
        )
        required_keys = {"alarm_name", "AlarmDescription", "Namespace", "MetricName", "Period"}
        for d in defs:
            assert required_keys.issubset(d.keys()), (
                f"Alarm {d['alarm_name']} missing keys: {required_keys - d.keys()}"
            )
