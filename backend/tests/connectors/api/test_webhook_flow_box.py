"""Webhook activation of a type whose signing keys live on its integration (Box).

The same flow as TAMS (``test_webhook_flow``), with what the type declares: the endpoint is
made for the type's profile and reads the *integration's* secret, so the platform makes no key
secret, puts none in the worker's environment, and never deletes one on a rollback or a
switch back to polling.
"""

from __future__ import annotations

import sys

import pytest

from connectors.domain.declaration import declaration_of
from tests._support.connector_templates import template
from tests.connectors.api.test_webhook_flow import (  # noqa: F401
    CID,
    ENDPOINT_URL,
    FIELDS,
    QUEUE_URL,
    SECRET_ARN,
    TENANT,
    _activating,
    _calls,
    _event,
    _record,
    _registered,
    _row,
    _stored,
    env,
    hooks,
)

INTEGRATION_ARN = (
    f"arn:aws:secretsmanager:us-east-1:1:secret:ml-dev/{TENANT}/integration/int-1-AbC123"
)


@pytest.fixture
def box(env, monkeypatch):  # noqa: F811
    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    monkeypatch.setattr(sys.modules["handler"], "declaration_for", lambda _item: declaration)
    seen: list[tuple[str, str]] = []

    def arn(tenant_id, integration_id):
        seen.append((tenant_id, integration_id))
        return INTEGRATION_ARN

    monkeypatch.setattr(env.flow, "integration_secret_arn", arn)
    env.resolved = seen
    _record(env, _activating(), connector_type="box", config={"integrationId": "int-1"})
    return env


def test_the_endpoint_is_made_for_the_box_profile_over_the_integrations_secret(box) -> None:
    assert box.flow.run_activate(_event(), None)["status"] == "active"
    box.endpoints.create_endpoint.assert_called_once_with(
        TENANT,
        connector_id=CID,
        queue_url=QUEUE_URL,
        secret_arn=INTEGRATION_ARN,
        profile="box",
    )
    assert box.resolved == [(TENANT, "int-1")]


def test_no_key_secret_is_made_recorded_or_given_to_the_worker(box) -> None:
    box.flow.run_activate(_event(), None)
    assert "prov.create_webhook_key_secret" not in _calls(box)
    record = _stored(box)
    assert "webhook_key_secret_arn" not in record
    assert {k: record[k] for k in FIELDS if k != "webhook_key_secret_arn"} == {
        k: v for k, v in FIELDS.items() if k != "webhook_key_secret_arn"
    }
    assert box.variables == {"HOOKS_QUEUE_URL": QUEUE_URL, "WEBHOOK_ENDPOINT_URL": ENDPOINT_URL}
    assert not [kind for kind, _name in _registered(box) if kind == "secret"]
    assert _row(box)["state"] == "active"


def test_a_failure_rolls_back_without_touching_the_integrations_secret(box) -> None:
    box.manager.invoke_worker.side_effect = box.flow.hooks.WebhookStepFailed(
        "WEBHOOK_GATE_UNVERIFIED"
    )
    result = box.flow.run_activate(_event(), None)
    assert result["status"] == "failed" and result["reason"] == "WEBHOOK_GATE_UNVERIFIED"
    box.prov.delete_webhook_key_secret.assert_not_called()
    assert _stored(box)["webhook"]["state"] == "activation_failed"


def test_an_existing_endpoint_is_replaced_with_the_same_profile(box) -> None:
    from types import SimpleNamespace

    box.endpoints.create_endpoint.side_effect = [
        SimpleNamespace(endpoint_id="ep_old", url="u", status="active", existing=True),
        SimpleNamespace(endpoint_id="ep_1", url=ENDPOINT_URL, status="active", existing=False),
    ]
    assert box.flow.run_activate(_event(), None)["status"] == "active"
    assert [c.kwargs["profile"] for c in box.endpoints.create_endpoint.call_args_list] == [
        "box",
        "box",
    ]


@pytest.mark.parametrize("kind", ["gone", "unavailable"])
def test_an_integration_that_cannot_be_resolved_fails_the_activation(
    box, monkeypatch, kind
) -> None:
    # The flow's own classes: it imports the lookup by its Lambda-flat name.
    def raises(*_args):
        if kind == "gone":
            raise box.flow.IntegrationLookupError("INTEGRATION_NOT_FOUND", "gone")
        raise box.flow.IntegrationLookupUnavailable("x")

    monkeypatch.setattr(box.flow, "integration_secret_arn", raises)
    result = box.flow.run_activate(_event(), None)
    assert result["status"] == "failed" and result["reason"] == "WEBHOOK_INTEGRATION_UNAVAILABLE"
    box.endpoints.create_endpoint.assert_not_called()
    assert _stored(box)["webhook"]["state"] == "activation_failed"


def test_switching_back_to_polling_deletes_no_secret(box) -> None:
    box.flow.run_activate(_event(), None)
    record = _stored(box)
    box.table.update_item(
        Key={"PK": record["PK"], "SK": "INFO"},
        UpdateExpression="SET webhook = :w",
        ExpressionAttributeValues={
            ":w": {
                "state": "deactivating",
                "attempt_id": "a2",
                "requested_at": hooks.iso(box.flow.now_utc()),
                "reason": "mode_switch",
            }
        },
    )
    result = box.flow.run_deactivate(
        {"action": "webhook-deactivate", "reason": "mode_switch", "tenantId": TENANT,
         "connectorId": CID, "attemptId": "a2"},
        None,
    )  # fmt: skip
    assert result["status"] == "deactivated"
    box.prov.delete_webhook_key_secret.assert_not_called()
    assert SECRET_ARN not in str(box.prov.method_calls)
