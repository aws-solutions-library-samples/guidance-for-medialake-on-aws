"""Property-based tests for optimistic locking.

**Optimistic Locking** — Update with expected version V succeeds
and returns V+1; update with any other version is rejected with CONFLICT.
New integrations always have version 1.

"""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import (
    AuthMethod,
    CreateIntegrationRequest,
    IntegrationType,
    UpdateIntegrationRequest,
)
from integrations.domain.services import (
    IntegrationService,
    _credential_cache,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_ID_COUNTER = 0


def _fake_new_id() -> str:
    global _ID_COUNTER
    _ID_COUNTER += 1
    return f"id-{_ID_COUNTER:04d}"


version_strategy = st.integers(min_value=1, max_value=1000)
wrong_version_strategy = st.integers(min_value=1, max_value=1000)
display_name_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters=" -_"),
).filter(lambda s: len(s.strip()) > 0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class FakeContext:
    tenant_id: str = "t-001"
    user_id: str = "user-001"


def _active_record(version: int = 1) -> dict:
    return {
        "tenant_id": "t-001",
        "integration_id": "int-001",
        "name": "my-integration",
        "display_name": "My Integration",
        "type": "inference_provider",
        "auth_method": "api_key",
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123:secret:test",
        "secret_version": "v1",
        "status": "active",
        "version": version,
        "provider": "openai",
        "rotation_config": None,
    }


@pytest.fixture(autouse=True)
def _reset_state():
    global _ID_COUNTER
    _ID_COUNTER = 0
    _credential_cache.clear()
    yield
    _credential_cache.clear()


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestOptimisticLocking:
    """Optimistic Locking."""

    @settings(max_examples=100)
    @given(current_version=version_strategy, new_display_name=display_name_strategy)
    def test_update_with_correct_version_passes_expected_version(
        self, current_version: int, new_display_name: str
    ) -> None:
        """Update with the correct expected version calls repository.update
        with that version.

        """
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        repo.update.return_value = {
            **_active_record(version=current_version + 1),
            "display_name": new_display_name,
        }

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        request = UpdateIntegrationRequest(
            display_name=new_display_name,
            version=current_version,
        )
        svc.update_integration(FakeContext(), "int-001", request)

        # Verify repository was called with the expected version
        repo.update.assert_called_once()
        call_kwargs = repo.update.call_args.kwargs
        assert call_kwargs["expected_version"] == current_version

    @settings(max_examples=100)
    @given(
        current_version=version_strategy,
        stale_version=wrong_version_strategy,
    )
    def test_update_with_wrong_version_rejected(
        self, current_version: int, stale_version: int
    ) -> None:
        """Update with a version different from the current version is rejected
        when the repository raises a conflict.

        """
        if stale_version == current_version:
            return  # Skip matching versions

        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        repo.update.side_effect = Exception("ConditionalCheckFailedException")

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        request = UpdateIntegrationRequest(
            display_name="Updated",
            version=stale_version,
        )

        with pytest.raises(Exception, match="ConditionalCheckFailedException"):
            svc.update_integration(FakeContext(), "int-001", request)

    def test_new_integration_has_version_1(self) -> None:
        """New integrations always have version 1."""
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None

        secrets = MagicMock()
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:new"

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=secrets,
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        request = CreateIntegrationRequest(
            name="test-integration",
            type=IntegrationType.INFERENCE_PROVIDER,
            auth_method=AuthMethod.API_KEY,
            credentials={"apiKey": "sk-test-key-12345678"},
        )
        result = svc.create_integration(FakeContext(), request)

        assert result.version == 1

    @settings(max_examples=50)
    @given(current_version=version_strategy)
    def test_update_result_has_incremented_version(self, current_version: int) -> None:
        """A successful update returns version V+1."""
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        repo.update.return_value = {
            **_active_record(version=current_version + 1),
        }

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        request = UpdateIntegrationRequest(
            display_name="Updated",
            version=current_version,
        )
        result = svc.update_integration(FakeContext(), "int-001", request)

        assert result["version"] == current_version + 1
