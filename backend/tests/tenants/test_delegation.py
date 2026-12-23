"""Per-capability delegation model + enforcement.

Two layers:
  * Pure-domain unit tests (``domain.delegation``) — posture defaults, author-time
    validation (never-delegatable, forced-only-for-toggles), and the enforcement
    decision. No AWS.
  * Route/gate tests — the real ``manage_tenants`` + ``manage_delegation`` routes
    over a moto repo, proving: a platform admin sets posture (AC #1) and is never
    gated; a tenant admin's change to a RESERVED capability is denied 403 (AC #2/#4);
    a DELEGATED capability is permitted for a tenant admin (AC #3). Control-
    reachability: flip the posture and the same call's outcome flips.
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
except ImportError:  # pragma: no cover
    HAS_MOTO = False

_src = str(Path(__file__).resolve().parents[2] / "src")
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
for _p in (_src, _tenants_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TENANTS_TABLE = "test-delegation-table"


# ---------------------------------------------------------------------------
# Pure-domain unit tests (no AWS)
# ---------------------------------------------------------------------------


class TestDelegationDomain:
    def test_defaults_match_fr17(self):
        from domain.delegation import DelegationPosture, default_posture

        # Delegated by default.
        for cap in ("branding", "features", "limits", "connectors"):
            assert default_posture(cap) is DelegationPosture.DELEGATED
        # Reserved by default.
        for cap in ("bucket_infrastructure", "capability_registry", "regions_satellites"):
            assert default_posture(cap) is DelegationPosture.RESERVED
        # Never delegatable → reserved default.
        for cap in ("tenant_lifecycle", "delegation_control"):
            assert default_posture(cap) is DelegationPosture.RESERVED
        # Unknown capability → fail-safe reserved (not silently tenant-changeable).
        assert default_posture("something_unknown") is DelegationPosture.RESERVED

    def test_never_delegatable_rejects_delegate_or_force(self):
        from domain.delegation import (
            DelegationPosture,
            InvalidDelegationPosture,
            validate_control,
        )

        for cap in ("tenant_lifecycle", "delegation_control"):
            with pytest.raises(InvalidDelegationPosture):
                validate_control(cap, DelegationPosture.DELEGATED)
            # 'reserved' is the only allowed posture for them.
            ctrl = validate_control(cap, DelegationPosture.RESERVED)
            assert ctrl.posture is DelegationPosture.RESERVED

    def test_forced_only_for_feature_toggles_and_needs_value(self):
        from domain.delegation import (
            DelegationPosture,
            InvalidDelegationPosture,
            validate_control,
        )

        # branding cannot be 'forced' (not a feature toggle).
        with pytest.raises(InvalidDelegationPosture):
            validate_control("branding", DelegationPosture.FORCED, forced_value=True)
        # features can be forced, but requires a value.
        with pytest.raises(InvalidDelegationPosture):
            validate_control("features", DelegationPosture.FORCED, forced_value=None)
        ctrl = validate_control("features", DelegationPosture.FORCED, forced_value=False)
        assert ctrl.posture is DelegationPosture.FORCED
        assert ctrl.forced_value is False

    def test_enforcement_decision(self):
        from domain.delegation import (
            DelegationControl,
            DelegationDenied,
            DelegationPosture,
            enforce_tenant_change,
        )

        # delegated → permitted (no raise).
        enforce_tenant_change(DelegationControl("branding", DelegationPosture.DELEGATED))
        # reserved → denied.
        with pytest.raises(DelegationDenied):
            enforce_tenant_change(DelegationControl("branding", DelegationPosture.RESERVED))
        # forced → denied.
        with pytest.raises(DelegationDenied):
            enforce_tenant_change(
                DelegationControl("features", DelegationPosture.FORCED, forced_value=True)
            )


# ---------------------------------------------------------------------------
# Route / gate tests (moto)
# ---------------------------------------------------------------------------

pytestmark_route = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


def _create_table():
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


def _seed_tenant(table, tenant_id="acme"):
    # Include the nested branding + settings maps the partial-merge updates
    # (`SET branding.appName = ...`) require to already exist on the item — this
    # is what create_tenant writes for a real tenant.
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}",
            "SK": "CONFIG",
            "entity_type": "TENANT",
            "tenant_id": tenant_id,
            "name": "Acme",
            "status": "active",
            "is_default": False,
            "branding": {"appName": "Acme", "logoUrl": "", "primaryColor": "#000000"},
            "settings": {"api_keys_enabled": False},
            "limits": {"maxUsers": 100, "maxStorageGb": 100, "maxAssets": 10000},
        }
    )


def _ctx(*, platform: bool):
    from shared_utilities.request_context import RequestContext

    perms = ["platform.*:*"] if platform else ["*:*"]
    return RequestContext(
        tenant_id="acme",
        user_id="u-plat" if platform else "u-tenant",
        correlation_id="c",
        request_id="r",
        is_admin=True,
        permissions=perms,
    )


def _event(method: str, path: str, body: dict | None = None) -> dict:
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
            "requestId": "r",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test",
        },
        "stageVariables": None,
    }


@pytest.fixture
def env(monkeypatch):
    if not HAS_MOTO:
        pytest.skip("moto not installed")
    monkeypatch.setenv("TENANTS_TABLE_NAME", TENANTS_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "tenants")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TenantsService")
    with mock_aws():
        table = _create_table()
        _seed_tenant(table)
        import routes.manage_delegation as md
        import routes.manage_tenants as mt
        from handler import app
        from infra.repository import TenantRepository

        repo = TenantRepository(TENANTS_TABLE)
        mt.repository = repo
        md.repository = repo
        with patch.object(mt, "publish_event", side_effect=lambda ev: None):
            yield app, table


def _resolve(app, event, *, platform: bool):
    import routes.manage_delegation as md
    import routes.manage_tenants as mt

    ctx = _ctx(platform=platform)
    # Patch the ambient resolver AND the route modules' bound get_current_context
    # references (imported at module load, so patching the source alone misses them).
    with (
        patch(
            "shared_utilities.request_context.get_request_context",
            return_value=ctx,
        ),
        patch.object(mt, "get_current_context", return_value=ctx),
        patch.object(md, "get_current_context", return_value=ctx),
    ):
        resp = app.resolve(event, {})
    body = resp.get("body", "")
    parsed = (json.loads(body) if isinstance(body, str) else body) if body else {}
    return {"statusCode": resp.get("statusCode", 200), "body": parsed}


@pytestmark_route
class TestDelegationRoutes:
    def test_platform_admin_sets_posture(self, env):
        app, table = env
        # Reserve branding for this tenant.
        r = _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/branding", {"posture": "reserved"}),
            platform=True,
        )
        assert r["statusCode"] == 200
        item = table.get_item(Key={"PK": "TENANT#acme", "SK": "DELEGATION#branding"}).get("Item")
        assert item is not None and item["posture"] == "reserved"

    def test_reserved_capability_denies_tenant_admin(self, env):
        app, table = env
        # Platform reserves branding...
        _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/branding", {"posture": "reserved"}),
            platform=True,
        )
        # ...tenant admin's branding change is denied at the gate (403).
        r = _resolve(
            app,
            _event("PATCH", "/tenants/acme/branding", {"appName": "Hijack"}),
            platform=False,
        )
        assert r["statusCode"] == 403
        assert r["body"]["error"]["code"] == "DELEGATION_DENIED"

    def test_delegated_capability_permits_tenant_admin(self, env):
        app, _table = env
        # branding is delegated by default → a tenant admin change is permitted.
        r = _resolve(
            app,
            _event("PATCH", "/tenants/acme/branding", {"appName": "Acme Cloud"}),
            platform=False,
        )
        assert r["statusCode"] == 200

    def test_platform_admin_is_never_gated(self, env):
        app, _table = env
        # Even after reserving branding, a PLATFORM admin can still change it.
        _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/branding", {"posture": "reserved"}),
            platform=True,
        )
        r = _resolve(
            app,
            _event("PATCH", "/tenants/acme/branding", {"appName": "Platform Set"}),
            platform=True,
        )
        assert r["statusCode"] == 200

    def test_control_reachability_flip_restores_access(self, env):
        """Reserve → denied; delegate back → permitted (proves the gate reads posture)."""
        app, _table = env
        _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/features", {"posture": "reserved"}),
            platform=True,
        )
        denied = _resolve(
            app,
            _event("PATCH", "/tenants/acme/settings", {"apiKeysEnabled": True}),
            platform=False,
        )
        assert denied["statusCode"] == 403

        _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/features", {"posture": "delegated"}),
            platform=True,
        )
        allowed = _resolve(
            app,
            _event("PATCH", "/tenants/acme/settings", {"apiKeysEnabled": True}),
            platform=False,
        )
        assert allowed["statusCode"] == 200

    def test_the_old_member_name_is_a_400_on_the_settings_route(self, env):
        app, _table = env
        old_name = _resolve(
            app,
            _event("PATCH", "/tenants/acme/settings", {"apiKeys": True}),
            platform=True,
        )
        assert old_name["statusCode"] == 400
        new_name = _resolve(
            app,
            _event("PATCH", "/tenants/acme/settings", {"apiKeysEnabled": True}),
            platform=True,
        )
        assert new_name["statusCode"] == 200
        assert new_name["body"]["data"]["settings"]["apiKeysEnabled"] is True

    def test_the_old_features_route_no_longer_exists(self, env):
        app, _table = env
        old_route = _resolve(
            app,
            _event("PATCH", "/tenants/acme/features", {"apiKeysEnabled": True}),
            platform=True,
        )
        assert old_route["statusCode"] == 404

    def test_cascade_delete_erases_delegation_postures(self, env):
        """Cascade delete erases the delegation-related delegation records."""
        app, table = env
        # Platform reserves branding (creates a DELEGATION# record)...
        _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/branding", {"posture": "reserved"}),
            platform=True,
        )
        assert (
            table.get_item(Key={"PK": "TENANT#acme", "SK": "DELEGATION#branding"}).get("Item")
            is not None
        )
        # ...deactivate, then cascade-delete with triple confirmation.
        table.update_item(
            Key={"PK": "TENANT#acme", "SK": "CONFIG"},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "inactive"},
        )
        r = _resolve(
            app,
            _event(
                "DELETE",
                "/tenants/acme",
                {"confirm": True, "confirmTenantId": "acme", "confirmErasure": True},
            ),
            platform=True,
        )
        assert r["statusCode"] == 200
        # Both the CONFIG row and the delegation posture record are gone.
        assert table.get_item(Key={"PK": "TENANT#acme", "SK": "CONFIG"}).get("Item") is None
        assert (
            table.get_item(Key={"PK": "TENANT#acme", "SK": "DELEGATION#branding"}).get("Item")
            is None
        )

    def test_never_delegatable_posture_rejected_at_author_time(self, env):
        app, _table = env
        r = _resolve(
            app,
            _event("PUT", "/tenants/acme/delegation/tenant_lifecycle", {"posture": "delegated"}),
            platform=True,
        )
        assert r["statusCode"] == 400
        assert r["body"]["error"]["code"] == "VALIDATION_ERROR"
