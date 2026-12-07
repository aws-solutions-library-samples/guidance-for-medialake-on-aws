"""Pipeline bridge, ``TriggerRejected``: a refused AUTOMATED start reaches the owner.

A schedule or connector start that the trigger worker refuses has no execution for
the UI to show, so the bridge tells the owner.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import pipeline_bridge_handler as bridge

BASE = {
    "tenant_id": "t1",
    "pipeline_id": "p-1",
    "pipeline_name": "Nightly Proxy",
    "owner_id": "owner-1",
    "execution_name": "",
}


def _run(detail: dict, subscribers: tuple[str, ...] = ()):
    repo = MagicMock()
    repo.list_subscribers.return_value = list(subscribers)
    with (
        patch.object(bridge, "_get_subscription_repo", return_value=repo),
        capture_deliveries() as client,
    ):
        result = bridge.handler(
            {
                "id": "evt-1",
                "time": "2026-11-13T01:43:15Z",
                "detail-type": "TriggerRejected",
                "detail": detail,
            },
            MagicMock(),
        )
        sent = [
            json.loads(e["Detail"])
            for c in client.put_events.call_args_list
            for e in c.kwargs["Entries"]
        ]
        return result, sent, repo


def test_a_rejected_schedule_fire_notifies_the_owner():
    result, sent, repo = _run(
        {**BASE, "reason": "envelope_invalid", "trigger_source": "aws.events/Scheduled Event"}
    )
    assert result["published"] == 1
    (note,) = sent
    assert note["recipient_user_id"] == "owner-1"
    assert note["notification_type"] == "job_failed"
    assert note["title"] == "Pipeline run did not start"
    assert "'Nightly Proxy'" in note["body"] and "its schedule" in note["body"]
    assert "envelope" not in note["body"], "the reason is in plain language, not the code"
    assert note["action_url"] == "/workflows/canvas/p-1"
    assert note["metadata"]["reason"] == "envelope_invalid"
    repo.list_subscribers.assert_called_once_with("t1", bridge.SubscriptionTopic.PIPELINE_FAILED)


def test_pipeline_failed_subscribers_hear_too_without_a_duplicate_for_the_owner():
    _, sent, _ = _run(
        {
            **BASE,
            "reason": "throttle_exhausted",
            "trigger_source": "media-lake.connectors/ObjectIngested",
        },
        subscribers=("owner-1", "ops-2"),
    )
    assert sorted(n["recipient_user_id"] for n in sent) == ["ops-2", "owner-1"]
    assert all("a connector event" in n["body"] for n in sent)
    assert all("retries ran out" in n["body"] for n in sent)


def test_interactive_starts_are_not_notified():
    """A manual or API start got its answer synchronously; a webhook has its own status."""
    for source in (
        "media-lake.pipelines/PipelineTriggerRequested",
        "media-lake.webhooks/WebhookTriggered",
    ):
        result, sent, repo = _run({**BASE, "reason": "envelope_invalid", "trigger_source": source})
        assert result["published"] == 0 and not sent
        repo.list_subscribers.assert_not_called()


def test_an_unknown_reason_still_reads_as_a_sentence():
    _, (note,), _ = _run(
        {**BASE, "reason": "something_new", "trigger_source": "aws.events/Scheduled Event"}
    )
    assert note["body"].endswith("did not run: it could not start.")


def test_no_owner_and_no_subscribers_publishes_nothing():
    result, sent, _ = _run(
        {
            **BASE,
            "owner_id": "",
            "reason": "envelope_invalid",
            "trigger_source": "aws.events/Scheduled Event",
        }
    )
    assert result["published"] == 0 and not sent
