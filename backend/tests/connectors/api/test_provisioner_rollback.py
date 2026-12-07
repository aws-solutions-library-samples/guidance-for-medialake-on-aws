"""Rollback / compensating-teardown tests for ``ConnectorProvisioner``.

When ``provision_connector`` fails partway through, every resource it has
already created must be torn down before the error propagates, so a failed
deploy never leaves orphaned infrastructure behind.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from connectors.api.provisioner import ConnectorProvisioner

CONNECTOR_ID = "abcd1234-5678-9012-3456-789012345678"
SHORT_ID = "abcd1234"
ACCOUNT_ID = "111111111111"
REGION = "us-east-1"

# Deterministic queue URLs/ARNs keyed by creation order: Tier-1 DLQ, ingestion.
# There is NO Tier-2 SQS queue.
_QUEUE_DATA = [
    (
        f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT_ID}/ml-dev-connector-{SHORT_ID}-dlq",
        f"arn:aws:sqs:{REGION}:{ACCOUNT_ID}:ml-dev-connector-{SHORT_ID}-dlq",
    ),
    (
        f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT_ID}/ml-dev-connector-{SHORT_ID}-ingestion",
        f"arn:aws:sqs:{REGION}:{ACCOUNT_ID}:ml-dev-connector-{SHORT_ID}-ingestion",
    ),
]


def _arn_for_url(url: str) -> str:
    for qurl, qarn in _QUEUE_DATA:
        if qurl == url:
            return qarn
    return f"arn:aws:sqs:{REGION}:{ACCOUNT_ID}:unknown"


def _make_clients() -> dict[str, MagicMock]:
    """Build mock boto3 clients with the happy-path responses pre-wired."""
    sqs = MagicMock()
    events = MagicMock()
    s3 = MagicMock()
    scheduler = MagicMock()
    lambda_client = MagicMock()
    cloudwatch = MagicMock()
    iam = MagicMock()

    # SQS: return distinct URLs per create, ARNs per URL.
    call_count = {"n": 0}

    def create_queue_side_effect(**_kwargs):
        idx = min(call_count["n"], len(_QUEUE_DATA) - 1)
        call_count["n"] += 1
        return {"QueueUrl": _QUEUE_DATA[idx][0]}

    sqs.create_queue.side_effect = create_queue_side_effect
    sqs.get_queue_attributes.side_effect = lambda **kw: {
        "Attributes": {"QueueArn": _arn_for_url(kw.get("QueueUrl", ""))}
    }

    # IAM role creation succeeds.
    iam.create_role.return_value = {
        "Role": {"Arn": f"arn:aws:iam::{ACCOUNT_ID}:role/ml-dev-connector-{SHORT_ID}-role"}
    }
    iam.list_role_policies.return_value = {"PolicyNames": [f"ml-dev-connector-{SHORT_ID}-policy"]}

    # Lambda creation + Active state.
    lambda_client.create_function.return_value = {
        "FunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT_ID}:function:ml-dev-connector-{SHORT_ID}-ingest"
    }
    lambda_client.get_function.return_value = {"Configuration": {"State": "Active"}}
    lambda_client.create_event_source_mapping.return_value = {"UUID": "esm-uuid-12345"}

    # S3 bucket notification (EventBridge enable) starts empty.
    s3.get_bucket_notification_configuration.return_value = {}

    return {
        "sqs": sqs,
        "events": events,
        "s3": s3,
        "scheduler": scheduler,
        "lambda_client": lambda_client,
        "cloudwatch": cloudwatch,
        "iam": iam,
        "logs": MagicMock(),
    }


def _make_provisioner(clients: dict[str, MagicMock]) -> ConnectorProvisioner:
    return ConnectorProvisioner(
        region=REGION,
        account_id=ACCOUNT_ID,
        sqs_client=clients["sqs"],
        events_client=clients["events"],
        s3_client=clients["s3"],
        scheduler_client=clients["scheduler"],
        lambda_client=clients["lambda_client"],
        cloudwatch_client=clients["cloudwatch"],
        iam_client=clients["iam"],
        logs_client=clients["logs"],
    )


_PROVISION_KWARGS = {
    "connector_id": CONNECTOR_ID,
    "tenant_id": "t-test-tenant",
    "bucket_name": "my-test-bucket",
    "bucket_region": REGION,
    "event_bus_name": "ml-dev-events",
    "version_s3_bucket": "ml-dev-connector-artifacts",
    "version_s3_key": "connectors/s3/3.0.0.zip",
    "deployed_version": "s3#3.0.0",
}


@pytest.fixture(autouse=True)
def _stable_region(monkeypatch):
    """Pin region + naming inputs so no S3 artifact download runs and resource
    names resolve deterministically to <prefix>-<env>-connector-*."""
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")


@patch("connectors.api.provisioner.time.sleep")
class TestProvisionRollback:
    """A mid-provision failure tears down everything created so far."""

    def test_esm_failure_rolls_back_lambda_role_rule_and_queues(self, _sleep):
        clients = _make_clients()
        # Fail at step 7 (event source mapping) after queues/rule/role/lambda exist.
        clients["lambda_client"].create_event_source_mapping.side_effect = Exception("ESM boom")
        provisioner = _make_provisioner(clients)

        with pytest.raises(RuntimeError, match="Event source mapping creation failed"):
            provisioner.provision_connector(**_PROVISION_KWARGS)

        # Per-connector Lambda removed.
        clients["lambda_client"].delete_function.assert_called_once_with(
            FunctionName=f"ml-dev-connector-{SHORT_ID}-ingest"
        )
        # Both SQS queues removed (ingestion + Tier-1 DLQ; no Tier-2).
        assert clients["sqs"].delete_queue.call_count == 2
        # EventBridge target removed then rule deleted.
        clients["events"].remove_targets.assert_called_once()
        clients["events"].delete_rule.assert_called_once_with(
            Name=f"ml-dev-connector-{SHORT_ID}-rule"
        )
        # IAM role removed.
        clients["iam"].delete_role.assert_called_once_with(
            RoleName=f"ml-dev-connector-{SHORT_ID}-role"
        )
        # Error alarm + S3 inventory removed (name-based teardown).
        clients["cloudwatch"].delete_alarms.assert_called_once()
        clients["s3"].delete_bucket_inventory_configuration.assert_called_once()
        # ESM never got a UUID, so no ESM delete attempted.
        clients["lambda_client"].delete_event_source_mapping.assert_not_called()

    def test_early_queue_failure_rolls_back_only_created_queues(self, _sleep):
        clients = _make_clients()
        # Fail on the second queue (ingestion); the Tier-1 DLQ already exists.
        clients["sqs"].create_queue.side_effect = [
            {"QueueUrl": _QUEUE_DATA[0][0]},
            Exception("SQS boom"),
        ]
        provisioner = _make_provisioner(clients)

        with pytest.raises(Exception, match="SQS boom"):
            provisioner.provision_connector(**_PROVISION_KWARGS)

        # Only the created Tier-1 DLQ is torn down; nothing else was created yet.
        assert clients["sqs"].delete_queue.call_count == 1
        clients["lambda_client"].delete_function.assert_not_called()
        clients["lambda_client"].create_function.assert_not_called()
        clients["events"].delete_rule.assert_not_called()

    def test_missing_version_artifact_raises_no_shared_fallback(self, _sleep):
        """Without a published version artifact there is NO shared-Lambda
        fallback — provisioning refuses before creating anything."""
        clients = _make_clients()
        provisioner = _make_provisioner(clients)

        kwargs = dict(_PROVISION_KWARGS)
        kwargs.pop("version_s3_bucket")
        kwargs.pop("version_s3_key")

        with pytest.raises(ValueError, match="version artifact"):
            provisioner.provision_connector(**kwargs)

        # Nothing was created — the guard trips before any AWS call.
        clients["sqs"].create_queue.assert_not_called()
        clients["lambda_client"].create_function.assert_not_called()
        clients["iam"].create_role.assert_not_called()

    def test_successful_provision_does_not_roll_back(self, _sleep):
        clients = _make_clients()
        provisioner = _make_provisioner(clients)

        result = provisioner.provision_connector(
            **_PROVISION_KWARGS,
            health_sns_topic_arn="",
            inventory_destination_bucket="",
        )

        # Returned the provisioned resource identifiers.
        assert result["sqsQueueUrl"] == _QUEUE_DATA[1][0]
        assert result["eventBridgeRuleName"] == f"ml-dev-connector-{SHORT_ID}-rule"
        # No Tier-2 queue is provisioned.
        assert "dlqTier2Url" not in result
        assert "dlqTier2Arn" not in result
        assert result["lambdaFunctionName"] == f"ml-dev-connector-{SHORT_ID}-ingest"
        assert result["eventSourceMappingUUID"] == "esm-uuid-12345"
        # No teardown happened on the happy path.
        clients["sqs"].delete_queue.assert_not_called()
        clients["lambda_client"].delete_function.assert_not_called()
        clients["events"].delete_rule.assert_not_called()
        clients["iam"].delete_role.assert_not_called()
