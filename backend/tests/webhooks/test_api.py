"""Route-level tests for the webhooks management API (real resolver, moto adapters)."""

from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

TENANT = "tenant-a"

ALL = {
    "webhooks:list",
    "webhooks:create",
    "webhooks:read",
    "webhooks:update",
    "webhooks:delete",
    "webhooks.settings:read",
    "webhooks.settings:update",
}

_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="req",
    function_name="webhooks-api",
    memory_limit_in_mb=256,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:webhooks-api",
    get_remaining_time_in_millis=lambda: 30000,
)


@pytest.fixture
def api(moto_env, monkeypatch):
    monkeypatch.setenv("WEBHOOKS_BASE_URL", "https://hooks.appexample.com")
    from webhooks.api import handler as module
    from webhooks.api import routes

    monkeypatch.setattr(module, "_service", None)
    granted = set(ALL)
    principal = {"service": False}

    def ctx():
        return SimpleNamespace(
            tenant_id=TENANT,
            user_id="u-1",
            has_permission=lambda p: p in granted,
            is_service=principal["service"],
        )

    monkeypatch.setattr(routes, "get_current_context", ctx)
    return SimpleNamespace(app=module.app, granted=granted, principal=principal)


def _call(app, method, path, body=None, query=None):
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "requestId": "r",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }
    response = app.resolve(event, _LAMBDA_CTX)
    payload = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], payload.get("data", payload)


CREATE = {
    "kind": "trigger",
    "target": {"pipelineId": "pipe-abc", "triggerInstanceId": "n_hook"},
    "auth": {"mode": "all", "verifiers": [{"type": "jira", "config": {"secretRef": "signing"}}]},
    "secrets": [{"ref": "signing", "generate": "hmac"}],
    "mapping": {"params": {"issue_key": "issue.key"}},
}


def test_create_get_list_and_mapping_keys_are_not_case_converted(api):
    status, created = _call(api.app, "POST", "/webhooks", CREATE)
    assert status == 201, created
    endpoint_id = created["endpointId"]
    assert created["url"] == f"https://hooks.appexample.com/hooks/{endpoint_id}"
    assert created["revealedSecrets"]["signing"]
    assert created["mapping"]["params"] == {"issue_key": "issue.key"}
    assert created["target"] == {"pipelineId": "pipe-abc", "triggerInstanceId": "n_hook"}

    status, fetched = _call(api.app, "GET", f"/webhooks/{endpoint_id}")
    assert status == 200
    assert "revealedSecrets" not in fetched
    assert "secretArn" not in json.dumps(fetched)

    status, listed = _call(
        api.app, "GET", "/webhooks", query={"pipelineId": "pipe-abc", "triggerInstanceId": "n_hook"}
    )
    assert [e["endpointId"] for e in listed["items"]] == [endpoint_id]


def test_permissions_are_enforced_server_side(api):
    api.granted.clear()
    assert _call(api.app, "POST", "/webhooks", CREATE)[0] == 403
    assert _call(api.app, "GET", "/webhooks")[0] == 403
    assert _call(api.app, "GET", "/webhooks/settings")[0] == 403


def test_validation_errors_are_400_or_422(api):
    assert _call(api.app, "POST", "/webhooks", {"kind": "trigger"})[0] == 400
    bad_policy = {**CREATE, "auth": {"verifiers": [{"type": "hmac", "config": {"secretRef": "x"}}]}}
    status, body = _call(api.app, "POST", "/webhooks", bad_policy)
    assert status == 422, body


def test_test_console_and_patch_and_delete(api):
    _, created = _call(api.app, "POST", "/webhooks", CREATE)
    endpoint_id = created["endpointId"]
    secret = created["revealedSecrets"]["signing"]
    sample = '{"issue":{"key":"MED-1"}}'
    sig = "sha256=" + hmac.new(secret.encode(), sample.encode(), hashlib.sha256).hexdigest()

    status, result = _call(
        api.app,
        "POST",
        f"/webhooks/{endpoint_id}/test",
        {"headers": {"X-Hub-Signature": sig, "Content-Type": "application/json"}, "body": sample},
    )
    assert status == 200, result
    assert result["auth"]["ok"] is True
    assert result["mapping"]["fields"] == {"issue_key": "MED-1"}

    status, patched = _call(api.app, "PATCH", f"/webhooks/{endpoint_id}", {"status": "disabled"})
    assert status == 200 and patched["status"] == "disabled"

    assert _call(api.app, "DELETE", f"/webhooks/{endpoint_id}")[0] == 200
    assert _call(api.app, "GET", f"/webhooks/{endpoint_id}")[0] == 404


def test_rotate_returns_new_value_once(api):
    _, created = _call(api.app, "POST", "/webhooks", CREATE)
    status, rotated = _call(
        api.app,
        "POST",
        f"/webhooks/{created['endpointId']}/rotate",
        {"ref": "signing", "graceSeconds": 900},
    )
    assert status == 200, rotated
    assert rotated["revealedSecrets"]["signing"] != created["revealedSecrets"]["signing"]
    assert rotated["secrets"][0]["rotating"] is True


def test_settings_round_trip(api):
    status, saved = _call(
        api.app, "PUT", "/webhooks/settings", {"requireSignature": True, "maxEndpoints": 10}
    )
    assert status == 200, saved
    assert saved["requireSignature"] is True
    assert _call(api.app, "GET", "/webhooks/settings")[1]["maxEndpoints"] == 10
    status, _ = _call(api.app, "PUT", "/webhooks/settings", {"allowUrlSecretAuth": True})
    assert status == 422


def test_deliveries_listing_hides_body_location(api):
    _, created = _call(api.app, "POST", "/webhooks", CREATE)
    status, page = _call(api.app, "GET", f"/webhooks/{created['endpointId']}/deliveries")
    assert status == 200
    assert page == {"items": [], "nextCursor": None}


def test_callback_route_needs_its_own_capability(api):
    body = {"eventSource": "media-lake.nodes", "jobId": "exec-1", "expiresInSeconds": 300}
    api.principal["service"] = True
    assert _call(api.app, "POST", "/webhooks/callbacks", body)[0] == 403  # ALL lacks it
    api.granted.add("webhooks.callbacks:create")
    status, data = _call(api.app, "POST", "/webhooks/callbacks", body)
    assert status == 201, data
    assert data["url"].startswith("https://hooks.appexample.com/hooks/whk_")
    assert data["expiresAt"] > 0


def test_a_human_cannot_mint_a_callback_even_with_the_permission(api):
    """A tenant admin's *:* grants the permission by wildcard; only services may mint."""
    body = {"eventSource": "media-lake.models", "jobId": "job-1", "expiresInSeconds": 300}
    api.granted.add("webhooks.callbacks:create")
    api.principal["service"] = False
    assert _call(api.app, "POST", "/webhooks/callbacks", body)[0] == 403


def test_a_cursor_from_another_endpoint_is_a_400_not_a_500(api):
    import base64

    _, created = _call(api.app, "POST", "/webhooks", CREATE)
    foreign = base64.urlsafe_b64encode(
        json.dumps(
            {"PK": "TENANT#other", "SK": "X", "GSI2PK": "TENANT#other#WHK#whk_x", "GSI2SK": "1"}
        ).encode()
    ).decode()
    status, _ = _call(
        api.app, "GET", f"/webhooks/{created['endpointId']}/deliveries", query={"cursor": foreign}
    )
    assert status == 400
    status, _ = _call(
        api.app, "GET", f"/webhooks/{created['endpointId']}/deliveries", query={"cursor": "%%%"}
    )
    assert status == 400
