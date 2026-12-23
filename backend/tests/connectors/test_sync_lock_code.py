"""A second sync start while the lock is held answers 409 ``CONNECTOR_SYNC_RUNNING`` and
leaves no ``SYNC#`` history row; a started sync has one row carrying the lock's job id."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from tests.connectors.api import test_manage_sync_worker_engine as base

manage_sync = base.manage_sync


class _MediaLakeError(Exception):
    def __init__(self, message, error_code=None, status_code=500, **_):
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code


def _start(repo, item=None):
    repo.get_connector.return_value = item or base._connector()
    with patch.object(manage_sync, "MediaLakeError", _MediaLakeError):
        return base._run(manage_sync.trigger_sync, base.CONNECTOR_ID, repo=repo)


def test_busy_lock_answers_409_with_code_and_writes_no_history_row():
    repo = MagicMock()
    repo.acquire_sync_lock.return_value = False
    with pytest.raises(_MediaLakeError) as err:
        _start(repo, base._connector(active_sync_job_id="job-9"))
    assert err.value.error_code == "CONNECTOR_SYNC_RUNNING"
    assert err.value.status_code == 409
    assert "already syncing (active job: job-9)" in str(err.value)
    repo.create_sync_record.assert_not_called()


def test_started_sync_has_one_history_row_with_the_lock_job_id():
    repo = MagicMock()
    repo.acquire_sync_lock.return_value = True
    out, _ = _start(repo)
    lock_id = repo.acquire_sync_lock.call_args.args[2]
    repo.create_sync_record.assert_called_once()
    assert repo.create_sync_record.call_args.kwargs["sync_id"] == lock_id
    assert out["syncId"] == lock_id


def test_awaiting_setup_keeps_its_own_conflict_and_takes_no_lock():
    repo = MagicMock()
    with (
        patch.object(manage_sync, "repository", repo),
        patch.object(manage_sync, "declaration_for", return_value=base.BOX),
        patch.object(manage_sync, "ConflictError", base._Conflict),
        pytest.raises(base._Conflict),
    ):
        manage_sync._start_sync(base._connector(status="awaiting_setup"), base._Ctx())
    repo.acquire_sync_lock.assert_not_called()
    repo.create_sync_record.assert_not_called()
