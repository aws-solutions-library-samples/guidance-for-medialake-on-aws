"""Webhook mode: the Box webhooks the worker keeps, the hints that feed it, the safety check."""

from __future__ import annotations

import json

import box_webhooks
import pytest
from errors import WorkerError
from state import Rows

from tests import world
from tests.test_hooks_platform_entrypoints import hint
from tests.world import NOW, PK, watch

QUEUE = "https://sqs.test/hooks.fifo"
ADDRESS = "https://abc.execute-api.us-east-1.amazonaws.com/v1/hooks/whk_abc"
ENV = {"HOOKS_QUEUE_URL": QUEUE, "WEBHOOK_ENDPOINT_URL": ADDRESS}
OK_GATE = (401, {"error": "unauthorized"})


def commit(table, state="active", **extra):
    """The ``WEBHOOK#`` row, as the connectors service leaves it once the subscription works."""
    table.put_item(
        Item={"PK": PK, "SK": "WEBHOOK#", "webhook_id": "connector:c-1", "state": state, **extra}
    )


@pytest.fixture
def folders(box, table):
    box.add_folder("10", "Marketing")
    box.add_folder("20", "Sales")
    watch(table, "10")
    watch(table, "20")
    return box


@pytest.fixture
def hooked(make_worker, folders, table):
    """A worker in webhook mode: environment set, row committed."""
    commit(table)
    return make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)


@pytest.fixture(autouse=True)
def _fresh_hooks():
    import hooks

    hooks.forget_seen()


def up(worker, table):
    """What the service does: replace any row, activate, commit the row ``active``."""
    table.delete_item(Key={"PK": PK, "SK": "WEBHOOK#"})
    activate(worker)
    table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET #s = :a",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":a": "active"},
    )


def state_of(table, ref):
    return Rows(table, PK).source_state(ref)


# ------------------------------------------------------------------------------ activation


def activate(worker, **event):
    return worker.dispatch({"action": "webhook_activate", "queueUrl": QUEUE, **event})


def test_activation_creates_one_webhook_per_watched_folder(make_worker, folders, table):
    watch(table, "0")  # never given a webhook (a root watch stays on the change list)
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    answer = activate(worker)
    assert answer == {"webhookId": "connector:c-1"}
    assert sorted(h["target"]["id"] for h in folders.webhooks.values()) == ["10", "20"]
    for hook in folders.webhooks.values():
        assert hook["address"] == ADDRESS and set(hook["triggers"]) == set(box_webhooks.TRIGGERS)
        assert state_of(table, hook["target"]["id"])["webhook_id"] == hook["id"]
    row = Rows(table, PK).webhook_row()
    assert row["state"] == "pending" and row["webhook_id"] == "connector:c-1"
    assert ("create_webhook", "0") not in folders.calls


def test_the_triggers_are_the_ones_the_webhooks_service_accepts():
    for trigger in box_webhooks.TRIGGERS:
        kind, action = trigger.split(".")
        assert kind in ("FILE", "FOLDER") and action.isupper()
    assert len(set(box_webhooks.TRIGGERS)) == len(box_webhooks.TRIGGERS) == 14


def test_activation_refuses_a_worker_that_lost_its_settings(make_worker, folders):
    worker = make_worker(hooks_env=lambda: {}, gate=lambda url: OK_GATE)
    with pytest.raises(WorkerError) as err:
        activate(worker)
    assert err.value.code == "WEBHOOK_WORKER_UNCONFIGURED"
    other = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    with pytest.raises(WorkerError):
        activate(other, queueUrl="https://sqs.test/another.fifo")
    assert folders.webhooks == {}


@pytest.mark.parametrize(
    "gate",
    [
        lambda url: (200, {"ok": True}),
        lambda url: (401, {"error": "other"}),
        lambda url: (_ for _ in ()).throw(OSError("down")),
    ],
)
def test_activation_needs_the_endpoint_to_refuse_an_unsigned_request(
    make_worker, folders, table, gate
):
    worker = make_worker(hooks_env=lambda: ENV, gate=gate)
    with pytest.raises(WorkerError) as err:
        activate(worker)
    assert err.value.code == "WEBHOOK_GATE_UNVERIFIED"
    assert folders.webhooks == {} and Rows(table, PK).webhook_row() is None


def test_the_gate_is_an_https_address_only():
    with pytest.raises(ValueError):
        box_webhooks.anonymous_gate("http://example.test/hooks")


def test_activation_fails_when_box_refuses_every_folder(make_worker, folders, table):
    folders.webhook_refusal = "forbidden"
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    with pytest.raises(WorkerError) as err:
        activate(worker)
    assert err.value.status == 502 and err.value.code == "WEBHOOK_REFUSED"
    assert state_of(table, "10")["webhook_error"]["code"] == "WEBHOOK_REFUSED"


def test_one_refused_folder_does_not_fail_the_activation(make_worker, folders, table):
    real = folders.create_webhook

    def refuse_ten(target_id, *args, **kw):
        if target_id == "10":
            folders.webhook_refusal = "forbidden"
        else:
            folders.webhook_refusal = None
        return real(target_id, *args, **kw)

    folders.create_webhook = refuse_ten
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    assert activate(worker) == {"webhookId": "connector:c-1"}
    assert state_of(table, "10")["webhook_error"]["code"] == "WEBHOOK_REFUSED"
    assert state_of(table, "20")["webhook_id"]


def test_activation_with_only_the_root_watched_creates_nothing_and_succeeds(
    make_worker, box, table
):
    watch(table, "0")
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    assert activate(worker) == {"webhookId": "connector:c-1"}
    assert box.webhooks == {}


def test_a_webhook_that_already_exists_and_is_ours_is_reused(make_worker, folders, table):
    folders.webhooks["w9"] = {
        "id": "w9",
        "type": "webhook",
        "target": {"id": "10", "type": "folder"},
        "address": ADDRESS,
        "triggers": ["FILE.UPLOADED"],
    }
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    activate(worker)
    assert state_of(table, "10")["webhook_id"] == "w9"
    assert set(folders.webhooks["w9"]["triggers"]) == set(box_webhooks.TRIGGERS)  # corrected
    assert len(folders.webhooks) == 2


def test_a_conflict_that_is_not_ours_fails_that_folder_and_touches_nothing(
    make_worker, folders, table
):
    folders.webhooks["w9"] = {
        "id": "w9",
        "type": "webhook",
        "target": {"id": "10", "type": "folder"},
        "address": ADDRESS,
        "triggers": ["FILE.UPLOADED"],
    }

    # The list names the target only; the webhook read answers another address.
    folders.webhooks["w9"]["address"] = "https://elsewhere.test/hook"
    real = folders.create_webhook

    def conflict(target_id, address, triggers, target_type="folder"):
        if target_id == "10":
            from box_errors import BoxBadRequest

            raise BoxBadRequest("conflict", status=409, code="conflict")
        return real(target_id, address, triggers, target_type)

    folders.create_webhook = conflict
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    activate(worker)
    assert state_of(table, "10")["webhook_error"]["code"] == "WEBHOOK_CONFLICT"
    assert folders.webhooks["w9"]["address"] == "https://elsewhere.test/hook"
    assert ("delete_webhook", "w9") not in folders.calls


# ------------------------------------------------------------------------ the safety check


def test_a_missing_webhook_is_created_again(hooked, folders, table):
    up(hooked, table)
    lost = state_of(table, "10")["webhook_id"]
    del folders.webhooks[lost]
    ctx = hooked.ctx(hooked.settings())
    result = hooked.check_webhooks(ctx)
    assert result["ok"] == 2 and result["repaired"] == 1 and result["failed"] == 0
    assert state_of(table, "10")["webhook_id"] != lost
    row = Rows(table, PK).webhook_row()
    assert row["state"] == "active" and row["repaired_at"] and "last_error" not in row


def test_a_webhook_with_another_address_or_triggers_is_edited_in_place(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "20")["webhook_id"]
    folders.webhooks[hook_id].update(address="https://old.test/h", triggers=["FILE.UPLOADED"])
    hooked.check_webhooks(hooked.ctx(hooked.settings()))
    assert folders.webhooks[hook_id]["address"] == ADDRESS
    assert set(folders.webhooks[hook_id]["triggers"]) == set(box_webhooks.TRIGGERS)
    assert state_of(table, "20")["webhook_id"] == hook_id


def test_a_disabled_webhook_is_restored(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "20")["webhook_id"]
    folders.webhooks[hook_id]["status"] = "disabled"
    # the fake keeps what an edit sets, so an edit that sets the status right restores it
    real = folders.update_webhook
    folders.update_webhook = lambda wid, **kw: real(wid, status="enabled", **kw)
    result = hooked.check_webhooks(hooked.ctx(hooked.settings()))
    assert result["repaired"] == 1 and folders.webhooks[hook_id]["status"] == "enabled"


def test_a_webhook_on_another_item_is_replaced(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "20")["webhook_id"]
    folders.webhooks[hook_id]["target"] = {"id": "10", "type": "folder"}
    hooked.check_webhooks(hooked.ctx(hooked.settings()))
    assert hook_id not in folders.webhooks
    assert folders.webhooks[state_of(table, "20")["webhook_id"]]["target"]["id"] == "20"


def test_a_folder_that_cannot_be_restored_is_reported_where_health_reads_it(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "20")["webhook_id"]
    del folders.webhooks[hook_id]
    folders.webhook_refusal = "forbidden"
    answer = hooked.dispatch({"action": "tick"})
    assert answer["webhooks"]["failed"] == 1
    row = state_of(table, "20")
    assert row["error"]["code"] == "WEBHOOK_REFUSED" and row["failure_count"] == 1
    assert "error" not in state_of(table, "10")
    hook_row = Rows(table, PK).webhook_row()
    assert hook_row["state"] == "degraded"
    assert hook_row["last_error"]["reason"] == "WEBHOOK_REFUSED"
    # Box allows it again: the next check restores it and the connector is active.
    folders.webhook_refusal = None
    hooked.dispatch({"action": "tick"})
    assert state_of(table, "20")["webhook_id"] and "error" not in state_of(table, "20")
    assert Rows(table, PK).webhook_row()["state"] == "active"


def test_the_root_is_never_asked_for_and_never_an_error(make_worker, folders, table):
    watch(table, "0")
    commit(table)
    worker = make_worker(hooks_env=lambda: ENV)
    answer = worker.dispatch({"action": "tick"})
    # Watching the root and folders together is refused by the API; the worker still
    # never calls Box for the root.
    assert ("create_webhook", "0") not in folders.calls
    assert answer["webhooks"]["rootWatched"] is True
    assert "error" not in state_of(table, "0")


def test_a_webhook_of_a_folder_no_longer_watched_is_removed(hooked, folders, table):
    up(hooked, table)
    stray = state_of(table, "20")["webhook_id"]
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#20"})
    answer = hooked.check_webhooks(hooked.ctx(hooked.settings()))
    assert answer["removed"] == 1 and stray not in folders.webhooks
    assert "webhook_id" not in state_of(table, "20")


def test_the_tick_in_webhook_mode_expects_the_safety_check_interval(hooked, table):
    hooked.dispatch({"action": "tick"})
    assert state_of(table, "10")["report_interval"] == 5 * 60  # reconcileIntervalMinutes
    poller = hooked.__class__  # the same row in poll mode
    del poller
    table.delete_item(Key={"PK": PK, "SK": "WEBHOOK#"})
    hooked.dispatch({"action": "tick"})
    assert state_of(table, "10")["report_interval"] == 60  # pollIntervalMinutes


def test_poll_mode_makes_no_webhook_call(make_worker, folders, table):
    worker = make_worker()
    worker.dispatch({"action": "tick"})
    assert not [c for c in folders.calls if "webhook" in c[0]]


# -------------------------------------------------------------------- watching and unwatching


def test_a_folder_watched_later_gets_its_webhook_before_its_first_walk(hooked, folders, table):
    folders.add_folder("30", "Late")
    watch(table, "30")
    hooked.dispatch({"action": "observe", "sourceRef": "30"})
    assert state_of(table, "30")["webhook_id"] in folders.webhooks
    order = [c[0] for c in folders.calls if c[0] in ("create_webhook", "list")]
    assert order.index("create_webhook") < order.index("list")


def test_a_folder_watched_in_poll_mode_gets_none(make_worker, folders, table):
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert folders.webhooks == {}


def test_a_box_that_refuses_does_not_stop_the_first_walk(hooked, folders, table):
    folders.webhook_refusal = "forbidden"
    answer = hooked.dispatch({"action": "observe", "sourceRef": "10"})
    assert answer["walked"] is True
    assert state_of(table, "10")["webhook_error"]["code"] == "WEBHOOK_REFUSED"


def test_unwatching_a_folder_deletes_its_webhook(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})
    answer = hooked.dispatch({"action": "release", "sourceRef": "10"})
    assert answer["webhookRemoved"] is True and hook_id not in folders.webhooks
    assert "webhook_id" not in state_of(table, "10")
    assert state_of(table, "20")["webhook_id"] in folders.webhooks


def test_a_box_that_does_not_answer_leaves_the_webhook_for_the_safety_check(hooked, folders, table):
    from box_errors import BoxServerError

    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})
    real = folders.delete_webhook
    folders.delete_webhook = lambda wid: (_ for _ in ()).throw(BoxServerError("down"))
    assert hooked.dispatch({"action": "release", "sourceRef": "10"})["webhookRemoved"] is False
    folders.delete_webhook = real
    hooked.check_webhooks(hooked.ctx(hooked.settings()))
    assert hook_id not in folders.webhooks


# --------------------------------------------------------------- switching off and deleting


def test_deactivation_deletes_every_webhook_and_forgets_them(hooked, folders, table):
    up(hooked, table)
    answer = hooked.dispatch({"action": "webhook_deactivate", "webhookId": "connector:c-1"})
    assert answer == {"deleted": 2, "left": 0, "pending": 0}
    assert folders.webhooks == {}
    assert all("webhook_id" not in state_of(table, ref) for ref in ("10", "20"))
    again = hooked.dispatch({"action": "webhook_deactivate", "webhookId": "connector:c-1"})
    assert again["deleted"] == 0


def test_a_webhook_box_no_longer_has_counts_as_deleted(hooked, folders, table):
    up(hooked, table)
    folders.webhooks.clear()
    assert hooked.dispatch({"action": "webhook_deactivate"})["deleted"] == 2


def test_the_delete_removes_the_webhooks_before_the_rows_that_name_them(
    hooked, folders, table, make_worker
):
    up(hooked, table)
    s3 = pytest.importorskip("boto3").client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=world.BUCKET)
    hooked.landing_bucket = world.BUCKET
    hooked._s3 = s3
    answer = hooked.dispatch({"action": "cleanup"})
    assert answer["done"] is True and folders.webhooks == {}
    assert Rows(table, PK).source_states() == {}


def test_the_delete_waits_while_box_cannot_remove_a_webhook(hooked, folders, table):
    from box_errors import BoxServerError

    up(hooked, table)
    folders.delete_webhook = lambda wid: (_ for _ in ()).throw(BoxServerError("down"))
    boto3 = pytest.importorskip("boto3")
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=world.BUCKET)
    hooked.landing_bucket = world.BUCKET
    answer = hooked.dispatch({"action": "cleanup"})
    assert answer["done"] is False and answer["phase"] == "webhooks"
    assert answer["webhooksPending"] == 2
    assert state_of(table, "10")["webhook_id"]  # still named: the next call goes on


def test_the_delete_does_not_wait_for_a_lost_sign_in(hooked, folders, table):
    from box_errors import BoxSignInLost

    up(hooked, table)
    folders.delete_webhook = lambda wid: (_ for _ in ()).throw(BoxSignInLost("lost"))
    boto3 = pytest.importorskip("boto3")
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=world.BUCKET)
    hooked.landing_bucket = world.BUCKET
    assert hooked.dispatch({"action": "cleanup"})["done"] is True


# --------------------------------------------------------------------- notifications


def test_a_notification_of_this_connectors_webhook_is_applied(hooked, folders, table, sqs):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.add_file("100", "a.mov", "10")
    import hooks

    answer = hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id)]})
    assert answer == {"batchItemFailures": []}
    assert [m["fileId"] for m in sqs.messages] == ["100"]
    assert Rows(table, PK).webhook_row()["last_delivery_at"] == "2026-12-09T12:00:00Z"


def test_a_notification_of_another_webhook_is_ignored(hooked, folders, table, sqs):
    up(hooked, table)
    folders.add_file("100", "a.mov", "10")
    import hooks

    records = [hint(webhook_id="999"), hint(webhook_id=None, message_id="n")]
    assert hooks.handle_batch(hooked, {"Records": records}) == {"batchItemFailures": []}
    assert sqs.sent == [] and ("get_file", "100") not in folders.calls
    assert "last_delivery_at" not in Rows(table, PK).webhook_row()


def test_an_event_is_looked_at_once_even_when_it_is_delivered_again(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.add_file("100", "a.mov", "10")
    import hooks

    same = hint(webhook_id=hook_id, event_id="ev-1", message_id="a")
    again = hint(webhook_id=hook_id, event_id="ev-1", message_id="b")
    hooks.handle_batch(hooked, {"Records": [same]})
    hooks.handle_batch(hooked, {"Records": [again]})
    assert folders.calls.count(("get_file", "100")) == 1


def test_a_notification_no_newer_than_what_was_applied_changes_nothing(hooked, folders, table, sqs):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.add_file("100", "a.mov", "10")
    folders.rename("100", "b.mov")  # sequence 1
    import hooks

    hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id, event_id="e1")]})
    assert len(sqs.sent) == 1 and Rows(table, PK).file("100")["seq"] == 1
    # Box delivers a second notification for the same state, and the change list repeats it.
    hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id, event_id="e2")]})
    assert len(sqs.sent) == 1
    # A later change is newer: it is applied.
    folders.new_version("100", b"v2", "v2")
    hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id, event_id="e3")]})
    assert [m["versionId"] for m in sqs.messages] == ["v1", "v2"]


def test_the_change_list_after_a_notification_does_not_apply_it_twice(hooked, folders, table, sqs):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.snapshots = True
    folders.add_file("100", "a.mov", "10")
    folders.rename("100", "b.mov")
    import hooks

    hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id)]})
    sent = len(sqs.sent)
    hooked.dispatch({"action": "tick"})  # the safety check reads the same event
    assert len(sqs.sent) == sent


def test_notifications_are_dropped_while_paused_and_the_change_list_catches_up(
    hooked, folders, table, sqs
):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.add_file("100", "a.mov", "10")
    hooked.dispatch({"action": "webhook_pause"})
    assert Rows(table, PK).webhook_row()["paused"] is True
    import hooks

    assert hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id)]}) == {
        "batchItemFailures": []
    }
    assert sqs.sent == []
    hooked.dispatch({"action": "webhook_resume"})
    assert Rows(table, PK).webhook_row()["paused"] is False


def test_notifications_are_dropped_while_the_connector_is_being_deleted(
    hooked, folders, table, sqs
):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    folders.add_file("100", "a.mov", "10")
    hooked.rows.update_stream({"closing_until": "2099-01-01T00:00:00Z"})
    import hooks

    hooks.handle_batch(hooked, {"Records": [hint(webhook_id=hook_id)]})
    assert sqs.sent == []


def test_a_webhook_deleted_notification_checks_the_webhooks_now(hooked, folders, table):
    up(hooked, table)
    hook_id = state_of(table, "10")["webhook_id"]
    del folders.webhooks[hook_id]
    import hooks

    note = hint(webhook_id=hook_id, trigger="WEBHOOK.DELETED", source_id="", source_type=None)
    body = json.loads(note["body"])
    body["hint"].pop("sourceId")
    body["hint"].pop("sourceType")
    note["body"] = json.dumps(body)
    hooks.handle_batch(hooked, {"Records": [note]})
    assert state_of(table, "10")["webhook_id"] != hook_id
    assert state_of(table, "10")["webhook_id"] in folders.webhooks


# ------------------------------------------------------------------------ the page's numbers


def test_stats_say_how_many_webhooks_are_in_place(hooked, folders, table):
    up(hooked, table)
    table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET #s = :a, last_delivery_at = :t",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":a": "active", ":t": "2026-12-09T11:00:00Z"},
    )
    answer = hooked.dispatch({"action": "stats"})
    assert answer["webhooks"] == {
        "mode": "webhook",
        "expected": 2,
        "active": 2,
        "rootWatched": False,
        "state": "active",
        "lastNotificationAt": "2026-12-09T11:00:00Z",
        "lastCheckedAt": answer["webhooks"]["lastCheckedAt"],
        "fallback": None,
        "problems": [],
    }
    assert answer["changes"]["pollIntervalMinutes"] == 5  # the safety check


def test_stats_show_a_folder_without_its_webhook_and_a_root_watch(make_worker, folders, table):
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#20"})
    watch(table, "0")
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})
    commit(table)
    worker = make_worker(hooks_env=lambda: ENV)
    webhooks = worker.dispatch({"action": "stats"})["webhooks"]
    assert webhooks["rootWatched"] is True and webhooks["expected"] == 0


def test_stats_in_poll_mode_have_no_webhooks(make_worker, folders):
    webhooks = make_worker().dispatch({"action": "stats"})["webhooks"]
    assert webhooks["mode"] == "poll" and webhooks["expected"] == 0 and webhooks["active"] == 0


def test_stats_list_the_folders_whose_webhook_is_refused(hooked, folders, table):
    folders.webhook_refusal = "forbidden"
    with pytest.raises(WorkerError):
        up(hooked, table)
    table.delete_item(Key={"PK": PK, "SK": "WEBHOOK#"})
    commit(table, "degraded")
    answer = hooked.dispatch({"action": "stats"})["webhooks"]
    assert answer["active"] == 0 and answer["expected"] == 2
    assert {p["code"] for p in answer["problems"]} == {"WEBHOOK_REFUSED"}


def test_the_worker_updates_no_webhook_row_it_did_not_find(make_worker, folders, table):
    worker = make_worker(hooks_env=lambda: ENV)
    worker.dispatch({"action": "webhook_pause"})
    import hooks

    hooks.handle_batch(worker, {"Records": [hint(webhook_id="1")]})
    assert Rows(table, PK).webhook_row() is None  # a stub would read as a subscription


def test_when_it_is_now(make_worker):
    assert make_worker().now() == NOW


# --------------------------------------------------------------------- the message contract


def _contract_examples():
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[5]
        / "contracts"
        / "webhooks"
        / "fixtures"
        / "box-notification.valid.json"
    )
    if not path.exists():  # the connector build stages this directory alone
        pytest.skip("the repository's contracts are not staged")
    return json.loads(path.read_text())["examples"]


def test_every_message_the_webhooks_service_can_send_is_read():
    """The fixtures of ``contracts/webhooks`` are what the ingress queues: each is either read
    as a hint about an item, a request to check the webhooks, or (a root folder, which has no
    webhook) dropped."""
    import hooks

    read = {}
    for example in _contract_examples():
        record = {
            "eventSource": "aws:sqs",
            "messageId": "m",
            "body": json.dumps(example["message"]),
        }
        read[example["name"]] = hooks._hint(record)
    assert read["root_folder"] is None
    assert read["file_uploaded"]["type"] == "file" and read["file_uploaded"]["id"] == "73835521473"
    assert read["folder_moved"]["type"] == "folder" and read["folder_moved"]["webhook_id"] == "53"
    assert read["minimal"]["event_id"] == "e1" and read["minimal"]["webhook_id"] is None
    for name in ("webhook_deleted", "no_active_session"):
        assert read[name]["trigger"] in hooks.REPAIR_TRIGGERS
    assert all(v is not None for k, v in read.items() if k != "root_folder")


# ------------------------------------------------------- All Files: a webhook per top-level folder


@pytest.fixture
def account(box, table):
    """All Files watched; two top-level folders, a subfolder and a loose top-level file."""
    box.add_folder("10", "Marketing")
    box.add_folder("20", "Sales")
    box.add_folder("11", "Spring", parent="10")
    box.add_file("100", "loose.mov", "0")
    watch(table, "0")
    return box


def hooked_root(make_worker, table, **kwargs):
    commit(table)
    return make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE, **kwargs)


def targets(box):
    return sorted(h["target"]["id"] for h in box.webhooks.values())


def test_a_root_watch_gets_a_webhook_on_each_top_level_folder_only(make_worker, account, table):
    worker = make_worker(hooks_env=lambda: ENV, gate=lambda url: OK_GATE)
    assert activate(worker) == {"webhookId": "connector:c-1"}
    assert targets(account) == ["10", "20"]  # not the root, not the subfolder, not the file
    assert ("create_webhook", "0") not in account.calls
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (2, 2) and "fallback" not in row


def test_the_check_gives_a_new_top_level_folder_its_webhook_and_drops_a_gone_one(
    make_worker, account, table
):
    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "tick"})
    assert targets(account) == ["10", "20"]
    account.add_folder("30", "Late")
    account.items["20"]["status"] = "trashed"
    answer = worker.dispatch({"action": "tick"})["webhooks"]
    assert targets(account) == ["10", "30"]
    assert (answer["created"], answer["removed"], answer["expected"]) == (1, 1, 2)
    assert "webhook_id" not in state_of(table, "20")
    stats = worker.dispatch({"action": "stats"})["webhooks"]
    assert (stats["expected"], stats["active"], stats["rootWatched"]) == (2, 2, True)


def test_top_level_files_stay_on_the_change_list(make_worker, account, table, sqs):
    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    assert [m["fileId"] for m in sqs.messages] == ["100"]
    assert state_of(table, "0").get("webhook_id") is None


def test_more_top_level_folders_than_box_allows_creates_none_and_says_why(
    make_worker, account, table, monkeypatch
):
    monkeypatch.setattr(box_webhooks, "WEBHOOK_LIMIT", 1)
    worker = hooked_root(make_worker, table)
    answer = worker.dispatch({"action": "tick"})["webhooks"]
    assert account.webhooks == {} and answer["fallback"] == "WEBHOOK_LIMIT"
    row = Rows(table, PK).webhook_row()
    assert row["fallback"]["code"] == "WEBHOOK_LIMIT" and row["state"] == "active"
    stats = worker.dispatch({"action": "stats"})["webhooks"]
    assert stats["fallback"]["code"] == "WEBHOOK_LIMIT" and stats["expected"] == 0
    # Back under the cap: the webhooks are made and the reason goes.
    monkeypatch.setattr(box_webhooks, "WEBHOOK_LIMIT", 1000)
    worker.dispatch({"action": "tick"})
    assert targets(account) == ["10", "20"]
    assert "fallback" not in Rows(table, PK).webhook_row()


def test_a_non_recursive_root_watch_has_no_webhooks(make_worker, box, table):
    box.add_folder("10", "Marketing")
    watch(table, "0", recursive=False)
    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "tick"})
    assert box.webhooks == {}


def test_a_box_that_cannot_list_the_root_keeps_the_webhooks_it_has(make_worker, account, table):
    from box_errors import BoxNoAccess

    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "tick"})
    real = account.list_folder_page

    def failing(folder_id, *args, **kwargs):
        if folder_id == "0":
            raise BoxNoAccess("no", status=403)
        return real(folder_id, *args, **kwargs)

    account.list_folder_page = failing
    answer = worker.dispatch({"action": "tick"})["webhooks"]
    assert targets(account) == ["10", "20"] and answer["removed"] == 0
    assert state_of(table, "0")["error"]["code"] == "WEBHOOK_UNAVAILABLE"


def test_unwatching_the_root_removes_the_top_level_webhooks(make_worker, account, table):
    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "tick"})
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#0"})
    answer = worker.dispatch({"action": "release", "sourceRef": "0"})
    assert answer["webhookRemoved"] is True and account.webhooks == {}
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (0, 0)


def test_watching_the_root_makes_the_webhooks_before_its_first_walk(make_worker, account, table):
    worker = hooked_root(make_worker, table)
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    assert targets(account) == ["10", "20"]
    order = [c[0] for c in account.calls if c[0] in ("create_webhook", "list")]
    assert order.index("create_webhook") < order.index("list", 1)


# ---------------------------------------------------- the counts move as the webhooks do


def test_the_webhook_rows_counts_move_when_a_folders_webhook_is_made_or_removed(
    hooked, folders, table
):
    up(hooked, table)
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (2, 2)
    folders.add_folder("30", "Late")
    watch(table, "30")
    hooked.dispatch({"action": "observe", "sourceRef": "30"})
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (3, 3)  # no check ran in between
    table.delete_item(Key={"PK": PK, "SK": "SOURCE#10"})
    hooked.dispatch({"action": "release", "sourceRef": "10"})
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (2, 2)


def test_a_refused_folder_is_expected_but_not_in_place(hooked, folders, table):
    folders.add_folder("30", "Late")
    watch(table, "30")
    folders.webhook_refusal = "forbidden"
    hooked.dispatch({"action": "observe", "sourceRef": "30"})
    row = Rows(table, PK).webhook_row()
    assert (row["expected"], row["in_place"]) == (3, 0)
