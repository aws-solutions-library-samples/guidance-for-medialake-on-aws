"""Agent-execution bridge — terminal execution → initiator notification.

Verifies the golden-path bridge:

* ``ExecutionCompleted`` with an initiator → one JOB_COMPLETED
  ``NotificationRequested`` addressed to that initiator;
* ``ExecutionFailed`` with an initiator → one JOB_FAILED notification carrying
  the error message;
* an event with NO initiator → nothing published (event/system-triggered runs
  have no inbox to notify);
* the action_url deep-links to the executions view with the execution id.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import agent_execution_bridge_handler as bridge


@pytest.fixture(autouse=True)
def _reset_client():
    bridge._events_client = None
    yield
    bridge._events_client = None


def _run(detail_type, detail):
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


def _published_detail(client):
    entries = client.put_events.call_args.kwargs["Entries"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["Source"] == "media-lake.notifications"
    assert entry["DetailType"] == "NotificationRequested"
    return json.loads(entry["Detail"])


def test_completed_notifies_initiator():
    result, client = _run(
        "ExecutionCompleted",
        {
            "tenant_id": "default",
            "pipeline_id": "pipe-1",
            "pipeline_name": "Topic Extraction",
            "execution_id": "exec-1",
            "initiator_user_id": "user-9",
        },
    )
    assert result["published"] == 1
    detail = _published_detail(client)
    assert detail["recipient_user_id"] == "user-9"
    assert detail["notification_type"] == "job_completed"
    assert "Topic Extraction" in detail["body"]
    assert detail["action_url"] == "/workflows/executions?executionId=exec-1"
    assert detail["tenant_id"] == "default"  # single top-level field; no metadata copy


def test_failed_notifies_initiator_with_error():
    result, client = _run(
        "ExecutionFailed",
        {
            "tenant_id": "default",
            "pipeline_id": "pipe-1",
            "pipeline_name": "Topic Extraction",
            "execution_id": "exec-2",
            "initiator_user_id": "user-9",
            "error_message": "model timeout",
            "error_type": "TimeoutError",
        },
    )
    assert result["published"] == 1
    detail = _published_detail(client)
    assert detail["notification_type"] == "job_failed"
    assert detail["priority"] == "high"
    assert "model timeout" in detail["body"]
    assert detail["metadata"]["error_type"] == "TimeoutError"


def test_no_initiator_publishes_nothing():
    result, client = _run(
        "ExecutionCompleted",
        {"tenant_id": "default", "pipeline_id": "pipe-1", "execution_id": "exec-3"},
    )
    assert result["published"] == 0
    assert result["recipients"] == 0
    client.put_events.assert_not_called()


def test_unhandled_detail_type_publishes_nothing():
    result, client = _run(
        "ExecutionStarted",
        {"tenant_id": "default", "pipeline_id": "pipe-1", "initiator_user_id": "user-9"},
    )
    assert result["published"] == 0
    client.put_events.assert_not_called()
