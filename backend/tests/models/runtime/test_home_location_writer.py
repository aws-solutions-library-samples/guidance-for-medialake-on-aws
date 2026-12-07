"""The CDK home-location writer against the 1.0c ``Location`` schema.

``infra/custom_resources/write_home_location/handler.py`` is stdlib + boto3 and lives in
the CDK tree, but what it writes is read back by ``RuntimeTable.get_location`` and served
by ``GET /models/runtime/locations``. This suite runs the real handler against a moto
``models-runtime`` table built from ``TABLE_DEFINITION`` and proves:

* the record it creates hydrates as a valid ``Location`` with the stack's facts;
* a re-run with the same properties writes nothing (``record_version`` stays put);
* a changed property updates only that field and bumps ``record_version`` by one;
* ``status`` / ``health`` set by the location rules survive an update;
* Delete removes the record, and tolerates a table that never existed;
* the API response never carries the network ids, bucket, repository or key ARN.
"""

from __future__ import annotations

import copy
import importlib.util
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import boto3
import pytest
from moto import mock_aws

from models.runtime.api.models import LocationResponse
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.table_schema import create_table_kwargs
from models.runtime.state.enums import LocationKind, LocationStatus

from .paths import REPO_ROOT

HANDLER = REPO_ROOT / "infra" / "custom_resources" / "write_home_location" / "handler.py"
TABLE = "ml-dev-models-runtime"
REGION = "eu-west-1"

PROPS: dict[str, Any] = {
    "ServiceToken": "arn:aws:lambda:eu-west-1:123456789012:function:framework",
    "TableName": TABLE,
    "Partition": "aws",
    "AccountId": "123456789012",
    "Region": REGION,
    "NetworkProfile": {
        "subnetIds": ["subnet-a", "subnet-b", "subnet-c"],
        "securityGroupId": "sg-model",
        "routeTableIds": ["rtb-a", "rtb-b", "rtb-c"],
    },
    "ArtifactBucket": "ml-dev-modelctl-artifacts-1234567-eu-west-1",
    "ImageRepository": "ml-dev-modelctl-images",
    "KmsKeyArn": "arn:aws:kms:eu-west-1:123456789012:key/abc",
    "EnabledDrivers": ["sagemaker-async"],
    "DriverVersionRange": ">=1 <2",
    "ResidencyJurisdictions": ["EU"],
    "ResidencyTags": ["gdpr"],
}


def _load_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location("write_home_location_handler", HANDLER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[ModuleType, RuntimeTable]]:
    for k, v in {
        "AWS_DEFAULT_REGION": REGION,
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name=REGION)
        client.create_table(**create_table_kwargs(TABLE))
        module = _load_handler()
        module.dynamodb = client
        yield module, RuntimeTable(TABLE, client=client)


def _event(request_type: str, props: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"RequestType": request_type, "ResourceProperties": copy.deepcopy(props or PROPS)}


def test_create_writes_a_valid_home_location(env) -> None:
    handler, table = env
    result = handler.handler(_event("Create"), None)
    assert result["PhysicalResourceId"] == f"models-runtime-home-location-{TABLE}"
    assert result["Data"] == {"RecordVersion": "1"}

    home = table.get_location("home")
    assert home is not None
    assert home.kind == LocationKind.HOME
    assert home.status == LocationStatus.ENABLED
    assert (home.partition, home.account_id, home.region) == ("aws", "123456789012", REGION)
    assert home.enabled_driver_ids() == ["sagemaker-async"]
    assert home.drivers[0].version_range == ">=1 <2"
    assert home.residency.jurisdictions == ["EU"] and home.residency.tags == ["gdpr"]
    assert home.network_profile == "managed"
    assert home.artifact_stores == {
        "bucket": PROPS["ArtifactBucket"],
        "repository": PROPS["ImageRepository"],
        "kms_key_arn": PROPS["KmsKeyArn"],
    }
    assert home.record_version == 1

    raw = table.client.get_item(
        TableName=TABLE, Key={"PK": {"S": "LOCATION#home"}, "SK": {"S": "LOCATION"}}
    )["Item"]
    assert raw["item_kind"]["S"] == "location"
    assert raw["status_key"]["S"] == "location#enabled"
    network = raw["network"]["M"]
    assert [s["S"] for s in network["subnet_ids"]["L"]] == ["subnet-a", "subnet-b", "subnet-c"]
    assert network["security_group_id"]["S"] == "sg-model"
    assert [s["S"] for s in network["route_table_ids"]["L"]] == ["rtb-a", "rtb-b", "rtb-c"]


def test_a_rerun_with_the_same_properties_writes_nothing(env) -> None:
    handler, table = env
    handler.handler(_event("Create"), None)
    before = table.get_location("home")
    result = handler.handler(_event("Update"), None)
    assert result["Data"] == {"RecordVersion": "1"}
    assert table.get_location("home") == before


def test_a_changed_property_updates_only_that_field_and_bumps_the_version(env) -> None:
    handler, table = env
    handler.handler(_event("Create"), None)
    # The location rules own status; CDK must never reset it.
    table.client.update_item(
        TableName=TABLE,
        Key={"PK": {"S": "LOCATION#home"}, "SK": {"S": "LOCATION"}},
        UpdateExpression="SET #s = :s, status_key = :k",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": {"S": "degraded"}, ":k": {"S": "location#degraded"}},
    )
    changed = {**PROPS, "EnabledDrivers": [], "ResidencyTags": ["gdpr", "eu-only"]}
    result = handler.handler(_event("Update", changed), None)
    assert result["Data"] == {"RecordVersion": "2"}
    home = table.get_location("home")
    assert home is not None
    assert home.record_version == 2
    assert home.drivers == []
    assert home.residency.tags == ["gdpr", "eu-only"]
    assert home.status == LocationStatus.DEGRADED
    assert home.region == REGION


def test_delete_removes_the_record(env) -> None:
    handler, table = env
    handler.handler(_event("Create"), None)
    handler.handler(_event("Delete"), None)
    assert table.get_location("home") is None


def test_delete_tolerates_a_table_that_was_never_created(env) -> None:
    handler, _ = env
    result = handler.handler(_event("Delete", {**PROPS, "TableName": "missing"}), None)
    assert result["PhysicalResourceId"] == "models-runtime-home-location-missing"


@pytest.mark.parametrize(
    "broken",
    [
        {"NetworkProfile": {"subnetIds": [], "securityGroupId": "sg", "routeTableIds": ["r"]}},
        {"AccountId": ""},
        {"KmsKeyArn": None},
    ],
)
def test_incomplete_properties_fail_loudly(env, broken: dict[str, Any]) -> None:
    handler, table = env
    with pytest.raises(ValueError):
        handler.handler(_event("Create", {**PROPS, **broken}), None)
    assert table.get_location("home") is None


def test_the_api_response_carries_no_network_ids_or_store_names(env) -> None:
    handler, table = env
    handler.handler(_event("Create"), None)
    home = table.get_location("home")
    assert home is not None
    body = LocationResponse.from_location(home).model_dump_json(by_alias=True)
    for secret in (
        "subnet-a",
        "sg-model",
        "rtb-a",
        "modelctl-artifacts",
        "modelctl-images",
        "arn:",
    ):
        assert secret not in body, secret
