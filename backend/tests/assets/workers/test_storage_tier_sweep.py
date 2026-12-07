"""The storage-tier sweep and the Worker failure reports, on the real repository."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from domain.restore_requests import iso_before
from workers.handle_version_restore_failed import handler as failed_worker
from workers.storage_tier_sweep import handler as sweep

from shared_utilities.time_utils import utc_iso
from tests.assets.api.routes.test_overwrite_versioning import _ids, _register
from tests.assets.api.routes.test_overwrite_versioning import repo as _repo_fixture
from tests.assets.api.routes.test_storage_tiering import _retrieve, _set_location, _tier_rep

repo = _repo_fixture


def _backdate(repo, minutes: int):
    _, asset_id, rep_id = _ids(repo)
    row = repo.get_placement_request("t1", asset_id, rep_id)
    repo.settle_placement_request(
        "t1",
        asset_id,
        rep_id,
        request_id=row["request_id"],
        updates={"requested_at": iso_before(utc_iso(), minutes * 60)},
    )
    return row


def _run_sweep(repo, head: dict | None = None):
    storage = MagicMock()
    if head is not None:
        storage.head.return_value = head
    roots = MagicMock()
    roots.get.return_value = MagicMock(locator=MagicMock(bucket="intake"))
    with (
        patch.object(sweep, "_repository", repo),
        patch.object(sweep, "_storage", storage),
        patch.object(sweep, "_roots", roots),
        patch.object(sweep, "publish_event") as published,
    ):
        result = sweep.handler({}, MagicMock())
    return result, storage, [type(c.args[0]).__name__ for c in published.call_args_list]


def test_a_retrieval_past_its_wait_is_completed_from_a_head(repo):
    _register(size=10, checksum="h", object_version_id="ov-1")
    _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})
    _backdate(repo, 721)  # Standard on DEEP_ARCHIVE: high end 720 min

    result, storage, events = _run_sweep(
        repo,
        head={
            "storage_class": "DEEP_ARCHIVE",
            "restore": 'ongoing-request="false", expiry-date="Fri, 21 Dec 2029 00:00:00 GMT"',
            "archive_status": None,
        },
    )

    assert result == {"record_restored": 1}
    assert storage.head.call_args.args == ("intake", "shared/default/uploads/cut.edl")
    assert storage.head.call_args.kwargs == {"version_id": "ov-1"}
    assert "ArchiveRetrievalCompleted" in events and "EffectiveStorageClassChanged" in events
    loc, _, _ = _ids(repo)
    assert loc["storage_status"] == "restore_completed"
    assert loc["restore_expiry"] == "Fri, 21 Dec 2029 00:00:00 GMT"
    assert repo.list_open_placement_requests() == []


def test_a_retrieval_still_restoring_waits_and_one_not_due_is_not_headed(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})

    result, storage, _ = _run_sweep(repo)
    assert result == {"wait": 1}
    storage.head.assert_not_called()

    _backdate(repo, 721)
    result, _, _ = _run_sweep(
        repo, head={"storage_class": "DEEP_ARCHIVE", "restore": 'ongoing-request="true"'}
    )
    assert result == {"wait": 1}


def test_nothing_restoring_past_the_wait_fails_the_request(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})
    _backdate(repo, 721)

    result, _, _ = _run_sweep(repo, head={"storage_class": "DEEP_ARCHIVE", "restore": None})

    assert result == {"fail": 1}
    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert row["status"] == "failed" and row["error"] == "RESTORE_NOT_IN_PROGRESS"
    assert repo.list_open_placement_requests() == []


def test_a_stalled_placement_is_closed(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")
    _tier_rep(repo, {"tier": "offline"})
    _backdate(repo, 73 * 60)

    result, _, events = _run_sweep(repo)

    assert result == {"close": 1} and events == []
    assert repo.list_open_placement_requests() == []


def test_a_placement_the_locations_say_completed_is_announced_and_closed(repo):
    """The Worker's PATCH recorded the class but its announcement was lost."""
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    _tier_rep(repo, {"tier": "offline"})
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    result, _, events = _run_sweep(repo)

    assert result == {"close": 1}
    assert events == ["StorageTierChanged"]
    assert repo.get_placement_request("t1", asset_id, rep_id)["completed_at"]
    assert repo.list_open_placement_requests() == []


def _report(repo, detail_type: str, detail: dict):
    with (
        patch.object(failed_worker, "_repository", repo),
        patch.object(failed_worker, "publish_event") as published,
    ):
        result = failed_worker.handler(
            {
                "Records": [
                    {
                        "messageId": "m1",
                        "body": json.dumps({"detail-type": detail_type, "detail": detail}),
                    }
                ]
            },
            MagicMock(),
        )
    return result, [c.args[0] for c in published.call_args_list]


def test_the_workers_failure_report_marks_the_request_and_republishes(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="DEEP_ARCHIVE")
    data, _, _ = _retrieve(repo, {})

    result, events = _report(
        repo,
        "StorageTierRequestFailed",
        {
            "tenantId": "t1",
            "assetId": asset_id,
            "representationId": rep_id,
            "requestId": data["requestId"],
            "kind": "retrieve",
            "error": "AccessDenied",
        },
    )

    assert result == {"batchItemFailures": []}
    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert (row["status"], row["error"]) == ("failed", "AccessDenied")
    (event,) = events
    assert type(event).__name__ == "StorageTierRequestFailed"
    assert (event.request_id, event.requested_by, event.kind) == (
        data["requestId"],
        "usr-1",
        "retrieve",
    )
    assert repo.list_open_placement_requests() == []


def test_a_late_report_for_another_request_marks_nothing(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})

    _, events = _report(
        repo,
        "StorageTierRequestFailed",
        {
            "tenantId": "t1",
            "assetId": asset_id,
            "representationId": rep_id,
            "requestId": "tr-old",
            "error": "X",
        },
    )

    assert events == []
    assert repo.get_placement_request("t1", asset_id, rep_id)["status"] == "requested"


def test_a_downgrade_report_is_recorded_on_the_request(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")
    data, _, _ = _retrieve(repo, {"retrievalTier": "Expedited"})

    _report(
        repo,
        "StorageTierRetrievalDowngraded",
        {
            "tenantId": "t1",
            "assetId": asset_id,
            "representationId": rep_id,
            "requestId": data["requestId"],
            "retrievalTier": "Standard",
        },
    )

    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert row["retrieval_tier"] == "Standard" and row["retrieval_tier_downgraded"] is True


def test_a_downloads_retrieval_failure_is_handed_to_its_job(repo):
    """``dl-{job}-{index}`` is a download's retrieval: it has no placement row, so the
    report goes to the download worker as a ``retrieval_failed`` step instead."""
    with patch.object(failed_worker, "_send_download_step") as sent:
        result, events = _report(
            repo,
            "StorageTierRequestFailed",
            {
                "tenantId": "t1",
                "assetId": "a-1",
                "representationId": "rep-1",
                "requestId": "dl-279097e8a3a74a6389aac5f284acafdb-3",
                "kind": "retrieve",
                "error": "AccessDenied",
                "message": "Access Denied",
            },
        )

    assert result == {"batchItemFailures": []}
    assert events == []  # nothing republished: no placement request failed
    sent.assert_called_once_with(
        {
            "type": "retrieval_failed",
            "tenant_id": "t1",
            "job_id": "279097e8a3a74a6389aac5f284acafdb",
            "index": 3,
            "error": "AccessDenied",
            "detail": "Access Denied",
        }
    )


def test_a_downloads_downgrade_report_is_ignored(repo):
    with patch.object(failed_worker, "_send_download_step") as sent:
        result, events = _report(
            repo,
            "StorageTierRetrievalDowngraded",
            {
                "tenantId": "t1",
                "assetId": "a-1",
                "representationId": "rep-1",
                "requestId": "dl-job-0",
                "retrievalTier": "Standard",
            },
        )

    assert result == {"batchItemFailures": []}
    sent.assert_not_called()
    assert events == []
