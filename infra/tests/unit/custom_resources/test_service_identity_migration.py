"""Service identity migration — tags, redeploys and upgrades, then enforces (one-way)."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_HANDLER = (
    Path(__file__).resolve().parents[3]
    / "custom_resources"
    / "service_identity_migration"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("service_identity_migration_handler", _HANDLER)
assert _spec is not None and _spec.loader is not None
mig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mig)

FLEET_ARN = "arn:aws:lambda:us-east-1:123456789012:function:fleet"
PROV_ARN = "arn:aws:lambda:us-east-1:123456789012:function:prov"


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class _Iam:
    def __init__(self, roles: dict[str, dict[str, str]]):
        self.roles = roles
        self.tagged: dict[str, list] = {}

    def get_paginator(self, name):
        pager = MagicMock()
        if name == "list_roles":
            pager.paginate.return_value = [{"Roles": [{"RoleName": n} for n in self.roles]}]
        else:
            pager.paginate.side_effect = lambda RoleName: [
                {"Tags": [{"Key": k, "Value": v} for k, v in self.roles[RoleName].items()]}
            ]
        return pager

    def tag_role(self, RoleName, Tags):
        self.tagged[RoleName] = Tags


class _Table:
    """A dict-backed DynamoDB table (get/put/update by PK+SK, filtered scan pages)."""

    def __init__(self, scan_pages=None):
        self.items: dict[tuple[str, str], dict] = {}
        self._scan_pages = list(scan_pages or [])

    def get_item(self, Key):
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": dict(item)} if item else {}

    def put_item(self, Item):
        self.items[(Item["PK"], Item["SK"])] = dict(Item)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        item = self.items.setdefault((Key["PK"], Key["SK"]), dict(Key))
        for clause in UpdateExpression.removeprefix("SET ").split(","):
            name, value = (part.strip() for part in clause.split("="))
            item[name] = ExpressionAttributeValues[value]

    def scan(self, **_kwargs):
        return self._scan_pages.pop(0)


class _Lambda:
    def __init__(self, answers):
        self.answers = answers
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, FunctionName, InvocationType, Payload):
        payload = json.loads(Payload)
        self.calls.append((FunctionName, payload))
        answer = self.answers(FunctionName, payload)
        return {"Payload": io.BytesIO(json.dumps(answer).encode())}


class _Ddb:
    def __init__(self, tables):
        self.tables = tables

    def Table(self, name):
        return self.tables[name]


@pytest.fixture
def env(monkeypatch):
    for name, value in {
        "RESOURCE_PREFIX": "ml2",
        "ENVIRONMENT": "dev",
        "AUTH_TABLE_NAME": "auth",
        "CONNECTORS_TABLE_NAME": "connectors",
        "FLEET_REDEPLOY_FN_ARN": FLEET_ARN,
        "CONNECTOR_PROVISIONING_FN_ARN": PROV_ARN,
        "S3_TARGET_VERSION": "3.4.1",
    }.items():
        monkeypatch.setenv(name, value)


def _wire(monkeypatch, *, iam=None, auth=None, connectors=None, answers=None):
    auth = auth or _Table()
    connectors = connectors or _Table([{"Items": []}])
    client = _Lambda(answers or (lambda _fn, _p: {}))
    monkeypatch.setattr(
        mig,
        "_clients",
        lambda: (iam or _Iam({}), client, _Ddb({"auth": auth, "connectors": connectors})),
    )
    return auth, client


def _mode(auth) -> str | None:
    return (auth.items.get(("CONFIG#SERVICE_IDENTITY", "ENFORCEMENT")) or {}).get("mode")


# --------------------------------------------------------------------------- #
# Role tags
# --------------------------------------------------------------------------- #


def test_only_this_deployments_managed_runtime_roles_are_tagged():
    iam = _Iam(
        {
            "ml2-dev-pipe-role-p1": {"ManagedBy": "PipelineProvisioner"},
            "ml2-dev-connector-c1-role": {"ManagedBy": "medialake-connector-service"},
            "ml2-dev-connector-hand-made": {"Owner": "someone"},
            "ml2-dev-pipe-role-p2": {
                "ManagedBy": "PipelineProvisioner",
                "media_lake_resource_prefix": "ml2",
                "media_lake_env": "dev",
            },
            "nl10-dev-pipe-role-p9": {"ManagedBy": "PipelineProvisioner"},
            "ml2-dev-ApiStack-Role": {"ManagedBy": "PipelineProvisioner"},
        }
    )

    result = mig.tag_runtime_roles(iam, "ml2", "dev")

    assert set(iam.tagged) == {"ml2-dev-pipe-role-p1", "ml2-dev-connector-c1-role"}
    assert iam.tagged["ml2-dev-pipe-role-p1"] == [
        {"Key": "media_lake_resource_prefix", "Value": "ml2"},
        {"Key": "media_lake_env", "Value": "dev"},
    ]
    assert result == {"tagged": 2, "alreadyTagged": 1, "notManaged": 1}


# --------------------------------------------------------------------------- #
# Which connectors move
# --------------------------------------------------------------------------- #


def test_s3_workers_below_the_target_on_its_major_are_upgraded():
    table = _Table(
        [
            {
                "Items": [
                    {"tenant_id": "t-1", "connector_id": "c-1", "deployed_version": "s3#3.0.0"},
                    {"tenant_id": "t-1", "connector_id": "c-2", "deployed_version": "s3#3.4.1"},
                ],
                "LastEvaluatedKey": {"k": 1},
            },
            {
                "Items": [
                    {"tenant_id": "t-2", "connector_id": "c-3", "deployed_version": "s3#2.0.0"},
                    {
                        "tenant_id": "t-2",
                        "connector_id": "c-4",
                        "deployed_version": "s3#3.3.0",
                        "status": "deleted",
                    },
                    {"tenant_id": "t-2", "connector_id": "c-5", "deployed_version": "s3#3.4.0"},
                    {"tenant_id": "t-2", "connector_id": "c-6", "deployed_version": "s3#weird"},
                ]
            },
        ]
    )

    upgrade, other_major = mig.connectors_to_upgrade(table, "3.4.1")

    assert [r["connectorId"] for r in upgrade] == ["c-1", "c-5"]
    assert other_major == [{"tenantId": "t-2", "connectorId": "c-3", "from": "2.0.0"}]


def test_a_malformed_target_version_is_refused():
    with pytest.raises(RuntimeError):
        mig.connectors_to_upgrade(_Table(), "latest")


# --------------------------------------------------------------------------- #
# The provider
# --------------------------------------------------------------------------- #


def test_create_starts_the_fleet_and_records_progress_without_enforcing(env, monkeypatch):
    connectors = _Table(
        [{"Items": [{"tenant_id": "t-1", "connector_id": "c-1", "deployed_version": "s3#3.4.0"}]}]
    )

    def answers(fn, payload):
        assert (fn, payload["action"]) == (FLEET_ARN, "start")
        return {"started": [{"tenantId": "t-1", "pipelineId": "p-1"}], "skipped": []}

    auth, _ = _wire(monkeypatch, connectors=connectors, answers=answers)

    assert mig.on_event({"RequestType": "Create"}, None)["PhysicalResourceId"]

    progress = auth.items[("CONFIG#SERVICE_IDENTITY", "MIGRATION")]
    assert progress["state"] == "running"
    assert progress["pipelines"] == [{"tenantId": "t-1", "pipelineId": "p-1"}]
    assert progress["connectors"] == [{"tenantId": "t-1", "connectorId": "c-1", "from": "3.4.0"}]
    assert _mode(auth) is None  # still migrating


def test_is_complete_waits_while_a_redeploy_is_running(env, monkeypatch):
    auth = _Table()
    auth.put_item(
        Item={
            "PK": "CONFIG#SERVICE_IDENTITY",
            "SK": "MIGRATION",
            "state": "running",
            "pipelines": [{"tenantId": "t-1", "pipelineId": "p-1"}],
            "connectors": [],
        }
    )

    def answers(fn, payload):
        return {"pipelines": [{"tenantId": "t-1", "pipelineId": "p-1", "status": "building_asl"}]}

    auth, _ = _wire(monkeypatch, auth=auth, answers=answers)

    assert mig.is_complete({"RequestType": "Create"}, None) == {"IsComplete": False}
    assert _mode(auth) is None


def test_is_complete_upgrades_connectors_then_enforces(env, monkeypatch):
    auth = _Table()
    auth.put_item(
        Item={
            "PK": "CONFIG#SERVICE_IDENTITY",
            "SK": "MIGRATION",
            "state": "running",
            "pipelines": [{"tenantId": "t-1", "pipelineId": "p-1"}],
            "connectors": [
                {"tenantId": "t-1", "connectorId": "c-1", "from": "3.4.0"},
                {"tenantId": "t-1", "connectorId": "c-2", "from": "3.0.0"},
            ],
        }
    )

    def answers(fn, payload):
        if fn == PROV_ARN:
            assert payload["action"] == "upgrade"
            assert payload["targetVersion"] == "3.4.1"
            if payload["connectorId"] == "c-2":
                return {"status": "failed", "reason": "VERSION_NOT_IN_CATALOG"}
            return {"status": "upgraded"}
        return {"pipelines": [{"tenantId": "t-1", "pipelineId": "p-1", "status": "deployed"}]}

    auth, client = _wire(monkeypatch, auth=auth, answers=answers)

    result = mig.is_complete({"RequestType": "Create"}, None)

    assert result["IsComplete"] is True
    assert result["Data"]["ConnectorsUpgraded"] == "1"
    assert result["Data"]["ConnectorsFailed"] == "1"
    assert _mode(auth) == "enforcing"
    assert auth.items[("CONFIG#SERVICE_IDENTITY", "MIGRATION")]["state"] == "done"
    assert [c[1]["connectorId"] for c in client.calls if c[0] == PROV_ARN] == ["c-1", "c-2"]


def test_connectors_are_upgraded_in_bounded_batches(env, monkeypatch):
    refs = [{"tenantId": "t-1", "connectorId": f"c-{i}", "from": "3.0.0"} for i in range(11)]
    auth = _Table()
    auth.put_item(
        Item={
            "PK": "CONFIG#SERVICE_IDENTITY",
            "SK": "MIGRATION",
            "state": "running",
            "pipelines": [],
            "connectors": refs,
        }
    )
    auth, client = _wire(monkeypatch, auth=auth, answers=lambda _f, _p: {"status": "upgraded"})

    assert mig.is_complete({"RequestType": "Create"}, None) == {"IsComplete": False}
    assert len(client.calls) == mig._UPGRADES_PER_POLL
    remaining = auth.items[("CONFIG#SERVICE_IDENTITY", "MIGRATION")]["connectors"]
    assert len(remaining) == 11 - mig._UPGRADES_PER_POLL

    assert mig.is_complete({"RequestType": "Create"}, None)["IsComplete"] is True
    assert _mode(auth) == "enforcing"


def test_an_enforcing_deployment_is_not_migrated_again(env, monkeypatch):
    auth = _Table()
    auth.put_item(Item={"PK": "CONFIG#SERVICE_IDENTITY", "SK": "ENFORCEMENT", "mode": "enforcing"})
    auth, client = _wire(monkeypatch, auth=auth)

    mig.on_event({"RequestType": "Update"}, None)

    assert client.calls == []
    assert mig.is_complete({"RequestType": "Update"}, None)["IsComplete"] is True
    assert _mode(auth) == "enforcing"


def test_delete_never_downgrades(env, monkeypatch):
    auth = _Table()
    auth.put_item(Item={"PK": "CONFIG#SERVICE_IDENTITY", "SK": "ENFORCEMENT", "mode": "enforcing"})
    auth, client = _wire(monkeypatch, auth=auth)

    mig.on_event({"RequestType": "Delete", "PhysicalResourceId": "x"}, None)
    assert mig.is_complete({"RequestType": "Delete"}, None) == {"IsComplete": True}
    assert _mode(auth) == "enforcing"
    assert client.calls == []
