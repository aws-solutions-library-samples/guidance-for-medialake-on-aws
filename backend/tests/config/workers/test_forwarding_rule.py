"""Unit tests for EventBridge forwarding rule configuration.

Verifies:
  - The forwarding event pattern includes all required event types
  - The forwarding target is a plain cross-region bus target (EventBridge
    does not support InputTransformer there; source provenance is embedded
    by the satellite emitters instead)
  - The forwarding DLQ is configured as the dead-letter target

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

# Ensure config src is importable
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
REGION = "eu-west-1"
ACCOUNT_ID = "123456789012"
PRIMARY_REGION = "us-east-1"
PRIMARY_ACCOUNT_ID = "999999999999"
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "dev"
EVENT_BUS_NAME = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def aws_env(monkeypatch):
    """Set up moto mock + env vars for forwarding rule tests."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("PRIMARY_ACCOUNT_ID", PRIMARY_ACCOUNT_ID)
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", EVENT_BUS_NAME)
    monkeypatch.setenv(
        "PRIMARY_ARTIFACT_BUCKET", f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts"
    )
    monkeypatch.setenv("AWS_DEFAULT_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")

    with mock_aws():
        # Create satellite EventBridge bus
        events = boto3.client("events", region_name=REGION)
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        resp = events.create_event_bus(Name=bus_name)
        bus_arn = resp["EventBusArn"]

        # Create primary EventBridge bus
        primary_events = boto3.client("events", region_name=PRIMARY_REGION)
        try:
            primary_events.create_event_bus(Name=EVENT_BUS_NAME)
        except Exception:
            pass

        # Reload module to pick up env vars
        import importlib

        import workers.satellite_manager.provision as prov_mod

        importlib.reload(prov_mod)

        yield {"bus_arn": bus_arn, "bus_name": bus_name}


# ===========================================================================
# Forwarding event pattern
# ===========================================================================


class TestForwardingEventPattern:
    """Verify the forwarding rule event pattern matches required event types."""

    def test_event_pattern_includes_all_required_types(self, aws_env):
        """The event pattern must match ObjectIngested, ConnectorHealth*,
        PipelineExecution*, and AssetRestore* event types.

        """
        from workers.satellite_manager.provision import (
            create_forwarding_rule,
        )

        bus_arn = aws_env["bus_arn"]
        bus_name = aws_env["bus_name"]

        create_forwarding_rule(REGION, ACCOUNT_ID, bus_arn, credentials=None)

        # Retrieve the rule and inspect the event pattern
        events = boto3.client("events", region_name=REGION)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-{REGION}"
        rule = events.describe_rule(Name=rule_name, EventBusName=bus_name)

        event_pattern = json.loads(rule["EventPattern"])
        detail_types = event_pattern["detail-type"]

        # Verify required event type categories are covered
        assert "ObjectIngested" in detail_types, "Missing ObjectIngested"

        connector_health = [dt for dt in detail_types if dt.startswith("ConnectorHealth")]
        assert len(connector_health) > 0, "Missing ConnectorHealth* events"

        pipeline_execution = [dt for dt in detail_types if dt.startswith("PipelineExecution")]
        assert len(pipeline_execution) > 0, "Missing PipelineExecution* events"

        asset_restore = [dt for dt in detail_types if dt.startswith("AssetRestore")]
        assert len(asset_restore) > 0, "Missing AssetRestore* events"

    def test_forwarding_event_patterns_constant_completeness(self):
        """The FORWARDING_EVENT_PATTERNS constant covers all required categories."""
        from workers.satellite_manager.provision import FORWARDING_EVENT_PATTERNS

        patterns = FORWARDING_EVENT_PATTERNS

        # Must have at least one entry per required category
        assert any(p == "ObjectIngested" for p in patterns)
        assert any(p.startswith("ConnectorHealth") for p in patterns)
        assert any(p.startswith("PipelineExecution") for p in patterns)
        assert any(p.startswith("AssetRestore") for p in patterns)

    def test_forwarding_rule_is_enabled(self, aws_env):
        """The forwarding rule must be in ENABLED state."""
        from workers.satellite_manager.provision import create_forwarding_rule

        bus_arn = aws_env["bus_arn"]
        bus_name = aws_env["bus_name"]

        create_forwarding_rule(REGION, ACCOUNT_ID, bus_arn, credentials=None)

        events = boto3.client("events", region_name=REGION)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-{REGION}"
        rule = events.describe_rule(Name=rule_name, EventBusName=bus_name)

        assert rule["State"] == "ENABLED"


# ===========================================================================
# Source provenance on forwarded events
# ===========================================================================


class TestForwardingTargetShape:
    """The forwarding target is a PLAIN cross-region bus target.

    EventBridge does not support an InputTransformer on a cross-region
    event-bus target, so the rule forwards events untouched. Source
    provenance (``sourceRegion`` / ``sourceAccountId``) is embedded by the
    satellite emitters themselves (the connector Worker stamps both fields into the
    detail) and consumers unwrap the forwarded
    shape (``pipelines/workers/execution_event_processor`` handles
    ``detail.original`` + source fields). These tests pin the target shape so
    an InputTransformer is never reintroduced and silently dropped by AWS.

     (as re-designed for cross-region targets)**
    """

    def _target(self, aws_env):
        from workers.satellite_manager.provision import create_forwarding_rule

        create_forwarding_rule(REGION, ACCOUNT_ID, aws_env["bus_arn"], credentials=None)

        events = boto3.client("events", region_name=REGION)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-{REGION}"
        targets = events.list_targets_by_rule(Rule=rule_name, EventBusName=aws_env["bus_name"])
        assert len(targets["Targets"]) == 1
        return targets["Targets"][0]

    def test_target_has_no_input_transformer(self, aws_env):
        """Cross-region bus targets must NOT carry an InputTransformer."""
        target = self._target(aws_env)
        assert "InputTransformer" not in target, (
            "InputTransformer is not supported on cross-region EventBridge bus "
            "targets — provenance is embedded by the satellite emitters instead"
        )

    def test_target_forwards_events_unmodified(self, aws_env):
        """No Input / InputPath override either — the event passes through whole."""
        target = self._target(aws_env)
        assert "Input" not in target
        assert "InputPath" not in target

    def test_cross_account_target_uses_delivery_role(self, aws_env):
        """A cross-account satellite forwards via MediaLakeEventDeliveryRole."""
        target = self._target(aws_env)
        assert target["RoleArn"] == (
            f"arn:aws:iam::{ACCOUNT_ID}:role/"
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-MediaLakeEventDeliveryRole"
        )

    def _same_account_rule(self, monkeypatch):
        """Create a same-account satellite bus and return (prov module, bus arn, bus name)."""
        import workers.satellite_manager.provision as prov_mod

        monkeypatch.setattr(prov_mod, "PRIMARY_ACCOUNT_ID", ACCOUNT_ID)
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-us-west-2"
        bus_arn = boto3.client("events", region_name="us-west-2").create_event_bus(Name=bus_name)[
            "EventBusArn"
        ]
        return prov_mod, bus_arn, bus_name

    def test_same_account_target_uses_the_forwarding_role(self, aws_env, monkeypatch):
        """EventBridge cannot assume the manager role; the CDK forwarding role is used."""
        role = f"arn:aws:iam::{ACCOUNT_ID}:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-event-forwarding"
        monkeypatch.setenv("SATELLITE_FORWARDING_ROLE_ARN", role)
        prov_mod, bus_arn, bus_name = self._same_account_rule(monkeypatch)
        prov_mod.create_forwarding_rule("us-west-2", ACCOUNT_ID, bus_arn, credentials=None)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-us-west-2"
        targets = boto3.client("events", region_name="us-west-2").list_targets_by_rule(
            Rule=rule_name, EventBusName=bus_name
        )["Targets"]
        assert [t["RoleArn"] for t in targets] == [role]

    def test_same_account_rule_needs_the_forwarding_role(self, aws_env, monkeypatch):
        """Without the env var nothing is created: no rule, no target."""
        monkeypatch.delenv("SATELLITE_FORWARDING_ROLE_ARN", raising=False)
        prov_mod, bus_arn, bus_name = self._same_account_rule(monkeypatch)
        with pytest.raises(RuntimeError, match="SATELLITE_FORWARDING_ROLE_ARN"):
            prov_mod.create_forwarding_rule("us-west-2", ACCOUNT_ID, bus_arn, credentials=None)
        rules = boto3.client("events", region_name="us-west-2").list_rules(EventBusName=bus_name)
        assert rules["Rules"] == []


# ===========================================================================
# Forwarding DLQ configuration
# ===========================================================================


class TestForwardingDLQ:
    """Verify failed events are configured to go to the forwarding DLQ."""

    def test_forwarding_target_has_dead_letter_config(self, aws_env):
        """The forwarding rule target must have a DeadLetterConfig pointing
        to the forwarding DLQ.

        """
        from workers.satellite_manager.provision import (
            create_forwarding_dlq,
            create_forwarding_rule,
        )

        bus_arn = aws_env["bus_arn"]
        bus_name = aws_env["bus_name"]

        # Create DLQ first
        dlq_info = create_forwarding_dlq(REGION, ACCOUNT_ID, credentials=None)
        dlq_arn = dlq_info["queue_arn"]

        # Create forwarding rule with DLQ
        create_forwarding_rule(REGION, ACCOUNT_ID, bus_arn, credentials=None, dlq_arn=dlq_arn)

        events = boto3.client("events", region_name=REGION)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-{REGION}"
        targets = events.list_targets_by_rule(Rule=rule_name, EventBusName=bus_name)

        target = targets["Targets"][0]
        assert "DeadLetterConfig" in target
        assert target["DeadLetterConfig"]["Arn"] == dlq_arn

    def test_forwarding_dlq_returns_url_and_arn(self, aws_env):
        """create_forwarding_dlq must return both queue_url and queue_arn."""
        from workers.satellite_manager.provision import create_forwarding_dlq

        result = create_forwarding_dlq(REGION, ACCOUNT_ID, credentials=None)

        assert "queue_url" in result
        assert "queue_arn" in result
        assert result["queue_url"].startswith("https://")
        assert result["queue_arn"].startswith("arn:aws:sqs:")

    def test_forwarding_dlq_is_idempotent(self, aws_env):
        """Calling create_forwarding_dlq twice returns the same queue."""
        from workers.satellite_manager.provision import create_forwarding_dlq

        result1 = create_forwarding_dlq(REGION, ACCOUNT_ID, credentials=None)
        result2 = create_forwarding_dlq(REGION, ACCOUNT_ID, credentials=None)

        assert result1["queue_arn"] == result2["queue_arn"]

    def test_target_points_to_primary_bus(self, aws_env):
        """The forwarding rule target ARN must point to the primary event bus."""
        from workers.satellite_manager.provision import create_forwarding_rule

        bus_arn = aws_env["bus_arn"]
        bus_name = aws_env["bus_name"]

        create_forwarding_rule(REGION, ACCOUNT_ID, bus_arn, credentials=None)

        events = boto3.client("events", region_name=REGION)
        rule_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{ACCOUNT_ID}-{REGION}"
        targets = events.list_targets_by_rule(Rule=rule_name, EventBusName=bus_name)

        target = targets["Targets"][0]
        expected_primary_bus = (
            f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}:event-bus/{EVENT_BUS_NAME}"
        )
        assert target["Arn"] == expected_primary_bus


# ===========================================================================
# Event Enrichment (hypothesis)
# ===========================================================================

import importlib
import os

from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

# Strategy: valid AWS region identifiers
_aws_regions = st.sampled_from(
    [
        "us-east-1",
        "us-east-2",
        "us-west-1",
        "us-west-2",
        "eu-west-1",
        "eu-west-2",
        "eu-west-3",
        "eu-central-1",
        "eu-north-1",
        "ap-southeast-1",
        "ap-southeast-2",
        "ap-northeast-1",
        "ap-northeast-2",
        "ap-south-1",
        "sa-east-1",
        "ca-central-1",
        "me-south-1",
        "af-south-1",
    ]
)

# Strategy: valid 12-digit AWS account IDs (ASCII digits only)
_account_ids = st.from_regex(r"[0-9]{12}", fullmatch=True)

# Env vars shared across all hypothesis examples (set once, safe to reuse)
_PROP9_ENV = {
    "CONFIG_TABLE_NAME": CONFIG_TABLE,
    "ENVIRONMENT": ENVIRONMENT,
    "RESOURCE_PREFIX": RESOURCE_PREFIX,
    "PRIMARY_ACCOUNT_ID": PRIMARY_ACCOUNT_ID,
    "PRIMARY_REGION": PRIMARY_REGION,
    "EVENT_BUS_NAME": EVENT_BUS_NAME,
    "PRIMARY_ARTIFACT_BUCKET": f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts",
    "AWS_DEFAULT_REGION": PRIMARY_REGION,
    "POWERTOOLS_SERVICE_NAME": "config",
    "POWERTOOLS_METRICS_NAMESPACE": "ConfigService",
    "SATELLITE_FORWARDING_ROLE_ARN": (
        f"arn:aws:iam::{PRIMARY_ACCOUNT_ID}:role/"
        f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-event-forwarding"
    ),
}


class TestForwardingTargetProperty:
    """(re-designed): forwarding target shape holds for ANY satellite.

    EventBridge does not support an InputTransformer on a cross-region
    event-bus target, so for any valid (region, account) pair the forwarding
    rule must produce a PLAIN pass-through target aimed at the primary bus,
    with the delivery role for that account. Source provenance is embedded by
    the connector Worker, not by the rule.

     (as re-designed for cross-region targets)**
    """

    @hypothesis_settings(max_examples=50, deadline=None)
    @given(sat_region=_aws_regions, sat_account=_account_ids)
    def test_forwarding_target_is_plain_passthrough(
        self, sat_region: str, sat_account: str
    ) -> None:
        """For any (region, account) pair the target points at the primary bus,
        carries no InputTransformer/Input/InputPath, and uses the account's
        event-delivery role."""
        old_env = {k: os.environ.get(k) for k in _PROP9_ENV}
        os.environ.update(_PROP9_ENV)

        try:
            with mock_aws():
                # Create satellite EventBridge bus
                events_client = boto3.client("events", region_name=sat_region)
                bus_name = (
                    f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{sat_account}-{sat_region}"
                )
                resp = events_client.create_event_bus(Name=bus_name)
                bus_arn = resp["EventBusArn"]

                # Create primary EventBridge bus
                primary_events = boto3.client("events", region_name=PRIMARY_REGION)
                try:
                    primary_events.create_event_bus(Name=EVENT_BUS_NAME)
                except Exception:
                    pass

                # Reload module to pick up env vars
                import workers.satellite_manager.provision as prov_mod

                importlib.reload(prov_mod)

                prov_mod.create_forwarding_rule(sat_region, sat_account, bus_arn, credentials=None)

                rule_name = (
                    f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-{sat_account}-{sat_region}"
                )
                targets = events_client.list_targets_by_rule(Rule=rule_name, EventBusName=bus_name)

                assert len(targets["Targets"]) == 1
                target = targets["Targets"][0]

                # Core property assertions: plain pass-through target.
                assert "InputTransformer" not in target, (
                    "InputTransformer must not be reintroduced — unsupported on "
                    "cross-region bus targets"
                )
                assert "Input" not in target
                assert "InputPath" not in target
                expected_bus = (
                    f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}"
                    f":event-bus/{EVENT_BUS_NAME}"
                )
                assert target["Arn"] == expected_bus
                if sat_account == PRIMARY_ACCOUNT_ID:
                    expected_role = _PROP9_ENV["SATELLITE_FORWARDING_ROLE_ARN"]
                else:
                    expected_role = (
                        f"arn:aws:iam::{sat_account}:role/"
                        f"{RESOURCE_PREFIX}-{ENVIRONMENT}-MediaLakeEventDeliveryRole"
                    )
                assert target["RoleArn"] == expected_role
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
