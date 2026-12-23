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


# --- Box connector hooks-queue message (contracts/webhooks/box-notification.schema.json)


@pytest.fixture(scope="module")
def box_validator() -> Draft202012Validator:
    from jsonschema import FormatChecker

    schema = json.loads((NOTIFICATION / "box-notification.schema.json").read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


@pytest.mark.parametrize(
    "example",
    json.loads((NOTIFICATION / "fixtures" / "box-notification.valid.json").read_text())["examples"],
    ids=lambda example: example["name"],
)
def test_box_notification_conforms_for_every_trigger(moto_env, box_validator, example):
    """Drive each fixture's hint through the real ingress as a signed Box delivery."""
    import base64
    import hashlib
    import hmac

    from tests.webhooks.test_box_connector import (
        PRIMARY,
        SECONDARY,
        VECTOR,
        BoxWorld,
        box_body,
    )

    hint = example["message"]["hint"]
    overrides = {"source": {"id": hint["sourceId"], "type": hint["sourceType"]}}
    body = box_body(hint["trigger"], **overrides)
    message = body + VECTOR["timestamp"].encode()

    def digest(key: str) -> str:
        return base64.b64encode(hmac.new(key.encode(), message, hashlib.sha256).digest()).decode()

    world = BoxWorld()
    endpoint = world.create_box().endpoint
    response = world.post(
        endpoint.endpoint_id,
        body,
        {"BOX-SIGNATURE-PRIMARY": digest(PRIMARY), "BOX-SIGNATURE-SECONDARY": digest(SECONDARY)},
    )
    assert response.status == 202, response.code
    box_validator.validate(json.loads(world.queue.sent[0]["body"]))


# --- Google and Azure connector hooks-queue messages (contracts/webhooks/{gcs,azure}-notification)


def _notification_validator(stem: str) -> Draft202012Validator:
    from jsonschema import FormatChecker

    schema = json.loads((NOTIFICATION / f"{stem}.schema.json").read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _examples(stem: str) -> list[dict]:
    return json.loads((NOTIFICATION / "fixtures" / f"{stem}.valid.json").read_text())["examples"]


@pytest.mark.parametrize("example", _examples("gcs-notification"), ids=lambda e: e["name"])
def test_gcs_notification_conforms_for_every_event_type(moto_env, example):
    """Drive each fixture's hint through the real ingress as a signed Pub/Sub push."""
    from tests.webhooks.test_gcs_connector import GcsWorld, push_body

    hint = example["message"]["hint"]
    extra = {}
    if hint.get("overwrittenByGeneration"):
        extra["overwrittenByGeneration"] = hint["overwrittenByGeneration"]
    body = push_body(
        event_type=hint["eventType"],
        name=hint["name"],
        generation=hint["generation"],
        message_id=hint["messageId"],
        **extra,
    )
    world = GcsWorld()
    endpoint = world.create_gcs()
    response = world.push(endpoint, body)
    assert response.status == 202, response.code
    _notification_validator("gcs-notification").validate(json.loads(world.queue.sent[0]["body"]))


@pytest.mark.parametrize("example", _examples("azure-notification"), ids=lambda e: e["name"])
def test_azure_notification_conforms_for_every_event_type(moto_env, example):
    """Drive each fixture's hint through the real ingress as a keyed Event Grid delivery."""
    from tests.webhooks.test_azure_connector import AzureWorld, body_of, event

    hint = example["message"]["hint"]
    document = {**event(hint["eventType"], url=hint["url"]), "id": hint["eventId"]}
    world = AzureWorld()
    endpoint = world.create_azure()
    response = world.send(endpoint, body_of(document))
    assert response.status == 202, response.code
    _notification_validator("azure-notification").validate(json.loads(world.queue.sent[0]["body"]))
