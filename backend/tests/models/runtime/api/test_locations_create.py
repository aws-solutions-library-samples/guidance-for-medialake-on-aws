"""``POST /models/runtime/locations`` and the satellite-backed reads."""

from __future__ import annotations

import json
from typing import Any

import boto3
import pytest

from models.runtime.api import deps
from models.runtime.infra.satellite_directory import SatelliteDirectory

from .conftest import PLATFORM_ADMIN, TENANT_ADMIN

CONFIG = "ml-dev-config"
SK = "SATELLITE#region#eu-central-1#account#210987654321"
SAT_EXTERNAL_ID = "satellite-own-external-id-0123456789"


@pytest.fixture
def config(table, monkeypatch) -> Any:  # noqa: ANN001 — the API conftest's moto runtime table
    client = boto3.client("dynamodb", region_name="eu-west-1")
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
    directory = SatelliteDirectory(CONFIG, client=client)
    monkeypatch.setattr(deps, "satellites", lambda: directory)
    return boto3.resource("dynamodb", region_name="eu-west-1").Table(CONFIG)


def _satellite(config, **over) -> dict:  # noqa: ANN001
    item = {
        "PK": "TENANT#PLATFORM",
        "SK": SK,
        "satellite_id": "sat-1",
        "tenant_id": "PLATFORM",
        "region": "eu-central-1",
        "account_id": "210987654321",
        "type": "cross-account-cross-region",
        "status": "active",
        "provisioning_role_arn": "arn:aws:iam::210987654321:role/provision",
        "external_id": SAT_EXTERNAL_ID,
        **over,
    }
    config.put_item(Item=item)
    return item


BODY = {
    "locationId": "loc-eu-central-1-a",
    "satelliteId": "sat-1",
    "drivers": [{"id": "sagemaker-async", "versionRange": ">=1 <2"}],
    "residency": {"jurisdictions": ["EU"], "tags": ["gdpr"]},
    "networkProfile": "private-default",
}


def _create(invoke, body=BODY, key="loc-1", permissions=PLATFORM_ADMIN):  # noqa: ANN001
    return invoke("POST", "/models/runtime/locations", permissions=permissions, key=key, body=body)


def test_create_attaches_and_the_read_shows_the_satellite_account_and_region(
    invoke, config, runtime_api
) -> None:
    _satellite(config)
    resp = _create(invoke)
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"] == {"locationId": "loc-eu-central-1-a", "status": "registering"}
    got = invoke("GET", "/models/runtime/locations/loc-eu-central-1-a", permissions=PLATFORM_ADMIN)
    assert got["statusCode"] == 200, got
    data = got["body"]["data"]
    assert (data["kind"], data["accountId"], data["region"]) == (
        "satellite",
        "210987654321",
        "eu-central-1",
    )
    assert data["satelliteAttachment"] == "attached" and data["status"] == "registering"
    assert data["residency"] == {"jurisdictions": ["EU"], "tags": ["gdpr"]}
    for r in (resp, got):
        raw = json.dumps(r)
        assert "arn:aws" not in raw and SAT_EXTERNAL_ID not in raw and "externalId" not in raw
    item = config.get_item(Key={"PK": "TENANT#PLATFORM", "SK": SK})["Item"]
    assert item["model_runtime"]["location_id"] == "loc-eu-central-1-a"
    assert item["model_runtime"]["external_id"] != SAT_EXTERNAL_ID
    assert item["model_runtime"]["external_id"] not in json.dumps(got)


def test_a_retry_replays_and_another_body_with_the_same_key_is_refused(invoke, config) -> None:
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202
    again = _create(invoke)
    assert (
        again["statusCode"] == 202 and again["body"]["data"]["locationId"] == "loc-eu-central-1-a"
    )
    other = _create(invoke, body={**BODY, "costTier": "premium"})
    assert other["statusCode"] == 409
    assert other["body"]["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


@pytest.mark.parametrize(
    ("over", "status", "code"),
    [
        ({"status": "pending"}, 409, "SATELLITE_NOT_ACTIVE"),
        ({"status": "decommissioning"}, 409, "SATELLITE_NOT_ACTIVE"),
        ({"model_runtime": {"location_id": "loc-x"}}, 409, "SATELLITE_ALREADY_ATTACHED"),
        ({"partition": "aws-cn"}, 422, "PARTITION_UNSUPPORTED"),
    ],
)
def test_create_is_refused_for_a_satellite_that_cannot_host(
    invoke, config, over, status, code
) -> None:
    _satellite(config, **over)
    resp = _create(invoke)
    assert (resp["statusCode"], resp["body"]["error"]["code"]) == (status, code), resp


def test_an_unknown_or_tenant_owned_satellite_is_not_found(invoke, config) -> None:
    _satellite(config, PK="TENANT#tenant-a", tenant_id="tenant-a")
    resp = _create(invoke)
    assert resp["statusCode"] == 404 and resp["body"]["error"]["code"] == "NOT_FOUND"


def test_a_tenant_wildcard_cannot_create_a_location(invoke, config) -> None:
    _satellite(config)
    resp = _create(invoke, permissions=TENANT_ADMIN)
    assert resp["statusCode"] == 403, resp


def test_creating_a_location_installs_nothing(invoke, config, runtime_api, builds, worker) -> None:
    """item 10 first half: a location is not a placement; no build or command starts."""
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202
    assert builds.started == [] and worker.commands == []
    assert runtime_api.list_installation_ids("loc-eu-central-1-a") == []


def test_create_needs_an_idempotency_key_and_a_well_formed_id(invoke, config) -> None:
    _satellite(config)
    assert _create(invoke, key=None)["statusCode"] == 400
    bad = _create(invoke, body={**BODY, "locationId": "home"})
    assert bad["statusCode"] == 400 and bad["body"]["error"]["code"] == "VALIDATION_ERROR"
