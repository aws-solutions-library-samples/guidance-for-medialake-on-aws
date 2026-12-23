"""The health worker and the liveness probe leave an ``awaiting_setup`` connector alone.

Such a connector is built but has nothing to verify until the customer deploys their side
and a passing setup check makes it ``active``. A health alarm must not turn it ``active`` or
``error``, and the probe must not report its missing route and queue as a broken config.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from connectors.domain.keys import connector_pk, status_gsi2pk
from connectors.workers.health import handler as health
from connectors.workers.liveness_probe import handler as probe

TABLE = "test-connectors"
TENANT = "t1"
CONNECTOR = "c1"
NOW = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        created = ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(health, "dynamodb", ddb)
        monkeypatch.setattr(health, "CONNECTORS_TABLE", TABLE)
        yield created


def _put(table, status, connector_id=CONNECTOR):
    table.put_item(
        Item={
            "PK": connector_pk(TENANT, connector_id),
            "SK": "INFO",
            "connector_id": connector_id,
            "tenant_id": TENANT,
            "status": status,
            "GSI2PK": status_gsi2pk(TENANT, status),
            "health_check": {},
        }
    )


def _status(table, connector_id=CONNECTOR):
    item = table.get_item(Key={"PK": connector_pk(TENANT, connector_id), "SK": "INFO"})["Item"]
    return item["status"], item["GSI2PK"]


def _alarm(state, connector_id=CONNECTOR):
    return {
        "AlarmName": f"ml-dev-connector-{connector_id}-errors",
        "NewStateValue": state,
        "NewStateReason": "threshold",
        "AlarmDescription": f"connector_id={connector_id},tenant_id={TENANT}",
    }


class TestHealthWorker:
    @pytest.mark.parametrize("state", ["ALARM", "OK"])
    def test_an_alarm_does_not_change_an_awaiting_setup_connector(self, table, state):
        _put(table, "awaiting_setup")

        with patch.object(health, "publish_detail") as publish:
            result = health._process_alarm(_alarm(state))

        assert result["status"] == "skipped"
        assert _status(table) == ("awaiting_setup", status_gsi2pk(TENANT, "awaiting_setup"))
        publish.assert_not_called()

    @pytest.mark.parametrize(
        ("current", "state", "expected"),
        [
            ("active", "ALARM", "error"),
            ("error", "OK", "active"),
            ("active", "OK", "active"),
        ],
    )
    def test_an_alarm_still_moves_every_other_live_connector(self, table, current, state, expected):
        _put(table, current)

        with patch.object(health, "publish_detail"):
            result = health._process_alarm(_alarm(state))

        assert result.get("status") != "skipped"
        assert _status(table) == (expected, status_gsi2pk(TENANT, expected))

    def test_an_alarm_for_one_connector_leaves_an_awaiting_neighbour_alone(self, table):
        _put(table, "awaiting_setup", "c-waiting")
        _put(table, "active", "c-live")

        with patch.object(health, "publish_detail"):
            health._process_alarm(_alarm("ALARM", "c-live"))

        assert _status(table, "c-waiting")[0] == "awaiting_setup"
        assert _status(table, "c-live")[0] == "error"


class TestLivenessProbe:
    def _run(self, items):
        connectors_table = MagicMock()
        connectors_table.scan.return_value = {"Items": items}
        hr_table = MagicMock()
        hr_table.query.return_value = {"Count": 0}
        events = MagicMock()
        events.describe_rule.return_value = {"State": "ENABLED"}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = {"EventBridgeConfiguration": {}}
        cw = MagicMock()
        cw.get_metric_data.return_value = {"MetricDataResults": [{"Timestamps": [], "Values": []}]}
        summary = probe.run_probe(
            connectors_table=connectors_table,
            hr_table=hr_table,
            events_client=events,
            s3_client=s3,
            cw_client=cw,
            now=NOW,
        )
        return summary, connectors_table, events

    def _connector(self, connector_id, status):
        return {
            "connector_id": connector_id,
            "tenant_id": TENANT,
            "status": status,
            "config": {"bucketName": f"b-{connector_id}"},
        }

    def test_an_awaiting_setup_connector_is_not_probed(self):
        summary, connectors_table, events = self._run([self._connector("c-wait", "awaiting_setup")])

        # ``probed`` counts the connectors scanned; nothing was verified or written.
        assert summary["degraded"] == 0
        events.describe_rule.assert_not_called()
        connectors_table.update_item.assert_not_called()

    def test_an_active_connector_beside_it_is_still_probed(self):
        summary, connectors_table, events = self._run(
            [self._connector("c-wait", "awaiting_setup"), self._connector("c-live", "active")]
        )

        assert summary["degraded"] == 0
        events.describe_rule.assert_called_once()
        written = json.dumps(
            [str(call.kwargs.get("Key")) for call in connectors_table.update_item.call_args_list]
        )
        assert "c-live" in written
        assert "c-wait" not in written
