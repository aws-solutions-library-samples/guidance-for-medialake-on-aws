"""Connector settings migration — S3 records onto declared settings, batched per poll."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_HANDLER = _REPO / "infra" / "custom_resources" / "connector_settings_migration" / "handler.py"
_spec = importlib.util.spec_from_file_location("connector_settings_migration_handler", _HANDLER)
assert _spec is not None and _spec.loader is not None
mig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mig)

PROV_ARN = "arn:aws:lambda:us-east-1:123456789012:function:prov"


class _Table:
    """A dict-backed DynamoDB table: get/put/update by PK+SK, scan pages as given."""

    def __init__(self, scan_pages=None):
        self.items: dict[tuple[str, str], dict] = {}
        self._scan_pages = list(scan_pages or [])
        self.scans: list[dict] = []

    def get_item(self, Key, ConsistentRead=False):  # noqa: ARG002
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": dict(item)} if item else {}

    def put_item(self, Item):
        self.items[(Item["PK"], Item["SK"])] = dict(Item)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        item = self.items.setdefault((Key["PK"], Key["SK"]), dict(Key))
        for clause in UpdateExpression.removeprefix("SET ").split(","):
            name, value = (part.strip() for part in clause.split("="))
            item[name] = ExpressionAttributeValues[value]

    def scan(self, **kwargs):
        self.scans.append(kwargs)
        return self._scan_pages.pop(0)


class _Lambda:
    def __init__(self, answers):
        self.answers = answers
        self.calls: list[dict] = []

    def invoke(self, FunctionName, InvocationType, Payload):
        assert (FunctionName, InvocationType) == (PROV_ARN, "RequestResponse")
        payload = json.loads(Payload)
        self.calls.append(payload)
        answer = self.answers(payload)
        response = {"Payload": io.BytesIO(json.dumps(answer).encode())}
        if answer.get("errorMessage"):
            response["FunctionError"] = "Unhandled"
        return response


class _Ddb:
    def __init__(self, table):
        self.table = table

    def Table(self, name):
        assert name == "connectors"
        return self.table


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name, value in {
        "CONNECTORS_TABLE_NAME": "connectors",
        "CONNECTOR_PROVISIONING_FN_ARN": PROV_ARN,
        "S3_TARGET_VERSION": "1.0.0",
    }.items():
        monkeypatch.setenv(name, value)


def _wire(monkeypatch, table, answers=lambda _p: {"status": "migrated"}):
    client = _Lambda(answers)
    monkeypatch.setattr(mig, "_clients", lambda: (client, _Ddb(table)))
    return client


def _record(connector_id, **fields):
    return {"tenant_id": "t-1", "connector_id": connector_id, "status": "active", **fields}


# --------------------------------------------------------------------------- #
# Which records
# --------------------------------------------------------------------------- #


def test_selects_s3_records_that_still_need_the_declared_model():
    table = _Table(
        [
            {
                "Items": [
                    # No config: written before declared settings.
                    _record("legacy", deployed_version="s3#0.9.0", lambda_function_name="fn"),
                    # Config (the seeder wrote it) but a legacy attribute remains.
                    _record(
                        "seeded",
                        config={"bucketName": "b"},
                        bucket_name="b",
                        deployed_version="s3#0.9.0",
                        lambda_function_name="fn",
                    ),
                    # Settings migrated, Worker not on the target.
                    _record(
                        "behind",
                        config={"bucketName": "b"},
                        deployed_version="s3#0.9.0",
                        lambda_function_name="fn",
                    ),
                ],
                "LastEvaluatedKey": {"PK": "x"},
            },
            {
                "Items": [
                    # Already there.
                    _record(
                        "current",
                        config={"bucketName": "b"},
                        deployed_version="s3#1.0.0",
                        lambda_function_name="fn",
                    ),
                    # Unprovisioned with settings: nothing to do.
                    _record("draft", config={"bucketName": "b"}),
                    # Deleted records are left alone.
                    _record("gone", status="deleted", deployed_version="s3#0.8.0"),
                    # Another type is reported, not touched.
                    _record("tams", connector_type="tams", deployed_version="tams#1.0.0"),
                ]
            },
        ]
    )

    migrate, other = mig.connectors_to_migrate(table, "1.0.0")

    assert [ref["connectorId"] for ref in migrate] == ["legacy", "seeded", "behind"]
    assert migrate[0] == {"tenantId": "t-1", "connectorId": "legacy", "from": "s3#0.9.0"}
    assert other == [{"tenantId": "t-1", "connectorId": "tams", "type": "tams"}]
    # Only connector rows: the progress item shares the table.
    assert table.scans[0]["ExpressionAttributeValues"] == {":info": "INFO"}
    assert table.scans[1]["ExclusiveStartKey"] == {"PK": "x"}


def test_a_target_that_is_not_semver_is_refused():
    with pytest.raises(RuntimeError, match="not x.y.z"):
        mig.connectors_to_migrate(_Table([{"Items": []}]), "latest")


def test_the_legacy_attribute_list_matches_the_connectors_domain():
    """This Lambda does not carry the connectors domain, so its copy is pinned here."""
    source = (
        _REPO / "backend" / "src" / "connectors" / "domain" / "settings_migration.py"
    ).read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "LEGACY_ATTRIBUTES" for t in node.targets
        ):
            assert ast.literal_eval(node.value) == mig.LEGACY_ATTRIBUTES
            return
    raise AssertionError("LEGACY_ATTRIBUTES not found in the connectors domain")


# --------------------------------------------------------------------------- #
# Provider lifecycle
# --------------------------------------------------------------------------- #


def test_create_records_the_work_then_polls_migrate_it_in_batches(monkeypatch):
    refs = [_record(f"c-{i}", deployed_version="s3#0.8.0") for i in range(11)]
    table = _Table([{"Items": refs}])
    client = _wire(monkeypatch, table)

    assert mig.on_event({"RequestType": "Create"}, None) == {
        "PhysicalResourceId": "connector-settings-migration"
    }
    assert client.calls == []  # the start step only records the work
    progress = table.items[(mig.PROGRESS_KEY["PK"], mig.PROGRESS_KEY["SK"])]
    assert progress["state"] == "running"
    assert len(progress["pending"]) == 11

    assert mig.is_complete({"RequestType": "Create"}, None) == {"IsComplete": False}
    assert len(client.calls) == mig._PER_POLL
    assert client.calls[0] == {
        "action": "migrate-settings",
        "tenantId": "t-1",
        "connectorId": "c-0",
        "targetVersion": "1.0.0",
        "userId": "connector-settings-migration",
    }

    done = mig.is_complete({"RequestType": "Create"}, None)
    assert done == {"IsComplete": True, "Data": {"Migrated": "11", "Failed": "0"}}
    assert len(client.calls) == 11
    progress = table.items[(mig.PROGRESS_KEY["PK"], mig.PROGRESS_KEY["SK"])]
    assert progress["state"] == "done"
    assert progress["pending"] == []
    # A finished run answers complete without migrating anything again.
    assert mig.is_complete({"RequestType": "Create"}, None) == {"IsComplete": True}
    assert len(client.calls) == 11


def test_a_connector_that_cannot_be_migrated_is_reported_not_retried(monkeypatch):
    table = _Table(
        [
            {
                "Items": [
                    _record("refused", deployed_version="s3#0.9.0"),
                    _record("crashed", deployed_version="s3#0.9.0"),
                    _record("fine", deployed_version="s3#0.9.0"),
                ]
            }
        ]
    )

    def answers(payload):
        if payload["connectorId"] == "refused":
            return {"status": "failed", "reason": "INVALID_CONFIG", "details": [{"n": 1.5}]}
        if payload["connectorId"] == "crashed":
            return {"errorMessage": "boom"}
        return {"status": "migrated", "settingsMigrated": True}

    client = _wire(monkeypatch, table, answers)
    mig.on_event({"RequestType": "Update"}, None)
    result = mig.is_complete({"RequestType": "Update"}, None)

    assert result == {"IsComplete": True, "Data": {"Migrated": "1", "Failed": "2"}}
    progress = table.items[(mig.PROGRESS_KEY["PK"], mig.PROGRESS_KEY["SK"])]
    failed = {entry["connectorId"]: entry for entry in progress["failed"]}
    assert failed["refused"]["reason"] == "INVALID_CONFIG"
    assert "boom" in failed["crashed"]["error"]
    assert [entry["connectorId"] for entry in progress["migrated"]] == ["fine"]
    assert len(client.calls) == 3


def test_delete_changes_nothing(monkeypatch):
    table = _Table()
    client = _wire(monkeypatch, table)
    assert mig.on_event(
        {"RequestType": "Delete", "PhysicalResourceId": "connector-settings-migration"}, None
    ) == {"PhysicalResourceId": "connector-settings-migration"}
    assert mig.is_complete({"RequestType": "Delete"}, None) == {"IsComplete": True}
    assert table.items == {}
    assert client.calls == []


def test_a_worker_invoke_that_times_out_is_that_connectors_failure(monkeypatch):
    from botocore.exceptions import ReadTimeoutError

    table = _Table([{"Items": [_record("slow", deployed_version="s3#0.9.0")]}])
    client = _wire(monkeypatch, table)

    def timeout(**_kwargs):
        raise ReadTimeoutError(endpoint_url="https://lambda")

    client.invoke = timeout
    mig.on_event({"RequestType": "Create"}, None)

    result = mig.is_complete({"RequestType": "Create"}, None)

    assert result == {"IsComplete": True, "Data": {"Migrated": "0", "Failed": "1"}}
    (failed,) = table.items[(mig.PROGRESS_KEY["PK"], mig.PROGRESS_KEY["SK"])]["failed"]
    assert failed["connectorId"] == "slow"


def test_a_poll_starts_no_invoke_it_could_not_wait_for(monkeypatch):
    """The worker may take up to its own timeout; a poll stops while it can still wait."""
    table = _Table([{"Items": [_record(f"c-{i}", deployed_version="s3#0.9.0") for i in range(3)]}])
    client = _wire(monkeypatch, table)
    remaining = iter([300_000])

    class _Context:
        def get_remaining_time_in_millis(self):
            return next(remaining)

    mig.on_event({"RequestType": "Create"}, None)
    assert mig.is_complete({"RequestType": "Create"}, _Context()) == {"IsComplete": False}
    # The first always runs; the second is skipped once too little time is left.
    assert [call["connectorId"] for call in client.calls] == ["c-0"]
    progress = table.items[(mig.PROGRESS_KEY["PK"], mig.PROGRESS_KEY["SK"])]
    assert [ref["connectorId"] for ref in progress["pending"]] == ["c-1", "c-2"]


def test_worker_invokes_wait_past_the_worker_timeout_and_never_retry():
    config = mig.Config(read_timeout=mig._WORKER_WAIT_S, retries={"total_max_attempts": 1})
    assert mig._WORKER_WAIT_S > 300  # the provisioning worker's timeout
    assert config.retries == {"total_max_attempts": 1}
