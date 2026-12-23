"""The connectors service's calls to the webhooks service's connector-endpoint routes."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from shared_utilities.http_client import HttpResponse
from shared_utilities.http_exceptions import HttpNotFoundError, HttpServerError

_API = Path(__file__).resolve().parents[3] / "src" / "connectors" / "api"
BASE = "https://api.example.test/v1/webhooks/connector-endpoints"


@pytest.fixture
def endpoints(monkeypatch):
    monkeypatch.syspath_prepend(str(_API))
    monkeypatch.delitem(sys.modules, "webhook_endpoints", raising=False)
    module = importlib.import_module("webhook_endpoints")
    monkeypatch.setattr(module, "base_url_configured", lambda: True)
    monkeypatch.setattr(
        module, "service_url", lambda base, path: f"https://api.example.test/v1{base}{path}"
    )
    signed: dict[str, Any] = {}

    def sign(method, url, *, headers=None, body=None, credentials=None, region=None):
        signed.update(method=method, url=url, headers=dict(headers or {}), body=body)
        return {**(headers or {}), "Authorization": "AWS4-HMAC-SHA256 signed"}

    from shared_utilities import service_signing

    monkeypatch.setattr(service_signing, "signed_platform_headers", sign)

    class Client:
        result: Any = None
        sent: dict[str, Any] = {}
        url = ""
        timeout = 0

        def request(self, method, path, *, headers=None, data=None, **_):
            self.sent = {"method": method, "headers": headers, "data": data}
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    client = Client()

    def make(url, timeout):
        client.url, client.timeout = url, timeout
        return client

    monkeypatch.setattr(module, "_client", make)
    return module, client, signed


def _answer(status: int, data: dict) -> HttpResponse:
    return HttpResponse(
        status_code=status, headers={}, body=json.dumps({"data": data}), elapsed_ms=1, attempts=1
    )


VIEW = {"endpointId": "ep_1", "url": "https://hooks.example/hooks/ep_1", "status": "active"}


def test_create_sends_the_queue_and_secret_as_the_connectors_service(endpoints) -> None:
    module, client, signed = endpoints
    client.result = _answer(201, VIEW)
    created = module.create_endpoint(
        "tenant-a", connector_id="c1", queue_url="https://q", secret_arn="arn:s"
    )
    assert created == module.ConnectorEndpoint("ep_1", VIEW["url"], "active", existing=False)
    assert client.url == BASE and signed["url"] == BASE
    assert json.loads(client.sent["data"]) == {
        "connectorId": "c1",
        "queueUrl": "https://q",
        "secretArn": "arn:s",
    }
    assert signed["body"] == client.sent["data"]
    assert signed["headers"]["X-Source-Service"] == "connectors-service"
    assert signed["headers"]["X-Tenant-ID"] == "tenant-a"


def test_a_profile_without_a_secret_is_created_with_no_secret_arn(endpoints) -> None:
    module, client, signed = endpoints
    client.result = _answer(201, VIEW)
    module.create_endpoint(
        "tenant-a", connector_id="c1", queue_url="https://q", secret_arn=None, profile="p"
    )
    assert json.loads(client.sent["data"]) == {
        "connectorId": "c1",
        "queueUrl": "https://q",
        "profile": "p",
    }
    assert signed["body"] == client.sent["data"]


def test_the_profile_context_is_set_on_the_endpoint_after_the_create(endpoints) -> None:
    module, client, signed = endpoints
    client.result = _answer(200, VIEW)
    updated = module.set_endpoint_profile_context(
        "tenant-a", "ep_1", {"audience": "https://hooks.example/hooks/ep_1", "sender": "s@x"}
    )
    assert updated.endpoint_id == "ep_1"
    assert client.sent["method"] == "PATCH"
    assert signed["url"] == f"{BASE}/ep_1"
    assert json.loads(client.sent["data"]) == {
        "profileContext": {"audience": "https://hooks.example/hooks/ep_1", "sender": "s@x"}
    }
    assert signed["headers"]["X-Tenant-ID"] == "tenant-a"


def test_a_refused_profile_context_is_a_failed_call(endpoints) -> None:
    module, client, _ = endpoints
    client.result = HttpServerError("boom", upstream_status_code=500)
    with pytest.raises(module.EndpointCallFailed):
        module.set_endpoint_profile_context("tenant-a", "ep_1", {"audience": "x"})


def test_an_existing_endpoint_is_reported_as_such(endpoints) -> None:
    module, client, _ = endpoints
    client.result = _answer(200, VIEW)
    assert module.create_endpoint("t", connector_id="c1", queue_url="q", secret_arn="s").existing


def test_pause_is_a_bounded_patch(endpoints) -> None:
    module, client, _ = endpoints
    client.result = _answer(200, {**VIEW, "status": "paused"})
    assert module.set_endpoint_status("t", "ep_1", "paused").status == "paused"
    assert client.url == f"{BASE}/ep_1"
    assert client.timeout == 5
    assert client.sent["method"] == "PATCH"
    assert json.loads(client.sent["data"]) == {"status": "paused"}


def test_a_revoke_of_a_gone_endpoint_is_success(endpoints) -> None:
    module, client, _ = endpoints
    client.result = HttpNotFoundError("x", upstream_status_code=404)
    module.delete_endpoint("t", "ep_1")
    assert client.sent["method"] == "DELETE"


def test_a_failure_is_raised(endpoints) -> None:
    module, client, _ = endpoints
    client.result = HttpServerError("x", upstream_status_code=503)
    with pytest.raises(module.EndpointCallFailed):
        module.delete_endpoint("t", "ep_1")


def test_a_profile_is_sent_only_when_one_is_named(endpoints) -> None:
    module, client, _ = endpoints
    client.result = _answer(201, VIEW)
    module.create_endpoint(
        "tenant-a", connector_id="c1", queue_url="q", secret_arn="arn:s", profile="box"
    )
    assert json.loads(client.sent["data"])["profile"] == "box"
    module.create_endpoint("tenant-a", connector_id="c1", queue_url="q", secret_arn="arn:s")
    assert "profile" not in json.loads(client.sent["data"])
