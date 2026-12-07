"""One restore in flight per representation, through the real routes.

Observed on a test deployment: a double-click on Restore sent two requests, both answered 202,
the connector copied the bytes back twice, and retention then pruned two older
versions to make room for the duplicates. A copy that failed in the Worker
(``AssetVersionRestoreFailed``) was never reported to anyone.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from api.routes import manage_versions
from domain import restore_requests
from domain.restore_requests import (
    RESTORE_REQUEST_WINDOW_SECONDS,
    iso_before,
    request_view,
)

from shared_utilities.exceptions import MediaLakeError
from shared_utilities.time_utils import utc_iso
from tests.assets.api.routes.test_overwrite_versioning import (
    CTX,
    _ids,
    _register,
    _versions,
)
from tests.assets.api.routes.test_overwrite_versioning import repo as _repo_fixture

#: The moto-backed repository the overwrite-versioning tests register through.
repo = _repo_fixture


def _restore(repo, version_id: str, *, answer=(202, {}), side_effect=None):
    _, asset_id, rep_id = _ids(repo)
    with (
        patch.object(manage_versions, "_repository", repo),
        patch.object(manage_versions, "get_current_context", return_value=CTX),
        patch.object(
            manage_versions, "_request_restore_copy", return_value=answer, side_effect=side_effect
        ) as sent,
    ):
        response = manage_versions.restore_version.__wrapped__(  # type: ignore[attr-defined]
            asset_id, rep_id, version_id
        )
    return json.loads(response.body)["data"], response.status_code, sent


def _listing(repo) -> dict:
    _, asset_id, rep_id = _ids(repo)
    with (
        patch.object(manage_versions, "_repository", repo),
        patch.object(manage_versions, "get_current_context", return_value=CTX),
    ):
        response = manage_versions.list_versions.__wrapped__(  # type: ignore[attr-defined]
            asset_id, rep_id
        )
    return json.loads(response.body)["data"]


def _three_versions(repo):
    for n in (1, 2, 3):
        _register(size=n, checksum=f"h-{n}", object_version_id=f"ov-{n}", sequencer=f"0{n}", at=n)
    return _versions(repo)


def test_a_second_request_for_the_same_version_copies_nothing_again(repo):
    v1, _, _ = _three_versions(repo)

    first, status1, sent1 = _restore(repo, v1["version_id"])
    second, status2, sent2 = _restore(repo, v1["version_id"])

    assert (status1, status2) == (202, 202)
    assert (first["duplicate"], second["duplicate"]) == (False, True)
    assert second["requestedAt"] == first["requestedAt"]
    sent1.assert_called_once()
    sent2.assert_not_called()
    assert _listing(repo)["restoreRequest"] == {
        "status": "requested",
        "versionId": v1["version_id"],
        "requestedAt": first["requestedAt"],
    }


def test_restoring_another_version_while_one_is_in_flight_is_refused(repo):
    v1, v2, _ = _three_versions(repo)
    _restore(repo, v1["version_id"])

    with pytest.raises(MediaLakeError) as refused:
        _restore(repo, v2["version_id"])

    assert refused.value.status_code == 409
    assert refused.value.error_code == "RESTORE_IN_PROGRESS"


def test_the_copy_registering_completes_the_request_and_frees_the_slot(repo):
    v1, v2, _ = _three_versions(repo)
    _restore(repo, v1["version_id"])

    copy = _register(size=1, checksum="h-1", object_version_id="ov-4", sequencer="04", at=4)

    assert _listing(repo)["restoreRequest"] == {
        "status": "completed",
        "versionId": v1["version_id"],
        "requestedAt": _listing(repo)["restoreRequest"]["requestedAt"],
        "resultVersionId": copy["versionId"],
    }
    # The slot is free: the same version or another may be restored again.
    again, status, sent = _restore(repo, v2["version_id"])
    assert (status, again["duplicate"]) == (202, False)
    sent.assert_called_once()


def test_a_connector_refusal_frees_the_slot_and_is_reported(repo):
    v1, _, _ = _three_versions(repo)
    refusal = (422, {"error": {"code": "CONNECTOR_READ_ONLY", "message": "read only"}})

    with pytest.raises(MediaLakeError):
        _restore(repo, v1["version_id"], answer=refusal)

    assert _listing(repo)["restoreRequest"]["status"] == "failed"
    assert _listing(repo)["restoreRequest"]["error"] == "CONNECTOR_READ_ONLY"
    # Nothing was queued, so the retry is a real request, not a "duplicate".
    retry, status, sent = _restore(repo, v1["version_id"])
    assert (status, retry["duplicate"]) == (202, False)
    sent.assert_called_once()


def test_an_unreachable_connector_frees_the_slot(repo):
    v1, _, _ = _three_versions(repo)

    with pytest.raises(TimeoutError):
        _restore(repo, v1["version_id"], side_effect=TimeoutError("connect timeout"))

    assert _listing(repo)["restoreRequest"]["error"] == "CONNECTOR_UNREACHABLE"


def test_the_worker_reporting_a_failed_copy_marks_the_request_failed(repo):
    v1, _, _ = _three_versions(repo)
    _restore(repo, v1["version_id"])
    _, asset_id, rep_id = _ids(repo)

    marked = restore_requests.mark_failed(
        repo,
        tenant_id="t1",
        asset_id=asset_id,
        rep_id=rep_id,
        version_id=v1["version_id"],
        object_version_id="ov-1",
        error="NoSuchVersion",
        now_iso=utc_iso(),
    )

    assert marked is True
    view = _listing(repo)["restoreRequest"]
    assert (view["status"], view["error"]) == ("failed", "NoSuchVersion")
    assert "failedAt" in view


def test_a_failure_for_an_older_copy_does_not_mark_a_newer_request(repo):
    v1, v2, _ = _three_versions(repo)
    _restore(repo, v2["version_id"])
    _, asset_id, rep_id = _ids(repo)

    for version_id, object_version_id in ((v1["version_id"], "ov-1"), (v2["version_id"], "ov-9")):
        assert not restore_requests.mark_failed(
            repo,
            tenant_id="t1",
            asset_id=asset_id,
            rep_id=rep_id,
            version_id=version_id,
            object_version_id=object_version_id,
            error="NoSuchVersion",
            now_iso=utc_iso(),
        )
    assert _listing(repo)["restoreRequest"]["status"] == "requested"


def test_the_restore_request_row_stays_out_of_the_asset_tree(repo):
    v1, _, _ = _three_versions(repo)
    _restore(repo, v1["version_id"])
    _, asset_id, _ = _ids(repo)

    rows = repo.get_asset_tree("t1", asset_id)
    assert rows
    assert all(r.get("entity_type") != "restore_request" for r in rows)
    assert len(_versions(repo)) == 3


# ---- request_view: the derived state, without storage ----------------------------


NOW = "2026-11-22T12:00:00.000000Z"


def _req(**kw) -> dict:
    return {"status": "requested", "version_id": "v1", "requested_at": NOW, **kw}


def test_a_stale_request_no_longer_holds_the_slot():
    old = iso_before(NOW, RESTORE_REQUEST_WINDOW_SECONDS + 1)
    assert request_view(_req(requested_at=old), [], now_iso=NOW).status == "expired"
    fresh = iso_before(NOW, RESTORE_REQUEST_WINDOW_SECONDS - 1)
    assert request_view(_req(requested_at=fresh), [], now_iso=NOW).status == "requested"


def test_an_older_restore_of_the_same_version_does_not_complete_a_new_request():
    earlier_copy = {"version_id": "v9", "restored_from": "v1", "created_at": iso_before(NOW, 60)}
    assert request_view(_req(), [earlier_copy], now_iso=NOW).status == "requested"
    later_copy = {**earlier_copy, "created_at": "2026-11-22T12:00:05.000000Z"}
    view = request_view(_req(), [earlier_copy, later_copy], now_iso=NOW)
    assert (view.status, view.result_version_id) == ("completed", "v9")


def test_no_request_and_a_malformed_request_have_no_view():
    assert request_view(None, [], now_iso=NOW) is None
    assert request_view({"status": "requested"}, [], now_iso=NOW) is None


def test_restoring_bytes_that_are_already_current_is_refused(repo):
    """Observed on a test deployment: a version whose bytes the current version already has.

    The copy changes nothing, so ingest records the same bytes seen again and no new
    version; the request never completed and held every restore for five minutes.
    """
    v1, _, _ = _three_versions(repo)
    _restore(repo, v1["version_id"])
    _register(size=1, checksum="h-1", object_version_id="ov-4", sequencer="04", at=4)
    # Deployed META carries no content_hash of its own (test deployment): the check must read
    # the current version's row, not META.
    _, asset_id, rep_id = _ids(repo)
    repo.update_representation("t1", asset_id, rep_id, {"content_hash": None})

    with pytest.raises(MediaLakeError) as refused:
        _restore(repo, v1["version_id"])

    assert (refused.value.status_code, refused.value.error_code) == (
        409,
        "RESTORE_ALREADY_CURRENT",
    )


def test_a_request_whose_copy_was_seen_again_as_current_completes():
    current_row = {"version_id": "v4", "content_hash": "h-1", "created_at": "2026-11-22T11:00:00Z"}
    versions = [{"version_id": "v1", "content_hash": "h-1"}, current_row]
    meta = {"current_version_id": "v4", "last_seen_at": "2026-11-22T12:00:03.000000Z"}

    view = request_view(_req(), versions, now_iso=NOW, current=meta)
    assert (view.status, view.result_version_id) == ("completed", "v4")
    # Seen before the request: an older touch, not this request's copy.
    stale = {**meta, "last_seen_at": "2026-11-22T11:59:00.000000Z"}
    assert request_view(_req(), versions, now_iso=NOW, current=stale).status == "requested"


def test_restoring_the_oldest_version_at_the_limit_completes_by_hash(repo):
    """Observed on a test deployment: the copy's hash arrives after retention pruned its source.

    Nothing was left to stamp ``restored_from`` from, so the request never completed
    and held every restore until it expired.
    """
    for n in range(1, 4):
        _register(size=n, checksum=f"h-{n}", object_version_id=f"ov-{n}", sequencer=f"0{n}", at=n)
    v1 = _versions(repo)[0]
    _restore(repo, v1["version_id"])
    # The copy registers hashless, retention (2 kept) prunes v1, then the hash attaches.
    with patch.dict("os.environ", {"ASSET_VERSIONS_DEFAULT_MAX": "2"}):
        copy = _register(size=1, object_version_id="ov-4", sequencer="04", at=4)
    assert v1["version_id"] not in {r["version_id"] for r in _versions(repo)}
    _, asset_id, rep_id = _ids(repo)
    repo.update_representation_version(
        "t1", asset_id, rep_id, copy["versionId"], {"content_hash": "h-1"}
    )

    view = _listing(repo)["restoreRequest"]
    assert (view["status"], view["resultVersionId"]) == ("completed", copy["versionId"])


def test_an_older_version_with_the_same_bytes_does_not_complete_a_new_request():
    earlier = {"version_id": "v5", "content_hash": "h-1", "created_at": iso_before(NOW, 60)}
    req = _req(content_hash="h-1")
    assert request_view(req, [earlier], now_iso=NOW).status == "requested"
    later = {**earlier, "version_id": "v6", "created_at": "2026-11-22T12:00:04.000000Z"}
    assert request_view(req, [earlier, later], now_iso=NOW).result_version_id == "v6"


def test_restoring_an_offline_object_version_is_refused_with_the_fix_named(repo):
    """S3 refuses CopyObject from a Glacier source; the catalog says so up front
    (VERSION_ARCHIVED, retrieve first)."""
    v1, _, _ = _three_versions(repo)
    loc, asset_id, rep_id = _ids(repo)
    row = repo.get_representation_version("t1", asset_id, rep_id, v1["version_id"])
    captured = [{**entry, "storage_class": "DEEP_ARCHIVE"} for entry in row["component_locations"]]
    repo.update_representation_version(
        "t1", asset_id, rep_id, v1["version_id"], {"component_locations": captured}
    )

    with pytest.raises(MediaLakeError) as info:
        _restore(repo, v1["version_id"])

    assert (info.value.status_code, info.value.error_code) == (409, "VERSION_ARCHIVED")
    assert info.value.details["storageTier"] == "offline"
    # Nothing was claimed: the slot stays free for the retrieval that follows.
    assert repo.get_restore_request("t1", asset_id, rep_id) is None
