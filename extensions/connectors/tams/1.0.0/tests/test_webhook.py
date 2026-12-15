"""Webhook mode: the mode rule, the store webhook's lifecycle and the tick."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
import write_access
from handler import answer
from shared_utilities.tams import (
    TamsHttpClientConfig,
    TamsWebhook,
    TamsWebhookEvent,
    TamsWebhookStatus,
)
from state import (
    ACTIVE,
    DEACTIVATING,
    DEGRADED,
    PENDING,
    REPAIRING,
    WebhookRow,
)
from webhook import (
    API_KEY_NAME,
    EVENTS,
    HooksEnv,
    dedupe_id,
    drift,
    grace_seconds,
    webhook_mode,
)

from tests._hooks import (
    ENDPOINT_URL,
    KEY,
    TAGS,
    Gate,
    make_hooked,
    put_row,
)
from tests._live import registered
from tests._store import (
    MUX,
    NOW,
    PK,
    SOURCE,
    SOURCE_AUDIO,
    SOURCE_VIDEO,
    muxed_store,
    watch,
)
from tests.test_tick import FUNCTION, RecordingLambda

OTHER = "44444444-4444-4444-8444-444444444444"


def _observed(table, ref: str = SOURCE, flows=(MUX,), sources=(SOURCE, SOURCE_AUDIO, SOURCE_VIDEO)):
    """A registered source whose last complete snapshot reported ``sources`` as its scope."""
    registered(table, ref, playing=tuple(flows), scope=tuple(sources), head=1)


def _activate(hooked) -> str:
    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})
    assert result["ok"], result
    # The provisioning worker's commit (step 8).
    hooked.table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET #s = :a",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":a": ACTIVE},
    )
    return result["result"]["webhookId"]


@pytest.fixture
def hooked(make_worker, table):
    watch(table)
    _observed(table)
    return make_hooked(make_worker, table, muxed_store())


# ------------------------------------------------------------------ mode rule


@pytest.mark.parametrize("queue", [True, False])
@pytest.mark.parametrize("state", [None, PENDING, ACTIVE, REPAIRING, DEGRADED, DEACTIVATING])
def test_the_webhook_mode_rule(queue, state):
    env = HooksEnv(queue_url="https://sqs/q.fifo" if queue else None)
    row = None if state is None else WebhookRow(webhook_id="w", state=state)
    assert webhook_mode(env, row) is (queue and state in (ACTIVE, REPAIRING, DEGRADED))


def test_every_worker_dedupe_id_is_64_hex_characters():
    long_ref = "a" * 128
    for parts in (("sweep", long_ref, "2026-10-23T12:00"), ("check", "x"), ("rotate", "r" * 128)):
        value = dedupe_id(*parts)
        assert len(value) == 64 and int(value, 16) >= 0
    assert dedupe_id("sweep", long_ref, "a") != dedupe_id("sweep", long_ref, "b")


def test_the_grace_formula():
    assert grace_seconds(5) == 2490
    assert grace_seconds(60) == 9090


# ---------------------------------------------------------------- activation


def test_activation_registers_the_expected_webhook_and_writes_the_row_pending(hooked):
    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    assert result["ok"], result
    webhook_id = result["result"]["webhookId"]
    (webhook,) = hooked.store.list_webhooks()
    config = webhook.config
    assert webhook.id == webhook_id
    assert config.url == ENDPOINT_URL
    assert set(config.events) == set(EVENTS)
    # Every store event type the TAMS webhook standard defines, created ones included.
    assert len(config.events) == 8
    assert TamsWebhookEvent.FLOWS_CREATED in config.events
    assert TamsWebhookEvent.SOURCES_CREATED in config.events
    assert set(config.source_ids) == {SOURCE, SOURCE_AUDIO, SOURCE_VIDEO}
    # No flow filter: an absent filter matches every flow of the Sources.
    assert config.flow_ids is None
    assert config.accept_get_urls == ()
    assert config.api_key_name == API_KEY_NAME
    assert config.flow_collected_by_ids is None and config.source_collected_by_ids is None
    assert dict(config.tags) == TAGS
    assert hooked.store.webhook_key_matches(webhook_id, KEY)
    assert hooked.gate.calls == [ENDPOINT_URL]
    row = hooked.row()
    assert (row.state, row.webhook_id, row.url) == (PENDING, webhook_id, ENDPOINT_URL)
    assert row.endpoint_id == "whk_abcdefghijklmnopqrstuvwxyz234567"
    assert row.store_host == "tams.example.test"
    assert row.key_version and row.key_created_at
    # Pending is not committed: the worker still polls.
    assert webhook_mode(hooked.worker.hooks.env, row) is False


def test_activation_refuses_another_queue_before_any_store_call(hooked):
    result = answer(
        hooked.worker,
        {"action": "webhook_activate", "queueUrl": "https://sqs.example/other.fifo"},
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "WEBHOOK_WORKER_UNCONFIGURED"
    assert hooked.store.calls == () or list(hooked.store.calls) == []
    assert hooked.gate.calls == []


@pytest.mark.parametrize(
    "gate",
    [Gate(202, {"deliveryId": "dlv_x"}), Gate(404, {"error": "not_found"}), Gate(401, {"x": 1})],
)
def test_activation_needs_the_gates_own_denial_first(make_worker, table, gate):
    watch(table)
    _observed(table)
    hooked = make_hooked(make_worker, table, muxed_store(), gate=gate)

    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    assert result["error"]["code"] == "WEBHOOK_GATE_UNVERIFIED"
    assert hooked.store.list_webhooks() == ()
    assert hooked.row() is None


def test_activation_deletes_a_webhook_the_store_saved_differently(hooked, monkeypatch):
    store = hooked.store
    original = store.get_webhook

    def changed(webhook_id):
        found = original(webhook_id)
        from dataclasses import replace

        return TamsWebhook(id=found.id, config=replace(found.config, tags={}), status=found.status)

    monkeypatch.setattr(store, "get_webhook", changed)

    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    assert result["error"]["code"] == "WEBHOOK_REGISTRATION_MISMATCH"
    assert store.list_webhooks() == ()
    assert hooked.row() is None


def test_activation_retries_a_refused_key_read(make_worker, table):
    from botocore.exceptions import ClientError

    watch(table)
    _observed(table)

    class Propagating:
        def __init__(self) -> None:
            self.real = None
            self.refusals = 2

        def get_secret_value(self, **kwargs):
            if self.refusals:
                self.refusals -= 1
                raise ClientError(
                    {"Error": {"Code": "AccessDeniedException", "Message": "no"}},
                    "GetSecretValue",
                )
            return self.real.get_secret_value(**kwargs)

    secrets = Propagating()
    hooked = make_hooked(make_worker, table, muxed_store(), secrets=secrets)
    secrets.real = hooked.secrets

    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    assert result["ok"], result
    assert hooked.sleeps == [5.0, 5.0]


def test_activation_needs_a_write_integration_for_webhooks(make_worker, table, platform):
    watch(table)
    _observed(table)
    platform.scopes["int-write"] = "tams-api/read tams-api/write tams-api/admin"
    hooked = make_hooked(make_worker, table, muxed_store())

    result = answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    assert result["error"]["code"] == "WRITE_INTEGRATION_INVALID"
    assert "tams-api/read and tams-api/write" in result["error"]["message"]
    assert hooked.gate.calls == []


def test_a_failed_activation_leaves_the_worker_polling(make_worker, table):
    watch(table)
    _observed(table)
    lam = RecordingLambda()
    hooked = make_hooked(
        make_worker,
        table,
        muxed_store(),
        gate=Gate(503, {}),
        lambda_client=lam,
        function_name=FUNCTION,
    )
    answer(hooked.worker, {"action": "webhook_activate", "queueUrl": hooked.queue_url})

    result = answer(hooked.worker, {"action": "tick"})

    assert result["result"]["invoked"] == 1
    assert [c["Payload"]["action"] for c in lam.calls] == ["reconcile"]
    assert hooked.messages() == []


# ---------------------------------------------------------------------- tick


def test_the_webhook_mode_tick_queues_a_check_and_reconciles_every_source(hooked):
    watch(hooked.table, OTHER)
    _activate(hooked)
    lam = RecordingLambda()
    hooked.worker._lambda = lam
    calls = len(hooked.store.calls)

    result = answer(hooked.worker, {"action": "tick", "intervalSeconds": 300})

    assert result["result"]["invoked"] == 2 and result["result"]["check"] is True
    assert sorted(c["Payload"]["sourceRef"] for c in lam.calls) == sorted([SOURCE, OTHER])
    assert {c["Payload"]["action"] for c in lam.calls} == {"reconcile"}
    # The tick itself calls no store: the reconcile per source sweeps.
    assert len(hooked.store.calls) == calls
    (message,) = hooked.messages()
    assert message["body"] == {"v": 1, "kind": "check"}
    assert message["group"] == "c-1"
    assert message["dedupe"] == dedupe_id("check", NOW.strftime("%Y-%m-%dT%H:%M"))


def test_after_deactivation_the_tick_queues_no_check(hooked):
    _activate(hooked)
    hooked.table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET #s = :d",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":d": DEACTIVATING},
    )
    lam = RecordingLambda()
    hooked.worker._lambda = lam
    hooked.worker.function_name = FUNCTION

    answer(hooked.worker, {"action": "tick"})

    assert [c["Payload"]["action"] for c in lam.calls] == ["reconcile"]
    assert hooked.messages() == []


@pytest.mark.parametrize("state", [ACTIVE, REPAIRING, DEGRADED])
def test_a_lost_environment_turns_the_row_degraded_and_polls(make_worker, table, state):
    watch(table)
    hooked = make_hooked(make_worker, table, muxed_store(), queue=False)
    put_row(table, WebhookRow(webhook_id="w-1", state=state))
    lam = RecordingLambda()
    hooked.worker._lambda = lam
    hooked.worker.function_name = FUNCTION

    answer(hooked.worker, {"action": "tick"})

    row = hooked.row()
    assert row.state == DEGRADED
    assert row.last_error["code"] == "WEBHOOK_WORKER_UNCONFIGURED"
    assert hooked.emitted.values("WebhookStatusRepairs", Kind="unconfigured") == [1]
    assert [c["Payload"]["action"] for c in lam.calls] == ["reconcile"]


@pytest.mark.parametrize("state", [PENDING, DEACTIVATING])
def test_a_transition_is_not_a_lost_environment(make_worker, table, state):
    watch(table)
    hooked = make_hooked(make_worker, table, muxed_store(), queue=False)
    put_row(table, WebhookRow(webhook_id="w-1", state=state))
    hooked.worker._lambda = RecordingLambda()

    answer(hooked.worker, {"action": "tick"})

    assert hooked.row().state == state
    assert hooked.emitted.values("WebhookStatusRepairs") == []


# --------------------------------------------------------------- the check


def _check(hooked):
    hooked.worker.hooks.check(
        client=hooked.worker.webhook_client(hooked.worker.settings()),
        states=[s for s in [_state(hooked)] if s],
        reconcile_minutes=5,
    )
    return hooked.row()


def _state(hooked):
    from state import load_state

    return load_state(hooked.table, PK, SOURCE)


def _carries_key_and_tags(hooked, webhook_id, key=KEY):
    webhook = hooked.store.get_webhook(webhook_id)
    assert hooked.store.webhook_key_matches(webhook_id, key)
    assert dict(webhook.config.tags) == TAGS


def test_a_check_finding_the_webhook_as_expected_changes_nothing(hooked):
    webhook_id = _activate(hooked)
    calls = len(hooked.store.calls)

    row = _check(hooked)

    assert (row.state, row.repairs, row.webhook_id) == (ACTIVE, 0, webhook_id)
    assert [c.operation for c in hooked.store.calls[calls:]] == ["get_webhook"]
    assert hooked.emitted.values("WebhookChecks", Outcome="ok") == [1]


def test_a_check_registers_a_missing_webhook_again(hooked):
    webhook_id = _activate(hooked)
    hooked.store.delete_webhook(webhook_id)

    row = _check(hooked)

    assert row.state == REPAIRING and row.repairs == 1
    assert row.webhook_id != webhook_id
    _carries_key_and_tags(hooked, row.webhook_id)
    assert hooked.emitted.values("WebhookStatusRepairs", Kind="missing") == [1]
    # The next clean check confirms.
    assert _check(hooked).state == ACTIVE


def test_a_check_re_enables_a_webhook_in_error(hooked):
    webhook_id = _activate(hooked)
    hooked.store.set_webhook_status(webhook_id, TamsWebhookStatus.ERROR)

    row = _check(hooked)

    assert row.state == REPAIRING
    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.CREATED
    _carries_key_and_tags(hooked, webhook_id)
    assert hooked.emitted.values("WebhookStatusRepairs", Kind="error") == [1]


def test_a_check_re_enables_a_disabled_webhook_unless_paused(hooked):
    webhook_id = _activate(hooked)
    hooked.store.set_webhook_status(webhook_id, TamsWebhookStatus.DISABLED)

    assert _check(hooked).state == REPAIRING
    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.CREATED
    assert hooked.emitted.values("WebhookStatusRepairs", Kind="disabled") == [1]


@pytest.mark.parametrize("change", ["tags", "url", "flow_ids"])
def test_a_check_puts_back_a_changed_webhook(hooked, change):
    webhook_id = _activate(hooked)
    document = {
        "url": ENDPOINT_URL,
        "events": [e.value for e in EVENTS],
        "status": "created",
        "source_ids": [SOURCE, SOURCE_AUDIO, SOURCE_VIDEO],
        "accept_get_urls": [],
        "api_key_name": API_KEY_NAME,
        "api_key_value": KEY,
        "tags": dict(TAGS),
    }
    if change == "tags":
        del document["tags"]  # a PUT without tags removes them
    elif change == "url":
        document["url"] = "https://elsewhere.example.test/hook"
    else:
        document["flow_ids"] = [MUX]  # a flow filter the connector never sends
    hooked.store.put_webhook_document(webhook_id, document)
    assert drift(
        hooked.store.get_webhook(webhook_id), hooked.worker.hooks.expected([_state(hooked)])
    )

    row = _check(hooked)

    assert row.state == REPAIRING
    assert not drift(
        hooked.store.get_webhook(webhook_id), hooked.worker.hooks.expected([_state(hooked)])
    )
    _carries_key_and_tags(hooked, webhook_id)
    assert hooked.emitted.values("WebhookStatusRepairs", Kind="drift") == [1]


def test_two_failed_checks_make_the_subscription_degraded(hooked, platform):
    _activate(hooked)
    hooked.worker._clients.clear()
    platform.scopes["int-write"] = "tams-api/read"

    first = _check(hooked)
    assert (first.state, first.check_failures) == (ACTIVE, 1)
    assert first.last_error["code"] == "WRITE_INTEGRATION_INVALID"
    second = _check(hooked)
    assert second.state == DEGRADED
    assert hooked.emitted.values("WebhookChecks", Outcome="failed") == [1, 1]

    platform.scopes["int-write"] = "tams-api/read tams-api/write"
    assert _check(hooked).state == ACTIVE


def test_a_check_never_touches_a_deactivating_webhook(hooked):
    webhook_id = _activate(hooked)
    hooked.store.delete_webhook(webhook_id)
    hooked.table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET #s = :d",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":d": DEACTIVATING},
    )

    row = _check(hooked)

    assert row.state == DEACTIVATING
    assert hooked.store.list_webhooks() == ()


# ------------------------------------------------------------- pause, resume


def test_pause_disables_the_webhook_and_a_later_check_leaves_it_alone(hooked, clock):
    webhook_id = _activate(hooked)
    hooks = hooked.worker.hooks
    client = hooked.worker.webhook_client(hooked.worker.settings())

    hooks.pause(client=client, states=[_state(hooked)])

    row = hooked.row()
    assert row.paused is True
    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.DISABLED
    _carries_key_and_tags(hooked, webhook_id)
    # A check after the pause, with the key old enough to rotate: nothing changes.
    hooked.table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET key_created_at = :old",
        ExpressionAttributeValues={":old": "2026-09-01T00:00:00Z"},
    )
    row = _check(hooked)
    assert row.state == ACTIVE and row.rotation is None
    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.DISABLED
    assert hooked.key() == KEY


def test_pause_of_a_webhook_in_error_enables_it_first(hooked):
    webhook_id = _activate(hooked)
    hooked.store.set_webhook_status(webhook_id, TamsWebhookStatus.ERROR)

    hooked.worker.hooks.pause(
        client=hooked.worker.webhook_client(hooked.worker.settings()), states=[_state(hooked)]
    )

    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.DISABLED


def test_resume_puts_the_current_key_and_clears_paused_and_a_waiting_rotation(hooked, clock):
    webhook_id = _activate(hooked)
    hooks = hooked.worker.hooks
    client = hooked.worker.webhook_client(hooked.worker.settings())
    hooks.pause(client=client, states=[_state(hooked)])
    hooks.rotate(reconcile_minutes=5)
    new_key = hooked.key()
    assert new_key != KEY and hooked.row().rotation
    clock.now = NOW + timedelta(minutes=10)

    hooks.resume(client=client, states=[_state(hooked)])

    row = hooked.row()
    assert row.paused is False and row.rotation is None
    assert hooked.store.get_webhook(webhook_id).status is TamsWebhookStatus.CREATED
    _carries_key_and_tags(hooked, webhook_id, key=new_key)


# ------------------------------------------------------------------ rotation


def test_rotation_phase_one_writes_the_new_key_and_the_grace_in_one_version(hooked):
    _activate(hooked)

    hooked.worker.hooks.rotate(reconcile_minutes=5)

    document = json.loads(
        hooked.secrets.get_secret_value(SecretId=hooked.secret_arn)["SecretString"]
    )
    assert document["value"] != KEY and len(document["value"]) == 64
    assert document["previousValidUntil"] == int(NOW.timestamp()) + 2490
    previous = json.loads(
        hooked.secrets.get_secret_value(SecretId=hooked.secret_arn, VersionStage="AWSPREVIOUS")[
            "SecretString"
        ]
    )
    assert previous["value"] == KEY
    rotation = hooked.row().rotation
    assert rotation["phase"] == "secret_rotated" and rotation["version_id"]


def test_a_rotation_is_refused_while_one_or_its_grace_is_running(hooked, clock):
    _activate(hooked)
    hooks = hooked.worker.hooks
    hooks.rotate(reconcile_minutes=5)
    key = hooked.key()

    assert hooks.rotate(reconcile_minutes=5) == {"skipped": "WEBHOOK_ROTATION_IN_PROGRESS"}
    # Second step done, but the grace still runs: still refused.
    clock.now = NOW + timedelta(seconds=120)
    _check(hooked)
    assert hooked.row().rotation is None
    assert hooks.rotate(reconcile_minutes=5) == {"skipped": "WEBHOOK_ROTATION_IN_PROGRESS"}
    assert hooked.key() == key


def test_phase_two_waits_90_seconds_and_a_repair_before_it_keeps_the_old_key(hooked, clock):
    webhook_id = _activate(hooked)
    hooked.worker.hooks.rotate(reconcile_minutes=5)
    new_key = hooked.key()

    clock.now = NOW + timedelta(seconds=60)
    hooked.store.set_webhook_status(webhook_id, TamsWebhookStatus.ERROR)
    row = _check(hooked)
    assert row.rotation is not None
    _carries_key_and_tags(hooked, webhook_id, key=KEY)

    clock.now = NOW + timedelta(seconds=90)
    row = _check(hooked)
    assert row.rotation is None
    _carries_key_and_tags(hooked, webhook_id, key=new_key)
    assert hooked.emitted.values("WebhookRotations") == [1]


def test_a_check_rotates_a_key_30_days_old(hooked):
    _activate(hooked)
    hooked.table.update_item(
        Key={"PK": PK, "SK": "WEBHOOK#"},
        UpdateExpression="SET key_created_at = :old",
        ExpressionAttributeValues={":old": "2026-09-22T12:00:00Z"},
    )

    row = _check(hooked)

    assert row.rotation and hooked.key() != KEY


# --------------------------------------------------------------- deactivation


def test_deactivation_deletes_the_webhook_named_by_the_event_with_the_bounded_client(
    make_worker, table
):
    store = muxed_store()
    bounded = []
    hooked = make_hooked(
        make_worker, table, store, bounded_client_factory=lambda c: bounded.append(c) or store
    )
    created = store.create_webhook(hooked.worker.hooks.expected([]), api_key_value=KEY)

    result = answer(hooked.worker, {"action": "webhook_deactivate", "webhookId": created.id})

    assert result["result"] == {"webhookId": created.id, "deleted": True}
    assert store.list_webhooks() == ()
    assert len(bounded) == 1
    again = answer(hooked.worker, {"action": "webhook_deactivate", "webhookId": created.id})
    assert again["result"] == {"webhookId": created.id, "deleted": False}


def test_the_bounded_client_has_a_10_second_timeout_and_no_retries(table, platform):
    from handler import Worker
    from shared_utilities.http_client import RETRY_DISABLED

    worker = Worker(table=table, pk=PK, connector_config=None, platform=platform)
    config = TamsHttpClientConfig(
        endpoint="https://tams.example.test",
        token_url="https://auth.example.test/token",
        client_id="c",
        client_secret="s",
        scope="tams-api/read tams-api/write",
    )

    client = worker.bounded_client_factory(config)

    transport = client._http._inner
    assert transport._config.timeout_seconds == 10
    assert transport._config.retry_policy == RETRY_DISABLED


# ------------------------------------------------------- the write purpose


def test_check_write_config_needs_read_and_write_and_never_admin():
    config = TamsHttpClientConfig(
        endpoint="https://tams.example.test",
        token_url="https://auth.example.test/token",
        client_id="c",
        client_secret="s",
        scope="tams-api/read tams-api/write",
    )
    read_endpoint = "https://tams.example.test/8.1"

    write_access.check_write_config(config, read_endpoint=read_endpoint)

    admin = TamsHttpClientConfig(
        endpoint=config.endpoint,
        token_url=config.token_url,
        client_id="c",
        client_secret="s",
        scope="tams-api/read tams-api/write tams-api/admin",
    )
    with pytest.raises(write_access.WriteRefused) as webhook:
        write_access.check_write_config(admin, read_endpoint=read_endpoint)
    assert webhook.value.message == (
        "The write integration's scopes must be tams-api/read and tams-api/write, "
        "without tams-api/admin"
    )


def test_the_required_message_names_webhook_mode():
    from config import settings_from

    settings = settings_from({"integrationId": "i"})
    with pytest.raises(write_access.WriteRefused) as webhook:
        write_access.check_write_integration(settings)
    assert webhook.value.message == "Webhook mode needs a write integration"


# ----------------------------------------------------------- the key stays put


def test_nothing_logs_or_answers_the_key(hooked, capsys, caplog, clock):
    webhook_id = _activate(hooked)
    hooks = hooked.worker.hooks
    hooks.rotate(reconcile_minutes=5)
    new_key = hooked.key()
    clock.now = NOW + timedelta(seconds=100)
    hooked.store.set_webhook_status(webhook_id, TamsWebhookStatus.ERROR)
    _check(hooked)
    answer(hooked.worker, {"action": "tick"})

    output = capsys.readouterr().out + caplog.text + json.dumps(hooked.emitted.docs)
    for key in (KEY, new_key):
        assert key not in output
    row = hooked.table.get_item(Key={"PK": PK, "SK": "WEBHOOK#"})["Item"]
    assert KEY not in json.dumps(row, default=str) and new_key not in json.dumps(row, default=str)
    for message in hooked.messages():
        assert KEY not in json.dumps(message) and new_key not in json.dumps(message)
