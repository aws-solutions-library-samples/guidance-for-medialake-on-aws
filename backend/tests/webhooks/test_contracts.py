"""The ingress's real output conforms to contracts/events/webhook-received.schema.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from .test_ingress import Harness, _endpoint

EVENTS = Path(__file__).resolve().parents[3] / "contracts" / "events"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    resources = []
    for path in EVENTS.glob("*.schema.json"):
        contents = json.loads(path.read_text())
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    schema = json.loads((EVENTS / "webhook-received.schema.json").read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def _as_event(detail: dict) -> dict:
    return {"source": "media-lake.webhooks", "detail-type": "WebhookReceived", "detail": detail}


def test_trigger_event_conforms(validator):
    h = Harness()
    assert h.call().status == 202
    validator.validate(_as_event(json.loads(json.dumps(h.publisher.published[0]))))


def test_trigger_event_without_execution_name_is_refused(validator):
    h = Harness()
    h.call()
    detail = dict(h.publisher.published[0])
    detail.pop("execution_name")
    assert list(validator.iter_errors(_as_event(detail)))


def test_provider_event_conforms(validator):
    from webhooks.domain.models import EndpointKind, EndpointTarget

    h = Harness(_endpoint(kind=EndpointKind.PROVIDER, target=EndpointTarget(integration_id="i")))
    assert h.call().status == 202
    validator.validate(_as_event(json.loads(json.dumps(h.publisher.published[0]))))


# --- connector hooks-queue message (contracts/webhooks/connector-notification.schema.json)

NOTIFICATION = Path(__file__).resolve().parents[3] / "contracts" / "webhooks"


@pytest.fixture(scope="module")
def notification_validator() -> Draft202012Validator:
    from jsonschema import FormatChecker

    schema = json.loads((NOTIFICATION / "connector-notification.schema.json").read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


@pytest.mark.parametrize(
    "event_type",
    [
        "flows/segments_added",
        "flows/segments_deleted",
        "flows/updated",
        "flows/deleted",
        "sources/updated",
        "sources/deleted",
    ],
)
def test_connector_notification_conforms(notification_validator, event_type):
    from tests.webhooks import connector_fixtures as fx
    from tests.webhooks.test_connector_ingress import Harness as ConnectorHarness

    h = ConnectorHarness()
    assert h.call(fx.delivery(event_type)).status == 202
    notification_validator.validate(h.message())


def test_connector_notification_without_a_subject_is_refused(notification_validator):
    from tests.webhooks.test_connector_ingress import Harness as ConnectorHarness

    h = ConnectorHarness()
    h.call()
    message = h.message()
    message["hint"].update({"flowId": None, "sourceId": None})
    assert list(notification_validator.iter_errors(message))
