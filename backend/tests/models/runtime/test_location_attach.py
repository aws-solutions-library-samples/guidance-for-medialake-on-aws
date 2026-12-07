"""Attaching a runtime-model location to a PLATFORM satellite.

Both records live in home: the satellite's ``model_runtime`` extension in the config table and the
``LOCATION#`` item in the runtime table, written in one transaction.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

from models.runtime.api.models import LocationResponse
from models.runtime.errors import ErrorCode, StateError
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.entities import Location, SatelliteRef
from models.runtime.state.enums import LocationKind, LocationStatus, SatelliteAttachment
from models.runtime.state.location_attach import (
    AttachRequest,
    ModelRuntimeExtension,
    plan_attach,
    redact,
)

RUNTIME = "ml-dev-models-runtime"
CONFIG = "ml-dev-config"
NOW = datetime(2026, 11, 12, 6, 0, tzinfo=UTC)
SAT_EXTERNAL_ID = "satellite-external-id-0123456789abcdef"


def _satellite(**over: Any) -> dict[str, Any]:
    item = {
        "PK": "TENANT#PLATFORM",
        "SK": "SATELLITE#region#eu-central-1#account#210987654321",
        "entity_type": "SATELLITE",
        "satellite_id": "sat-1",
        "tenant_id": "PLATFORM",
        "region": "eu-central-1",
        "account_id": "210987654321",
        "type": "cross-account-cross-region",
        "status": "active",
        "provisioning_role_arn": "arn:aws:iam::210987654321:role/provision",
        "execution_role_arn": "arn:aws:iam::210987654321:role/exec",
        "external_id": SAT_EXTERNAL_ID,
    }
    item.update(over)
    return {k: v for k, v in item.items() if v is not None}


@pytest.fixture
def tables(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RuntimeTable, Any]]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(RUNTIME))
        client.update_time_to_live(
            TableName=RUNTIME, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        client.create_table(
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
        config = boto3.resource("dynamodb", region_name="eu-west-1").Table(CONFIG)
        yield RuntimeTable(RUNTIME, client=client), config


def _attach(table: RuntimeTable, config: Any, sat: dict[str, Any], **request: Any) -> Location:
    config.put_item(Item=sat)
    plan = plan_attach(
        AttachRequest(
            location_id=request.pop("location_id", "loc-eu-central-1-a"),
            satellite_id="sat-1",
            **request,
        ),
        sat,
        actor="admin-1",
        now=NOW,
    )
    return table.attach_location(plan, satellite_table=CONFIG)


def test_attach_writes_the_extension_and_the_location_together(tables) -> None:
    table, config = tables
    location = _attach(table, config, _satellite(), network_profile="private-default")
    stored = table.get_location("loc-eu-central-1-a")
    assert stored is not None and stored == location
    assert stored.kind == LocationKind.SATELLITE and stored.status == LocationStatus.REGISTERING
    assert stored.satellite_ref == SatelliteRef(tenant_id="PLATFORM", satellite_id="sat-1")
    assert stored.satellite_attachment == SatelliteAttachment.ATTACHED
    assert stored.attached_satellite_ref == "PLATFORM#sat-1"
    # Account and region exist once: on the satellite record.
    assert stored.account_id is None and stored.region is None
    sat = config.get_item(Key={"PK": "TENANT#PLATFORM", "SK": _satellite()["SK"]})["Item"]
    ext = ModelRuntimeExtension.model_validate(sat["model_runtime"])
    assert ext.location_id == "loc-eu-central-1-a" and ext.network_profile == "private-default"
    assert ext.attached_by == "admin-1"
    # A new external ID, never the satellite's, stored only on the extension.
    assert len(ext.external_id) == 64 and ext.external_id != SAT_EXTERNAL_ID
    raw_location = json.dumps(
        table.client.get_item(
            TableName=RUNTIME,
            Key={"PK": {"S": "LOCATION#loc-eu-central-1-a"}, "SK": {"S": "LOCATION"}},
        )["Item"]
    )
    assert ext.external_id not in raw_location and "arn:aws" not in raw_location
    assert sat["external_id"] == SAT_EXTERNAL_ID  # the satellite's own is untouched


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"tenant_id": "tenant-a", "PK": "TENANT#tenant-a"}, ErrorCode.SATELLITE_NOT_PLATFORM),
        ({"partition": "aws-cn"}, ErrorCode.PARTITION_UNSUPPORTED),
        ({"status": "pending"}, ErrorCode.SATELLITE_NOT_ACTIVE),
        ({"status": "decommissioning"}, ErrorCode.SATELLITE_NOT_ACTIVE),
        ({"model_runtime": {"location_id": "loc-x"}}, ErrorCode.SATELLITE_ALREADY_ATTACHED),
    ],
)
def test_attach_refuses_a_satellite_that_cannot_host(tables, over, code) -> None:
    table, config = tables
    with pytest.raises(StateError) as exc:
        _attach(table, config, _satellite(**over))
    assert exc.value.code == code
    assert table.get_location("loc-eu-central-1-a") is None


def test_a_satellite_that_changed_after_the_read_is_refused_and_nothing_is_written(tables) -> None:
    table, config = tables
    sat = _satellite()
    config.put_item(Item=sat)
    plan = plan_attach(AttachRequest("loc-eu-central-1-a", "sat-1"), sat, actor="a", now=NOW)
    config.update_item(
        Key={"PK": sat["PK"], "SK": sat["SK"]},
        UpdateExpression="SET #s = :d",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":d": "decommissioning"},
    )
    with pytest.raises(StateError) as exc:
        table.attach_location(plan, satellite_table=CONFIG)
    assert exc.value.code == ErrorCode.SATELLITE_NOT_ACTIVE
    assert table.get_location("loc-eu-central-1-a") is None


def test_a_taken_location_id_leaves_the_satellite_unattached(tables) -> None:
    table, config = tables
    _attach(table, config, _satellite())
    other = _satellite(
        satellite_id="sat-2",
        SK="SATELLITE#region#eu-south-2#account#210987654321",
        region="eu-south-2",
    )
    with pytest.raises(StateError) as exc:
        _attach(table, config, other)
    assert exc.value.code == ErrorCode.LOCATION_EXISTS
    item = config.get_item(Key={"PK": other["PK"], "SK": other["SK"]})["Item"]
    assert "model_runtime" not in item


@pytest.mark.parametrize("location_id", ["home", "Loc-EU", "eu-central-1", "loc-"])
def test_a_malformed_or_reserved_location_id_is_refused(location_id: str) -> None:
    with pytest.raises(StateError) as exc:
        plan_attach(AttachRequest(location_id, "sat-1"), _satellite(), actor="a", now=NOW)
    assert exc.value.code == ErrorCode.PLACEMENT_INVALID


def test_a_satellite_location_cannot_store_account_or_region() -> None:
    ref = SatelliteRef(tenant_id="PLATFORM", satellite_id="sat-1")
    with pytest.raises(ValidationError, match="reads account and region"):
        Location(
            location_id="loc-eu-central-1-a",
            kind=LocationKind.SATELLITE,
            satellite_ref=ref,
            satellite_attachment=SatelliteAttachment.ATTACHED,
            attached_satellite_ref=ref.ref,
            account_id="210987654321",
        )


def test_no_role_arn_external_id_or_key_arn_leaves_through_a_response_or_a_log(tables) -> None:
    table, config = tables
    location = _attach(table, config, _satellite())
    body = json.dumps(LocationResponse.from_location(location).model_dump(mode="json"))
    assert "arn:aws" not in body and SAT_EXTERNAL_ID not in body
    ext = ModelRuntimeExtension(
        location_id="loc-eu-central-1-a",
        external_id="e" * 64,
        location_role_arn="arn:aws:iam::210987654321:role/ml-dev-modelctl-eu-central-1-location",
        signing_key_arn="arn:aws:kms:eu-central-1:210987654321:key/abc",
        kms_key_arns={"io": "arn:aws:kms:eu-central-1:210987654321:key/def"},
        attached_at="2026-11-12T06:00:00Z",
        attached_by="a",
    )
    logged = json.dumps(redact({"satellite": _satellite(), "model_runtime": ext.model_dump()}))
    assert "arn:aws" not in logged and "e" * 64 not in logged and SAT_EXTERNAL_ID not in logged
