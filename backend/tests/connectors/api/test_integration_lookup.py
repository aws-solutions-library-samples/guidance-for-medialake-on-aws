"""The connectors service's call to the integrations connection test route."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from shared_utilities.http_client import HttpResponse
from shared_utilities.http_exceptions import (
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)

_API = Path(__file__).resolve().parents[3] / "src" / "connectors" / "api"
URL = "https://api.example.test/v1/integrations/int-w/test"


@pytest.fixture
def lookup(monkeypatch):
    monkeypatch.syspath_prepend(str(_API))
    monkeypatch.delitem(sys.modules, "integration_lookup", raising=False)
    module = importlib.import_module("integration_lookup")
    monkeypatch.setattr(module, "base_url_configured", lambda: True)
    monkeypatch.setattr(
        module, "service_url", lambda base, path: f"https://api.example.test/v1/integrations{path}"
    )

    signed: dict[str, Any] = {}

    def sign(method, url, *, headers=None, body=None, credentials=None, region=None):
        signed.update(method=method, url=url, headers=dict(headers or {}), body=body)
        return {**(headers or {}), "Authorization": "AWS4-HMAC-SHA256 signed"}

    from shared_utilities import service_signing

    monkeypatch.setattr(service_signing, "signed_platform_headers", sign)

    class Client:
        def __init__(self) -> None:
            self.result: Any = None
            self.sent: dict[str, Any] = {}
            self.base_url = ""

        def request(self, method, path, *, headers=None, data=None, **_):
            self.sent = {"method": method, "path": path, "headers": headers, "data": data}
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    client = Client()

    def make(url):
        client.base_url = url
        return client

    monkeypatch.setattr(module, "_client", make)
    return module, client, signed


def _ok(payload: Any) -> HttpResponse:
    return HttpResponse(
        status_code=200, headers={}, body=json.dumps(payload), elapsed_ms=1, attempts=1
    )


def _error(cls, status):
    return cls("x", upstream_status_code=status, endpoint=URL, service_name="integrations-test")


EXPECT = {"purpose": "write", "sameEndpointAs": "int-r"}


def test_the_signed_body_is_the_sent_body_with_the_service_identity(lookup):
    module, client, signed = lookup
    client.result = _ok({"data": {"status": "success", "reason": "OK", "message": "fine"}})

    outcome = module.test_integration("tenant-1", "int-w", EXPECT)

    assert outcome == module.IntegrationTestOutcome(passed=True, reason="OK", message="fine")
    assert client.base_url == URL and signed["url"] == URL
    assert signed["method"] == "POST" and client.sent["method"] == "POST"
    assert client.sent["data"] == signed["body"]
    assert json.loads(client.sent["data"]) == {"expect": EXPECT}
    assert signed["headers"] == {
        "Content-Type": "application/json",
        "X-Source-Service": "connectors-service",
        "X-Tenant-ID": "tenant-1",
    }
    assert client.sent["headers"]["Authorization"].startswith("AWS4-HMAC-SHA256")


def test_a_failure_carries_its_reason_and_message(lookup):
    module, client, _ = lookup
    client.result = _ok(
        {"data": {"status": "failure", "reason": "AUTH_REFUSED", "message": "refused"}}
    )

    outcome = module.test_integration("tenant-1", "int-w", EXPECT)

    assert (outcome.passed, outcome.reason, outcome.message) == (False, "AUTH_REFUSED", "refused")


def test_a_404_is_integration_not_found(lookup):
    module, client, _ = lookup
    client.result = _error(HttpNotFoundError, 404)

    with pytest.raises(module.IntegrationLookupError) as caught:
        module.test_integration("tenant-1", "int-w", EXPECT)
    assert caught.value.code == "INTEGRATION_NOT_FOUND"


@pytest.mark.parametrize(
    "result",
    (
        _error(HttpServerError, 500),
        _error(HttpUnauthorizedError, 403),
        _error(HttpTimeoutError, None),
        HttpResponse(status_code=200, headers={}, body="<html>", elapsed_ms=1, attempts=1),
        _ok({"data": {"status": "maybe"}}),
        _ok([]),
        _ok({"data": {"status": "failure", "reason": "PROBE_ERROR", "message": "bug"}}),
    ),
    ids=("500", "403", "timeout", "not-json", "bad-status", "not-object", "probe-error"),
)
def test_anything_else_is_unavailable(lookup, result):
    module, client, _ = lookup
    client.result = result

    with pytest.raises(module.IntegrationLookupUnavailable):
        module.test_integration("tenant-1", "int-w", EXPECT)


def test_the_real_client_does_not_retry_or_add_context_headers(monkeypatch):
    monkeypatch.syspath_prepend(str(_API))
    monkeypatch.delitem(sys.modules, "integration_lookup", raising=False)
    module = importlib.import_module("integration_lookup")
    config = module._client(URL)._config
    assert config.retry_policy.max_attempts == 1
    assert config.propagate_context is False
    assert config.base_url == URL
    # Covers the probe's 12 s budget plus a cold start of the integrations API, and
    # stays under API Gateway's 29 s.
    assert 12 < config.timeout_seconds < 29


def test_the_secret_arn_of_an_integration_is_read_from_the_resolve_answer(lookup, monkeypatch):
    module, _client, _signed = lookup
    monkeypatch.setattr(module, "_resolve", lambda tenant, integration: {"secretArn": "arn:s"})
    assert module.integration_secret_arn("t", "int-1") == "arn:s"


@pytest.mark.parametrize("answer", [{}, {"secretArn": ""}, {"secretArn": 3}])
def test_an_answer_without_a_secret_is_not_guessed(lookup, monkeypatch, answer):
    module, _client, _signed = lookup
    monkeypatch.setattr(module, "_resolve", lambda tenant, integration: answer)
    with pytest.raises(module.IntegrationLookupUnavailable):
        module.integration_secret_arn("t", "int-1")
