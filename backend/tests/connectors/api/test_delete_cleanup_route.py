"""Deleting a connector whose type declares ``cleanup``: the worker prepares first, and a
worker that fails or has more to do leaves the connector untouched and the delete retryable."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from connectors.domain.declaration import declaration_of
from connectors.infra import delete_cleanup
from connectors.infra.worker_dispatch import CONNECTOR_NOT_PROVISIONED, WORKER_FAILED
from tests._support.connector_templates import template, version_entry
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401

BOX_ITEM = {
    "connector_id": "connector-1",
    "tenant_id": "tenant-test",
    "name": "Marketing Box",
    "connector_type": "box",
    "status": "active",
    "deployed_version": "box#1.0.0",
    "config": {"integrationId": "int-1"},
    "lambda_function_name": "ml-dev-connector-connecto-poll",
    "lambda_function_arn": "arn:aws:lambda:us-east-1:1:function:ml-dev-connector-connecto-poll",
    "connector_role_arn": "arn:aws:iam::1:role/ml-dev-connector-connecto-role",
    "tick_schedule_name": "ml-dev-connector-connecto-tick",
}


@pytest.fixture
def box(route):  # noqa: F811
    route.repository.get_latest_version.return_value = version_entry("box", "1.0.0")
    route.module.declaration_for = lambda item: declaration_of(template("box", "1.0.0"))
    route.repository.get_connector.return_value = dict(BOX_ITEM)
    route.repository.copy_targets_registered.return_value = ([], 0)
    route.repository.delete_source_rows.return_value = 0
    return route


def _delete(connector_route, body: dict):
    connector_route.handler.app.current_event = SimpleNamespace(json_body=body)
    return connector_route.module.delete_connector("connector-1")


def _error_code(response) -> str:
    return json.loads(response.body)["error"]["code"]


def test_the_worker_prepares_before_the_connector_is_marked_deleted(box) -> None:
    order: list[str] = []
    progress_type = box.module.delete_cleanup.CleanupProgress
    box.repository.apply_change.side_effect = lambda *a, **k: order.append("marked deleted")
    box.handler.provisioner.deprovision_connector.side_effect = lambda *a, **k: (
        order.append("deprovisioned") or []
    )

    def cleanup(item, **_kw):
        order.append("cleanup")
        return progress_type(done=True, phase="done")

    with patch.object(box.module.delete_cleanup, "run", side_effect=cleanup) as run:
        response = _delete(box, {"confirm": True, "mode": "keep_assets"})

    assert response.status_code == 200, response.body
    assert order == ["cleanup", "marked deleted", "deprovisioned"]
    assert run.call_args.args[0]["connector_id"] == "connector-1"


def test_a_worker_with_more_to_do_leaves_the_connector_alone_and_asks_for_a_retry(box) -> None:
    progress = box.module.delete_cleanup.CleanupProgress(False, "file")
    with patch.object(box.module.delete_cleanup, "run", return_value=progress):
        response = _delete(box, {"confirm": True})

    assert response.status_code == 409
    assert _error_code(response) == "CLEANUP_IN_PROGRESS"
    box.repository.apply_change.assert_not_called()
    box.handler.provisioner.deprovision_connector.assert_not_called()
    box.repository.delete_source_rows.assert_not_called()


def test_a_failed_cleanup_leaves_the_delete_retryable(box) -> None:
    failure = box.module.WorkerCallFailed(502, WORKER_FAILED, "The connector's worker failed")
    with patch.object(box.module.delete_cleanup, "run", side_effect=failure):
        response = _delete(box, {"confirm": True})

    assert response.status_code == 502
    assert _error_code(response) == WORKER_FAILED
    error = json.loads(response.body)["error"]
    assert "Nothing was deleted" in error["message"]
    assert {"reason": "CLEANUP_FAILED"} in error["details"]
    box.repository.apply_change.assert_not_called()
    box.handler.provisioner.deprovision_connector.assert_not_called()


def test_a_connector_whose_worker_is_gone_is_deleted_without_cleanup(box) -> None:
    gone = box.module.WorkerCallFailed(
        409, CONNECTOR_NOT_PROVISIONED, "The connector's worker is gone"
    )
    with patch.object(box.module.delete_cleanup, "run", side_effect=gone):
        response = _delete(box, {"confirm": True})

    assert response.status_code == 200, response.body
    box.repository.apply_change.assert_called_once()


def test_a_connector_that_never_got_a_worker_is_not_asked(box) -> None:
    box.repository.get_connector.return_value = {
        k: v for k, v in BOX_ITEM.items() if not k.startswith("lambda_function")
    }
    with patch.object(box.module.delete_cleanup, "run") as run:
        response = _delete(box, {"confirm": True})

    assert response.status_code == 200, response.body
    run.assert_not_called()


def test_the_preview_asks_nothing(box) -> None:
    with patch.object(box.module.delete_cleanup, "run") as run:
        response = _delete(box, {})

    assert response.status_code == 200
    assert json.loads(response.body)["data"]["requiresConfirmation"] is True
    run.assert_not_called()


def test_a_type_without_cleanup_is_deleted_as_before(box) -> None:
    box.module.declaration_for = lambda item: declaration_of(template("tams", "1.0.0"))
    with patch.object(box.module.delete_cleanup, "run") as run:
        response = _delete(box, {"confirm": True})

    assert response.status_code == 200, response.body
    run.assert_not_called()


# ---------------------------------------------------------------- the seam itself


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_seam_asks_again_until_done_within_the_request_budget() -> None:
    clock = _Clock()
    answers = iter([{"done": False, "phase": "file"}, {"done": True, "phase": "done"}])
    calls: list[tuple[str, dict]] = []

    def invoke(item, action, payload):
        calls.append((action, payload))
        clock.now += 8
        return next(answers)

    progress = delete_cleanup.run({"connector_id": "c"}, invoke=invoke, clock=clock)

    assert progress == delete_cleanup.CleanupProgress(done=True, phase="done")
    assert [action for action, _ in calls] == ["cleanup", "cleanup"]
    assert calls[0][1]["budgetSeconds"] == delete_cleanup.CALL_BUDGET_SECONDS
    assert 0 < calls[1][1]["budgetSeconds"] < delete_cleanup.CALL_BUDGET_SECONDS


def test_the_seam_stops_when_the_requests_time_is_spent() -> None:
    clock = _Clock()

    def invoke(item, action, payload):
        clock.now += 18
        return {"done": False, "phase": "file"}

    progress = delete_cleanup.run({"connector_id": "c"}, invoke=invoke, clock=clock)
    assert progress == delete_cleanup.CleanupProgress(done=False, phase="file")


def test_the_seam_treats_anything_but_done_true_as_not_done() -> None:
    clock = _Clock()

    def invoke(item, action, payload):
        clock.now += 30
        return {"done": "yes"}

    progress = delete_cleanup.run({"connector_id": "c"}, invoke=invoke, clock=clock)
    assert progress.done is False


def test_a_delete_of_a_build_that_never_finished_clears_what_it_left(box) -> None:
    box.repository.get_connector.return_value = {
        k: v for k, v in BOX_ITEM.items() if not k.startswith("lambda_function")
    }
    with (
        patch.object(box.module, "clear_unfinished_build", return_value=[]) as clear,
        patch.object(box.module.delete_cleanup, "run"),
    ):
        response = _delete(box, {"confirm": True})

    assert response.status_code == 200, response.body
    clear.assert_called_once()
    assert clear.call_args.kwargs["tenant_id"] == "tenant-test"
    assert clear.call_args.kwargs["connector_id"] == "connector-1"


def test_a_delete_of_a_finished_build_does_not_read_the_registry_for_leftovers(box) -> None:
    progress = box.module.delete_cleanup.CleanupProgress(True, "done")
    with (
        patch.object(box.module, "clear_unfinished_build") as clear,
        patch.object(box.module.delete_cleanup, "run", return_value=progress),
    ):
        response = _delete(box, {"confirm": True})

    assert response.status_code == 200, response.body
    clear.assert_not_called()
