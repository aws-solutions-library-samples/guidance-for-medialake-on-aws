"""Fleet redeploy — what the service-identity migration drives to move pipelines onto the proof."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pipelines.workers.fleet_redeploy import handler as fleet

DEPLOY_ARN = "arn:aws:lambda:us-east-1:123456789012:function:deploy"


class _Lost(Exception):
    pass


class _Repo:
    """The four repository calls the worker makes, recorded."""

    ConditionalCheckFailed = _Lost

    def __init__(self, rows, *, lose=(), statuses=None):
        self._table = MagicMock()
        pages = [{"Items": rows[:1], "LastEvaluatedKey": {"k": 1}}, {"Items": rows[1:]}]
        self._table.scan.side_effect = pages
        self._lose = set(lose)
        self._statuses = statuses or {}
        self.locked: list[dict] = []
        self.restored: list[tuple[str, str, str]] = []

    def conditional_update_status(self, tenant_id, pipeline_id, **kwargs):
        if pipeline_id in self._lose:
            raise _Lost
        self.locked.append({"tenant_id": tenant_id, "pipeline_id": pipeline_id, **kwargs})

    def update_status(self, tenant_id, pipeline_id, status):
        self.restored.append((tenant_id, pipeline_id, status))

    def get(self, tenant_id, pipeline_id):
        status = self._statuses.get(pipeline_id)
        return SimpleNamespace(status=SimpleNamespace(value=status)) if status else None


def _row(tenant, pipeline, token="tok"):
    return {"tenant_id": tenant, "pipeline_id": pipeline, "version_token": token}


@pytest.fixture
def wire(monkeypatch):
    def _wire(repo, lambda_client=None):
        client = lambda_client or MagicMock()
        monkeypatch.setattr(fleet, "_repo", repo)
        monkeypatch.setattr(fleet, "_lambda", client)
        monkeypatch.setattr(fleet, "DEPLOY_PIPELINE_FN_ARN", DEPLOY_ARN)
        return client

    return _wire


def test_every_deployed_pipeline_is_locked_and_redeployed(wire):
    repo = _Repo([_row("t-1", "p-1", "a"), _row("t-2", "p-2", "b")])
    client = wire(repo)

    result = fleet.handler({"action": "start", "actor": "migration"}, None)

    assert result == {
        "started": [
            {"tenantId": "t-1", "pipelineId": "p-1"},
            {"tenantId": "t-2", "pipelineId": "p-2"},
        ],
        "skipped": [],
    }
    # The scan is the deployed-PIPELINE filter, followed across pages.
    scan = repo._table.scan.call_args_list[0].kwargs
    assert scan["ExpressionAttributeValues"] == {":pipeline": "PIPELINE", ":deployed": "deployed"}
    assert repo._table.scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"k": 1}
    # The redeploy route's lock: expected deployed + the row's token → initializing.
    assert repo.locked[0]["expected_status"] == "deployed"
    assert repo.locked[0]["expected_token"] == "a"
    assert repo.locked[0]["new_status"] == "initializing"
    payload = json.loads(client.invoke.call_args_list[0].kwargs["Payload"])
    assert payload == {
        "action": "deploy",
        "pipeline_id": "p-1",
        "tenant_id": "t-1",
        "version_token": repo.locked[0]["new_version_token"],
        "user_id": "migration",
    }
    assert client.invoke.call_args_list[0].kwargs["InvocationType"] == "Event"


def test_a_lost_lock_is_skipped_not_redeployed(wire):
    repo = _Repo([_row("t-1", "p-1"), _row("t-1", "p-2")], lose={"p-1"})
    client = wire(repo)

    result = fleet.handler({"action": "start"}, None)

    assert result["skipped"] == [
        {"tenantId": "t-1", "pipelineId": "p-1", "reason": "lock_conflict"}
    ]
    assert [c.kwargs["FunctionName"] for c in client.invoke.call_args_list] == [DEPLOY_ARN]


def test_a_failed_invoke_puts_the_pipeline_back_to_deployed(wire):
    repo = _Repo([_row("t-1", "p-1"), _row("t-1", "p-2")])
    client = MagicMock()
    client.invoke.side_effect = [RuntimeError("throttled"), {}]
    wire(repo, client)

    result = fleet.handler({"action": "start"}, None)

    assert repo.restored == [("t-1", "p-1", "deployed")]
    assert result["skipped"] == [
        {"tenantId": "t-1", "pipelineId": "p-1", "reason": "invoke_failed"}
    ]
    assert result["started"] == [{"tenantId": "t-1", "pipelineId": "p-2"}]


def test_without_a_deploy_function_nothing_is_locked(wire, monkeypatch):
    repo = _Repo([_row("t-1", "p-1")])
    wire(repo)
    monkeypatch.setattr(fleet, "DEPLOY_PIPELINE_FN_ARN", "")
    with pytest.raises(RuntimeError):
        fleet.handler({"action": "start"}, None)
    assert repo.locked == []


def test_status_reports_each_pipeline_and_missing_ones(wire):
    repo = _Repo([], statuses={"p-1": "deployed", "p-2": "building_asl"})
    wire(repo)

    result = fleet.handler(
        {
            "action": "status",
            "pipelines": [
                {"tenantId": "t-1", "pipelineId": "p-1"},
                {"tenantId": "t-1", "pipelineId": "p-2"},
                {"tenantId": "t-1", "pipelineId": "gone"},
            ],
        },
        None,
    )

    assert [p["status"] for p in result["pipelines"]] == ["deployed", "building_asl", "missing"]


def test_an_unknown_action_is_reported(wire):
    wire(_Repo([]))
    assert "error" in fleet.handler({"action": "nope"}, None)
