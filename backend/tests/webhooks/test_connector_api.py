"""The connector-endpoint routes: service identity plus capability, nothing else."""

from __future__ import annotations

import boto3
import pytest

from tests.webhooks.test_api import _call
from tests.webhooks.test_api import api as api  # noqa: F401  (fixture)

CONNECTOR = "c0ffee12-3456-4789-abcd-ef0123456789"
QUEUE = "https://sqs.us-east-1.amazonaws.com/123456789012/ml2-dev-connector-c0ffee12-hooks.fifo"
CAPABILITIES = {
    "webhooks.connectors:create",
    "webhooks.connectors:update",
    "webhooks.connectors:delete",
}


@pytest.fixture
def service_api(api, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCOUNT_ID", "123456789012")
    arn = boto3.client("secretsmanager", region_name="us-east-1").create_secret(
        Name=f"ml2-dev/tenant-a/connector/{CONNECTOR}/webhook-key", SecretString="{}"
    )["ARN"]
    api.body = {"connectorId": CONNECTOR, "queueUrl": QUEUE, "secretArn": arn}
    return api


def test_a_user_with_every_webhooks_capability_cannot_create_one(service_api):
    service_api.granted |= CAPABILITIES
    status, _ = _call(service_api.app, "POST", "/webhooks/connector-endpoints", service_api.body)
    assert status == 403


def test_a_service_without_the_capability_cannot_create_one(service_api):
    service_api.principal["service"] = True
    status, _ = _call(service_api.app, "POST", "/webhooks/connector-endpoints", service_api.body)
    assert status == 403


def test_the_connectors_service_creates_pauses_and_revokes(service_api):
    service_api.principal["service"] = True
    service_api.granted |= CAPABILITIES
    status, data = _call(service_api.app, "POST", "/webhooks/connector-endpoints", service_api.body)
    assert status == 201, data
    endpoint_id = data["endpointId"]
    assert data["url"] == f"https://hooks.appexample.com/hooks/{endpoint_id}"
    assert data["connectorId"] == CONNECTOR
    assert set(data) == {"endpointId", "url", "status", "connectorId", "profileContext"}
    assert data["profileContext"] == {}  # TAMS has none

    again, repeat = _call(
        service_api.app, "POST", "/webhooks/connector-endpoints", service_api.body
    )
    assert (again, repeat["endpointId"]) == (200, endpoint_id)

    status, data = _call(
        service_api.app,
        "PATCH",
        f"/webhooks/connector-endpoints/{endpoint_id}",
        {"status": "paused"},
    )
    assert (status, data["status"]) == (200, "paused")

    # The generic routes refuse it.
    status, data = _call(
        service_api.app, "PATCH", f"/webhooks/{endpoint_id}", {"status": "disabled"}
    )
    assert status == 409, data
    assert "ENDPOINT_MANAGED_BY_CONNECTOR" in str(data)

    status, _ = _call(service_api.app, "DELETE", f"/webhooks/connector-endpoints/{endpoint_id}")
    assert status == 200


def test_a_bad_queue_url_is_422(service_api):
    service_api.principal["service"] = True
    service_api.granted |= CAPABILITIES
    body = {**service_api.body, "queueUrl": QUEUE.replace("c0ffee12", "deadbeef")}
    status, _ = _call(service_api.app, "POST", "/webhooks/connector-endpoints", body)
    assert status == 422


def test_the_generic_create_refuses_a_connector_kind(service_api):
    status, _ = _call(
        service_api.app,
        "POST",
        "/webhooks",
        {
            "kind": "connector",
            "target": {"connectorId": CONNECTOR},
            "auth": {"verifiers": [{"type": "bearer", "config": {"secretRef": "k"}}]},
            "secrets": [{"ref": "k", "generate": "bearer"}],
        },
    )
    assert status == 422
