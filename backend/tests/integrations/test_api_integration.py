"""Integration tests for the Integration Service.

Tests the domain service + repository + secrets gateway together using moto.
Covers the full lifecycle: create → get → list → update → delete, rotation,
internal resolve/credentials, and error responses.

             6.1-6.2, 7.1-7.5**
"""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import MagicMock

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE_NAME = "test-api-integration"
TENANT_ID = "tenant-api-001"
USER_ID = "user-api-001"

# ---------------------------------------------------------------------------
# Table creation helper
# ---------------------------------------------------------------------------


def _create_integrations_table():
    """Create the integrations DynamoDB table with PK/SK + 3 GSIs."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    gsi_attr_defs = []
    gsis = []
    for i in range(1, 4):
        pk_name = f"GSI{i}PK"
        sk_name = f"GSI{i}SK"
        gsi_attr_defs.extend(
            [
                {"AttributeName": pk_name, "AttributeType": "S"},
                {"AttributeName": sk_name, "AttributeType": "S"},
            ]
        )
        gsis.append(
            {
                "IndexName": f"GSI{i}",
                "KeySchema": [
                    {"AttributeName": pk_name, "KeyType": "HASH"},
                    {"AttributeName": sk_name, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )

    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            *gsi_attr_defs,
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class FakeContext:
    tenant_id: str = TENANT_ID
    user_id: str = USER_ID


_ID_COUNTER = 0


def _fake_new_id() -> str:
    global _ID_COUNTER
    _ID_COUNTER += 1
    return f"int-{_ID_COUNTER:04d}"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env_vars(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("INTEGRATIONS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "test")


@pytest.fixture(autouse=True)
def _reset_state():
    global _ID_COUNTER
    _ID_COUNTER = 0
    from integrations.domain.services import _credential_cache

    _credential_cache.clear()
    yield
    _credential_cache.clear()


@pytest.fixture
def service():
    """Create IntegrationService with real moto-backed adapters."""
    with mock_aws():
        _create_integrations_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.Table(TABLE_NAME)

        from integrations.infra.repositories import IntegrationRepository
        from integrations.infra.secrets_gateway import SecretsGateway

        repo = IntegrationRepository(table=table)
        sm_client = boto3.client("secretsmanager", region_name="us-east-1")
        secrets = SecretsGateway(client=sm_client)
        event_publisher = MagicMock()

        from integrations.domain.services import IntegrationService

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=secrets,
            event_publisher=event_publisher,
            id_generator=_fake_new_id,
        )

        yield svc, repo, secrets, event_publisher


# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------


def _create_request(name: str = "my-openai", **overrides):
    from integrations.domain.models import (
        AuthMethod,
        CreateIntegrationRequest,
        IntegrationType,
    )

    defaults = {
        "name": name,
        "display_name": f"Display {name}",
        "description": "Test integration",
        "type": IntegrationType.INFERENCE_PROVIDER,
        "auth_method": AuthMethod.API_KEY,
        "credentials": {"apiKey": "sk-test-key-12345678"},
        "tags": ["ai"],
    }
    defaults.update(overrides)
    return CreateIntegrationRequest(**defaults)


def _update_request(version: int, **overrides):
    from integrations.domain.models import UpdateIntegrationRequest

    defaults = {
        "version": version,
    }
    defaults.update(overrides)
    return UpdateIntegrationRequest(**defaults)


# ---------------------------------------------------------------------------
# Tests: Full Lifecycle (create → get → list → update → delete)
# ---------------------------------------------------------------------------


class TestLifecycle:
    """Integration tests for the full CRUD lifecycle."""

    def test_create_get_list_update_delete(self, service):
        svc, repo, secrets, events = service
        ctx = FakeContext()

        # --- Create ---
        integration = svc.create_integration(ctx, _create_request("lifecycle-test"))
        assert integration.name == "lifecycle-test"
        assert integration.version == 1
        assert integration.status.value == "active"
        assert integration.secret_arn  # ARN was assigned

        iid = integration.integration_id

        # --- Get by ID ---
        record = repo.get_by_id(TENANT_ID, iid)
        assert record is not None
        assert record["name"] == "lifecycle-test"
        assert record["version"] == 1

        # --- Get by Name ---
        by_name = repo.get_by_name(TENANT_ID, "lifecycle-test")
        assert by_name is not None
        assert by_name["integration_id"] == iid

        # --- List ---
        items, cursor = repo.list_by_tenant(TENANT_ID)
        assert len(items) == 1
        assert items[0]["integration_id"] == iid

        # --- Update ---
        updated = svc.update_integration(
            ctx,
            iid,
            _update_request(version=1, display_name="Updated Display"),
        )
        assert updated["display_name"] == "Updated Display"
        assert updated["version"] == 2

        # --- Delete ---
        svc.delete_integration(ctx, iid)
        deleted_record = repo.get_by_id(TENANT_ID, iid)
        assert deleted_record["status"] == "deleted"

    def test_create_publishes_event_and_audit(self, service):
        svc, repo, secrets, events = service
        ctx = FakeContext()

        svc.create_integration(ctx, _create_request("event-test"))

        # Event published
        events.publish.assert_called()
        call_kwargs = events.publish.call_args.kwargs
        assert call_kwargs["detail_type"] == "IntegrationCreated"

        # Audit record created
        audits, _ = repo.list_audit_records(TENANT_ID)
        assert len(audits) >= 1
        assert any(a["action"] == "integration_created" for a in audits)

    def test_update_with_credentials_updates_secret(self, service):
        """Updating credentials triggers a Secrets Manager update."""
        svc, repo, secrets, events = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("cred-update"))
        iid = integration.integration_id

        # Update with new credentials
        svc.update_integration(
            ctx,
            iid,
            _update_request(
                version=1,
                credentials={"apiKey": "sk-new-key-87654321"},
            ),
        )

        # Verify the secret was updated by reading it back
        cred = secrets.get_secret_value(secret_arn=integration.secret_arn)
        assert cred["apiKey"] == "sk-new-key-87654321"


# ---------------------------------------------------------------------------
# Tests: Error Responses
# ---------------------------------------------------------------------------


class TestErrorResponses:
    """Integration tests for error conditions."""

    def test_404_get_nonexistent(self, service):
        """GET for a non-existent integration returns None / raises NotFound."""
        from integrations.domain.services import IntegrationNotFoundError

        svc, repo, _, _ = service

        record = repo.get_by_id(TENANT_ID, "nonexistent-id")
        assert record is None

        # Service-level resolve also raises
        with pytest.raises(IntegrationNotFoundError):
            svc.resolve_by_name(TENANT_ID, "nonexistent-name")

    def test_409_name_conflict(self, service):
        """Creating two integrations with the same name raises conflict."""
        from integrations.domain.services import IntegrationNameConflictError

        svc, _, _, _ = service
        ctx = FakeContext()

        svc.create_integration(ctx, _create_request("duplicate-name"))

        with pytest.raises(IntegrationNameConflictError):
            svc.create_integration(ctx, _create_request("duplicate-name"))

    def test_409_version_conflict(self, service):
        """Updating with a stale version raises conflict."""
        from integrations.infra.repositories import ConflictError

        svc, _, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("version-test"))
        iid = integration.integration_id

        with pytest.raises(ConflictError):
            svc.update_integration(
                ctx,
                iid,
                _update_request(version=99, display_name="Stale"),
            )

    def test_429_limit_exceeded(self, service):
        """Creating beyond the 500 limit raises LimitExceededError."""
        from integrations.domain.services import LimitExceededError

        svc, repo, _, _ = service
        ctx = FakeContext()

        # Patch count_by_tenant to simulate 500 existing integrations
        original_count = repo.count_by_tenant
        repo.count_by_tenant = lambda tid: 500

        try:
            with pytest.raises(LimitExceededError):
                svc.create_integration(ctx, _create_request("over-limit"))
        finally:
            repo.count_by_tenant = original_count

    def test_400_validation_error(self, service):
        """Invalid credentials schema raises validation error."""
        from integrations.domain.validation import InvalidCredentialsSchemaError

        svc, _, _, _ = service
        ctx = FakeContext()

        with pytest.raises(InvalidCredentialsSchemaError):
            svc.create_integration(
                ctx,
                _create_request(
                    "bad-creds",
                    credentials={"wrongField": "value"},
                ),
            )

    def test_404_delete_nonexistent(self, service):
        """Deleting a non-existent integration raises NotFound."""
        from integrations.domain.services import IntegrationNotFoundError

        svc, _, _, _ = service
        ctx = FakeContext()

        with pytest.raises(IntegrationNotFoundError):
            svc.delete_integration(ctx, "nonexistent-id")


# ---------------------------------------------------------------------------
# Tests: Rotation Flow
# ---------------------------------------------------------------------------


class TestRotationFlow:
    """Integration tests for credential rotation."""

    def test_rotation_happy_path(self, service):
        """Rotate credentials: new secret staged, version updated, event published."""
        svc, repo, secrets, events = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("rotate-test"))
        iid = integration.integration_id

        result = svc.rotate_credentials(
            ctx,
            iid,
            new_credentials={"apiKey": "sk-rotated-key-12345"},
        )

        assert result.integration_id == iid
        assert result.secret_version  # New version assigned
        assert result.rotated_at is not None

        # Verify the secret was updated
        cred = secrets.get_secret_value(secret_arn=integration.secret_arn)
        assert cred["apiKey"] == "sk-rotated-key-12345"

        # Integration status should be back to active
        record = repo.get_by_id(TENANT_ID, iid)
        assert record["status"] == "active"

    def test_rotation_concurrent_rejection(self, service):
        """Concurrent rotation is rejected with RotationInProgressError.

        We simulate concurrency by making the lock-acquisition update fail
        (as it would if another rotation already incremented the version).

        """

        from integrations.domain.services import RotationInProgressError

        svc, repo, secrets, events = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("concurrent-rotate"))
        iid = integration.integration_id

        # Patch repo.update to raise on the lock-acquisition call
        original_update = repo.update

        call_count = 0

        def failing_update(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            # First update call in rotate_credentials is the lock acquisition
            if call_count == 1:
                raise Exception("ConditionalCheckFailedException")
            return original_update(*args, **kwargs)

        repo.update = failing_update

        with pytest.raises(RotationInProgressError):
            svc.rotate_credentials(
                ctx,
                iid,
                new_credentials={"apiKey": "sk-concurrent-key-123"},
            )

        repo.update = original_update

    def test_rotation_invalid_credentials_rejected(self, service):
        """Rotation with invalid credentials is rejected."""
        from integrations.domain.validation import InvalidCredentialsSchemaError

        svc, _, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("rotate-invalid"))
        iid = integration.integration_id

        with pytest.raises(InvalidCredentialsSchemaError):
            svc.rotate_credentials(
                ctx,
                iid,
                new_credentials={"wrongField": "value"},
            )


class TestRotationDefectsFoundLive:
    """Each reproduced on a test deployment before the fix, replayed here on moto."""

    def test_the_arn_survives_rotation_and_the_old_key_is_previous(self, service):
        # What the pipeline-node design relies on: the IAM grant names this ARN.
        svc, repo, secrets, _ = service
        ctx = FakeContext()
        integration = svc.create_integration(ctx, _create_request("arn-stable"))

        svc.rotate_credentials(ctx, integration.integration_id, {"apiKey": "sk-second-key-12345"})

        record = repo.get_by_id(TENANT_ID, integration.integration_id)
        assert record["secret_arn"] == integration.secret_arn
        current = secrets.get_secret_value(secret_arn=integration.secret_arn)
        previous = secrets.get_secret_value(
            secret_arn=integration.secret_arn, version_stage="AWSPREVIOUS"
        )
        assert current["apiKey"] == "sk-second-key-12345"
        assert previous["apiKey"] == "sk-test-key-12345678"

    def test_rotating_a_deleted_integration_does_not_resurrect_it(self, service):
        from integrations.domain.services import IntegrationNotFoundError

        svc, repo, _, _ = service
        ctx = FakeContext()
        integration = svc.create_integration(ctx, _create_request("deleted-rotate"))
        svc.delete_integration(ctx, integration.integration_id)

        with pytest.raises(IntegrationNotFoundError):
            svc.rotate_credentials(ctx, integration.integration_id, {"apiKey": "sk-late-key-12345"})

        assert repo.get_by_id(TENANT_ID, integration.integration_id)["status"] == "deleted"

    def test_a_stale_patch_leaves_the_key_alone(self, service):
        from integrations.infra.repositories import ConflictError

        svc, _, secrets, _ = service
        ctx = FakeContext()
        integration = svc.create_integration(ctx, _create_request("stale-patch"))
        svc.update_integration(
            ctx, integration.integration_id, _update_request(version=1, tags=["x"])
        )

        with pytest.raises(ConflictError):
            svc.update_integration(
                ctx,
                integration.integration_id,
                _update_request(version=1, credentials={"apiKey": "sk-stale-key-12345"}),
            )

        cred = secrets.get_secret_value(secret_arn=integration.secret_arn)
        assert cred["apiKey"] == "sk-test-key-12345678"

    def test_a_patched_key_is_recorded_like_a_rotation(self, service):
        svc, repo, secrets, events = service
        ctx = FakeContext()
        integration = svc.create_integration(ctx, _create_request("patched-key"))
        iid = integration.integration_id

        svc.update_integration(
            ctx, iid, _update_request(version=1, credentials={"apiKey": "sk-patched-key-12345"})
        )

        record = repo.get_by_id(TENANT_ID, iid)
        assert record["status"] == "active"
        assert record["secret_version"] != "v1"
        assert secrets.get_secret_value(secret_arn=integration.secret_arn)["apiKey"] == (
            "sk-patched-key-12345"
        )
        audits, _ = repo.list_audit_records(TENANT_ID)
        assert any(a["action"] == "credential_rotated" for a in audits)
        assert any(
            c.kwargs["detail_type"] == "CredentialRotated" for c in events.publish.call_args_list
        )

    def test_the_rotation_due_date_is_stored(self, service):
        from integrations.domain.models import RotationConfig

        svc, repo, _, _ = service
        ctx = FakeContext()
        integration = svc.create_integration(
            ctx,
            _create_request(
                "scheduled", rotation_config=RotationConfig(enabled=True, interval_days=30)
            ),
        )
        iid = integration.integration_id
        stored = repo.get_by_id(TENANT_ID, iid)["rotation_config"]
        assert stored["next_rotation_at"], "creation schedules the first due date"

        result = svc.rotate_credentials(ctx, iid, {"apiKey": "sk-rotated-key-12345"})

        stored = repo.get_by_id(TENANT_ID, iid)["rotation_config"]
        assert stored["last_rotated_at"]
        assert stored["next_rotation_at"].startswith(result.next_rotation_at.date().isoformat())


# ---------------------------------------------------------------------------
# Tests: Internal Resolve and Credentials
# ---------------------------------------------------------------------------


class TestInternalEndpoints:
    """Integration tests for internal resolve and credentials endpoints."""

    def test_resolve_by_name(self, service):
        """Resolve integration by name returns correct credential info."""
        svc, _, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("resolve-test"))

        result = svc.resolve_by_name(
            TENANT_ID,
            "resolve-test",
            consumer="service:pipeline-service",
        )

        assert result.integration_id == integration.integration_id
        assert result.secret_arn == integration.secret_arn
        assert result.auth_method.value == "api_key"
        assert result.status.value == "active"
        assert result.version_stage == "AWSCURRENT"

    def test_get_credentials_by_id(self, service):
        """Get credentials by ID returns correct credential info."""
        svc, _, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("cred-test"))

        result = svc.get_credentials(
            TENANT_ID,
            integration.integration_id,
            consumer="service:model-service",
        )

        assert result.integration_id == integration.integration_id
        assert result.secret_arn == integration.secret_arn
        assert result.auth_method.value == "api_key"

    def test_resolve_nonexistent_raises_not_found(self, service):
        """Resolving a non-existent integration raises NotFound."""
        from integrations.domain.services import IntegrationNotFoundError

        svc, _, _, _ = service

        with pytest.raises(IntegrationNotFoundError):
            svc.resolve_by_name(TENANT_ID, "nonexistent")

    def test_resolve_inactive_raises_not_active(self, service):
        """Resolving a deleted integration raises NotActive."""
        from integrations.domain.services import (
            IntegrationNotActiveError,
            IntegrationNotFoundError,
        )

        svc, repo, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("inactive-test"))
        svc.delete_integration(ctx, integration.integration_id)

        # resolve_by_name should reject deleted integrations
        # The integration is soft-deleted (status=deleted), so it should
        # either not be found or be rejected as not active
        with pytest.raises((IntegrationNotActiveError, IntegrationNotFoundError)):
            svc.resolve_by_name(TENANT_ID, "inactive-test")

    def test_credential_access_creates_audit(self, service):
        """Credential resolution creates an audit record."""
        svc, repo, _, _ = service
        ctx = FakeContext()

        svc.create_integration(ctx, _create_request("audit-resolve"))

        svc.resolve_by_name(
            TENANT_ID,
            "audit-resolve",
            consumer="service:pipeline-service",
        )

        audits, _ = repo.list_audit_records(TENANT_ID)
        credential_accessed = [a for a in audits if a["action"] == "credential_accessed"]
        assert len(credential_accessed) >= 1


# ---------------------------------------------------------------------------
# Tests: Connection Testing
# ---------------------------------------------------------------------------


class TestConnectionTesting:
    """Integration tests for connection testing."""

    def test_connection_test_success(self, service):
        """Connection test returns success when secret is retrievable."""
        svc, _, _, _ = service
        ctx = FakeContext()

        integration = svc.create_integration(ctx, _create_request("conn-test"))

        result = svc.test_connection(ctx, integration.integration_id)

        assert result.status == "success"
        assert result.latency_ms >= 0
        assert result.tested_at is not None

    def test_connection_test_nonexistent_raises(self, service):
        """Connection test for non-existent integration raises NotFound."""
        from integrations.domain.services import IntegrationNotFoundError

        svc, _, _, _ = service
        ctx = FakeContext()

        with pytest.raises(IntegrationNotFoundError):
            svc.test_connection(ctx, "nonexistent-id")


# ---------------------------------------------------------------------------
# Tests: Type Filtering via Service
# ---------------------------------------------------------------------------


class TestTypeFiltering:
    """Integration tests for type-based listing."""

    def test_list_with_type_filter(self, service):
        from integrations.domain.models import IntegrationType

        svc, repo, _, _ = service
        ctx = FakeContext()

        svc.create_integration(ctx, _create_request("ai-int"))
        svc.create_integration(
            ctx,
            _create_request("search-int", type=IntegrationType.SEARCH_PROVIDER),
        )

        ai_items, _ = repo.list_by_tenant(TENANT_ID, type_filter="inference_provider")
        assert len(ai_items) == 1
        assert ai_items[0]["name"] == "ai-int"

        search_items, _ = repo.list_by_tenant(TENANT_ID, type_filter="search_provider")
        assert len(search_items) == 1
        assert search_items[0]["name"] == "search-int"

        all_items, _ = repo.list_by_tenant(TENANT_ID)
        assert len(all_items) == 2
