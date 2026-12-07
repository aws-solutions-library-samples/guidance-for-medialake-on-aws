"""``GET /models/runtime/locations*`` on ``modelctl-api``."""

from __future__ import annotations

import pytest

from models.runtime.infra.runtime_table import _marshal, to_item

from .. import state_builders as b
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN

LIST = "/models/runtime/locations"
HOME = "/models/runtime/locations/home"

#: The complete set of keys a location response may carry (task 1.0c allowlist).
ALLOWED_KEYS = {
    "locationId",
    "kind",
    "partition",
    "accountId",
    "region",
    "status",
    "enabledDrivers",
    "networkProfile",
    "residency",
    "recordVersion",
    "health",
    "satelliteAttachment",
}


def test_lists_only_what_the_table_holds_home(invoke, table) -> None:
    resp = invoke("GET", LIST, permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200, resp
    items = resp["body"]["data"]["items"]
    assert [i["locationId"] for i in items] == ["home"]
    home = items[0]
    assert home["kind"] == "home" and home["partition"] == "aws"
    assert home["accountId"] == "123456789012" and home["region"] == "eu-west-1"
    assert home["status"] == "enabled" and home["recordVersion"] == 1
    assert home["enabledDrivers"] == [
        {"id": "sagemaker-async", "versionRange": ">=1 <2", "capabilities": {}}
    ]
    assert home["residency"] == {"jurisdictions": ["EU"], "tags": ["gdpr"]}
    assert home["networkProfile"] == "private-isolated"


def test_an_empty_table_lists_nothing(invoke, table) -> None:
    table.client.delete_item(
        TableName=table.table_name, Key=_marshal({"PK": "LOCATION#home", "SK": "LOCATION"})
    )
    resp = invoke("GET", LIST, permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200 and resp["body"]["data"]["items"] == []


def test_get_home(invoke, table) -> None:
    resp = invoke("GET", HOME, permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200, resp
    assert resp["body"]["data"]["locationId"] == "home"
    assert set(resp["body"]["data"]) <= ALLOWED_KEYS


def test_unknown_location_is_404(invoke, table) -> None:
    resp = invoke("GET", "/models/runtime/locations/loc-nowhere", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 404
    assert resp["body"]["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("path", [LIST, HOME])
def test_platform_locations_read_is_accepted(invoke, table, path) -> None:
    assert invoke("GET", path, permissions="platform.locations:read")["statusCode"] == 200


@pytest.mark.parametrize("path", [LIST, HOME])
@pytest.mark.parametrize(
    "permissions",
    [TENANT_ADMIN, "*:read", "platform.models:read", "models:*", ""],
    ids=["tenant-star-star", "star-read", "models-read-only", "tenant-models", "none"],
)
def test_without_platform_locations_read_is_refused(invoke, table, path, permissions) -> None:
    """A tenant ``*:*`` never satisfies ``platform.locations:read`` (carve-out), in-handler too."""
    resp = invoke("GET", path, permissions=permissions)
    assert resp["statusCode"] == 403, resp
    assert "locationId" not in resp["raw"]


def test_response_is_an_allowlist_and_never_leaks_secrets(invoke, table) -> None:
    """A record carrying role ARNs, external IDs, key ARNs and policies never leaks them."""
    secrets = {
        "provisioning_role_arn": "arn:aws:iam::123456789012:role/ml-dev-provisioning",
        "provisioningRoleArn": "arn:aws:iam::123456789012:role/camel-provisioning",
        "model_location_role_arn": "arn:aws:iam::123456789012:role/ml-dev-modelctl-eu-central-1-location",
        "external_id": "ext-id-secret-0001",
        "externalId": "ext-id-secret-0002",
        "signing_key_arn": "arn:aws:kms:eu-west-1:123456789012:key/signing-secret",
        "signingKeyArn": "arn:aws:kms:eu-west-1:123456789012:key/camel-signing-secret",
        "bucket_policy": '{"Statement": [{"Effect": "Allow", "Sid": "policy-secret"}]}',
    }
    item = to_item(
        b.home(
            health={
                "checked_at": "2026-11-07T12:00:00Z",
                "interval_seconds": 300,
                "checks": {"network": "ok", "signing": "ok", "detail": {"keyArn": "nested-arn"}},
                "signing_key_arn": "arn:aws:kms:eu-west-1:123456789012:key/health-secret",
            },
        )
    )
    item.update(secrets)
    item["drivers"][0]["capabilities"] = {
        "accelerators": ["none"],
        "roleArn": "arn:aws:iam::123456789012:role/driver-secret",
    }
    item["artifact_stores"] = {"bucket": "home-model-artifacts", "kms_key_arn": "arn:aws:kms:x"}
    table.client.put_item(TableName=table.table_name, Item=_marshal(item))

    for path in (LIST, HOME):
        resp = invoke("GET", path, permissions=PLATFORM_ADMIN)
        assert resp["statusCode"] == 200, resp
        raw = resp["raw"]
        for marker in (
            "arn:",
            "ext-id-secret",
            "policy-secret",
            "Statement",
            "home-model-artifacts",
            "nested-arn",
        ):
            assert marker not in raw, f"{marker!r} leaked through {path}"
        data = resp["body"]["data"]
        location = data["items"][0] if path == LIST else data
        assert set(location) <= ALLOWED_KEYS, set(location) - ALLOWED_KEYS
        assert location["health"] == {
            "checkedAt": "2026-11-07T12:00:00Z",
            "intervalSeconds": 300,
            "checks": {"network": "ok", "signing": "ok"},
        }
        assert location["enabledDrivers"][0]["capabilities"] == {"accelerators": ["none"]}
