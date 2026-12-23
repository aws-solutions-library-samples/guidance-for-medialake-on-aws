"""The endpoint a landing connector gets in its create run.

The webhooks service, the AWS calls and the worker's environment are stand-ins that record
the order of every call; the declaration is a throwaway type (``fake-landing``).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests._support import fake_landing

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)

CID = "c0ffee12-3456-4789-abcd-ef0123456789"
TENANT = "t1"
FUNCTION = "ml-dev-connector-c0ffee12-poll"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c0ffee12-hooks.fifo"
QUEUE_ARN = "arn:aws:sqs:us-east-1:1:ml-dev-connector-c0ffee12-hooks.fifo"
DLQ_URL = "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c0ffee12-hooks-dlq.fifo"
DLQ_ARN = "arn:aws:sqs:us-east-1:1:ml-dev-connector-c0ffee12-hooks-dlq.fifo"
SECRET_ARN = (
    f"arn:aws:secretsmanager:us-east-1:1:secret:ml-dev/{TENANT}/connector/{CID}/webhook-key-AbC123"
)
ENDPOINT_URL = "https://hooks.example/hooks/ep_1"


def _declaration(*, key=False, context=True, webhook=True, keys_on_integration=False):
    """The shared ``fake-landing`` type; its setup declares a secret (so a key) unless
    ``key`` is false."""
    from domain.declaration import declaration_of

    template = fake_landing.template()
    if not key:
        del template["setup"]["secrets"]
    if not context:
        del template["webhook"]["context"]
    if not webhook:
        del template["webhook"]
    if keys_on_integration:
        template["parameters"].append(
            {"name": "integ", "type": "integration_reference", "label": "i"}
        )
        template["webhook"]["signing_keys_from"] = "integ"
        template.pop("setup")
        template["capabilities"] = ["poll", "notify"]
    return declaration_of(template, strict=True)


@pytest.fixture
def parts(monkeypatch):
    import webhook_flow

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("WEBHOOKS_INGRESS_ROLE_NAME", "ml-dev-webhooks-ingress")
    calls = MagicMock()
    prov = calls.prov
    prov.account_id = "123456789012"
    prov.worker_timeout_seconds.return_value = 60
    prov.create_hooks_dlq.return_value = {"url": DLQ_URL, "arn": DLQ_ARN}
    prov.create_hooks_queue.return_value = {"url": QUEUE_URL, "arn": QUEUE_ARN}
    prov.create_webhook_key_secret.return_value = SECRET_ARN
    prov.create_hooks_event_source_mapping.return_value = "esm-hooks"
    endpoints = calls.endpoints
    endpoints.create_endpoint.return_value = SimpleNamespace(
        endpoint_id="ep_1", url=ENDPOINT_URL, status="active", existing=False
    )
    monkeypatch.setattr(webhook_flow, "endpoints", endpoints)
    monkeypatch.setattr(webhook_flow, "push_worker_config", calls.push_worker_config)
    run = SimpleNamespace(
        provisioner=prov, created={}, values={"function_name": FUNCTION}, result={}
    )
    item = {
        "connector_id": CID,
        "tenant_id": TENANT,
        "connector_type": "fake-landing",
        "config": {"projectId": "demo", "sourceBucket": "src"},
    }
    return webhook_flow, calls, run, item


def test_the_endpoint_is_made_with_its_queues_key_context_environment_and_mapping(parts):
    flow, calls, run, item = parts
    flow.landing_endpoint_step(item=item, declaration=_declaration(key=True))(run)

    prov = calls.prov
    prov.create_webhook_key_secret.assert_called_once_with(
        tenant_id=TENANT, connector_id=CID, ingress_role_name="ml-dev-webhooks-ingress"
    )
    calls.endpoints.create_endpoint.assert_called_once_with(
        TENANT, connector_id=CID, queue_url=QUEUE_URL, secret_arn=SECRET_ARN, profile="fake_profile"
    )
    assert run.created == {
        "hooksDlqUrl": DLQ_URL,
        "hooksQueueUrl": QUEUE_URL,
        "webhookKeySecretArn": SECRET_ARN,
        "webhookEndpointId": "ep_1",
        "webhookEndpointUrl": ENDPOINT_URL,
        "hooksMappingUUID": "esm-hooks",
    }
    variables = calls.push_worker_config.call_args.kwargs["set_variables"]
    assert variables == {
        "HOOKS_QUEUE_URL": QUEUE_URL,
        "WEBHOOK_ENDPOINT_URL": ENDPOINT_URL,
        "WEBHOOK_KEY_SECRET_ARN": SECRET_ARN,
    }
    prov.create_hooks_event_source_mapping.assert_called_once_with(
        queue_arn=QUEUE_ARN, function_name=FUNCTION
    )
    prov.set_hooks_mapping_enabled.assert_called_once_with("esm-hooks", enabled=True)


def test_the_order_is_queues_then_key_then_endpoint_then_context_then_environment(parts):
    flow, calls, run, item = parts
    names: list[str] = []
    for label, mock in {
        "dlq": calls.prov.create_hooks_dlq,
        "queue": calls.prov.create_hooks_queue,
        "key": calls.prov.create_webhook_key_secret,
        "endpoint": calls.endpoints.create_endpoint,
        "context": calls.endpoints.set_endpoint_profile_context,
        "environment": calls.push_worker_config,
        "mapping": calls.prov.create_hooks_event_source_mapping,
    }.items():
        previous = mock.side_effect or (lambda *a, _m=mock, **k: _m.return_value)
        mock.side_effect = lambda *a, _l=label, _p=previous, **k: (names.append(_l), _p(*a, **k))[1]
    flow.landing_endpoint_step(item=item, declaration=_declaration(key=True))(run)
    assert names == ["dlq", "queue", "key", "endpoint", "context", "environment", "mapping"]


def test_a_profile_without_a_secret_is_created_without_one(parts):
    flow, calls, run, item = parts
    flow.landing_endpoint_step(item=item, declaration=_declaration(key=False, webhook=True))(run)
    # The type's setup hands the customer no secret, so the platform makes no key.
    declaration = _declaration()
    assert declaration.setup is not None and declaration.setup.secrets == ()
    calls.prov.create_webhook_key_secret.assert_not_called()
    assert calls.endpoints.create_endpoint.call_args.kwargs["secret_arn"] is None
    variables = calls.push_worker_config.call_args.kwargs["set_variables"]
    assert "WEBHOOK_KEY_SECRET_ARN" not in variables
    assert "webhookKeySecretArn" not in run.created


def test_the_profile_context_is_rendered_from_the_endpoint_address_and_the_settings(parts):
    flow, calls, run, item = parts
    flow.landing_endpoint_step(item=item, declaration=_declaration())(run)
    calls.endpoints.set_endpoint_profile_context.assert_called_once_with(
        TENANT,
        "ep_1",
        {
            "audience": ENDPOINT_URL,
            "sender": "push-c0ffee12@demo.example",
        },
    )


def test_a_type_that_declares_no_context_sends_none(parts):
    flow, calls, run, item = parts
    flow.landing_endpoint_step(item=item, declaration=_declaration(context=False))(run)
    calls.endpoints.set_endpoint_profile_context.assert_not_called()


def test_a_context_that_cannot_be_rendered_stops_the_step_and_leaves_what_exists_recorded(parts):
    flow, calls, run, item = parts
    item["config"] = {"sourceBucket": "src"}  # projectId, which the sender names, is unset
    # By name: other suites load ``domain`` under two names, so the class may be either.
    with pytest.raises(ValueError, match="projectId") as refused:
        flow.landing_endpoint_step(item=item, declaration=_declaration())(run)
    assert type(refused.value).__name__ == "ContextError"
    calls.endpoints.set_endpoint_profile_context.assert_not_called()
    # The endpoint exists, so the plan's rollback is told to revoke it.
    assert run.created["webhookEndpointId"] == "ep_1"
    calls.push_worker_config.assert_not_called()
    calls.prov.create_hooks_event_source_mapping.assert_not_called()


def test_an_endpoint_left_by_an_earlier_attempt_is_revoked_and_made_again(parts):
    flow, calls, run, item = parts
    calls.endpoints.create_endpoint.side_effect = [
        SimpleNamespace(endpoint_id="old", url="u", status="active", existing=True),
        SimpleNamespace(endpoint_id="ep_1", url=ENDPOINT_URL, status="active", existing=False),
    ]
    flow.landing_endpoint_step(item=item, declaration=_declaration())(run)
    calls.endpoints.delete_endpoint.assert_called_once_with(TENANT, "old")
    assert run.created["webhookEndpointId"] == "ep_1"


def test_a_type_without_a_webhook_block_is_refused_before_anything_is_made(parts):
    flow, calls, run, item = parts
    with pytest.raises(ValueError, match="webhook profile"):
        flow.landing_endpoint_step(item=item, declaration=_declaration(webhook=False))(run)
    calls.prov.create_hooks_dlq.assert_not_called()
    assert run.created == {}


def test_keys_on_an_integration_use_its_secret_and_make_no_key(parts, monkeypatch):
    flow, calls, run, item = parts
    item["config"]["integ"] = "int-1"
    monkeypatch.setattr(
        flow, "_integration_keys_secret", lambda it, parameter: f"arn:int:{parameter}"
    )
    flow.landing_endpoint_step(item=item, declaration=_declaration(keys_on_integration=True))(run)
    calls.prov.create_webhook_key_secret.assert_not_called()
    assert calls.endpoints.create_endpoint.call_args.kwargs["secret_arn"] == "arn:int:integ"
    assert (
        "WEBHOOK_KEY_SECRET_ARN" not in calls.push_worker_config.call_args.kwargs["set_variables"]
    )


def test_a_failed_queue_leaves_only_what_was_made(parts):
    flow, calls, run, item = parts
    calls.prov.create_hooks_queue.side_effect = RuntimeError("sqs down")
    with pytest.raises(RuntimeError):
        flow.landing_endpoint_step(item=item, declaration=_declaration())(run)
    assert run.created == {"hooksDlqUrl": DLQ_URL}
