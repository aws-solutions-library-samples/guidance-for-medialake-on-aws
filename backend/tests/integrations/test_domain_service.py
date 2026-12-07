"""Unit tests for Integration Service domain service.

Tests cover:
- Create flow: happy path, name conflict, limit exceeded, SM failure
- Update flow: happy path with version increment, credential update triggers SM update
- Delete flow: soft-delete, SM deletion, event publishing
- Rotation flow: happy path, concurrent rotation, lock release on failure
- Test connection: success and failure paths
- Resolve/credentials: cache hit, cache miss, inactive rejection, audit
- Cache: TTL expiry, invalidation

"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from integrations.domain.models import (
    AuditAction,
    AuthMethod,
    CreateIntegrationRequest,
    HealthStatusLevel,
    IntegrationStatus,
    IntegrationType,
    ResolvedCredential,
    RotationConfig,
    UpdateIntegrationRequest,
    schedule_rotation,
)
from integrations.domain.services import (
    IntegrationNameConflictError,
    IntegrationNotActiveError,
    IntegrationNotFoundError,
    IntegrationService,
    LimitExceededError,
    RotationInProgressError,
    _credential_cache,
    compute_health_status,
    invalidate_credential_cache,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ID_COUNTER = 0


def _fake_new_id() -> str:
    global _ID_COUNTER
    _ID_COUNTER += 1
    return f"id-{_ID_COUNTER:04d}"


@dataclass
class FakeContext:
    tenant_id: str = "t-001"
    user_id: str = "user-001"


def _make_service(
    repo: Any = None,
    secrets: Any = None,
    publisher: Any = None,
) -> IntegrationService:
    return IntegrationService(
        repository=repo or MagicMock(),
        secrets_gateway=secrets or MagicMock(),
        event_publisher=publisher or MagicMock(),
        id_generator=_fake_new_id,
    )


def _valid_create_request() -> CreateIntegrationRequest:
    return CreateIntegrationRequest(
        name="my-integration",
        display_name="My Integration",
        description="Test integration",
        type=IntegrationType.INFERENCE_PROVIDER,
        provider="openai",
        auth_method=AuthMethod.API_KEY,
        credentials={"apiKey": "sk-test-key-12345678"},
        tags=["ai", "test"],
    )


def _active_record(integration_id: str = "int-001") -> dict:
    return {
        "tenant_id": "t-001",
        "integration_id": integration_id,
        "name": "my-integration",
        "display_name": "My Integration",
        "type": "inference_provider",
        "auth_method": "api_key",
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123:secret:test",
        "secret_version": "v1",
        "status": "active",
        "version": 1,
        "provider": "openai",
        "rotation_config": None,
    }


@pytest.fixture(autouse=True)
def _reset_state():
    """Reset module-level state between tests."""
    global _ID_COUNTER
    _ID_COUNTER = 0
    _credential_cache.clear()
    yield
    _credential_cache.clear()


# ===========================================================================
# Create Integration
# ===========================================================================


class TestCreateIntegration:
    def test_happy_path(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None

        secrets = MagicMock()
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:new"

        publisher = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets, publisher=publisher)

        result = svc.create_integration(FakeContext(), _valid_create_request())

        assert result.integration_id == "id-0001"
        assert result.name == "my-integration"
        assert result.version == 1
        assert result.status == IntegrationStatus.ACTIVE
        assert result.health.status == HealthStatusLevel.UNKNOWN
        assert result.secret_arn == "arn:aws:secretsmanager:us-east-1:123:secret:new"

        repo.create.assert_called_once()
        secrets.create_secret.assert_called_once()
        publisher.publish.assert_called_once()
        assert repo.create_audit_record.call_count == 1

    def test_the_secret_is_tagged_with_the_integrations_type_and_provider(self) -> None:
        """A grant that cannot name ids is narrowed by these tags (live-source)."""
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None
        secrets = MagicMock()
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:new"

        _make_service(repo=repo, secrets=secrets).create_integration(
            FakeContext(), _valid_create_request()
        )

        kwargs = secrets.create_secret.call_args.kwargs
        assert kwargs["integration_type"] == "inference_provider"
        assert kwargs["integration_provider"] == "openai"

    def test_name_conflict_raises(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = {"name": "my-integration"}

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNameConflictError):
            svc.create_integration(FakeContext(), _valid_create_request())

    def test_limit_exceeded_raises(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 500

        svc = _make_service(repo=repo)

        with pytest.raises(LimitExceededError):
            svc.create_integration(FakeContext(), _valid_create_request())

    def test_invalid_credentials_schema_raises(self) -> None:
        svc = _make_service()
        request = CreateIntegrationRequest(
            name="bad-creds",
            type=IntegrationType.INFERENCE_PROVIDER,
            auth_method=AuthMethod.BASIC_AUTH,
            credentials={"apiKey": "wrong-field"},  # basic_auth needs username+password
        )

        from integrations.domain.validation import InvalidCredentialsSchemaError

        with pytest.raises(InvalidCredentialsSchemaError):
            svc.create_integration(FakeContext(), request)


# ===========================================================================
# Update Integration
# ===========================================================================


class TestUpdateIntegration:
    def test_happy_path_metadata_only(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.return_value = {**_active_record(), "display_name": "Updated", "version": 2}

        publisher = MagicMock()
        svc = _make_service(repo=repo, publisher=publisher)

        request = UpdateIntegrationRequest(
            display_name="Updated",
            version=1,
        )
        result = svc.update_integration(FakeContext(), "int-001", request)

        assert result["display_name"] == "Updated"
        repo.update.assert_called_once()
        publisher.publish.assert_called_once()

    def test_credential_update_is_a_rotation_after_the_version_check(self) -> None:
        # A credential change goes through the rotation path, and only once the
        # version check has passed: the first write is the version-checked record
        # update, the secret is written after it, and never via the unlocked
        # ``update_secret``.
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.return_value = {**_active_record(), "version": 2}
        calls: list[str] = []
        repo.update.side_effect = lambda **kw: (
            calls.append(f"update:{kw['expected_version']}"),
            {**_active_record(), "version": kw["expected_version"] + 1},
        )[1]

        secrets = MagicMock()
        secrets.rotate_secret.side_effect = lambda **kw: (
            calls.append("rotate_secret"),
            ("v2", "AWSCURRENT"),
        )[1]
        publisher = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets, publisher=publisher)

        request = UpdateIntegrationRequest(
            credentials={"apiKey": "new-key-12345678"},
            version=1,
        )
        svc.update_integration(FakeContext(), "int-001", request)

        assert calls[0] == "update:1", "the request's version is checked before any write"
        assert "rotate_secret" in calls
        assert calls.index("rotate_secret") > 0
        secrets.update_secret.assert_not_called()
        assert any(
            c.kwargs["detail_type"] == "CredentialRotated" for c in publisher.publish.call_args_list
        )

    def test_a_stale_version_writes_no_secret(self) -> None:
        from integrations.infra.repositories import ConflictError

        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.side_effect = ConflictError("stale")
        secrets = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets)

        request = UpdateIntegrationRequest(credentials={"apiKey": "new-key-12345678"}, version=7)
        with pytest.raises(ConflictError):
            svc.update_integration(FakeContext(), "int-001", request)
        secrets.rotate_secret.assert_not_called()
        secrets.update_secret.assert_not_called()

    def test_a_deleted_integration_cannot_be_updated(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {**_active_record(), "status": "deleted"}
        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.update_integration(
                FakeContext(), "int-001", UpdateIntegrationRequest(display_name="X", version=1)
            )
        repo.update.assert_not_called()

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = None

        svc = _make_service(repo=repo)

        request = UpdateIntegrationRequest(display_name="X", version=1)
        with pytest.raises(IntegrationNotFoundError):
            svc.update_integration(FakeContext(), "missing", request)


# ===========================================================================
# Delete Integration
# ===========================================================================


class TestDeleteIntegration:
    def test_happy_path(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()

        secrets = MagicMock()
        publisher = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets, publisher=publisher)

        svc.delete_integration(FakeContext(), "int-001")

        repo.soft_delete.assert_called_once_with(
            tenant_id="t-001",
            integration_id="int-001",
            expected_version=1,
        )
        secrets.delete_secret.assert_called_once()
        assert secrets.delete_secret.call_args.kwargs["recovery_window_days"] == 30
        publisher.publish.assert_called_once()
        repo.create_audit_record.assert_called_once()

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = None

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.delete_integration(FakeContext(), "missing")


# ===========================================================================
# Rotate Credentials
# ===========================================================================


class TestRotateCredentials:
    def test_happy_path(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.return_value = {**_active_record(), "version": 2}

        secrets = MagicMock()
        secrets.rotate_secret.return_value = ("new-version-id", "AWSCURRENT")

        publisher = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets, publisher=publisher)

        result = svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})

        assert result.integration_id == "int-001"
        assert result.secret_version == "new-version-id"
        assert result.version_stage == "AWSCURRENT"
        secrets.rotate_secret.assert_called_once()
        publisher.publish.assert_called_once()
        assert repo.create_audit_record.call_count == 1

    def test_concurrent_rotation_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.side_effect = Exception("ConditionalCheckFailedException")

        svc = _make_service(repo=repo)

        with pytest.raises(RotationInProgressError):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})

    def test_lock_released_on_sm_failure(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        # First update (lock) succeeds, second update (release) succeeds
        repo.update.side_effect = [
            {**_active_record(), "status": "rotating", "version": 2},
            {**_active_record(), "status": "active", "version": 3},
        ]

        secrets = MagicMock()
        secrets.rotate_secret.side_effect = RuntimeError("SM failure")

        svc = _make_service(repo=repo, secrets=secrets)

        with pytest.raises(RuntimeError, match="SM failure"):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})

        # Lock release should have been attempted (second update call)
        assert repo.update.call_count == 2
        release_call = repo.update.call_args_list[1]
        assert release_call.kwargs["updates"]["status"] == "active"

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = None

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.rotate_credentials(FakeContext(), "missing", {"apiKey": "key"})

    def test_invalid_credentials_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()

        svc = _make_service(repo=repo)

        from integrations.domain.validation import InvalidCredentialsSchemaError

        with pytest.raises(InvalidCredentialsSchemaError):
            svc.rotate_credentials(FakeContext(), "int-001", {"username": "wrong-schema"})

    def test_a_deleted_integration_is_not_found_and_untouched(self) -> None:
        # A live test deployment, before the fix: HTTP 500, and the integration came back as
        # "active" because the failure path released the lock to a blanket active.
        repo = MagicMock()
        repo.get_by_id.return_value = {**_active_record(), "status": "deleted"}
        secrets = MagicMock()
        svc = _make_service(repo=repo, secrets=secrets)

        with pytest.raises(IntegrationNotFoundError):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})
        repo.update.assert_not_called()
        secrets.rotate_secret.assert_not_called()

    def test_a_revoked_integration_cannot_be_re_keyed(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {**_active_record(), "status": "revoked"}
        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotActiveError):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})
        repo.update.assert_not_called()

    @pytest.mark.parametrize(
        ("before", "released"),
        [("active", "active"), ("expired", "expired"), ("rotating", "active")],
    )
    def test_a_failed_rotation_restores_the_status_it_found(self, before, released) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {**_active_record(), "status": before}
        secrets = MagicMock()
        secrets.rotate_secret.side_effect = RuntimeError("SM failure")
        svc = _make_service(repo=repo, secrets=secrets)

        with pytest.raises(RuntimeError):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})
        assert repo.update.call_args_list[-1].kwargs["updates"] == {"status": released}

    def test_the_schedule_dates_are_stored(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {
            **_active_record(),
            "rotation_config": {"enabled": True, "interval_days": 30},
        }
        secrets = MagicMock()
        secrets.rotate_secret.return_value = ("v2", "AWSCURRENT")
        svc = _make_service(repo=repo, secrets=secrets)

        result = svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})

        stored = repo.update.call_args_list[-1].kwargs["updates"]["rotation_config"]
        assert stored.last_rotated_at == result.rotated_at
        assert stored.next_rotation_at == result.rotated_at + timedelta(days=30)
        assert result.next_rotation_at == stored.next_rotation_at

    def test_a_rotation_without_a_schedule_still_records_when_it_happened(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()  # rotation_config None
        secrets = MagicMock()
        secrets.rotate_secret.return_value = ("v2", "AWSCURRENT")
        svc = _make_service(repo=repo, secrets=secrets)

        result = svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": "rotated-key-12345"})

        stored = repo.update.call_args_list[-1].kwargs["updates"]["rotation_config"]
        assert stored.enabled is False
        assert stored.last_rotated_at == result.rotated_at
        assert stored.next_rotation_at is None


class TestRotationSchedule:
    """``last_rotated_at``/``next_rotation_at`` are server-owned."""

    NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)

    def test_create_schedules_one_interval_after_creation(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None
        secrets = MagicMock()
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:x"
        svc = _make_service(repo=repo, secrets=secrets)

        request = _valid_create_request().model_copy(
            update={"rotation_config": RotationConfig(enabled=True, interval_days=30)}
        )
        integration = svc.create_integration(FakeContext(), request)

        config = integration.rotation_config
        assert config.last_rotated_at is None
        assert config.next_rotation_at == integration.created_at + timedelta(days=30)

    def test_update_reschedules_from_the_last_rotation(self) -> None:
        repo = MagicMock()
        last = self.NOW - timedelta(days=10)
        repo.get_by_id.return_value = {
            **_active_record(),
            "created_at": (self.NOW - timedelta(days=100)).isoformat(),
            "rotation_config": {
                "enabled": True,
                "interval_days": 90,
                "last_rotated_at": last.isoformat(),
            },
        }
        repo.update.return_value = {**_active_record(), "version": 2}
        svc = _make_service(repo=repo)

        # A client-sent due date is ignored: the schedule is computed.
        request = UpdateIntegrationRequest.model_validate(
            {
                "version": 1,
                "rotationConfig": {
                    "enabled": True,
                    "intervalDays": 30,
                    "nextRotationAt": "2099-01-01T00:00:00Z",
                },
            }
        )
        svc.update_integration(FakeContext(), "int-001", request)

        stored = repo.update.call_args.kwargs["updates"]["rotation_config"]
        assert stored.interval_days == 30
        assert stored.last_rotated_at == last
        assert stored.next_rotation_at == last + timedelta(days=30)

    def test_update_without_a_rotation_anchors_on_creation(self) -> None:
        repo = MagicMock()
        created = self.NOW - timedelta(days=100)
        repo.get_by_id.return_value = {**_active_record(), "created_at": created.isoformat()}
        repo.update.return_value = {**_active_record(), "version": 2}
        svc = _make_service(repo=repo)

        request = UpdateIntegrationRequest(
            version=1, rotation_config=RotationConfig(enabled=True, interval_days=30)
        )
        svc.update_integration(FakeContext(), "int-001", request)

        stored = repo.update.call_args.kwargs["updates"]["rotation_config"]
        assert stored.next_rotation_at == created + timedelta(days=30)

    def test_disabling_clears_the_due_date(self) -> None:
        config = schedule_rotation(
            {"enabled": False, "interval_days": 30}, last_rotated_at=self.NOW, anchor=self.NOW
        )
        assert config.next_rotation_at is None
        assert config.last_rotated_at == self.NOW

    def test_the_consoles_camel_case_interval_is_honoured(self) -> None:
        # A live test deployment, before the fix: 30 days saved from the console was stored as 90.
        request = UpdateIntegrationRequest.model_validate(
            {"version": 1, "rotationConfig": {"enabled": True, "intervalDays": 30}}
        )
        assert request.rotation_config.interval_days == 30

    def test_storage_stays_snake_case(self) -> None:
        # The record and the reminder worker read snake_case.
        dumped = RotationConfig(enabled=True, interval_days=30).model_dump(mode="json")
        assert "interval_days" in dumped and "next_rotation_at" in dumped


# ===========================================================================
# Test Connection
# ===========================================================================


class TestTestConnection:
    def test_success(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()

        secrets = MagicMock()
        secrets.get_secret_value.return_value = {"apiKey": "test"}

        svc = _make_service(repo=repo, secrets=secrets)

        result = svc.test_connection(FakeContext(), "int-001")

        assert result.status == "success"
        assert result.latency_ms >= 0
        # Relabel: the check only proves the secret is READABLE — it must
        # not claim a connection to the external system was made.
        assert "readable" in result.message.lower()
        repo.create_audit_record.assert_called_once()

    def test_failure(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()

        secrets = MagicMock()
        secrets.get_secret_value.side_effect = RuntimeError("Connection refused")

        svc = _make_service(repo=repo, secrets=secrets)

        result = svc.test_connection(FakeContext(), "int-001")

        assert result.status == "failure"
        assert "RuntimeError" in result.message
        repo.create_audit_record.assert_called_once()

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = None

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.test_connection(FakeContext(), "missing")


# ===========================================================================
# Resolve by Name
# ===========================================================================


class TestResolveByName:
    def test_cache_miss_then_hit(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = _active_record()

        svc = _make_service(repo=repo)

        # First call — cache miss
        result1 = svc.resolve_by_name("t-001", "my-integration")
        assert result1.integration_id == "int-001"
        assert result1.auth_method == AuthMethod.API_KEY
        assert result1.version_stage == "AWSCURRENT"
        assert repo.get_by_name.call_count == 1

        # Second call — cache hit
        result2 = svc.resolve_by_name("t-001", "my-integration")
        assert result2.integration_id == "int-001"
        assert repo.get_by_name.call_count == 1  # Not called again
        assert repo.create_audit_record.call_count == 2

    def test_inactive_integration_rejected(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = {**_active_record(), "status": "inactive"}

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotActiveError):
            svc.resolve_by_name("t-001", "my-integration")

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = None

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.resolve_by_name("t-001", "nonexistent")

    def test_audit_record_created(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = _active_record()

        svc = _make_service(repo=repo)
        svc.resolve_by_name("t-001", "my-integration", consumer="service:pipeline")

        audit_call = repo.create_audit_record.call_args[0][0]
        assert audit_call.action == AuditAction.CREDENTIAL_ACCESSED
        assert audit_call.performed_by == "service:pipeline"


# ===========================================================================
# Get Credentials
# ===========================================================================


class TestGetCredentials:
    def test_cache_miss_then_hit(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()

        svc = _make_service(repo=repo)

        result1 = svc.get_credentials("t-001", "int-001", "service:model")
        assert result1.integration_id == "int-001"
        assert repo.get_by_id.call_count == 1

        result2 = svc.get_credentials("t-001", "int-001", "service:model")
        assert result2.integration_id == "int-001"
        assert repo.get_by_id.call_count == 1  # Cache hit
        assert repo.create_audit_record.call_count == 2

    def test_inactive_rejected(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {**_active_record(), "status": "deleted"}

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotActiveError):
            svc.get_credentials("t-001", "int-001", "service:model")

    def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = None

        svc = _make_service(repo=repo)

        with pytest.raises(IntegrationNotFoundError):
            svc.get_credentials("t-001", "missing", "service:model")


# ===========================================================================
# Cache TTL and Invalidation
# ===========================================================================


class TestCredentialCache:
    def test_cache_expires_after_ttl(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = _active_record()

        svc = _make_service(repo=repo)

        # Populate cache
        svc.resolve_by_name("t-001", "my-integration")
        assert repo.get_by_name.call_count == 1

        # Manually expire the cache entry
        cache_key = "t-001:my-integration"
        cached_result, _ = _credential_cache[cache_key]
        _credential_cache[cache_key] = (cached_result, time.time() - 1)

        # Next call should miss cache
        svc.resolve_by_name("t-001", "my-integration")
        assert repo.get_by_name.call_count == 2

    def test_invalidate_busts_cache(self) -> None:
        repo = MagicMock()
        repo.get_by_name.return_value = _active_record()

        svc = _make_service(repo=repo)

        # Populate cache
        svc.resolve_by_name("t-001", "my-integration")
        assert "t-001:my-integration" in _credential_cache

        # Invalidate
        invalidate_credential_cache("t-001", "int-001")
        assert "t-001:my-integration" not in _credential_cache

    def test_invalidate_only_affects_matching_integration(self) -> None:
        # Manually populate cache with two entries
        result_a = ResolvedCredential(
            integration_id="int-001",
            secret_arn="arn:a",
            auth_method=AuthMethod.API_KEY,
            status=IntegrationStatus.ACTIVE,
        )
        result_b = ResolvedCredential(
            integration_id="int-002",
            secret_arn="arn:b",
            auth_method=AuthMethod.API_KEY,
            status=IntegrationStatus.ACTIVE,
        )
        _credential_cache["t-001:integration-a"] = (result_a, time.time() + 60)
        _credential_cache["t-001:integration-b"] = (result_b, time.time() + 60)

        invalidate_credential_cache("t-001", "int-001")

        assert "t-001:integration-a" not in _credential_cache
        assert "t-001:integration-b" in _credential_cache


# ===========================================================================
# Health Status Computation
# ===========================================================================


class TestComputeHealthStatus:
    def test_unknown_when_no_usage(self) -> None:
        result = compute_health_status(0, 0)
        assert result.status == HealthStatusLevel.UNKNOWN

    def test_healthy_low_error_rate(self) -> None:
        result = compute_health_status(100, 2, last_successful_use_at=datetime.now(UTC))
        assert result.status == HealthStatusLevel.HEALTHY
        assert result.error_rate_24h < 0.05

    def test_degraded_medium_error_rate(self) -> None:
        result = compute_health_status(80, 10)
        assert result.status == HealthStatusLevel.DEGRADED

    def test_error_band_on_high_error_rate(self) -> None:
        result = compute_health_status(50, 50)
        assert result.status == HealthStatusLevel.ERROR

    def test_degraded_when_no_recent_success(self) -> None:
        result = compute_health_status(100, 1, last_successful_use_at=None)
        assert result.status == HealthStatusLevel.DEGRADED


# ===========================================================================
# Node-type classification and optional host permission
# ===========================================================================


class TestNodeTypesAndAllowedHosts:
    """Who may bind an integration, and where its credential may go."""

    def _create(self, **extra):
        repo, secrets = MagicMock(), MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:x"
        svc = _make_service(repo=repo, secrets=secrets)
        request = _valid_create_request().model_copy(update=extra)
        return svc, repo, secrets, request

    def test_create_normalises_and_stores_them(self) -> None:
        svc, repo, _, request = self._create(
            node_types=["HTTP-Request", "http-request"],
            allowed_hosts=["API.Example.com.", "*.example.org"],
        )
        integration = svc.create_integration(FakeContext(), request)
        assert integration.node_types == ["http-request"]
        assert integration.allowed_hosts == ["api.example.com", "*.example.org"]

    @pytest.mark.parametrize(
        "extra",
        [
            {"allowed_hosts": ["https://api.example.com"]},
            {"allowed_hosts": ["*"]},
            {"allowed_hosts": ["10.0.0.1"]},
            {"allowed_hosts": ["api.example.com:443"]},
            {"node_types": ["Not A Node"]},
        ],
    )
    def test_a_bad_value_is_refused_before_anything_is_stored(self, extra) -> None:
        from integrations.domain.validation import InvalidCredentialsSchemaError

        svc, repo, secrets, request = self._create(**extra)
        with pytest.raises(InvalidCredentialsSchemaError):
            svc.create_integration(FakeContext(), request)
        secrets.create_secret.assert_not_called()
        repo.create.assert_not_called()

    def test_resolve_returns_them(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = {
            **_active_record(),
            "node_types": ["http-request"],
            "allowed_hosts": ["api.example.com"],
        }
        result = _make_service(repo=repo).get_credentials("t-001", "int-001", "service:pipelines")
        assert result.node_types == ["http-request"]
        assert result.allowed_hosts == ["api.example.com"]

    def test_an_older_record_resolves_with_empty_rules(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        result = _make_service(repo=repo).get_credentials("t-001", "int-001", "service:pipelines")
        assert result.node_types == [] and result.allowed_hosts == []

    def test_update_changes_them_and_flushes_the_resolve_cache(self) -> None:
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record()
        repo.update.return_value = {**_active_record(), "version": 2}
        svc = _make_service(repo=repo)
        svc.get_credentials("t-001", "int-001", "service:pipelines")
        assert _credential_cache
        request = UpdateIntegrationRequest(node_types=["http-request"], allowed_hosts=[], version=1)
        svc.update_integration(FakeContext(), "int-001", request)
        updates = repo.update.call_args.kwargs["updates"]
        assert updates["node_types"] == ["http-request"] and updates["allowed_hosts"] == []
        assert not _credential_cache
