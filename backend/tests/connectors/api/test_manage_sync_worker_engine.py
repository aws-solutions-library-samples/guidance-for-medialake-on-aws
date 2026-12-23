"""The one sync API, run by the connector's own worker for a poll-shape type.

``POST /connectors/{id}/sync`` and ``POST /connectors/{id}/sources/{ref}/sync`` start a
worker sync (a ``JOB#`` row marked ``engine: worker``, then ``sync`` on the worker);
``POST /connectors/{id}/sync/{syncId}/report`` is where that worker reports, and only
that connector's own worker may.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
for _p in (str(_CONNECTORS_ROOT / "api"), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.modules.setdefault("shared_utilities", MagicMock())
sys.modules.setdefault("shared_utilities.exceptions", MagicMock())
sys.modules.setdefault("shared_utilities.models", MagicMock())
sys.modules.setdefault("shared_utilities.dynamo_utils", MagicMock())
sys.modules.setdefault("shared_utilities.runtime_registry", MagicMock())
sys.modules.setdefault("events", MagicMock())
sys.modules.setdefault("provisioner", MagicMock())

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.keys", _c_keys)
_c_domain.keys = _c_keys

_mock_app = MagicMock()
_mock_app.post = lambda path: lambda fn: fn
_mock_app.get = lambda path: lambda fn: fn
_mock_handler_mod = MagicMock()
_mock_handler_mod.app = _mock_app
_mock_handler_mod.tracer.capture_method = lambda f: f
sys.modules["handler"] = _mock_handler_mod

import connectors.api.routes.manage_sync as manage_sync  # noqa: E402

CONNECTOR_ID = "conn-1"
TENANT_ID = "tenant-test"
JOB_ID = "sync-1"


class _BadRequest(Exception):
    pass


class _NotFound(Exception):
    pass


class _Conflict(Exception):
    pass


class _Forbidden(Exception):
    pass


class _ServerError(Exception):
    pass


class _Declaration:
    def __init__(self, *capabilities: str) -> None:
        self._capabilities = set(capabilities)

    def supports(self, capability: str) -> bool:
        return capability in self._capabilities


class _Ctx:
    def __init__(self, *, service: bool = False, caller: str | None = None) -> None:
        self.tenant_id = TENANT_ID
        self.user_id = "user-test"
        self.email = "someone@example.com"
        self.is_service = service
        self.raw_claims = {"callerConnectorId": caller} if caller is not None else {}


BOX = _Declaration("poll", "sources", "sync")
S3 = _Declaration("sync")


def _connector(**extra: Any) -> dict[str, Any]:
    return {"connector_id": CONNECTOR_ID, "tenant_id": TENANT_ID, "status": "active", **extra}


def _run(
    route, *args, ctx=None, declaration=BOX, job_row=None, body=None, repo=None, invoke_error=None
):
    repo = repo or MagicMock()
    if not isinstance(repo.get_connector.return_value, dict):
        repo.get_connector.return_value = _connector()
    if not isinstance(repo.create_sync_record.return_value, dict):
        repo.create_sync_record.return_value = {"sync_id": JOB_ID, "started_at": "t0"}
    gateway = MagicMock()
    gateway.enabled = True
    gateway.get_job.return_value = job_row
    jobs = MagicMock()
    jobs.apply_report.side_effect = lambda _t, job, report: {
        **job,
        "status": report.status if report.terminal else job["status"],
    }
    invoke = MagicMock(side_effect=invoke_error)
    publish = MagicMock()
    event = MagicMock()
    event.json_body = body
    with (
        patch.object(manage_sync, "get_current_context", return_value=ctx or _Ctx()),
        patch.object(manage_sync, "repository", repo),
        patch.object(manage_sync, "_sync_job_gateway", gateway),
        patch.object(manage_sync, "worker_sync_jobs", jobs),
        patch.object(manage_sync, "invoke_worker", invoke),
        patch.object(manage_sync, "_publish_event", publish),
        patch.object(manage_sync, "declaration_for", return_value=declaration),
        patch.object(manage_sync.uuid, "uuid4", return_value=JOB_ID),
        patch.object(manage_sync, "metrics", MagicMock()),
        patch.object(manage_sync, "lambda_client", MagicMock()),
        patch.object(manage_sync, "json_response", lambda data, status_code=200: data),
        patch.object(manage_sync, "BadRequestError", _BadRequest),
        patch.object(manage_sync, "NotFoundError", _NotFound),
        patch.object(manage_sync, "ConflictError", _Conflict),
        patch.object(manage_sync, "ForbiddenError", _Forbidden),
        patch.object(manage_sync, "InternalServerError", _ServerError),
        patch.object(manage_sync.app, "current_event", event),
    ):
        out = route(*args)
    return out, {"repo": repo, "jobs": jobs, "invoke": invoke, "publish": publish}


def test_a_poll_type_sync_creates_a_worker_job_and_asks_its_worker():
    out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID)
    assert out["syncId"] == JOB_ID
    assert out["type"] == "manual"
    assert m["jobs"].create_job.call_args.kwargs["scope"] is None
    item, action, payload = m["invoke"].call_args.args
    assert action == "sync"
    assert payload == {"action": "sync", "syncId": JOB_ID, "mode": "copy"}
    assert m["invoke"].call_args.kwargs == {"asynchronous": True}
    m["repo"].acquire_sync_lock.assert_called_once_with(TENANT_ID, CONNECTOR_ID, JOB_ID)


def test_a_source_sync_names_the_source_to_the_worker():
    out, m = _run(manage_sync.trigger_source_sync, CONNECTOR_ID, "box-folder-42")
    assert out["type"] == "source"
    assert out["sourceRef"] == "box-folder-42"
    assert m["jobs"].create_job.call_args.kwargs["scope"] == "box-folder-42"
    assert m["invoke"].call_args.args[2] == {
        "action": "sync",
        "syncId": JOB_ID,
        "mode": "copy",
        "sourceRef": "box-folder-42",
    }
    assert m["repo"].create_sync_record.call_args.args[2] == "source"
    assert m["repo"].create_sync_record.call_args.kwargs["sync_id"] == JOB_ID


def test_a_source_that_is_not_watched_is_not_found():
    repo = MagicMock()
    repo.get_source.return_value = None
    with pytest.raises(_NotFound):
        _run(manage_sync.trigger_source_sync, CONNECTOR_ID, "box-folder-42", repo=repo)
    repo.acquire_sync_lock.assert_not_called()


def test_a_batch_type_syncs_as_a_whole_not_by_source():
    with pytest.raises(_BadRequest):
        _run(
            manage_sync.trigger_source_sync,
            CONNECTOR_ID,
            "box-folder-42",
            declaration=_Declaration("sync", "sources"),
        )


def test_a_batch_type_still_starts_the_batch_engine():
    with patch.dict("os.environ", {"SYNC_LAMBDA_ARN": "arn:aws:lambda:r:1:function:engine"}):
        _out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID, declaration=S3)
    m["jobs"].create_job.assert_not_called()
    m["invoke"].assert_not_called()


def test_a_worker_that_cannot_be_asked_releases_the_lock_and_fails_the_history_row():
    repo = MagicMock()
    with pytest.raises(_ServerError):
        _run(manage_sync.trigger_sync, CONNECTOR_ID, repo=repo, invoke_error=RuntimeError("x"))
    repo.release_sync_lock.assert_called_once_with(TENANT_ID, CONNECTOR_ID, status="active")
    repo.mark_sync_record.assert_called_once_with(TENANT_ID, CONNECTOR_ID, JOB_ID, "failed")


def _repo_with(**record: Any) -> MagicMock:
    repo = MagicMock()
    repo.get_connector.return_value = _connector(**record)
    return repo


class TestSyncMode:
    """``POST /connectors/{id}/sync`` takes ``mode``: ``copy`` (the default) or ``count``."""

    def test_the_default_is_copy_and_it_is_kept_on_the_history_and_job_rows(self):
        out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID)

        assert out["mode"] == "copy"
        assert m["repo"].create_sync_record.call_args.kwargs["mode"] == "copy"
        assert m["jobs"].create_job.call_args.kwargs["mode"] == "copy"
        assert m["invoke"].call_args.args[2]["mode"] == "copy"

    def test_a_count_is_sent_to_the_worker_and_kept_on_both_rows(self):
        out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID, body={"mode": "count"})

        assert out["mode"] == "count"
        assert m["repo"].create_sync_record.call_args.kwargs["mode"] == "count"
        assert m["jobs"].create_job.call_args.kwargs["mode"] == "count"
        assert m["invoke"].call_args.args[2] == {
            "action": "sync",
            "syncId": JOB_ID,
            "mode": "count",
        }

    def test_the_first_copy_sets_the_marker(self):
        _out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID, body={"mode": "copy"})

        m["repo"].mark_first_copy_started.assert_called_once_with(TENANT_ID, CONNECTOR_ID)

    def test_a_count_never_sets_the_marker(self):
        _out, m = _run(manage_sync.trigger_sync, CONNECTOR_ID, body={"mode": "count"})

        m["repo"].mark_first_copy_started.assert_not_called()

    def test_a_copy_after_the_first_does_not_write_the_marker_again(self):
        repo = _repo_with(first_copy_started_at="2026-12-19T00:00:00+00:00")

        _run(manage_sync.trigger_sync, CONNECTOR_ID, repo=repo)

        repo.mark_first_copy_started.assert_not_called()

    def test_a_sync_that_could_not_start_leaves_the_marker_unset(self):
        repo = MagicMock()
        with pytest.raises(_ServerError):
            _run(manage_sync.trigger_sync, CONNECTOR_ID, repo=repo, invoke_error=RuntimeError("x"))

        repo.mark_first_copy_started.assert_not_called()

    def test_a_marker_that_cannot_be_written_does_not_fail_the_running_sync(self):
        repo = MagicMock()
        repo.mark_first_copy_started.side_effect = RuntimeError("throttled")

        out, _m = _run(manage_sync.trigger_sync, CONNECTOR_ID, repo=repo)

        assert out["syncId"] == JOB_ID

    def test_a_source_sync_is_a_copy(self):
        _out, m = _run(manage_sync.trigger_source_sync, CONNECTOR_ID, "box-folder-42")

        assert m["invoke"].call_args.args[2]["mode"] == "copy"
        m["repo"].mark_first_copy_started.assert_called_once()

    def test_a_count_source_sync_is_a_count_and_writes_nothing(self):
        """A ``count`` of one source counts: the worker is asked to count, both rows keep
        ``count``, and the first-copy marker is not written."""
        out, m = _run(
            manage_sync.trigger_source_sync, CONNECTOR_ID, "box-folder-42", body={"mode": "count"}
        )

        assert out["mode"] == "count"
        assert m["invoke"].call_args.args[2] == {
            "action": "sync",
            "syncId": JOB_ID,
            "mode": "count",
            "sourceRef": "box-folder-42",
        }
        assert m["repo"].create_sync_record.call_args.kwargs["mode"] == "count"
        assert m["jobs"].create_job.call_args.kwargs["mode"] == "count"
        m["repo"].mark_first_copy_started.assert_not_called()

    def test_a_source_sync_with_an_unknown_mode_is_a_bad_request_and_starts_nothing(self):
        repo = _repo_with()
        with pytest.raises(_BadRequest):
            _run(
                manage_sync.trigger_source_sync,
                CONNECTOR_ID,
                "box-folder-42",
                body={"mode": "everything"},
                repo=repo,
            )

        repo.acquire_sync_lock.assert_not_called()
        repo.create_sync_record.assert_not_called()

    @pytest.mark.parametrize("body", [{"mode": "everything"}, {"mode": 1}, {"mode": ""}, ["count"]])
    def test_a_mode_that_is_not_known_is_a_bad_request_and_starts_nothing(self, body):
        repo = MagicMock()
        with pytest.raises(_BadRequest):
            _run(manage_sync.trigger_sync, CONNECTOR_ID, body=body, repo=repo)

        repo.create_sync_record.assert_not_called()
        repo.acquire_sync_lock.assert_not_called()

    def test_a_count_for_a_batch_type_is_a_bad_request(self):
        """Only a worker can answer a count: the batch engine lists and feeds in one job."""
        repo = MagicMock()
        with pytest.raises(_BadRequest):
            _run(
                manage_sync.trigger_sync,
                CONNECTOR_ID,
                declaration=S3,
                body={"mode": "count"},
                repo=repo,
            )

        repo.acquire_sync_lock.assert_not_called()

    def test_a_copy_for_a_batch_type_still_works(self):
        with patch.dict("os.environ", {"SYNC_LAMBDA_ARN": "arn:aws:lambda:r:1:function:engine"}):
            out, _m = _run(manage_sync.trigger_sync, CONNECTOR_ID, declaration=S3)

        assert out["mode"] == "copy"


class TestAwaitingSetupSync:
    """A connector waiting for its setup is never synced."""

    @pytest.mark.parametrize(
        ("route", "args"),
        [
            (manage_sync.trigger_sync, (CONNECTOR_ID,)),
            (manage_sync.trigger_source_sync, (CONNECTOR_ID, "box-folder-42")),
        ],
    )
    def test_it_is_refused_with_a_409_and_nothing_starts(self, route, args):
        repo = _repo_with(status="awaiting_setup")

        out, m = _run(route, *args, repo=repo)

        assert getattr(out, "status_code", 409) == 409
        assert not isinstance(out, dict)
        repo.create_sync_record.assert_not_called()
        repo.acquire_sync_lock.assert_not_called()
        m["jobs"].create_job.assert_not_called()
        m["invoke"].assert_not_called()

    def test_the_answer_carries_the_stable_code(self):
        from connectors.api.provisioning_guard import refuse_while_awaiting_setup

        response = refuse_while_awaiting_setup({"status": "awaiting_setup"}, command="sync")

        assert response.status_code == 409
        assert '"CONNECTOR_AWAITING_SETUP"' in response.body

    @pytest.mark.parametrize("status", ["active", "inactive", "error", "syncing", "provisioning"])
    def test_every_other_status_is_not_refused_by_this_rule(self, status):
        from connectors.api.provisioning_guard import refuse_while_awaiting_setup

        assert refuse_while_awaiting_setup({"status": status}, command="sync") is None

    def test_the_last_guard_inside_the_start_refuses_it_too(self):
        item = _connector(status="awaiting_setup")
        repo = MagicMock()
        with (
            patch.object(manage_sync, "repository", repo),
            patch.object(manage_sync, "declaration_for", return_value=BOX),
            patch.object(manage_sync, "ConflictError", _Conflict),
            pytest.raises(_Conflict),
        ):
            manage_sync._start_sync(item, _Ctx())

        repo.create_sync_record.assert_not_called()


def _worker_job(**extra: Any) -> dict[str, Any]:
    return {
        "job_id": JOB_ID,
        "connector_id": CONNECTOR_ID,
        "tenant_id": TENANT_ID,
        "engine": "worker",
        "status": "processing",
        **extra,
    }


def _report(body, *, ctx=None, job_row=None):
    return _run(
        manage_sync.report_sync,
        CONNECTOR_ID,
        JOB_ID,
        ctx=ctx or _Ctx(service=True, caller=CONNECTOR_ID),
        job_row=job_row if job_row is not None else _worker_job(),
        body=body,
    )


def test_the_connectors_own_worker_reports_progress():
    out, m = _report({"status": "running", "stats": {"total_objects_scanned": 3}})
    assert out == {"syncId": JOB_ID, "status": "processing"}
    m["repo"].release_sync_lock.assert_not_called()


def test_a_final_report_releases_the_lock_and_closes_the_history_row():
    out, m = _report({"status": "completed"})
    assert out["status"] == "completed"
    m["repo"].release_sync_lock.assert_called_once_with(TENANT_ID, CONNECTOR_ID, status="active")
    args = m["repo"].mark_sync_record.call_args
    assert args.args == (TENANT_ID, CONNECTOR_ID, JOB_ID, "completed")
    assert args.kwargs["stats"]["objects_processed"] == 0


def test_a_count_reports_like_any_worker_sync_and_never_sets_the_first_copy_marker():
    out, m = _report(
        {"status": "completed", "stats": {"total_objects_scanned": 9}},
        job_row=_worker_job(mode="count"),
    )

    assert out["status"] == "completed"
    m["repo"].release_sync_lock.assert_called_once_with(TENANT_ID, CONNECTOR_ID, status="active")
    assert m["repo"].mark_sync_record.call_args.args[3] == "completed"
    m["repo"].mark_first_copy_started.assert_not_called()


@pytest.mark.parametrize("report_status", ["running", "completed", "failed"])
def test_a_report_on_a_finished_sync_touches_no_lock_and_no_history(report_status):
    finished = _worker_job(status="completed")
    out, m = _report({"status": report_status, "succeeded": ["k/1"]}, job_row=finished)
    assert out["status"] in ("completed", "failed")
    m["repo"].release_sync_lock.assert_not_called()
    m["repo"].mark_sync_record.assert_not_called()
    m["jobs"].apply_report.assert_called_once()


def test_a_report_on_a_finished_sync_still_needs_the_connectors_own_worker():
    with pytest.raises(_Forbidden):
        _report(
            {"status": "running", "succeeded": ["k/1"]},
            ctx=_Ctx(service=True, caller="another-connector"),
            job_row=_worker_job(status="failed"),
        )


@pytest.mark.parametrize(
    "ctx",
    [
        _Ctx(),
        _Ctx(service=True),
        _Ctx(service=True, caller="another-connector"),
        _Ctx(service=False, caller=CONNECTOR_ID),
    ],
)
def test_only_the_connectors_own_worker_may_report(ctx):
    with pytest.raises(_Forbidden):
        _report({"status": "completed"}, ctx=ctx)


def test_a_batch_engine_job_takes_no_worker_report():
    with pytest.raises(_Conflict):
        _report({"status": "completed"}, job_row=_worker_job(engine=None))


def test_a_malformed_report_is_a_bad_request():
    with pytest.raises(_BadRequest):
        _report({"status": "exploded"})


def test_another_connectors_job_is_not_found():
    with pytest.raises(_NotFound):
        _report({"status": "running"}, job_row=_worker_job(connector_id="someone-else"))


@pytest.mark.parametrize("route", ["get_sync_pipeline", "get_sync_logs", "get_sync_batch_job"])
def test_the_batch_views_refuse_a_worker_job(route):
    with pytest.raises(_Conflict):
        _run(getattr(manage_sync, route), CONNECTOR_ID, JOB_ID, job_row=_worker_job())


def test_retrying_a_worker_syncs_failures_hands_them_to_its_worker():
    claimed = ["f/1", "f/2"]
    with patch.object(manage_sync.sync_failures, "claim_keys", return_value=claimed) as claim:
        out, m = _run(
            manage_sync.retry_sync_failures,
            CONNECTOR_ID,
            JOB_ID,
            job_row=_worker_job(status="completed"),
            body={"keys": ["f/1", "f/2", "f/3"]},
        )
    assert claim.call_args.args[1:] == (JOB_ID, ["f/1", "f/2", "f/3"])
    assert m["invoke"].call_args.args[1:] == ("sync_retry", {"syncId": JOB_ID, "keys": claimed})
    assert out == {"queued": 2, "skipped": 1}
