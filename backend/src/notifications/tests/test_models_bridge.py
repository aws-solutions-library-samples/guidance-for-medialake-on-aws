"""Models bridge — an alias that can no longer run its followers → the owners' bells."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import models_bridge_handler as bridge

DETAIL = {
    "tenantId": "t1",
    "aliasId": "default-vision",
    "aliasDisplayName": "Default vision model",
    "changedModels": ["us.anthropic.claude-old"],
    "cannotRun": [
        {
            "kind": "prompt",
            "promptId": "p-1",
            "promptVersion": "2.0.0",
            "reason": "bedrock/x: needs an image",
        },
        {
            "kind": "binding",
            "promptId": "p-2",
            "pipelineId": "pipe",
            "nodeId": "n",
            "pipelineName": "News",
            "reason": "bedrock/x: removed",
        },
    ],
    "ownerUserIds": ["u-admin", "u-prompt", "u-admin"],
    "checkedAt": "2026-01-01T00:00:00Z",
}


def _run(detail: dict):
    with capture_deliveries() as client:
        result = bridge.handler(
            {
                "id": "evt-1",
                "time": "2026-01-01T00:00:00Z",
                "detail-type": "AliasFitChanged",
                "detail": detail,
            },
            MagicMock(),
        )
        return result, client


def test_each_owner_is_told_once_with_a_link_to_the_alias() -> None:
    result, client = _run(DETAIL)
    assert result["published"] == 2
    details = [
        json.loads(e["Detail"])
        for call in client.put_events.call_args_list
        for e in call.kwargs["Entries"]
    ]
    assert sorted(d["recipient_user_id"] for d in details) == ["u-admin", "u-prompt"]
    first = details[0]
    assert first["notification_type"] == "job_failed" and first["priority"] == "high"
    assert first["action_url"] == "/platform/models/aliases/default-vision"
    assert first["group_key"] == "alias-fit:default-vision"
    assert "1 prompt that recommend it" in first["body"]
    assert "1 pipeline node in News" in first["body"]
    assert first["metadata"] == {
        "kind": "alias_fit",
        "alias_id": "default-vision",
        "changed_models": ["us.anthropic.claude-old"],
        "cannot_run_count": 2,
        "checked_at": "2026-01-01T00:00:00Z",
    }


def test_no_owner_means_nothing_to_send() -> None:
    result, client = _run({**DETAIL, "ownerUserIds": []})
    assert result["published"] == 0
    assert not client.put_events.called
