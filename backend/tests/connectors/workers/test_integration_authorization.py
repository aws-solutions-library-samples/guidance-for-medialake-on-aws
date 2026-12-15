"""The consumer that shows 'reconnect' on connectors whose integration lost its sign-in.

DynamoDB is moto; the health path is the shared publisher, patched.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")

from connectors.domain.integration_authorization import (  # noqa: E402
    AuthorizationChange,
    parse_event,
    references_integration,
)
from connectors.workers.integration_authorization import handler as h  # noqa: E402

TABLE = "test-connectors"
TENANT = "t1"
INT = "int-box-1"
LOST_AT = "2026-12-09T10:00:00+00:00"
SIGNED_IN_AT = "2026-12-09T11:00:00+00:00"


def lost_event(integration=INT, tenant=TENANT, at=LOST_AT, reason="invalid_grant"):
    return {
        "source": "media-lake.integrations",
        "detail-type": "IntegrationAuthorizationLost",
        "detail": {
            "tenant_id": tenant,
            "integration_id": integration,
            "provider": "box",
            "reason": reason,
            "occurred_at": at,
        },
    }


def signed_in_event(integration=INT, tenant=TENANT, at=SIGNED_IN_AT, reason="oauth_sign_in"):
    return {
        "source": "media-lake.integrations",
        "detail-type": "CredentialRotated",
        "detail": {
            "tenant_id": tenant,
            "integration_id": integration,
            "reason": reason,
            "occurred_at": at,
        },
    }


class TestParse:
    def test_lost(self):
        change = parse_event(lost_event())
        assert change == AuthorizationChange(
            TENANT, INT, True, "2026-12-09T10:00:00.000000Z", "invalid_grant", provider="box"
        )

    def test_lost_carries_what_the_notice_names(self):
        event = lost_event()
        event["detail"].update(
            event_id="evt-1", integration_name="newsroom-box", account_login="a@example.com"
        )
        change = parse_event(event)
        assert (change.event_id, change.integration_name, change.provider) == (
            "evt-1",
            "newsroom-box",
            "box",
        )
        assert change.account_login == "a@example.com"

    def test_a_sign_in_rotation(self):
        change = parse_event(signed_in_event())
        assert change is not None and change.lost is False

    @pytest.mark.parametrize(
        "event",
        [
            signed_in_event(reason=""),  # a person's rotation
            signed_in_event(reason="scheduled"),
            {**lost_event(), "source": "media-lake.connectors"},
            {**lost_event(), "detail-type": "Other"},
            lost_event(integration=""),
            lost_event(tenant=""),
            lost_event(at="not a time"),
            {"source": "media-lake.integrations", "detail-type": "IntegrationAuthorizationLost"},
        ],
    )
    def test_anything_else_is_ignored(self, event):
        assert parse_event(event) is None

    def test_times_are_compared_in_one_spelling(self):
        a = parse_event(lost_event(at="2026-12-09T10:00:00Z"))
        b = parse_event(lost_event(at="2026-12-09T12:00:00+02:00"))
        assert a.at == b.at


class TestContract:
    def test_the_contracts_valid_fixture_is_read_as_lost(self):
        path = (
            Path(__file__).resolve().parents[4]
            / "contracts"
            / "events"
            / "fixtures"
            / "integration-authorization-lost.valid.json"
        )
        change = parse_event(json.loads(path.read_text()))
        assert change is not None and change.lost
        assert (change.tenant_id, change.integration_id) == (
            "tnt_0123456789abcdef",
            "int-0123456789ab",
        )

    def test_a_storage_failure_reason_is_lost_too(self):
        assert parse_event(lost_event(reason="token_storage_failed")).lost


class TestReferences:
    def test_a_setting_or_a_list_naming_it(self):
        assert references_integration({"integrationId": INT}, INT)
        assert references_integration({"integrationIds": ["x", f" {INT} "]}, INT)

    def test_other_settings_do_not(self):
        assert not references_integration({"integrationId": "other", "n": 3}, INT)
        assert not references_integration({}, INT)
        assert not references_integration(None, INT)


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("CONNECTORS_TABLE", TABLE)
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
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(h, "_dynamodb", boto3.resource("dynamodb", region_name="us-east-1"))
        yield created


def _connector(table, cid, tenant=TENANT, status="active", **config):
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant}#CONNECTOR#{cid}",
            "SK": "INFO",
            "GSI1PK": f"TENANT#{tenant}",
            "GSI1SK": f"CONNECTOR#{cid}",
            "connector_id": cid,
            "tenant_id": tenant,
            "status": status,
            "config": config,
        }
    )


def _item(table, cid, tenant=TENANT):
    return table.get_item(Key={"PK": f"TENANT#{tenant}#CONNECTOR#{cid}", "SK": "INFO"})["Item"]


@pytest.fixture
def published():
    with patch.object(h, "publish_detail") as publish:
        yield publish


class _Context:
    function_name = "connector-integration-authorization"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:f"
    aws_request_id = "req-1"


def _health(published):
    """The ``ConnectorHealthChanged`` publishes (the reconnect notice is a separate event)."""
    return [c for c in published.call_args_list if c.args[1] == "ConnectorHealthChanged"]


def _notices(published):
    return [c for c in published.call_args_list if c.args[1] == "IntegrationReconnectRequired"]


def _name(table, cid, name):
    table.update_item(
        Key={"PK": f"TENANT#{TENANT}#CONNECTOR#{cid}", "SK": "INFO"},
        UpdateExpression="SET #n = :n",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":n": name},
    )


def run(event):
    return h.handler(event, _Context())


class TestLost:
    def test_marks_every_connector_of_the_tenant_that_names_the_integration(self, table, published):
        _connector(table, "c1", integrationId=INT)
        _connector(table, "c2", integrationIds=["x", INT])
        _connector(table, "c3", integrationId="another")
        _connector(table, "c4", tenant="t2", integrationId=INT)  # another tenant
        _connector(table, "c5", status="deleted", integrationId=INT)

        result = h.apply(parse_event(lost_event()))

        assert result["changed"] == 2
        for cid in ("c1", "c2"):
            assert _item(table, cid)["authorization"] == {
                "state": "lost",
                "integration_id": INT,
                "at": "2026-12-09T10:00:00.000000Z",
            }
        for cid, tenant in (("c3", TENANT), ("c4", "t2"), ("c5", TENANT)):
            assert "authorization" not in _item(table, cid, tenant)
        # The connector's own status is left alone.
        assert _item(table, "c1")["status"] == "active"

    def test_each_marked_connector_is_announced_on_the_health_path(self, table, published):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(lost_event()))
        source, detail_type, detail = _health(published)[0].args
        assert (source, detail_type) == ("media-lake.connectors", "ConnectorHealthChanged")
        assert detail["connectorId"] == "c1" and detail["tenantId"] == TENANT
        assert detail["newState"] == "RECONNECT"
        assert _health(published)[0].kwargs["tenant_id"] == TENANT

    def test_nothing_secret_or_provider_worded_is_stored(self, table, published):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(lost_event(reason="token_storage_failed")))
        assert set(_item(table, "c1")["authorization"]) == {"state", "integration_id", "at"}

    def test_a_redelivery_changes_nothing_new_and_an_older_event_does_not_win(
        self, table, published
    ):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(lost_event(at="2026-12-09T10:00:00Z")))
        h.apply(parse_event(lost_event(at="2026-12-09T10:00:00Z")))  # same: idempotent
        older = h.apply(parse_event(lost_event(at="2026-12-09T09:00:00Z")))
        assert older["changed"] == 0
        assert _item(table, "c1")["authorization"]["at"] == "2026-12-09T10:00:00.000000Z"

    def test_a_connector_with_no_reference_is_untouched_and_gets_no_health_event(
        self, table, published
    ):
        _connector(table, "c1", integrationId="another")
        assert h.apply(parse_event(lost_event()))["changed"] == 0
        assert _health(published) == []

    def test_a_large_tenant_is_read_across_pages(self, table, published):
        for i in range(30):
            _connector(table, f"c{i:02d}", integrationId=INT, blob="x" * 30000)
        assert h.apply(parse_event(lost_event()))["changed"] == 30  # > 1 MB: paged


class TestReconnectNotice:
    """One ``IntegrationReconnectRequired`` per loss, naming the connectors that use it."""

    def _lost(self, **detail):
        event = lost_event()
        event["detail"].update(
            event_id="evt-1", integration_name="newsroom-box", account_login="a@example.com"
        )
        event["detail"].update(detail)
        return parse_event(event)

    def test_it_lists_the_connectors_that_use_the_integration_sorted_by_name(
        self, table, published
    ):
        _connector(table, "c1", integrationId=INT)
        _name(table, "c1", "Zeta")
        _connector(table, "c2", integrationIds=[INT])
        _name(table, "c2", "alpha")
        _connector(table, "c3", integrationId="another")
        _connector(table, "c4", tenant="t2", integrationId=INT)
        _connector(table, "c5", status="deleted", integrationId=INT)

        h.apply(self._lost())

        (call,) = _notices(published)
        source, detail_type, detail = call.args
        assert (source, detail_type) == ("media-lake.connectors", "IntegrationReconnectRequired")
        assert call.kwargs["tenant_id"] == TENANT
        assert detail["connector_count"] == 2
        assert detail["connectors"] == [
            {"connector_id": "c2", "name": "alpha"},
            {"connector_id": "c1", "name": "Zeta"},
        ]
        assert detail["integration_id"] == INT
        assert (detail["integration_name"], detail["provider"]) == ("newsroom-box", "box")
        assert detail["account_login"] == "a@example.com"
        assert detail["reason"] == "invalid_grant"

    def test_an_integration_no_connector_uses_is_still_announced(self, table, published):
        _connector(table, "c1", integrationId="another")
        h.apply(self._lost())
        (call,) = _notices(published)
        assert call.args[2]["connector_count"] == 0 and call.args[2]["connectors"] == []

    def test_its_id_derives_from_the_loss_event_so_a_redelivery_is_the_same_notice(
        self, table, published
    ):
        _connector(table, "c1", integrationId=INT)
        h.apply(self._lost())
        h.apply(self._lost())
        first, second = (c.args[2]["event_id"] for c in _notices(published))
        assert first == second == "reconnect:evt-1"

    def test_a_loss_without_an_event_id_leaves_the_id_to_the_publisher(self, table, published):
        h.apply(parse_event(lost_event()))
        assert "event_id" not in _notices(published)[0].args[2]

    def test_a_long_list_is_cut_and_the_count_stays_true(self, table, published):
        for i in range(h.MAX_NOTICE_CONNECTORS + 3):
            _connector(table, f"c{i:03d}", integrationId=INT)
        h.apply(self._lost())
        detail = _notices(published)[0].args[2]
        assert detail["connector_count"] == h.MAX_NOTICE_CONNECTORS + 3
        assert len(detail["connectors"]) == h.MAX_NOTICE_CONNECTORS

    def test_a_sign_in_publishes_no_notice(self, table, published):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(signed_in_event()))
        assert _notices(published) == []

    def test_a_bus_that_refuses_the_notice_fails_the_record_for_retry(
        self, table, published, monkeypatch
    ):
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        published.return_value = None
        _connector(table, "c1", integrationId=INT)
        assert run(_sqs(lost_event(), ids=["m1"])) == {
            "batchItemFailures": [{"itemIdentifier": "m1"}]
        }

    def test_the_event_validates_against_its_contract(self, table, published):
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012

        events = Path(__file__).resolve().parents[4] / "contracts" / "events"
        registry = Registry().with_resources(
            (
                path.name,
                Resource.from_contents(
                    json.loads(path.read_text()), default_specification=DRAFT202012
                ),
            )
            for path in events.glob("*.schema.json")
        )
        schema = json.loads((events / "integration-reconnect-required.schema.json").read_text())
        _connector(table, "c1", integrationId=INT)
        h.apply(self._lost())
        _, detail_type, detail = _notices(published)[0].args
        envelope = {
            "detail-type": detail_type,
            "source": "media-lake.connectors",
            # What the publisher adds on top of the business payload.
            "detail": {**detail, "timestamp": "2026-12-09T10:00:01Z"},
        }
        Draft202012Validator(schema, registry=registry).validate(envelope)


class TestSignedInAgain:
    def test_clears_the_marker_for_that_integration(self, table, published):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(lost_event()))
        result = h.apply(parse_event(signed_in_event()))
        assert result["changed"] == 1
        assert "authorization" not in _item(table, "c1")
        assert _health(published)[-1].args[2]["newState"] == "OK"

    def test_leaves_a_marker_for_another_integration(self, table, published):
        _connector(table, "c1", integrationId=INT, other="int-2")
        h.apply(parse_event(lost_event(integration="int-2")))
        assert h.apply(parse_event(signed_in_event()))["changed"] == 0
        assert _item(table, "c1")["authorization"]["integration_id"] == "int-2"

    def test_an_older_sign_in_does_not_clear_a_newer_loss(self, table, published):
        _connector(table, "c1", integrationId=INT)
        h.apply(parse_event(lost_event(at="2026-12-09T12:00:00Z")))
        assert h.apply(parse_event(signed_in_event(at="2026-12-09T11:00:00Z")))["changed"] == 0
        assert "authorization" in _item(table, "c1")

    def test_nothing_to_clear_is_not_an_error(self, table, published):
        _connector(table, "c1", integrationId=INT)
        assert h.apply(parse_event(signed_in_event()))["changed"] == 0
        published.assert_not_called()


def _sqs(*events, ids=None):
    return {
        "Records": [
            {"messageId": (ids or [f"m{i}" for i in range(len(events))])[i], "body": json.dumps(e)}
            for i, e in enumerate(events)
        ]
    }


class TestHandler:
    def test_ignores_other_events(self, table, published):
        other = {"source": "x", "detail-type": "y", "detail": {}}
        assert run(_sqs(other)) == {"batchItemFailures": []}
        published.assert_not_called()

    def test_applies_a_batch_in_order(self, table, published):
        _connector(table, "c1", integrationId=INT)
        assert run(_sqs(lost_event(), signed_in_event())) == {"batchItemFailures": []}
        assert "authorization" not in _item(table, "c1")

    def test_a_failing_record_is_reported_and_its_neighbour_still_runs(self, table, published):
        _connector(table, "c1", integrationId=INT)
        bad = {"messageId": "bad", "body": "{not json"}
        batch = {"Records": [bad, *_sqs(lost_event(), ids=["ok"])["Records"]]}
        assert run(batch) == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
        assert _item(table, "c1")["authorization"]["state"] == "lost"

    def test_a_store_failure_is_reported_for_retry(self, table, published):
        _connector(table, "c1", integrationId=INT)
        with patch.object(h, "_tenant_connectors", side_effect=RuntimeError("throttled")):
            assert run(_sqs(lost_event(), ids=["m1"])) == {
                "batchItemFailures": [{"itemIdentifier": "m1"}]
            }
