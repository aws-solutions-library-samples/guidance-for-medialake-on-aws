"""Handler-level tenant lifecycle tests.

Drives the REAL chain end-to-end: the registered route handler in
``tenants.api.routes.manage_tenants`` → the domain state-machine validator
(``validate_tenant_status_transition``) + domain services → the real
``TenantRepository`` backed by moto DynamoDB. No repository or validator is
mocked; only ``publish_event`` is replaced with an in-memory capture so we can
assert the emitted ``media-lake.tenants`` events without a live EventBridge.

Covers:
  AC #1  create → status=active, is_default=false (single owner)
  AC #2  valid transitions persist; illegal transitions rejected 409
          (validate_tenant_status_transition on a LIVE path, incl. deleted→active)
  AC #4  default tenant deactivate/delete → CANNOT_DELETE_DEFAULT_TENANT
  AC #5  delete of active → TENANT_NOT_INACTIVE; delete w/o confirm →
          DELETE_CONFIRMATION_REQUIRED
  AC #6  each successful mutation publishes the expected event
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# The tenants route modules use bare-name imports (``from handler import app``)
# matching the Lambda runtime where the handler root IS backend/src/tenants/api.
_src = str(Path(__file__).resolve().parents[2] / "src")
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
for _p in (_src, _tenants_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TENANTS_TABLE = "test-tenants-table"


# ---------------------------------------------------------------------------
# DynamoDB + event capture helpers
# ---------------------------------------------------------------------------


def _create_tenants_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TENANTS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_tenant(table, tenant_id: str, *, status: str = "active", is_default: bool = False):
    """Insert a tenant record directly (snake_case storage shape)."""
    item = {
        "PK": f"TENANT#{tenant_id}",
        "SK": "CONFIG",
        "entity_type": "TENANT",
        "tenant_id": tenant_id,
        "name": f"Org {tenant_id}",
        "status": status,
        "is_default": is_default,
    }
    table.put_item(Item=item)


def _admin_context():
    """Build a real RequestContext for a platform admin caller."""
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id="platform",
        user_id="u-admin",
        correlation_id="test-correlation-id",
        request_id="test-request-id",
        is_admin=True,
        permissions=["platform.*:*"],
    )


def _make_event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture
def env(monkeypatch):
    """Wire the real manage_tenants routes to a moto-backed repository.

    Yields ``(app, table, captured_events)``.
    """
    monkeypatch.setenv("TENANTS_TABLE_NAME", TENANTS_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "tenants")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TenantsService")
    # No EVENT_BUS_NAME — we patch publish_event to capture anyway.

    with mock_aws():
        table = _create_tenants_table()

        import routes.manage_tenants as mt
        from handler import app
        from infra.repository import TenantRepository

        # Point the module-level repository at the moto table (it was built at
        # import time with an empty/other table name).
        mt.repository = TenantRepository(TENANTS_TABLE)

        captured: list = []
        with patch.object(
            mt, "publish_event", side_effect=lambda ev: captured.append(ev) or "evt-1"
        ):
            yield app, table, captured


def _resolve(app, event: dict) -> dict:
    # Both the route middleware (_build_meta) and publish_event resolve the
    # caller via shared_utilities.request_context.get_request_context — patch it
    # once to inject a real platform-admin RequestContext.
    with patch(
        "shared_utilities.request_context.get_request_context",
        return_value=_admin_context(),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


def _get_status(table, tenant_id: str) -> str | None:
    resp = table.get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"})
    item = resp.get("Item")
    return item.get("status") if item else None


# ==========================================================================
# AC #1 — create yields an active, non-default tenant (single owner)
# ==========================================================================


def _assert_answers_contract(event, schema_file: str) -> None:
    """The event as ``publish_event`` sends it validates against ``contracts/events``."""
    from dataclasses import asdict

    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    contracts = Path(__file__).resolve().parents[3] / "contracts" / "events"
    registry = Registry().with_resources(
        (doc["$id"], Resource(contents=doc, specification=DRAFT202012))
        for doc in (
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(contracts.glob("*.schema.json"))
        )
    )
    schema = json.loads((contracts / schema_file).read_text(encoding="utf-8"))
    detail = {k: v for k, v in asdict(event).items() if k not in {"source", "detail_type"}}
    published = {
        "source": event.source,
        "detail-type": event.detail_type,
        # The envelope publish_event stamps on every detail.
        "detail": {"event_id": "evt-test", **detail},
    }
    errors = [
        f"{list(e.path)}: {e.message}"
        for e in Draft202012Validator(schema, registry=registry).iter_errors(published)
    ]
    assert not errors, errors


class TestCreateTenant:
    def test_tenant_created_answers_its_contract(self, env):
        app, table, events = env
        _resolve(
            app,
            _make_event(
                "POST",
                "/tenants",
                {"name": "Acme", "firstAdmin": {"email": "admin@acme.example.com"}},
            ),
        )
        (event,) = events
        _assert_answers_contract(event, "tenant-created.schema.json")
        assert event.tenant_generation == 1

    def test_create_records_who_created_the_tenant(self, env):
        # Found by post-deploy validation: every new tenant answered createdBy: null.
        app, table, events = env
        # The route module bound ``get_current_context`` at import, so _resolve's
        # patch of the source function does not reach it; patch the bound name too.
        routes = next(m for name, m in sys.modules.items() if name.endswith("manage_tenants"))
        with patch.object(routes, "get_current_context", return_value=_admin_context()):
            result = _resolve(
                app,
                _make_event(
                    "POST",
                    "/tenants",
                    {"name": "Acme", "firstAdmin": {"email": "admin@acme.example.com"}},
                ),
            )
        assert result["statusCode"] == 201
        data = result["body"]["data"]
        assert data["createdBy"] == "u-admin"
        stored = table.get_item(Key={"PK": f"TENANT#{data['tenantId']}", "SK": "CONFIG"})["Item"]
        assert stored["created_by"] == "u-admin"

    def test_create_returns_provisioning_non_default_with_generated_id(self, env):
        # The tenant id is auto-generated server-side as a short prefixed UID
        # (``tnt_<hex>``); the caller supplies only the name (+ firstAdmin).
        app, table, events = env
        event = _make_event(
            "POST",
            "/tenants",
            {"name": "Acme Corp", "firstAdmin": {"email": "admin@acme.example.com"}},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 201
        data = result["body"]["data"]
        assert data["tenantId"].startswith("tnt_")
        assert data["status"] == "provisioning"
        assert data["isDefault"] is False

        # Persisted authoritatively by the tenants service repository.
        assert _get_status(table, data["tenantId"]) == "provisioning"

    def test_create_publishes_tenant_created_with_generated_id(self, env):
        app, table, events = env
        result = _resolve(
            app,
            _make_event(
                "POST",
                "/tenants",
                {"name": "Acme", "firstAdmin": {"email": "admin@acme.example.com"}},
            ),
        )
        generated_id = result["body"]["data"]["tenantId"]

        assert len(events) == 1
        assert events[0].detail_type == "TenantCreated"
        assert events[0].source == "media-lake.tenants"
        assert events[0].tenant_id == generated_id
        assert generated_id.startswith("tnt_")

    def test_create_generates_unique_ids(self, env):
        # Two creates with the same name yield distinct auto-generated ids
        # (no caller-supplied id, so no collision / no 409 path).
        app, table, events = env
        a = _resolve(
            app,
            _make_event("POST", "/tenants", {"name": "Acme", "firstAdmin": {"email": "a@x.com"}}),
        )
        b = _resolve(
            app,
            _make_event("POST", "/tenants", {"name": "Acme", "firstAdmin": {"email": "b@x.com"}}),
        )
        assert a["body"]["data"]["tenantId"] != b["body"]["data"]["tenantId"]


# ==========================================================================
# AC #2 — valid transitions persist; illegal transitions rejected 409
# ==========================================================================


class TestValidTransitions:
    def test_deactivate_active_tenant_succeeds(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="active")

        result = _resolve(app, _make_event("POST", "/tenants/t1/deactivate"))

        assert result["statusCode"] == 200
        assert result["body"]["data"]["status"] == "inactive"
        assert _get_status(table, "t1") == "inactive"
        assert any(e.detail_type == "TenantDeactivated" for e in events)

    def test_reactivate_inactive_tenant_succeeds(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(app, _make_event("POST", "/tenants/t1/reactivate"))

        assert result["statusCode"] == 200
        assert result["body"]["data"]["status"] == "active"
        assert _get_status(table, "t1") == "active"
        assert any(e.detail_type == "TenantReactivated" for e in events)

    def test_suspend_active_tenant_succeeds(self, env):
        # Active → suspended is a distinct, reachable admin action.
        app, table, events = env
        _seed_tenant(table, "t1", status="active")

        result = _resolve(app, _make_event("POST", "/tenants/t1/suspend"))

        assert result["statusCode"] == 200
        assert result["body"]["data"]["status"] == "suspended"
        assert _get_status(table, "t1") == "suspended"
        assert any(e.detail_type == "TenantSuspended" for e in events)

    def test_reactivate_suspended_tenant_succeeds(self, env):
        # suspended → active is a valid edge; reactivate un-suspends.
        app, table, events = env
        _seed_tenant(table, "t1", status="suspended")

        result = _resolve(app, _make_event("POST", "/tenants/t1/reactivate"))

        assert result["statusCode"] == 200
        assert result["body"]["data"]["status"] == "active"
        assert _get_status(table, "t1") == "active"
        assert any(e.detail_type == "TenantReactivated" for e in events)


class TestIllegalTransitions:
    """The validator is exercised on a LIVE path (was previously uncalled)."""

    def test_reactivate_already_active_rejected_409(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="active")

        result = _resolve(app, _make_event("POST", "/tenants/t1/reactivate"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "INVALID_TENANT_STATE_TRANSITION"
        # No write happened, no event emitted.
        assert _get_status(table, "t1") == "active"
        assert events == []

    def test_deactivate_already_inactive_rejected_409(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(app, _make_event("POST", "/tenants/t1/deactivate"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "INVALID_TENANT_STATE_TRANSITION"
        assert _get_status(table, "t1") == "inactive"
        assert events == []

    def test_suspend_already_inactive_rejected_409(self, env):
        # Only an ACTIVE tenant can be suspended (inactive → suspended has no edge).
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(app, _make_event("POST", "/tenants/t1/suspend"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "INVALID_TENANT_STATE_TRANSITION"
        assert _get_status(table, "t1") == "inactive"
        assert events == []

    def test_suspend_default_tenant_rejected(self, env):
        # Always-a-tenant: the default tenant can never be suspended.
        app, table, events = env
        _seed_tenant(table, "default", status="active", is_default=True)

        result = _resolve(app, _make_event("POST", "/tenants/default/suspend"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "CANNOT_DELETE_DEFAULT_TENANT"
        assert _get_status(table, "default") == "active"
        assert events == []

    def test_reactivate_deleted_tenant_rejected_409(self, env):
        # deleted → active has NO valid edge in VALID_STATUS_TRANSITIONS.
        app, table, events = env
        _seed_tenant(table, "t1", status="deleted")

        result = _resolve(app, _make_event("POST", "/tenants/t1/reactivate"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "INVALID_TENANT_STATE_TRANSITION"
        assert _get_status(table, "t1") == "deleted"
        assert events == []

    def test_control_reachability_valid_edge_is_not_rejected(self, env):
        """Test-of-the-test: the SAME route accepts a genuinely valid edge, so
        the 409s above are the validator firing — not a blanket rejection."""
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(app, _make_event("POST", "/tenants/t1/reactivate"))

        assert result["statusCode"] == 200


# ==========================================================================
# AC #4 — default tenant can never be deactivated/deleted
# ==========================================================================


class TestDefaultTenantInvariant:
    def test_deactivate_default_rejected(self, env):
        app, table, events = env
        _seed_tenant(table, "default", status="active", is_default=True)

        result = _resolve(app, _make_event("POST", "/tenants/default/deactivate"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "CANNOT_DELETE_DEFAULT_TENANT"
        assert _get_status(table, "default") == "active"
        assert events == []

    def test_delete_default_rejected(self, env):
        app, table, events = env
        _seed_tenant(table, "default", status="inactive", is_default=True)

        result = _resolve(app, _make_event("DELETE", "/tenants/default", {"confirm": True}))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "CANNOT_DELETE_DEFAULT_TENANT"

    def test_reactivate_default_rejected(self, env):
        # The default tenant hits the is_default guard on reactivate BEFORE the
        # state-machine check (``reactivate_tenant`` in manage_tenants.py). Seed it inactive so that,
        # absent the guard, the edge would otherwise be valid — proving the
        # default carve-out, not the transition matrix, is what rejects it.
        app, table, events = env
        _seed_tenant(table, "default", status="inactive", is_default=True)

        result = _resolve(app, _make_event("POST", "/tenants/default/reactivate"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "CANNOT_DELETE_DEFAULT_TENANT"
        assert _get_status(table, "default") == "inactive"
        assert events == []


# ==========================================================================
# AC #5 — delete preconditions + spec-canonical codes
# ==========================================================================


class TestDeletePreconditions:
    def test_delete_active_tenant_returns_tenant_not_inactive(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="active")

        result = _resolve(app, _make_event("DELETE", "/tenants/t1", {"confirm": True}))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "TENANT_NOT_INACTIVE"

    def test_delete_suspended_tenant_returns_tenant_not_inactive(self, env):
        # The precondition is "status == inactive", not merely "not active" —
        # a suspended tenant must also be rejected before the confirm gate.
        app, table, events = env
        _seed_tenant(table, "t1", status="suspended")

        result = _resolve(app, _make_event("DELETE", "/tenants/t1", {"confirm": True}))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "TENANT_NOT_INACTIVE"
        assert _get_status(table, "t1") == "suspended"
        assert events == []

    def test_delete_without_confirm_returns_confirmation_required(self, env):
        # confirm:false with the other two present → the triple-confirm gate.
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(
            app,
            _make_event(
                "DELETE",
                "/tenants/t1",
                {"confirm": False, "confirmTenantId": "t1", "confirmErasure": True},
            ),
        )

        assert result["statusCode"] == 400
        assert result["body"]["error"]["code"] == "DELETE_CONFIRMATION_REQUIRED"

    def test_delete_inactive_triple_confirmed_succeeds(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(
            app,
            _make_event(
                "DELETE",
                "/tenants/t1",
                {"confirm": True, "confirmTenantId": "t1", "confirmErasure": True},
            ),
        )

        assert result["statusCode"] == 200
        assert _get_status(table, "t1") is None  # record removed
        # Both the legacy TenantDeleted AND the standardized
        # cross-domain erasure-contract event are published.
        assert any(e.detail_type == "TenantDeleted" for e in events)
        assert any(e.detail_type == "TenantDeletionRequested" for e in events)

    def test_tenant_deletion_requested_answers_its_contract(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")
        _resolve(
            app,
            _make_event(
                "DELETE",
                "/tenants/t1",
                {"confirm": True, "confirmTenantId": "t1", "confirmErasure": True},
            ),
        )
        (event,) = [e for e in events if e.detail_type == "TenantDeletionRequested"]
        _assert_answers_contract(event, "tenant-deletion-requested.schema.json")

    def test_delete_acknowledges_the_tenants_own_erasure(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")
        _resolve(
            app,
            _make_event(
                "DELETE",
                "/tenants/t1",
                {"confirm": True, "confirmTenantId": "t1", "confirmErasure": True},
            ),
        )
        (ack,) = [e for e in events if e.detail_type == "TenantDataErased"]
        assert ack.domain == "tenants" and ack.tenant_id == "t1"
        _assert_answers_contract(ack, "tenant-data-erased.schema.json")

    def test_delete_tenant_id_mismatch_rejected(self, env):
        # Triple confirmation: confirmTenantId must match the path tenant.
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(
            app,
            _make_event(
                "DELETE",
                "/tenants/t1",
                {"confirm": True, "confirmTenantId": "t2", "confirmErasure": True},
            ),
        )

        assert result["statusCode"] == 400
        assert result["body"]["error"]["code"] == "DELETE_CONFIRMATION_MISMATCH"
        assert _get_status(table, "t1") == "inactive"  # NOT deleted
        assert events == []


# ==========================================================================
# Erasure re-drive: re-publish TenantDeletionRequested for a deleted tenant
# ==========================================================================


class TestRedriveTenantErasure:
    def test_a_deleted_tenant_gets_its_deletion_request_again(self, env):
        app, table, events = env

        result = _resolve(app, _make_event("POST", "/tenants/tnt_e1d0a00396db46d5/erasure/redrive"))

        assert result["statusCode"] == 202
        (event,) = events
        assert event.detail_type == "TenantDeletionRequested"
        assert event.tenant_id == "tnt_e1d0a00396db46d5"
        _assert_answers_contract(event, "tenant-deletion-requested.schema.json")

    def test_a_tenant_that_still_exists_is_refused(self, env):
        app, table, events = env
        _seed_tenant(table, "t1", status="inactive")

        result = _resolve(app, _make_event("POST", "/tenants/t1/erasure/redrive"))

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "TENANT_NOT_DELETED"
        assert events == []

    def test_the_default_tenant_is_refused(self, env):
        app, table, events = env

        result = _resolve(app, _make_event("POST", "/tenants/default/erasure/redrive"))

        assert result["statusCode"] == 409
        assert events == []
