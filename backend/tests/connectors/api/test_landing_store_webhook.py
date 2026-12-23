"""A landing type without ``setup`` follows the ingest-mode store-webhook lifecycle (E20).

The same moto stack as ``test_landing_end_to_end`` (real routes, real provisioning worker,
real repository), with one more throwaway type: ``fake-landing-hooks``, a landing type with
no ``setup`` that declares ``ingestMode``. In poll mode it has no endpoint; turning webhook
mode on makes the hooks queue, key, endpoint and mapping on its control worker; turning it
off removes them. Pause, resume and delete move the ingest trigger, the tick and the
endpoint together. A landing type WITH ``setup`` is the contrast: its endpoint is made by
the create run and no store-webhook route applies to it.

Stand-ins as in the step 1 test: the webhooks service and the control worker's Lambda
client. The worker answers ``webhook_activate`` with a webhook id.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from moto import mock_aws

from connectors.domain.declaration import (
    declaration_of,
    endpoint_made_at_create,
    uses_store_webhook,
)
from tests._support import fake_landing
from tests.connectors.api.test_landing_end_to_end import (
    ACCOUNT,
    ON,
    TENANT,
    Stack,
    base_name,
    intake,
    landing_bucket_of,
)

HOOKS_TYPE = "fake-landing-hooks"


def hooks_template() -> dict:
    """``fake-landing`` with no ``setup`` and the ingest-mode settings of a live source."""
    template = fake_landing.template_without_setup()
    template["name"] = HOOKS_TYPE
    template["parameters"] = [
        *template["parameters"],
        {
            "name": "ingestMode",
            "type": "select",
            "label": "How changes are found",
            "options": [
                {"value": "poll", "label": "Check on a schedule"},
                {"value": "webhook", "label": "Webhooks"},
            ],
            "default": "poll",
        },
        {
            "name": "pollIntervalMinutes",
            "type": "number",
            "label": "Check every",
            "integer": True,
            "min": 1,
            "max": 1440,
            "default": 1,
        },
        {
            "name": "reconcileIntervalMinutes",
            "type": "number",
            "label": "Safety check every",
            "integer": True,
            "min": 1,
            "max": 60,
            "default": 5,
        },
    ]
    return template


@pytest.fixture(scope="module")
def stack():
    with pytest.MonkeyPatch.context() as mp, mock_aws():
        saved = dict(sys.modules)
        try:
            built = Stack(mp)
            built.entries[HOOKS_TYPE] = built._publish(
                HOOKS_TYPE, fake_landing.VERSION, template=hooks_template()
            )
            import webhook_flow  # noqa: PLC0415 — the runtime's bare module name

            mp.setattr(webhook_flow, "hooks_available", lambda: True)
            mp.setattr(webhook_flow, "_worker_client", built.worker)
            mp.setattr(webhook_flow, "ACTIVATION_PRE_WAIT", {"Delay": 1, "MaxAttempts": 5})
            built.webhook_flow = webhook_flow
            built.worker.handlers["webhook_activate"] = lambda name, _event: register_store_hook(
                built, name
            )
            yield built
        finally:
            for name in list(sys.modules):
                if name not in saved:
                    del sys.modules[name]
            sys.modules.update(saved)


#: When set, the control worker answers ``webhook_activate`` without a webhook id.
STORE_ANSWERS_NO_ID = {"on": False}


def register_store_hook(stack: Stack, function_name: str) -> dict:
    """What the real worker does on ``webhook_activate``: register the store's webhook and
    write its ``WEBHOOK#`` row ``pending``; the platform's commit makes it ``active``."""
    if STORE_ANSWERS_NO_ID["on"]:
        return {}
    items = stack.table.scan()["Items"]
    record = next(
        i
        for i in items
        if i.get("lambda_function_name") and function_name.endswith(i["lambda_function_name"])
    )
    stack.table.put_item(
        Item={
            "PK": record["PK"],
            "SK": "WEBHOOK#",
            "state": "pending",
            "webhook_id": "store-hook-1",
            "store_host": "store.example",
        }
    )
    return {"webhookId": "store-hook-1"}


def new_connector(stack: Stack, name: str, **config) -> str:
    connector_id = stack.create(name, connector_type=HOOKS_TYPE, **config)
    stack.provision(connector_id)
    assert stack.record(connector_id)["status"] == "active"
    return connector_id


def run_next(stack: Stack, connector_id: str, action: str) -> dict:
    """Run the newest dispatched provisioning event of ``action`` for the connector."""
    event = [
        e
        for e in stack.dispatched
        if e.get("connectorId") == connector_id and e.get("action") == action
    ][-1]
    run = stack.webhook_flow.run_activate if action == "webhook-activate" else None
    if run is None:
        run = stack.webhook_flow.run_deactivate
    return run(dict(event), SimpleNamespace(get_remaining_time_in_millis=lambda: 240_000))


def webhook_mode(stack: Stack, name: str) -> str:
    """A connector in webhook mode with its subscription committed."""
    connector_id = new_connector(stack, name, ingestMode="webhook")
    answer = run_next(stack, connector_id, "webhook-activate")
    assert answer["status"] == "active", answer
    return connector_id


# --------------------------------------------------------------------- the declaration


def test_the_rule_is_read_from_the_declaration_alone():
    with_setup = fake_landing.declaration()
    without_setup = declaration_of(hooks_template(), strict=True)
    # A landing type with ``setup``: its events are always on.
    assert endpoint_made_at_create(with_setup) is True
    assert uses_store_webhook(with_setup) is False
    # A landing type without ``setup``: the ingest-mode lifecycle.
    assert endpoint_made_at_create(without_setup) is False
    assert uses_store_webhook(without_setup) is True
    # No ``notify``: neither.
    quiet = fake_landing.template_without_setup()
    quiet["capabilities"] = ["poll", "sync"]
    quiet["webhook"] = None
    quiet = {k: v for k, v in quiet.items() if v is not None}
    assert uses_store_webhook(declaration_of(quiet, strict=True)) is False


# --------------------------------------------------------------------- poll mode


def test_poll_mode_makes_no_endpoint_no_queue_and_no_key(stack):
    connector_id = new_connector(stack, "poll")
    record = stack.record(connector_id)
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}
    assert stack.webhooks.of(TENANT, connector_id) is None
    for field in ("hooks_queue_url", "webhook_endpoint_id", "webhook_key_secret_arn", "webhook"):
        assert not record.get(field), field
    # The only queues are the landing shape's own.
    queues = stack.sqs.list_queues(QueueNamePrefix=base_name(connector_id)).get("QueueUrls", [])
    assert not [q for q in queues if "hooks" in q]


def test_webhook_mode_at_create_requests_the_activation_after_the_run(stack):
    connector_id = new_connector(stack, "wanted", ingestMode="webhook")
    record = stack.record(connector_id)
    assert record["webhook"]["state"] == "activating"
    assert stack.webhooks.of(TENANT, connector_id) is None  # nothing before the worker runs
    assert [
        e
        for e in stack.dispatched
        if e.get("action") == "webhook-activate" and e["connectorId"] == connector_id
    ]


# --------------------------------------------------------------------- webhook mode on


def test_the_activation_makes_the_endpoint_queue_key_and_mapping(stack):
    connector_id = webhook_mode(stack, "on")
    record = stack.record(connector_id)
    assert record["webhook"]["state"] == "active"
    endpoint = stack.webhooks.of(TENANT, connector_id)
    assert endpoint["status"] == "active"
    assert endpoint["profile"] == "fake_profile"
    # The type's own profile context, rendered with the endpoint's address (E4, E6).
    assert endpoint["profileContext"]["audience"] == endpoint["url"]
    assert record["webhook_endpoint_url"] == endpoint["url"]
    assert record["hooks_queue_url"]
    assert record["webhook_key_secret_arn"]
    # The hooks queue feeds the CONTROL worker, not the ingest function.
    mapping = stack.lam.get_event_source_mapping(UUID=record["hooks_event_source_mapping_uuid"])
    assert mapping["FunctionArn"].endswith(f"{base_name(connector_id)}-poll")
    # The store webhook was registered by the control worker.
    asked = stack.worker.actions("webhook_activate")
    assert any(e.get("queueUrl") == record["hooks_queue_url"] for e in asked)
    # The ingest trigger and the tick stay on; the endpoint is on.
    assert intake(stack, connector_id) == ON
    # The tick moved to the safety-check interval.
    schedule = stack.scheduler.get_schedule(Name=record["tick_schedule_name"])
    assert schedule["ScheduleExpression"] == "rate(5 minutes)"
    # One role still: the hooks grants were added to the landing role.
    roles = [
        r["RoleName"]
        for r in stack.iam.list_roles()["Roles"]
        if r["RoleName"].startswith(base_name(connector_id))
    ]
    assert roles == [f"{base_name(connector_id)}-role"]
    policy_name = stack.iam.list_role_policies(RoleName=roles[0])["PolicyNames"][0]
    document = stack.iam.get_role_policy(RoleName=roles[0], PolicyName=policy_name)[
        "PolicyDocument"
    ]
    assert record["hooks_queue_url"].rsplit("/", 1)[-1] in str(document)


def test_turning_webhook_mode_on_later_makes_the_endpoint(stack):
    connector_id = new_connector(stack, "later")
    assert stack.webhooks.of(TENANT, connector_id) is None
    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": {"ingestMode": "webhook"}}
    )
    assert status == 200, body
    assert stack.record(connector_id)["webhook"]["state"] == "activating"
    assert run_next(stack, connector_id, "webhook-activate")["status"] == "active"
    assert stack.webhooks.of(TENANT, connector_id)["status"] == "active"


def test_a_failed_activation_leaves_no_endpoint_and_the_connector_polling(stack):
    connector_id = new_connector(stack, "failing", ingestMode="webhook")
    STORE_ANSWERS_NO_ID["on"] = True  # the worker answers no webhook id
    try:
        answer = run_next(stack, connector_id, "webhook-activate")
    finally:
        STORE_ANSWERS_NO_ID["on"] = False
    assert answer["status"] == "failed", answer
    record = stack.record(connector_id)
    assert record["webhook"]["state"] == "activation_failed"
    assert stack.webhooks.of(TENANT, connector_id) is None
    assert not record.get("hooks_queue_url")
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}


# --------------------------------------------------------------------- pause and resume


@pytest.mark.parametrize("route", ["post", "patch"])
def test_pause_and_resume_move_the_trigger_the_tick_and_the_endpoint_together(stack, route):
    connector_id = webhook_mode(stack, f"pause-{route}")
    before = len(stack.worker.calls)

    def pause():
        if route == "post":
            return stack.call("POST", f"/connectors/{connector_id}/disable")
        return stack.call("PATCH", f"/connectors/{connector_id}", {"status": "inactive"})

    def resume():
        if route == "post":
            return stack.call("POST", f"/connectors/{connector_id}/enable")
        return stack.call("PATCH", f"/connectors/{connector_id}", {"status": "active"})

    status, body = pause()
    assert status == 200, body
    assert stack.record(connector_id)["status"] == "inactive"
    assert intake(stack, connector_id) == {
        "ingest_trigger": "off",
        "tick": "off",
        "endpoint": "off",
    }
    # The store webhook is paused by the worker too, and the hooks queue is untouched.
    assert len(stack.worker.actions("webhook_pause")) >= 1
    assert stack.record(connector_id)["webhook"]["state"] == "active"

    status, body = resume()
    assert status == 200, body
    assert stack.record(connector_id)["status"] == "active"
    assert intake(stack, connector_id) == ON
    assert len(stack.worker.actions("webhook_resume")) >= 1
    assert len(stack.worker.calls) > before


def test_a_failed_endpoint_change_puts_the_other_switches_back(stack):
    connector_id = webhook_mode(stack, "pause-fails")
    stack.webhooks.fail_status_changes = 1
    try:
        status, _body = stack.call("POST", f"/connectors/{connector_id}/disable")
    finally:
        stack.webhooks.fail_status_changes = 0
    assert status == 502
    assert stack.record(connector_id)["status"] == "active"
    assert intake(stack, connector_id) == ON


def test_pause_in_poll_mode_moves_the_trigger_and_the_tick_and_asks_no_worker(stack):
    connector_id = new_connector(stack, "pause-poll")
    before = len(stack.worker.calls)
    status, body = stack.call("POST", f"/connectors/{connector_id}/disable")
    assert status == 200, body
    assert intake(stack, connector_id) == {
        "ingest_trigger": "off",
        "tick": "off",
        "endpoint": "none",
    }
    assert len(stack.worker.calls) == before
    status, _body = stack.call("POST", f"/connectors/{connector_id}/enable")
    assert status == 200
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}


def test_a_landing_type_with_setup_never_takes_the_store_webhook_path(stack):
    connector_id = stack.create("with-setup")
    stack.provision(connector_id)
    stack.worker.setup_answer = type(stack.worker).PASS
    assert stack.call("POST", f"/connectors/{connector_id}/setup/check")[0] == 200
    before = len(stack.worker.actions("webhook_pause"))
    assert stack.call("POST", f"/connectors/{connector_id}/disable")[0] == 200
    assert intake(stack, connector_id)["endpoint"] == "off"
    # The record's webhook block is the endpoint's state only: no worker webhook action.
    assert len(stack.worker.actions("webhook_pause")) == before
    assert stack.call("POST", f"/connectors/{connector_id}/enable")[0] == 200
    assert intake(stack, connector_id) == ON
    # And a switch of the ingest mode is not a thing for it: no activation was requested.
    assert not [
        e
        for e in stack.dispatched
        if e.get("connectorId") == connector_id and e.get("action") == "webhook-activate"
    ]


# --------------------------------------------------------------------- webhook mode off


def test_turning_webhook_mode_off_removes_the_endpoint_and_keeps_the_landing_shape(stack):
    connector_id = webhook_mode(stack, "off")
    record = stack.record(connector_id)
    queue_url = record["hooks_queue_url"]
    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": {"ingestMode": "poll"}}
    )
    assert status == 200, body
    assert stack.record(connector_id)["webhook"]["state"] == "deactivating"
    answer = run_next(stack, connector_id, "webhook-deactivate")
    assert answer["status"] == "deactivated", answer
    record = stack.record(connector_id)
    for field in ("hooks_queue_url", "webhook_endpoint_id", "webhook_key_secret_arn", "webhook"):
        assert not record.get(field), field
    assert stack.webhooks.of(TENANT, connector_id) is None
    urls = stack.sqs.list_queues(QueueNamePrefix=base_name(connector_id)).get("QueueUrls", [])
    assert queue_url not in urls
    # The landing shape is untouched: the bucket, the ingest function and its trigger, the
    # control worker, the tick (back on the poll interval).
    assert stack.s3.head_bucket(Bucket=landing_bucket_of(connector_id))
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}
    schedule = stack.scheduler.get_schedule(Name=record["tick_schedule_name"])
    assert schedule["ScheduleExpression"] == "rate(1 minute)"
    assert stack.lam.get_function(FunctionName=f"{base_name(connector_id)}-ingest")
    assert stack.lam.get_function(FunctionName=f"{base_name(connector_id)}-poll")


# --------------------------------------------------------------------- rotate


def test_a_landing_type_with_its_own_key_rotates_it_as_a_poll_type_does(stack):
    connector_id = webhook_mode(stack, "rotate")
    assert stack.record(connector_id)["webhook_key_secret_arn"]
    before = len(stack.worker.actions("webhook_rotate"))

    status, body = stack.call("POST", f"/connectors/{connector_id}/webhook/rotate")

    assert status == 202, body
    assert len(stack.worker.actions("webhook_rotate")) == before + 1


def test_rotate_in_poll_mode_has_no_store_webhook_to_rotate(stack):
    connector_id = new_connector(stack, "rotate-poll")

    status, body = stack.call("POST", f"/connectors/{connector_id}/webhook/rotate")

    assert status == 409, body
    assert body["error"]["code"] == "WEBHOOK_NOT_ACTIVE"


def test_another_tenant_cannot_rotate_the_key(stack):
    from tests.connectors.api.test_landing_end_to_end import OTHER_TENANT

    connector_id = webhook_mode(stack, "rotate-other")
    before = len(stack.worker.actions("webhook_rotate"))

    status, _body = stack.call(
        "POST", f"/connectors/{connector_id}/webhook/rotate", tenant=OTHER_TENANT
    )

    assert status == 404
    assert len(stack.worker.actions("webhook_rotate")) == before


# --------------------------------------------------------------------- delete


def test_delete_in_webhook_mode_removes_the_endpoint_the_queues_and_keeps_the_bucket(stack):
    connector_id = webhook_mode(stack, "delete")
    record = stack.record(connector_id)
    queue_url = record["hooks_queue_url"]
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 200, body
    assert stack.webhooks.of(TENANT, connector_id) is None
    urls = stack.sqs.list_queues(QueueNamePrefix=base_name(connector_id)).get("QueueUrls", [])
    assert queue_url not in urls
    assert stack.s3.head_bucket(Bucket=landing_bucket_of(connector_id))
    assert {"resourceType": "s3_bucket", "physicalId": landing_bucket_of(connector_id)} in body[
        "data"
    ]["kept"]
    # A landing connector takes the plain delete: the platform removes the hooks resources
    # with the rest (a type's own clean-up, when it declares one, removes its store webhooks),
    # and no store-webhook deactivation job is started.
    assert not [
        e
        for e in stack.dispatched
        if e.get("connectorId") == connector_id and e.get("action") == "webhook-deactivate"
    ]
    assert stack.handler.repository.get_connector(connector_id, TENANT) is None


def test_delete_in_poll_mode_has_no_endpoint_to_remove(stack):
    connector_id = new_connector(stack, "delete-poll")
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 200, body
    assert stack.handler.repository.get_connector(connector_id, TENANT) is None
    assert stack.s3.head_bucket(Bucket=landing_bucket_of(connector_id))


def test_delete_is_refused_while_the_store_webhook_is_being_set_up(stack):
    connector_id = new_connector(stack, "delete-busy", ingestMode="webhook")
    assert stack.record(connector_id)["webhook"]["state"] == "activating"
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 409, body
    assert stack.record(connector_id)["status"] == "active"


def test_another_tenant_cannot_pause_or_turn_webhook_mode_off(stack):
    from tests.connectors.api.test_landing_end_to_end import OTHER_TENANT

    connector_id = webhook_mode(stack, "other-tenant")
    for method, path, body in (
        ("POST", f"/connectors/{connector_id}/disable", None),
        ("PATCH", f"/connectors/{connector_id}", {"config": {"ingestMode": "poll"}}),
    ):
        status, _answer = stack.call(method, path, body, tenant=OTHER_TENANT)
        assert status == 404
    assert intake(stack, connector_id) == ON
    assert stack.record(connector_id)["webhook"]["state"] == "active"
    assert ACCOUNT  # the account the stack runs in
