"""A satellite hosting a runtime-model location is never decommissioned (satellite side).

Covers the guard itself, the DELETE route (with and without ``force``), the worker's checks before
force/grace and again immediately before deletion, and the race with a location attach.
"""

from __future__ import annotations

import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

_src = Path(__file__).resolve().parents[2] / "src"
for p in (str(_src), str(_src / "config")):
    if p not in sys.path:
        sys.path.insert(0, p)

CONFIG = "test-config"
RUNTIME = "ml-dev-models-runtime"
TENANT = "PLATFORM"
SAT = "sat-ml-1"
REGION, ACCOUNT = "eu-central-1", "210987654321"
SK = f"SATELLITE#region#{REGION}#account#{ACCOUNT}"
EXTENSION = {"location_id": "loc-eu-central-1-a", "external_id": "e" * 64}


@pytest.fixture
def aws(monkeypatch):
    for k, v in {
        "CONFIG_TABLE_NAME": CONFIG,
        "ENVIRONMENT": "dev",
        "RESOURCE_PREFIX": "ml",
        "PRIMARY_ACCOUNT_ID": "999999999999",
        "PRIMARY_REGION": "us-east-1",
        "EVENT_BUS_NAME": "ml-dev-events",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "POWERTOOLS_SERVICE_NAME": "config",
        "POWERTOOLS_METRICS_NAMESPACE": "ConfigService",
        "SATELLITE_MANAGER_STATE_MACHINE_ARN": "",
        "MODELS_RUNTIME_TABLE_NAME": RUNTIME,
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=CONFIG,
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
        ddb.create_table(
            TableName=RUNTIME,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "attached_satellite_ref", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "satellite-attachment-index",
                    "KeySchema": [{"AttributeName": "attached_satellite_ref", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ddb


def _config():
    return boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG)


def _satellite(status: str = "active", **extra) -> dict:
    item = {
        "PK": f"TENANT#{TENANT}",
        "SK": SK,
        "satellite_id": SAT,
        "tenant_id": TENANT,
        "region": REGION,
        "account_id": ACCOUNT,
        "type": "same-account",
        "status": status,
        "active_connectors": Decimal(0),
        "active_pipelines": Decimal(0),
        **extra,
    }
    _config().put_item(Item=item)
    return item


def _location(attachment: str, status: str = "enabled") -> None:
    item = {
        "PK": {"S": "LOCATION#loc-eu-central-1-a"},
        "SK": {"S": "LOCATION"},
        "location_id": {"S": "loc-eu-central-1-a"},
        "status": {"S": status},
        "satellite_attachment": {"S": attachment},
    }
    if attachment == "attached":
        item["attached_satellite_ref"] = {"S": f"{TENANT}#{SAT}"}
    boto3.client("dynamodb", region_name="us-east-1").put_item(TableName=RUNTIME, Item=item)


def _status() -> str:
    return _config().get_item(Key={"PK": f"TENANT#{TENANT}", "SK": SK})["Item"]["status"]


# ── the guard ─────────────────────────────────────────────────────────────


def test_the_extension_or_an_attached_location_blocks(aws) -> None:
    from infra.model_location_guard import model_location_blockers

    assert model_location_blockers(_satellite()) == []
    assert model_location_blockers(_satellite(model_runtime=EXTENSION)) == ["loc-eu-central-1-a"]
    _location("attached", status="cleanup_abandoned")
    assert model_location_blockers(_satellite()) == ["loc-eu-central-1-a"]


def test_a_released_tombstone_does_not_block(aws) -> None:
    from infra.model_location_guard import model_location_blockers

    _location("released", status="decommissioned")
    assert model_location_blockers(_satellite()) == []


def test_an_unreadable_runtime_table_blocks(aws) -> None:
    from infra.model_location_guard import ModelLocationAttachedError, model_location_blockers

    with pytest.raises(ModelLocationAttachedError):
        model_location_blockers(_satellite(), table_name="no-such-table")


# ── the route ─────────────────────────────────────────────────────────────


def _delete(query: dict | None = None) -> dict:
    import api.routes.decommission_satellite as ds
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver
    from infra.satellite_repository import SatelliteRepository

    from shared_utilities import register_exception_handlers

    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    ds._repository = SatelliteRepository(CONFIG)
    resolver.delete("/settings/regions/<satellite_id>")(ds.decommission_satellite)
    event = {
        "httpMethod": "DELETE",
        "path": f"/settings/regions/{SAT}",
        "resource": f"/settings/regions/{SAT}",
        "queryStringParameters": query,
        "headers": {},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {"stage": "test", "requestId": "r", "identity": {}},
    }

    class Ctx:
        tenant_id, user_id, correlation_id = TENANT, "admin", "c"

    with patch("api.routes.decommission_satellite.get_current_context", return_value=Ctx()):
        out = resolver.resolve(event, {})
    return {"statusCode": out["statusCode"], "body": json.loads(out["body"])}


@pytest.mark.parametrize("query", [None, {"force": "true"}])
def test_the_route_refuses_while_a_location_is_attached_with_or_without_force(aws, query) -> None:
    _satellite(model_runtime=EXTENSION)
    resp = _delete(query)
    assert resp["statusCode"] == 409, resp
    assert resp["body"]["error"]["code"] == "MODEL_LOCATION_ATTACHED"
    assert "loc-eu-central-1-a" in resp["body"]["error"]["message"]
    assert "e" * 64 not in json.dumps(resp)  # the extension's secret never leaves
    assert _status() == "active"


def test_the_route_decommissions_a_satellite_without_a_location(aws) -> None:
    _satellite()
    _location("released", status="decommissioned")
    assert _delete()["statusCode"] == 202
    assert _status() == "decommissioning"


def test_an_attach_and_a_decommission_cannot_both_succeed(aws) -> None:
    """begin_decommission requires no extension; an attach requires active and no extension."""
    from infra.satellite_repository import SatelliteRepository

    _satellite(model_runtime=EXTENSION)
    assert SatelliteRepository(CONFIG).begin_decommission(TENANT, REGION, ACCOUNT) is None
    assert _status() == "active"


# ── the worker ────────────────────────────────────────────────────────────


def _decommission(**kw):
    from workers.satellite_manager.decommission import decommission_satellite

    # CONFIG_TABLE_NAME is read at import; another suite may have imported the module first
    # under a different table, so the worker is pointed at this suite's table explicitly.
    with (
        patch("workers.satellite_manager.decommission.publish_event"),
        patch("workers.satellite_manager.decommission.CONFIG_TABLE_NAME", CONFIG),
    ):
        return decommission_satellite(
            satellite_id=SAT, region=REGION, account_id=ACCOUNT, tenant_id=TENANT, **kw
        )


@pytest.mark.parametrize("force", [False, True])
def test_the_worker_refuses_before_force_or_grace(aws, force) -> None:
    from infra.model_location_guard import ModelLocationAttachedError

    _satellite(model_runtime=EXTENSION)
    with pytest.raises(ModelLocationAttachedError):
        _decommission(force=force, grace_period_seconds=3600)
    assert _status() == "active"


def test_an_attach_during_the_grace_period_is_caught_before_deletion(aws) -> None:
    from infra.model_location_guard import ModelLocationAttachedError

    _satellite(status="decommissioning", decommission_started_at=str(time.time() - 7200))
    _location("attached")  # landed during the grace period by a path that ignored the status
    with pytest.raises(ModelLocationAttachedError):
        _decommission(force=False, grace_period_seconds=3600)
    # Nothing was deleted, so the satellite returns to active rather than failed.
    assert _status() == "active"


# ── a foundation shared with another owner's satellite ──────────────────────


def test_a_shared_regional_foundation_is_kept_for_the_other_satellite(aws) -> None:
    """A tenant's region and the PLATFORM satellite in the same account and region share one
    foundation (it is named by account and region). Decommissioning one releases its record
    and deletes nothing regional while the other is live."""
    _satellite()
    _config().put_item(
        Item={
            "PK": "TENANT#default",
            "SK": SK,
            "entity_type": "SATELLITE",
            "satellite_id": "sat-tenant-1",
            "tenant_id": "default",
            "region": REGION,
            "account_id": ACCOUNT,
            "status": "active",
        }
    )
    _config().update_item(
        Key={"PK": f"TENANT#{TENANT}", "SK": SK},
        UpdateExpression="SET entity_type = :e",
        ExpressionAttributeValues={":e": "SATELLITE"},
    )
    from workers.satellite_manager import decommission as d

    with (
        patch.object(d, "publish_event"),
        patch.object(d, "CONFIG_TABLE_NAME", CONFIG),
        patch.object(d, "delete_buckets") as buckets,
        patch.object(d, "delete_event_bus") as bus,
        patch.object(d, "delete_per_connector_resources") as connectors,
    ):
        out = d.decommission_satellite(SAT, REGION, ACCOUNT, TENANT, force=True)
    assert out["status"] == "decommissioned"
    assert out["foundation_kept_for"] == ["sat-tenant-1"]
    buckets.assert_not_called()
    bus.assert_not_called()
    connectors.assert_not_called()
    assert _status() == "decommissioned"
