"""The tenant erasure runs a connector type's own ``cleanup`` before it tears the connector down.

A Box connector's webhooks live in the customer's Box account: the platform's teardown cannot
remove them, only the worker can, while the connector's credential still exists. A cleanup
that cannot be done (revoked credential, remote side gone) is a WARNING and the erasure goes
on: it must never block an erasure forever.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from connectors.domain.declaration import declaration_of
from connectors.infra.worker_dispatch import (
    CONNECTOR_NOT_PROVISIONED,
    WORKER_FAILED,
    WORKER_THROTTLED,
)
from tests._support.connector_templates import template
from tests.connectors.api import test_delete_cleanup_route as _delete_route
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401

BOX_ITEM = _delete_route.BOX_ITEM
box = _delete_route.box  # the fixture, re-exported


def _progress(box, done: bool):
    return box.module.delete_cleanup.CleanupProgress(done=done, phase="done" if done else "file")


def _run(box, answers, *, time_left=lambda: 900.0, min_seconds=85.0):
    """``cleanup_for_erasure`` over scripted worker answers; returns (result, sleeps, run)."""
    sleeps: list[float] = []
    with (
        patch.object(box.module.delete_cleanup, "run", side_effect=answers) as run,
        patch.object(box.module, "logger") as log,
    ):
        result = box.module.cleanup_for_erasure(
            dict(BOX_ITEM), time_left=time_left, min_seconds=min_seconds, sleep=sleeps.append
        )
    return result, sleeps, run, log


def _failure(box, status: int, code: str):
    return box.module.WorkerCallFailed(status, code, f"worker said {code}")


def test_a_cleanup_asks_again_until_the_worker_is_done(box) -> None:
    result, sleeps, run, log = _run(box, [_progress(box, False), _progress(box, True)])
    assert result is True
    assert run.call_count == 2 and sleeps == []
    log.warning.assert_not_called()


def test_a_transient_failure_is_retried_then_succeeds(box) -> None:
    answers = [_failure(box, 429, WORKER_THROTTLED), _progress(box, True)]
    result, sleeps, run, log = _run(box, answers)
    assert result is True and run.call_count == 2
    assert sleeps == [box.module.ERASURE_CLEANUP_BACKOFF_SECONDS]
    log.warning.assert_not_called()


def test_a_transient_failure_that_persists_is_a_warning_and_the_erasure_goes_on(box) -> None:
    answers = [_failure(box, 502, WORKER_FAILED)] * 5
    result, sleeps, run, log = _run(box, answers)
    assert result is True  # never blocks the erasure
    assert run.call_count == box.module.ERASURE_CLEANUP_ATTEMPTS
    assert len(sleeps) == box.module.ERASURE_CLEANUP_ATTEMPTS - 1
    (call,) = log.warning.call_args_list
    assert call.kwargs["extra"]["connector_id"] == "connector-1"
    assert call.kwargs["extra"]["attempts"] == box.module.ERASURE_CLEANUP_ATTEMPTS


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_revoked_credential_or_vanished_remote_is_final_at_once(box, status) -> None:
    result, sleeps, run, log = _run(box, [_failure(box, status, "AUTHORIZATION_REVOKED")])
    assert result is True
    assert run.call_count == 1 and sleeps == []
    (call,) = log.warning.call_args_list
    assert call.kwargs["extra"]["connector_id"] == "connector-1"
    assert call.kwargs["extra"]["code"] == "AUTHORIZATION_REVOKED"


def test_a_connector_whose_worker_is_gone_has_nothing_to_clean(box) -> None:
    result, _sleeps, _run_, log = _run(box, [_failure(box, 409, CONNECTOR_NOT_PROVISIONED)])
    assert result is True
    log.warning.assert_not_called()


def test_a_type_without_cleanup_is_not_asked(box) -> None:
    box.module.declaration_for = lambda item: declaration_of(template("tams", "1.0.0"))
    result, _sleeps, run, _log = _run(box, [])
    assert result is True
    run.assert_not_called()


def test_a_connector_that_never_got_a_worker_is_not_asked(box) -> None:
    item = {k: v for k, v in BOX_ITEM.items() if not k.startswith("lambda_function")}
    with patch.object(box.module.delete_cleanup, "run") as run:
        result = box.module.cleanup_for_erasure(item, time_left=lambda: 900.0, min_seconds=85.0)
    assert result is True
    run.assert_not_called()


def test_out_of_time_stops_so_the_erasure_continues_on_a_fresh_message(box) -> None:
    result, _sleeps, run, _log = _run(box, [], time_left=lambda: 30.0)
    assert result is False
    run.assert_not_called()


def test_the_cleanup_is_asked_with_the_connectors_own_record(box) -> None:
    _result, _sleeps, run, _log = _run(box, [_progress(box, True)])
    assert run.call_args.args[0]["connector_id"] == "connector-1"
