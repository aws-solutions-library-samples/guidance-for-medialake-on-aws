"""``DELETE /connectors/{id}`` with ``force: true``: delete anyway when the worker's
clean-up fails.

The route over a mock repository (the delete-cleanup fixture), then the partition sweep
against moto, then the pure leftovers list.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorRepository
from connectors.domain import force_delete
from connectors.domain.declaration import declaration_of
from connectors.infra.worker_dispatch import WORKER_FAILED
from tests._support.connector_templates import template
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401
from tests.connectors.api.test_delete_cleanup_route import (
    _delete,
    _error_code,
    box,  # noqa: F401
)


def _as(connector_route, *permissions: str) -> None:
    granted = set(permissions)
    connector_route.module.get_current_context = lambda: SimpleNamespace(
        tenant_id="tenant-test",
        user_id="admin-1",
        has_permission=lambda p: p in granted,
    )


@pytest.fixture
def admin(box):  # noqa: F811
    _as(box, "connectors:delete", force_delete.FORCE_DELETE_PERMISSION)
    box.repository.delete_partition_rows.return_value = (7, True)
    box.handler.provisioner.deprovision_connector.return_value = []
    registry = MagicMock()
    box.module._connector_registry = lambda: registry
    box.registry = registry
    return box


def _failing_cleanup(connector_route):
    failure = connector_route.module.WorkerCallFailed(502, WORKER_FAILED, "worker failed")
    return patch.object(connector_route.module.delete_cleanup, "run", side_effect=failure)


def test_a_forced_delete_skips_the_failing_worker_cleanup(admin) -> None:
    with _failing_cleanup(admin) as run:
        response = _delete(admin, {"confirm": True, "force": True})

    assert response.status_code == 200, response.body
    run.assert_not_called()
    admin.repository.apply_change.assert_called_once()
    admin.handler.provisioner.deprovision_connector.assert_called_once()


def test_without_force_the_same_failure_still_refuses(admin) -> None:
    with _failing_cleanup(admin):
        response = _delete(admin, {"confirm": True})

    assert response.status_code == 502
    admin.repository.delete_partition_rows.assert_not_called()


def test_a_forced_delete_removes_the_connectors_rows_but_its_record(admin) -> None:
    with _failing_cleanup(admin):
        response = _delete(admin, {"confirm": True, "force": True})

    data = json.loads(response.body)["data"]
    assert data["rowsRemoved"] == 7
    assert data["rowsPending"] is False
    args, kwargs = admin.repository.delete_partition_rows.call_args
    assert args == ("tenant-test", "connector-1")
    assert kwargs["keep"] is force_delete.keeps_row


def test_rows_left_when_the_request_time_is_spent_go_to_the_worker(admin) -> None:
    admin.repository.delete_partition_rows.return_value = (3000, False)
    with (
        _failing_cleanup(admin),
        patch.object(admin.module.webhook_flow, "dispatch_provisioning") as dispatch,
    ):
        response = _delete(admin, {"confirm": True, "force": True})

    data = json.loads(response.body)["data"]
    assert data["rowsRemoved"] == 3000
    assert data["rowsPending"] is True
    dispatch.assert_called_once_with(
        {
            "action": "purge-rows",
            "tenantId": "tenant-test",
            "connectorId": "connector-1",
            "userId": "admin-1",
        }
    )


def test_a_forced_delete_answers_what_may_remain_and_who_forced_it(admin) -> None:
    with _failing_cleanup(admin):
        response = _delete(admin, {"confirm": True, "force": True})

    data = json.loads(response.body)["data"]
    assert data["status"] == "deleted"
    assert data["forced"] is True
    assert data["forcedBy"] == "admin-1"
    kinds = [entry["kind"] for entry in data["mayRemain"]]
    # The Box declaration: cleanup, notify and a copy target.
    assert kinds == ["source_state", "source_webhooks", "open_uploads"]
    assert data["retained"] == []
    logged = [c.args[0] for c in admin.handler.logger.warning.call_args_list]
    assert "Connector force-deleted" in logged


def test_what_could_not_be_deleted_is_registered_for_the_sweeper(admin) -> None:
    admin.handler.provisioner.deprovision_connector.return_value = [
        ("lambda", "ml-dev-connector-connecto-poll"),
        ("sqs_queue", "ml-dev-connector-connecto-fn-copy-dlq"),
    ]
    with _failing_cleanup(admin):
        response = _delete(admin, {"confirm": True, "force": True})

    data = json.loads(response.body)["data"]
    assert data["retained"] == [
        {"resourceType": "lambda", "physicalId": "ml-dev-connector-connecto-poll"},
        {"resourceType": "sqs_queue", "physicalId": "ml-dev-connector-connecto-fn-copy-dlq"},
    ]
    registered = {
        (c.kwargs["resource_type"], c.kwargs["physical_id"])
        for c in admin.registry.register.call_args_list
    }
    assert registered == {
        ("lambda", "ml-dev-connector-connecto-poll"),
        ("sqs_queue", "ml-dev-connector-connecto-fn-copy-dlq"),
    }
    first = admin.registry.register.call_args_list[0].kwargs
    assert first["service"] == "connectors"
    assert first["parent_entity_id"] == "connector-1"
    assert first["created_by"] == "admin-1"
    # Their registry rows are kept, not deregistered.
    kept = {
        (c.kwargs["resource_type"], c.kwargs["physical_id"])
        for c in admin.registry.deregister.call_args_list
    }
    assert not kept & registered


def test_a_forced_delete_needs_the_admin_permission(admin) -> None:
    _as(admin, "connectors:delete")
    with _failing_cleanup(admin):
        with pytest.raises(admin.module.ForbiddenError, match="connectors:manage"):
            _delete(admin, {"confirm": True, "force": True})

    admin.repository.apply_change.assert_not_called()


def test_the_forced_preview_lists_what_may_remain_and_changes_nothing(admin) -> None:
    with _failing_cleanup(admin) as run:
        response = _delete(admin, {"force": True})

    data = json.loads(response.body)["data"]
    assert data["requiresConfirmation"] is True
    assert data["forced"] is True
    assert [e["kind"] for e in data["mayRemain"]] == [
        "source_state",
        "source_webhooks",
        "open_uploads",
    ]
    run.assert_not_called()
    admin.repository.apply_change.assert_not_called()


def test_a_forced_delete_still_refuses_a_connector_others_copy_into(admin) -> None:
    admin.repository.copy_targets_registered.return_value = (["copier-1"], 1)

    response = _delete(admin, {"confirm": True, "force": True})

    assert response.status_code == 409
    assert _error_code(response) == "CONNECTOR_TARGETED"
    admin.repository.apply_change.assert_not_called()
    admin.repository.delete_partition_rows.assert_not_called()


# ---------------------------------------------------------------- the partition sweep

TABLE = "test-connectors"


def test_the_partition_sweep_keeps_only_the_record_rows() -> None:
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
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
        pk = "TENANT#t1#CONNECTOR#c1"
        sks = [
            "INFO",
            "COPY_TARGETS",
            "SYNC#2026-12-01T00:00:00Z",
            "SOURCE#1",
            "SOURCESTATE#1",
            "FILE#9",
            "COPY#a",
            "STREAM#",
            "WEBHOOK#",
        ]
        for sk in sks:
            table.put_item(Item={"PK": pk, "SK": sk})
        table.put_item(Item={"PK": "TENANT#t1#CONNECTOR#other", "SK": "FILE#9"})
        repo = ConnectorRepository(connectors_table_name=TABLE, version_table_name="v")

        removed, done = repo.delete_partition_rows("t1", "c1", keep=force_delete.keeps_row)

        left = sorted(i["SK"] for i in table.scan()["Items"] if i["PK"] == pk)
        other = [i for i in table.scan()["Items"] if i["PK"] != pk]
    assert (removed, done) == (6, True)
    assert left == ["COPY_TARGETS", "INFO", "SYNC#2026-12-01T00:00:00Z"]
    assert len(other) == 1


def test_the_partition_sweep_stops_between_pages_when_time_runs_out(monkeypatch) -> None:
    from connectors.api import repository as repository_module

    monkeypatch.setattr(repository_module, "PARTITION_DELETE_PAGE", 2)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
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
        pk = "TENANT#t1#CONNECTOR#c1"
        for n in range(5):
            table.put_item(Item={"PK": pk, "SK": f"FILE#{n}"})
        repo = ConnectorRepository(connectors_table_name=TABLE, version_table_name="v")

        first = repo.delete_partition_rows(
            "t1", "c1", keep=force_delete.keeps_row, out_of_time=lambda: True
        )
        rest = repo.delete_partition_rows("t1", "c1", keep=force_delete.keeps_row)
        left = table.scan()["Items"]
    assert first == (2, False)
    assert rest == (3, True)
    assert left == []


# ---------------------------------------------------------------- the leftovers list


def test_a_type_without_cleanup_notify_or_copy_leaves_nothing_listed() -> None:
    declaration = declaration_of(template("s3", "1.0.0"))
    assert force_delete.may_remain(declaration.capabilities, copies=False) == []


def test_the_leftovers_follow_the_declaration_not_the_type() -> None:
    assert [e["kind"] for e in force_delete.may_remain({"notify"}, copies=False)] == [
        "source_webhooks"
    ]
    assert [e["kind"] for e in force_delete.may_remain(set(), copies=True)] == ["open_uploads"]
