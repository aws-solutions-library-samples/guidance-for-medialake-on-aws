"""Tests for the API-key management API.

Exercises the domain service + DynamoDB repository + serializers against a moto
``api-keys`` table, plus the cross-component contract that a management-created
key is resolvable/deny-able by the authorizer's ``APIKeyStrategy``.

Why not drive the full ``APIGatewayRestResolver`` handler here: the management
Lambda uses bare imports (``from handler import app``, ``from models import
...``) that collide with the custom_authorizer's own bare ``models``/``handler``
in the shared ``tests/auth`` session. Testing the service/infra/serializer
layers directly (the pattern the permissions domain uses) covers every AC's
substance without that fragility. The route-capability gate
(``auth.apikeys:create`` etc.) is an authorizer concern, covered by the
route_permissions + authorizer enforcement tests.

Validates AC #1 (create: plaintext once + meta warning, hash-only persistence),
AC #3 (revoke rejects next request; rotate inherits scope with a grace window),
and tenant isolation.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# The auth conftest puts src/auth + src/auth/custom_authorizer on sys.path
# (custom_authorizer first, so bare ``models`` resolves to the authorizer's).
# Append src/auth/api LAST so its unique modules (domain, infra, serializers)
# resolve without shadowing the authorizer's bare ``models``.
_AUTH_API_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "api")
if _AUTH_API_ROOT not in sys.path:
    sys.path.append(_AUTH_API_ROOT)

from domain.models import ApiKeyStatus  # noqa: E402
from domain.services import DEFAULT_GRACE_HOURS, ApiKeyService, hash_secret  # noqa: E402
from infra.repositories import ApiKeyRepository  # noqa: E402
from serializers import serialize_api_key, serialize_created_api_key  # noqa: E402

from shared_utilities.exceptions import ForbiddenError, ValidationError  # noqa: E402

TABLE = "api-keys"
TENANT = "tenant-1"
OTHER_TENANT = "tenant-2"
USER = "user-admin"
# ~180 days out — comfortably inside the 1-year cap and always in the future.
FUTURE = (datetime.now(UTC) + timedelta(days=180)).isoformat().replace("+00:00", "Z")


def _api_key_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"ApiKey {key}"}


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "HashIndex",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "TenantIndex",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _raw_item(tenant_id: str, key_id: str) -> dict:
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.Table(TABLE)
    resp = table.get_item(Key={"PK": f"TENANT#{tenant_id}#APIKEY#{key_id}", "SK": "METADATA"})
    return resp["Item"]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with mock_aws():
        _create_table()
        yield


def _service(
    events: list | None = None,
    *,
    actor_permissions: list[str] | None = None,
) -> ApiKeyService:
    """Build a service with explicit actor authority and a captured publisher."""
    publish = (lambda e: events.append(e)) if events is not None else (lambda e: None)
    if actor_permissions is None:
        actor_permissions = ["*:*", "platform.*:*"]
    return ApiKeyService(
        repository=ApiKeyRepository(TABLE),
        publish=publish,
        is_prod=False,
        actor_permissions=actor_permissions,
    )


# ---------------------------------------------------------------------------
# Create — one-time secret, hash-only persistence
# ---------------------------------------------------------------------------


class TestCreate:
    def test_returns_plaintext_once_and_persists_only_hash(self, env):
        events: list = []
        svc = _service(events)
        record, plaintext = svc.create_key(
            tenant_id=TENANT,
            name="ci-bot",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )

        # The caller receives the plaintext, which starts with a dev prefix.
        assert plaintext.startswith("ml_test_")

        item = _raw_item(TENANT, record.key_id)
        # Only the hash is persisted — never the plaintext.
        # HMAC-SHA256, not a bare digest: a bare digest of a known-format secret
        # is precomputable if the table leaks. hash_secret is the one hasher, so
        # asserting through it also pins issuance and the authorizer together.
        assert item["key_hash"] == hash_secret(plaintext)
        assert plaintext not in item.values()
        assert "key_hash" in item and item.get("plaintext") is None
        # GSI1PK matches exactly what the authorizer will query.
        assert item["GSI1PK"] == f"HASH#{hash_secret(plaintext)}"
        assert item["GSI1SK"] == "APIKEY"
        # Tenant-list GSI is populated.
        assert item["GSI2PK"] == f"TENANT#{TENANT}#APIKEYS"

        # An ApiKeyCreated event fired; it carries no secret/hash.
        assert len(events) == 1
        detail = events[0].__dict__
        assert events[0].source == "media-lake.auth"
        assert events[0].detail_type == "ApiKeyCreated"
        assert plaintext not in detail.values()
        assert record.key_hash not in detail.values()

    def test_created_serializer_includes_secret_but_metadata_serializer_does_not(self, env):
        svc = _service()
        record, plaintext = svc.create_key(
            tenant_id=TENANT,
            name="ci-bot",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        created = serialize_created_api_key(record, plaintext)
        assert created["apiKey"] == plaintext

        meta_only = serialize_api_key(record)
        # Metadata view never leaks the secret, the hash, or structural keys.
        assert "apiKey" not in meta_only
        assert "keyHash" not in meta_only
        assert "key_hash" not in meta_only
        assert "tenantId" not in meta_only
        assert not any(k in meta_only for k in ("PK", "SK", "GSI1PK", "GSI2PK", "entityType"))

    def test_rejects_empty_actions(self, env):
        from shared_utilities.exceptions import ValidationError

        svc = _service()
        with pytest.raises(ValidationError):
            svc.create_key(
                tenant_id=TENANT,
                name="ci-bot",
                expires_at=FUTURE,
                allowed_actions=[],
                user_id=USER,
            )

    def test_rejects_past_expiry(self, env):
        from shared_utilities.exceptions import ValidationError

        svc = _service()
        with pytest.raises(ValidationError):
            svc.create_key(
                tenant_id=TENANT,
                name="ci-bot",
                expires_at="2000-01-01T00:00:00Z",
                allowed_actions=["assets:read"],
                user_id=USER,
            )

    def test_rejects_expiry_beyond_one_year(self, env):
        from shared_utilities.exceptions import ValidationError

        svc = _service()
        with pytest.raises(ValidationError):
            svc.create_key(
                tenant_id=TENANT,
                name="ci-bot",
                expires_at="2100-01-01T00:00:00Z",
                allowed_actions=["assets:read"],
                user_id=USER,
            )


# ---------------------------------------------------------------------------
# Delegation ceiling — a credential can never exceed its creator
# ---------------------------------------------------------------------------


class TestDelegationCeiling:
    def test_creator_can_delegate_a_capability_they_hold_via_wildcard(self, env):
        svc = _service(actor_permissions=["assets:*"])
        record, _ = svc.create_key(
            tenant_id=TENANT,
            name="asset-reader",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        assert record.allowed_actions == ["assets:read"]

    def test_creator_cannot_delegate_a_capability_they_do_not_hold(self):
        svc = _service(actor_permissions=["assets:read"])
        with pytest.raises(ForbiddenError, match="assets:create"):
            svc.create_key(
                tenant_id=TENANT,
                name="asset-writer",
                expires_at=FUTURE,
                allowed_actions=["assets:create"],
                user_id=USER,
            )

    def test_missing_actor_context_fails_closed(self):
        svc = _service(actor_permissions=[])
        with pytest.raises(ForbiddenError, match="assets:read"):
            svc.create_key(
                tenant_id=TENANT,
                name="asset-reader",
                expires_at=FUTURE,
                allowed_actions=["assets:read"],
                user_id=USER,
            )

    def test_tenant_wildcard_cannot_delegate_platform_authority(self):
        svc = _service(actor_permissions=["*:*"])
        with pytest.raises(ForbiddenError, match="platform.tenants:manage"):
            svc.create_key(
                tenant_id=TENANT,
                name="platform-key",
                expires_at=FUTURE,
                allowed_actions=["platform.tenants:manage"],
                user_id=USER,
            )

    def test_bare_wildcard_is_not_a_valid_capability(self):
        svc = _service(actor_permissions=["*:*"])
        with pytest.raises(ValidationError, match="resource:action"):
            svc.create_key(
                tenant_id=TENANT,
                name="wildcard-key",
                expires_at=FUTURE,
                allowed_actions=["*"],
                user_id=USER,
            )


# ---------------------------------------------------------------------------
# List / Get — metadata only, tenant-scoped
# ---------------------------------------------------------------------------


class TestRateLimitBounds:
    """The issued rateLimit is bounded.

    It was stored unvalidated, so a key could name any ceiling — including one far
    above what the authorizer's counter can enforce, which made the field read as a
    control while granting none.
    """

    def _create(self, svc, rate_limit):
        return svc.create_key(
            tenant_id=TENANT,
            name="ci-bot",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
            rate_limit=rate_limit,
        )

    def test_omitting_it_uses_the_default(self, env):
        record, _ = self._create(_service(), None)
        assert record.rate_limit == {"requestsPerMinute": 100}

    def test_a_value_inside_the_bounds_is_kept(self, env):
        record, _ = self._create(_service(), {"requestsPerMinute": 5_000})
        assert record.rate_limit == {"requestsPerMinute": 5_000}

    def test_above_the_ceiling_is_rejected(self):
        """The ceiling is where the counter stops being able to enforce."""
        with pytest.raises(ValidationError) as exc:
            self._create(_service(), {"requestsPerMinute": 10_000_000})
        assert "requestsPerMinute" in str(exc.value)

    def test_zero_is_rejected_rather_than_meaning_unlimited(self):
        """The limiter treats a non-positive limit as unlimited.

        So 0 would read as "no requests allowed" while meaning the exact opposite —
        refuse it at issuance instead.
        """
        with pytest.raises(ValidationError) as exc:
            self._create(_service(), {"requestsPerMinute": 0})
        assert "requestsPerMinute" in str(exc.value)

    def test_negative_is_rejected(self):
        with pytest.raises(ValidationError):
            self._create(_service(), {"requestsPerMinute": -1})

    def test_a_non_integer_is_rejected(self):
        with pytest.raises(ValidationError):
            self._create(_service(), {"requestsPerMinute": "lots"})

    def test_a_bool_is_not_accepted_as_an_int(self):
        """``True`` is an int in Python and would slip through a naive check."""
        with pytest.raises(ValidationError):
            self._create(_service(), {"requestsPerMinute": True})

    def test_a_dict_without_the_key_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            self._create(_service(), {"burstLimit": 10})
        assert "requestsPerMinute" in str(exc.value)


class TestListAndGet:
    def test_list_returns_tenant_keys_only(self, env):
        svc = _service()
        svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        svc.create_key(
            tenant_id=TENANT,
            name="key-b",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        svc.create_key(
            tenant_id=OTHER_TENANT,
            name="key-other",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )

        items, _ = svc.list_keys(TENANT)
        assert {k.name for k in items} == {"key-a", "key-b"}
        # Other tenant's key is not visible.
        assert all(k.tenant_id == TENANT for k in items)

    def test_get_is_tenant_scoped(self, env):
        from shared_utilities.exceptions import NotFoundError

        svc = _service()
        record, _ = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        # Same key id, wrong tenant → not found (no cross-tenant read).
        with pytest.raises(NotFoundError):
            svc.get_key(OTHER_TENANT, record.key_id)
        assert svc.get_key(TENANT, record.key_id).key_id == record.key_id


# ---------------------------------------------------------------------------
# Revoke — permanent, rejected on next request
# ---------------------------------------------------------------------------


class TestRevoke:
    def test_revoke_sets_status_and_emits_event(self, env):
        events: list = []
        svc = _service(events)
        record, _ = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        events.clear()

        svc.revoke_key(TENANT, record.key_id)

        assert svc.get_key(TENANT, record.key_id).status == ApiKeyStatus.REVOKED
        assert len(events) == 1
        assert events[0].detail_type == "ApiKeyRevoked"

    def test_revoke_cross_tenant_denied(self, env):
        from shared_utilities.exceptions import NotFoundError

        svc = _service()
        record, _ = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        with pytest.raises(NotFoundError):
            svc.revoke_key(OTHER_TENANT, record.key_id)


# ---------------------------------------------------------------------------
# Rotate — new secret inherits scope; both valid during grace
# ---------------------------------------------------------------------------


class TestRotate:
    def test_rotate_issues_new_key_inheriting_scope(self, env):
        events: list = []
        svc = _service(events)
        old, old_plain = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read", "assets:list"],
            user_id=USER,
        )
        events.clear()

        new, new_plain = svc.rotate_key(TENANT, old.key_id, user_id=USER)

        assert new.key_id != old.key_id
        assert new_plain != old_plain
        # New key inherits the old key's tenant + capability scope.
        assert new.tenant_id == TENANT
        assert new.allowed_actions == ["assets:read", "assets:list"]
        assert new.status == ApiKeyStatus.ACTIVE
        # Old key is still active during the grace window, stamped with successor.
        old_after = svc.get_key(TENANT, old.key_id)
        assert old_after.status == ApiKeyStatus.ACTIVE
        assert old_after.rotated_to == new.key_id
        assert old_after.grace_expires_at is not None
        # New key is independently retrievable.
        assert svc.get_key(TENANT, new.key_id).key_id == new.key_id
        # Event carries no secret.
        assert len(events) == 1
        assert events[0].detail_type == "ApiKeyRotated"
        assert new_plain not in events[0].__dict__.values()

    def test_rotation_cannot_return_inherited_scope_the_actor_lacks(self, env):
        creator = _service(actor_permissions=["assets:read"])
        old, _ = creator.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )

        rotator = _service(actor_permissions=["auth.apikeys:update"])
        with pytest.raises(ForbiddenError, match="assets:read"):
            rotator.rotate_key(TENANT, old.key_id, user_id=USER)

        # A denied rotation creates no successor and does not stamp the old key.
        old_after = creator.get_key(TENANT, old.key_id)
        assert old_after.rotated_to is None
        keys, _ = creator.list_keys(TENANT)
        assert [key.key_id for key in keys] == [old.key_id]

    def test_rotate_rejects_invalid_grace(self, env):
        from shared_utilities.exceptions import ValidationError

        svc = _service()
        old, _ = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        with pytest.raises(ValidationError):
            svc.rotate_key(TENANT, old.key_id, user_id=USER, grace_hours=9999)

    def test_default_grace_is_24h(self):
        assert DEFAULT_GRACE_HOURS == 24

    def test_cannot_rotate_revoked_key(self, env):
        """Revoke is permanent: a revoked key cannot be rotated back into service."""
        from shared_utilities.exceptions import ValidationError

        svc = _service()
        old, _ = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        svc.revoke_key(TENANT, old.key_id)
        with pytest.raises(ValidationError):
            svc.rotate_key(TENANT, old.key_id, user_id=USER)


# ---------------------------------------------------------------------------
# Cross-component — authorizer resolves / denies a management-created key
# ---------------------------------------------------------------------------


class TestAuthorizerIntegration:
    @pytest.fixture(autouse=True)
    def config_table(self, env, monkeypatch):
        """The tenants/config table the authorizer reads ``api_keys_enabled`` from.

        No rows: every tenant setting reads as its default (on). The reader is built over
        moto's DynamoDB, so the strategy exercises the real read path.
        """
        import tenant_setting_gates
        from tenant_settings import TenantSettingsReader

        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.create_table(
            TableName="config",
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
        monkeypatch.setattr(
            tenant_setting_gates, "_reader", TenantSettingsReader(dynamodb, "config")
        )
        return table

    def test_a_created_key_stops_authenticating_when_the_tenant_turns_api_keys_off(
        self, env, monkeypatch, config_table
    ):
        """End to end: management creates a key, the authorizer reads the tenant row."""
        from strategies.api_key_strategy import APIKeyStrategy

        from models import InvalidAPIKeyError

        svc = _service()
        record, plaintext = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
        strategy = APIKeyStrategy()
        strategy.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        config_table.put_item(
            Item={
                "PK": f"TENANT#{TENANT}",
                "SK": "CONFIG",
                "settings": {"api_keys_enabled": False},
            }
        )

        with pytest.raises(InvalidAPIKeyError, match="turned off"):
            asyncio.run(strategy.authenticate(_api_key_headers(plaintext)))
        assert record.key_id  # the key itself is untouched: only the tenant setting refuses it

    def test_created_key_authenticates_then_denied_after_revoke(self, env, monkeypatch):
        """A management-created key is resolvable by the authorizer via HashIndex;
        after revoke it is rejected on the next authenticated request (AC #2/#3)."""
        from strategies.api_key_strategy import APIKeyStrategy

        from models import InvalidAPIKeyError, PrincipalType

        svc = _service()
        record, plaintext = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )

        # The authorizer uses a real boto3 resource against the moto table.
        monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
        strategy = APIKeyStrategy()
        strategy.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        principal = asyncio.run(strategy.authenticate(_api_key_headers(plaintext)))
        assert principal.principal_type == PrincipalType.API_KEY
        assert principal.principal_id == record.key_id
        assert principal.tenant_id == TENANT
        assert principal.permissions == ["assets:read"]

        # Revoke → the same presented key is now rejected.
        svc.revoke_key(TENANT, record.key_id)
        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(strategy.authenticate(_api_key_headers(plaintext)))

    def test_ip_restricted_key_denies_when_source_ip_is_missing(self, env, monkeypatch):
        """Missing request identity cannot turn an IP allowlist into allow-all."""
        from strategies.api_key_strategy import APIKeyStrategy

        from models import InvalidAPIKeyError

        svc = _service()
        _record, plaintext = svc.create_key(
            tenant_id=TENANT,
            name="ip-restricted",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            allowed_ips=["10.0.0.0/8"],
            user_id=USER,
        )

        monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
        strategy = APIKeyStrategy()
        strategy.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        with pytest.raises(InvalidAPIKeyError, match="Source IP unavailable"):
            asyncio.run(strategy.authenticate(_api_key_headers(plaintext)))

    def test_rotate_keeps_both_keys_authenticating_during_grace(self, env, monkeypatch):
        """After rotation, BOTH the old and new secrets authenticate through the
        authorizer during the grace window (AC #3: 'keeps both valid during
        grace'), each resolving to its own key id but the same tenant + scope."""
        from strategies.api_key_strategy import APIKeyStrategy

        from models import PrincipalType

        svc = _service()
        old, old_plain = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        new, new_plain = svc.rotate_key(TENANT, old.key_id, user_id=USER)

        monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
        strategy = APIKeyStrategy()
        strategy.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        # Old key still authenticates during grace (not yet auto-revoked).
        old_principal = asyncio.run(strategy.authenticate(_api_key_headers(old_plain)))
        assert old_principal.principal_type == PrincipalType.API_KEY
        assert old_principal.principal_id == old.key_id
        assert old_principal.tenant_id == TENANT

        # New key authenticates and inherits the scope.
        new_principal = asyncio.run(strategy.authenticate(_api_key_headers(new_plain)))
        assert new_principal.principal_id == new.key_id
        assert new_principal.tenant_id == TENANT
        assert new_principal.permissions == old_principal.permissions

    def test_old_key_denied_after_grace_elapses(self, env, monkeypatch):
        """Once the grace window has passed, the OLD (rotated) secret is denied
        by the authorizer even though its stored status is still 'active' — this
        is what makes rotation 'auto-revoke the old key after grace' (AC #3)."""
        from strategies.api_key_strategy import APIKeyStrategy

        from models import InvalidAPIKeyError

        svc = _service()
        old, old_plain = svc.create_key(
            tenant_id=TENANT,
            name="key-a",
            expires_at=FUTURE,
            allowed_actions=["assets:read"],
            user_id=USER,
        )
        # Rotate with a zero-hour grace so the old key's window is already past.
        new, new_plain = svc.rotate_key(TENANT, old.key_id, user_id=USER, grace_hours=0)

        monkeypatch.setenv("API_KEYS_TABLE_NAME", TABLE)
        strategy = APIKeyStrategy()
        strategy.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        # Old secret is now denied (grace elapsed), new secret still works.
        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(strategy.authenticate(_api_key_headers(old_plain)))
        new_principal = asyncio.run(strategy.authenticate(_api_key_headers(new_plain)))
        assert new_principal.principal_id == new.key_id
