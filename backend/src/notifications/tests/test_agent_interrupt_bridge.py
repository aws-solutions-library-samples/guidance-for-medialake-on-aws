"""AgentInterruptOpened → approver NotificationRequested.

Covers the approver path: a run paused on a *task* or *external* root run (children
included) notifies its approvers; a chat-rooted interrupt notifies nobody
(it shows in the chat only).

The pure decision function (``agent_interrupt_decision.build_interrupt_plan``)
is tested first — it encodes the whole policy (who is notified, the 50-user
cap and ``notify_truncated``, the relay/dedupe rule, and the tokenless link)
given recipients already resolved by the caller. The handler tests come after
and cover the best-effort team-member lookups and the EventBridge publish.

* only task/external root runs are notified; chat → nobody.
* approver teams expand to at most 50 users; above 50 → notify_truncated.
* a relayed interrupt (relayed_from) sends no second notification.
* a failed member lookup drops that team, logs a metric, never aborts.
* the link is {uiBaseUrl}/interrupts/{interruptId} and carries no token.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import agent_execution_bridge_handler as bridge
from .. import agent_interrupt_decision as decision

UI_BASE_URL = "https://console.example.com"


# ---------------------------------------------------------------------------
# Pure decision function (tested first)
# ---------------------------------------------------------------------------


def _detail(**over):
    base = {
        "tenant_id": "t-acme",
        "event_id": "evt-1",
        "correlation_id": "corr-1",
        "interrupt_id": "int-01",
        "run_id": "run-01",
        "run_kind": "task",
        "root_run_kind": "task",
        "kind": "approval",
        "message": "Approve destructive delete?",
        "expires_at": "2026-08-26T10:15:00Z",
        "approver": {"user_id": "user-aria"},
    }
    base.update(over)
    return base


def test_only_task_or_external_root():
    """decides on the ROOT run's kind, children included."""
    for run_kind, root_kind in (
        ("task", "task"),
        ("external", "external"),
        ("child", "task"),
        ("child", "external"),
    ):
        plan = decision.build_interrupt_plan(
            _detail(run_kind=run_kind, root_run_kind=root_kind),
            resolved_recipients=["user-aria"],
            ui_base_url=UI_BASE_URL,
        )
        assert plan.should_notify is True, (run_kind, root_kind)
        assert plan.recipients == ["user-aria"]

    # A chat run, and a child of a chat run, show in the chat only.
    for run_kind in ("chat", "child"):
        plan = decision.build_interrupt_plan(
            _detail(run_kind=run_kind, root_run_kind="chat"),
            resolved_recipients=["user-aria"],
            ui_base_url=UI_BASE_URL,
        )
        assert plan.should_notify is False, run_kind
        assert plan.skip_reason == "root_run_kind:chat"

    # An event without root_run_kind is never notified.
    detail = _detail()
    del detail["root_run_kind"]
    plan = decision.build_interrupt_plan(
        detail, resolved_recipients=["user-aria"], ui_base_url=UI_BASE_URL
    )
    assert plan.should_notify is False
    assert plan.skip_reason == "root_run_kind:missing"


def test_50_user_cap_BR11_4():
    recipients = [f"user-{i}" for i in range(75)]
    plan = decision.build_interrupt_plan(
        _detail(approver={"team_ids": ["team-ops"]}),
        resolved_recipients=recipients,
        ui_base_url=UI_BASE_URL,
    )
    assert plan.should_notify is True
    assert len(plan.recipients) == 50
    assert plan.recipients == recipients[:50]
    assert plan.notify_truncated is True


def test_dedupe_preserves_first_seen_order():
    recipients = ["user-a", "user-b", "user-a", "user-c", "user-b"]
    plan = decision.build_interrupt_plan(
        _detail(approver={"team_ids": ["t1", "t2"]}),
        resolved_recipients=recipients,
        ui_base_url=UI_BASE_URL,
    )
    assert plan.recipients == ["user-a", "user-b", "user-c"]
    assert plan.notify_truncated is False


def test_relayed_interrupt_is_not_notified():
    # A relayed copy (relayed_from) sends no second notification.
    plan = decision.build_interrupt_plan(
        _detail(relayed_from="int-child"),
        resolved_recipients=["user-aria"],
        ui_base_url=UI_BASE_URL,
    )
    assert plan.should_notify is False
    assert plan.recipients == []


def test_link_carries_no_token():
    # The only link is the Media Lake interrupt page, no token/query.
    plan = decision.build_interrupt_plan(
        _detail(interrupt_id="int-01"),
        resolved_recipients=["user-aria"],
        ui_base_url=UI_BASE_URL,
    )
    assert plan.action_url == "https://console.example.com/interrupts/int-01"
    assert "?" not in plan.action_url
    assert "token" not in plan.action_url.lower()


def test_link_defaults_to_root_relative_when_no_base_url():
    # With no UI base URL the link is root-relative (the app origin prepends it,
    # as the other bridges' action_urls are), still tokenless.
    plan = decision.build_interrupt_plan(
        _detail(interrupt_id="int-09"),
        resolved_recipients=["user-aria"],
        ui_base_url="",
    )
    assert plan.action_url == "/interrupts/int-09"
    assert "token" not in plan.action_url.lower()


def test_plan_has_no_recipients_when_none_resolved():
    plan = decision.build_interrupt_plan(
        _detail(approver={"team_ids": ["team-ops"]}),
        resolved_recipients=[],
        ui_base_url=UI_BASE_URL,
    )
    assert plan.should_notify is False


# ---------------------------------------------------------------------------
# Handler (tested after): best-effort lookups + publish
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_client():
    bridge._events_client = None
    yield
    bridge._events_client = None


def _envelope(detail, event_id="evt-1"):
    return {
        "id": event_id,
        "time": "2026-08-26T10:00:00Z",
        "source": "media-lake.agents",
        "detail-type": "AgentInterruptOpened",
        "detail": detail,
    }


def _run(detail, *, members=None, lookup=None, ui_base_url=UI_BASE_URL, event=None, **capture):
    """Invoke the handler with deliveries captured (delivery.deliver, in process)."""
    members = members or {}

    def _default_lookup(tenant_id, team_id, *, source_service):  # noqa: ARG001
        return members.get(team_id, [])

    with (
        capture_deliveries(**capture) as client,
        patch.object(bridge, "_list_team_member_ids", lookup or _default_lookup),
        patch.object(bridge, "UI_BASE_URL", ui_base_url),
    ):
        result = bridge.handler(event or _envelope(detail), MagicMock())
        return result, client


def _published(client):
    details = []
    for call in client.put_events.call_args_list:
        for entry in call.kwargs["Entries"]:
            assert entry["Source"] == "media-lake.notifications"
            assert entry["DetailType"] == "NotificationRequested"
            details.append(json.loads(entry["Detail"]))
    return details


def test_handler_notifies_named_user_for_task_run():
    result, client = _run(
        {
            "tenant_id": "t-acme",
            "event_id": "evt-1",
            "correlation_id": "corr-1",
            "interrupt_id": "int-01",
            "run_id": "run-01",
            "run_kind": "task",
            "root_run_kind": "task",
            "kind": "approval",
            "expires_at": "2026-08-26T10:15:00Z",
            "approver": {"user_id": "user-aria"},
        }
    )
    assert result["published"] == 1
    (detail,) = _published(client)
    assert detail["recipient_user_id"] == "user-aria"
    assert detail["tenant_id"] == "t-acme"
    assert detail["metadata"]["tenant_id"] == "t-acme"
    assert detail["action_url"] == "https://console.example.com/interrupts/int-01"
    assert detail["notification_type"] == "approval_requested"


def test_handler_chat_root_publishes_nothing():
    result, client = _run(
        {
            "tenant_id": "t-acme",
            "interrupt_id": "int-01",
            "run_id": "run-01",
            "run_kind": "chat",
            "root_run_kind": "chat",
            "kind": "approval",
            "approver": {"user_id": "user-aria"},
        }
    )
    assert result["published"] == 0
    client.put_events.assert_not_called()


def test_handler_expands_teams_and_caps_at_50():
    members = {"team-ops": [f"user-{i}" for i in range(60)]}
    result, client = _run(
        {
            "tenant_id": "t-acme",
            "interrupt_id": "int-01",
            "run_id": "run-01",
            "run_kind": "task",
            "root_run_kind": "task",
            "kind": "approval",
            "approver": {"team_ids": ["team-ops"]},
        },
        members=members,
    )
    assert result["published"] == 50
    details = _published(client)
    assert len(details) == 50
    assert all(d["metadata"]["notify_truncated"] is True for d in details)


def test_handler_best_effort_lookup_drops_failed_team():
    # One team lookup raises; the other team's members still notified.
    def _lookup(tenant_id, team_id, *, source_service):  # noqa: ARG001
        if team_id == "team-bad":
            raise RuntimeError("teams service 503")
        return ["user-ok"]

    result, client = _run(
        {
            "tenant_id": "t-acme",
            "interrupt_id": "int-01",
            "run_id": "run-01",
            "run_kind": "task",
            "root_run_kind": "task",
            "kind": "approval",
            "approver": {"team_ids": ["team-bad", "team-good"]},
        },
        lookup=_lookup,
    )
    assert result["published"] == 1
    (detail,) = _published(client)
    assert detail["recipient_user_id"] == "user-ok"


def test_handler_no_duplicate_on_relay_same_event():
    # / dedupe: the same interrupt event delivered twice (SQS redelivery)
    # publishes a stable group_key per recipient so the router collapses it.
    detail = {
        "tenant_id": "t-acme",
        "event_id": "evt-dup",
        "interrupt_id": "int-01",
        "run_id": "run-01",
        "run_kind": "task",
        "root_run_kind": "task",
        "kind": "approval",
        "approver": {"user_id": "user-aria"},
    }
    _, client = _run(detail)
    (published,) = _published(client)
    assert published["group_key"] == "agent-interrupt:int-01:user-aria"


def test_handler_relayed_interrupt_publishes_nothing():
    result, client = _run(
        {
            "tenant_id": "t-acme",
            "interrupt_id": "int-parent",
            "relayed_from": "int-child",
            "run_id": "run-01",
            "run_kind": "task",
            "root_run_kind": "task",
            "kind": "approval",
            "approver": {"user_id": "user-aria"},
        }
    )
    assert result["published"] == 0
    client.put_events.assert_not_called()


def test_handler_link_carries_no_token():
    _, client = _run(
        {
            "tenant_id": "t-acme",
            "interrupt_id": "int-77",
            "run_id": "run-01",
            "run_kind": "external",
            "root_run_kind": "external",
            "kind": "approval",
            "approver": {"user_id": "user-aria"},
        }
    )
    (detail,) = _published(client)
    assert detail["action_url"] == "https://console.example.com/interrupts/int-77"
    assert "token" not in detail["action_url"].lower()


def _approval(**over):
    base = {
        "tenant_id": "t-acme",
        "interrupt_id": "int-01",
        "run_id": "run-01",
        "run_kind": "task",
        "root_run_kind": "task",
        "kind": "approval",
        "approver": {"user_id": "user-aria"},
    }
    base.update(over)
    return base


def test_handler_delivers_in_process_with_one_bell_per_recipient():
    """There is no bus hop: the bridge hands each bell to deliver()."""
    result, client = _run(_approval())
    (detail,) = _published(client)
    assert detail["group_key"] == "agent-interrupt:int-01:user-aria"
    assert detail["source_event_id"] == "agent-interrupt:int-01"
    assert detail["priority"] == "high"
    assert result["published"] == 1


def test_a_failed_delivery_fails_the_record_so_the_queue_retries_it():
    """A transient persistence failure is retried, never dropped as best-effort."""
    record = {
        "messageId": "m-1",
        "body": json.dumps(_envelope(_approval())),
    }
    result, _client = _run(None, event={"Records": [record]}, fail_on_call=1)
    assert result["batchItemFailures"] == [{"itemIdentifier": "m-1"}]


def test_a_republished_interrupt_is_one_bell():
    """A relayed interrupt: delivery dedupes on the source event id, and a
    republished domain event gets a new EventBridge id. The bell is keyed on the
    interrupt, so both copies resolve to one notification row."""
    from models import Notification, NotificationRequest

    ids = []
    for envelope_id in ("evt-first", "evt-second"):
        _, client = _run(_approval(), event=_envelope(_approval(), event_id=envelope_id))
        (detail,) = _published(client)
        ids.append(
            Notification.from_request(NotificationRequest.model_validate(detail)).notification_id
        )
    assert ids[0] == ids[1]
