"""Downloads bridge — download lifecycle → the owner's notifications."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import downloads_bridge_handler as bridge


def _run(detail_type: str, detail: dict):
    with capture_deliveries() as client:
        result = bridge.handler(
            {
                "id": "evt-1",
                "time": "2026-01-01T00:00:00Z",
                "detail-type": detail_type,
                "detail": detail,
            },
            MagicMock(),
        )
        return result, client


def _sent(client) -> dict:
    (entry,) = client.put_events.call_args.kwargs["Entries"]
    assert entry["DetailType"] == "NotificationRequested"
    return json.loads(entry["Detail"])


BASE = {"tenant_id": "t1", "job_id": "job-9", "owner_user_id": "u1", "name": "Pick"}


def test_ready_notifies_only_the_owner_with_a_durable_link() -> None:
    result, client = _run("DownloadReady", {**BASE, "file_count": 3, "total_bytes": 5 * 1024**3})
    assert result["published"] == 1
    detail = _sent(client)
    assert detail["recipient_user_id"] == "u1"
    assert detail["notification_type"] == "job_completed"
    assert detail["action_url"] == "/?activity=job-9"
    # The Download action starts the download; the URL is minted at that click.
    assert [(a["id"], a["label"], a["url"]) for a in detail["actions"]] == [
        ("download", "Download", "/?download=job-9"),
        ("view-download", "View in Activity", "/?activity=job-9"),
    ]
    assert "amazonaws" not in json.dumps(detail)
    assert detail["group_key"] == "download:job-9"
    assert detail["metadata"]["kind"] == "download" and detail["metadata"]["job_id"] == "job-9"
    assert detail["tenant_id"] == "t1"  # single top-level field; no metadata copy
    assert "5.0 GB" in detail["body"]
    assert "http" not in json.dumps(detail), "a notification must never carry a presigned URL"


def test_restore_started_states_the_wait() -> None:
    _, client = _run(
        "DownloadRestoreStarted",
        {
            **BASE,
            "restore_count": 2,
            "retrieval_tier": "Standard",
            "eta_min_minutes": 180,
            "eta_max_minutes": 300,
        },
    )
    detail = _sent(client)
    # Its own type (persisted, bell only), not job_started, which is never stored.
    assert detail["notification_type"] == "download_restore_started"
    assert "3 h–5 h" in detail["body"]
    assert [a["id"] for a in detail["actions"]] == ["view-download"], "nothing to download yet"


def test_failure_is_high_priority() -> None:
    _, client = _run(
        "DownloadFailed",
        {**BASE, "error_code": "OBJECT_CHANGED", "error_message": "a source changed"},
    )
    detail = _sent(client)
    assert detail["notification_type"] == "job_failed"
    assert detail["priority"] == "high"


@pytest.mark.parametrize("missing", ["tenant_id", "job_id", "owner_user_id"])
def test_incomplete_events_publish_nothing(missing: str) -> None:
    detail = {k: v for k, v in BASE.items() if k != missing}
    result, client = _run("DownloadReady", detail)
    assert result["published"] == 0
    client.put_events.assert_not_called()


def test_sqs_envelopes_are_accepted() -> None:
    body = json.dumps(
        {
            "id": "evt-1",
            "time": "2026-01-01T00:00:00Z",
            "detail-type": "DownloadReady",
            "detail": BASE,
        }
    )
    with capture_deliveries():
        result = bridge.handler({"Records": [{"body": body}]}, MagicMock())
    assert result["processed"] == 1 and result["published"] == 1


# --- storage tiering ---------------

STORAGE = {
    "tenant_id": "t1",
    "request_id": "tr-1",
    "requested_by": "u1",
    "asset_id": "a-1",
    "representation_id": "rep-1",
    "storage_class": "DEEP_ARCHIVE",
}


def test_a_completed_retrieval_notifies_the_requester_with_a_link_to_the_asset() -> None:
    result, client = _run(
        "ArchiveRetrievalCompleted", {**STORAGE, "restore_expiry": "2026-12-21T00:00:00Z"}
    )
    assert result["published"] == 1
    detail = _sent(client)
    assert detail["recipient_user_id"] == "u1"
    assert detail["notification_type"] == "job_completed"
    assert detail["action_url"] == "/assets/a-1"
    assert detail["group_key"] == "storage:tr-1"
    assert "2026-12-21" in detail["body"]
    assert detail["metadata"]["kind"] == "storage"


def test_a_failed_placement_is_high_priority() -> None:
    _, client = _run(
        "StorageTierRequestFailed", {**STORAGE, "kind": "tier", "error": "AccessDenied"}
    )
    detail = _sent(client)
    assert detail["notification_type"] == "job_failed"
    assert detail["priority"] == "high"
    assert "AccessDenied" in detail["body"]


def test_a_finished_bulk_reports_its_counts() -> None:
    _, client = _run(
        "StorageTierBulkCompleted",
        {
            "tenant_id": "t1",
            "bulk_id": "tb-1",
            "requested_by": "u1",
            "completed": 98,
            "stalled": 1,
            "refused": 1,
            "failed": 0,
        },
    )
    detail = _sent(client)
    assert detail["body"] == "98 moved, 1 stalled, 1 refused or failed."
    assert detail["action_url"] == "/?activity=tb-1"


def test_a_storage_event_without_a_requester_is_skipped() -> None:
    result, client = _run("StorageTierChanged", {**STORAGE, "requested_by": ""})
    assert result["published"] == 0
    client.put_events.assert_not_called()
