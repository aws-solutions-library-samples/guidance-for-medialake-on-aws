"""The ingress Lambda on a connector endpoint: metrics, 500 on a secret error, no key in logs."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from tests.webhooks import connector_fixtures as fx
from tests.webhooks.test_connector_ingress import CONNECTOR, KEY, Harness

_CTX = SimpleNamespace(
    aws_request_id="req",
    function_name="webhooks-ingress",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:webhooks-ingress",
    get_remaining_time_in_millis=lambda: 10_000,
)


@pytest.fixture
def ingress(monkeypatch):
    from webhooks.ingress import handler as module

    harness = Harness()
    monkeypatch.setattr(module, "_service", harness.service)
    return SimpleNamespace(module=module, harness=harness)


def _event(endpoint_id: str, key: str | None, body: bytes) -> dict:
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["x-api-key"] = key
    return {
        "pathParameters": {"endpointId": endpoint_id},
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "body": body.decode(),
        "isBase64Encoded": False,
        "requestContext": {"identity": {"sourceIp": "198.51.100.1"}},
    }


def _emf(out: str, name: str) -> list[dict]:
    lines = []
    for line in out.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and name in doc and doc.get("ConnectorId"):
            lines.append(doc)
    return lines


def test_accepted_delivery_reports_the_connector_and_logs_no_key(ingress, capsys):
    endpoint_id = ingress.harness.endpoint.endpoint_id
    response = ingress.module.handler(
        _event(endpoint_id, KEY, fx.delivery("flows/segments_added")), _CTX
    )
    assert response["statusCode"] == 202
    out = capsys.readouterr().out
    assert KEY not in out
    (delivered,) = _emf(out, "WebhookDeliveries")
    assert delivered["ConnectorId"] == CONNECTOR
    assert delivered["Outcome"] == "accepted"
    assert delivered["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "MediaLake/Connectors"


def test_a_wrong_key_counts_a_verify_failure_and_is_never_logged(ingress, capsys):
    wrong = "w" * 64
    endpoint_id = ingress.harness.endpoint.endpoint_id
    response = ingress.module.handler(
        _event(endpoint_id, wrong, fx.delivery("flows/deleted")), _CTX
    )
    assert response["statusCode"] == 401
    out = capsys.readouterr().out
    assert wrong not in out and KEY not in out
    assert _emf(out, "WebhookVerifyFailures")
    assert _emf(out, "WebhookDeliveries")[0]["Outcome"] == "rejected"


def test_access_denied_on_the_secret_is_500_and_enqueues_nothing(ingress, capsys, caplog):
    class Denied:
        def material(self, secret, now):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                "GetSecretValue",
            )

    ingress.harness.service._secrets = Denied()
    endpoint_id = ingress.harness.endpoint.endpoint_id
    response = ingress.module.handler(_event(endpoint_id, KEY, fx.delivery("flows/deleted")), _CTX)
    assert response["statusCode"] == 500
    assert json.loads(response["body"]) == {"error": "internal_error"}
    assert ingress.harness.queue.sent == []
    captured = capsys.readouterr()
    assert KEY not in captured.out and KEY not in captured.err
    (delivered,) = _emf(captured.out, "WebhookDeliveries")
    assert delivered["ConnectorId"] == CONNECTOR
    assert delivered["Outcome"] == "failed"
    (logged,) = [r for r in caplog.records if r.getMessage() == "webhook request"]
    assert logged.levelname == "ERROR"
    assert logged.code == "secret_unreadable"
    assert logged.error_detail == "ClientError:AccessDeniedException"


def test_delivery_outcome_classes(ingress):
    outcome = ingress.module.delivery_outcome
    assert [outcome(s) for s in (202, 401, 413, 422, 429, 503, 500)] == [
        "accepted",
        "rejected",
        "rejected",
        "rejected",
        "rejected",
        "rejected",
        "failed",
    ]
