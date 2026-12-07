"""Property-based tests for rotation concurrency control.

**Rotation Concurrency** — If two rotations are attempted
concurrently, exactly one succeeds and the other is rejected. Integration
never remains in ``rotating`` status after both complete.

"""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.services import (
    IntegrationService,
    RotationInProgressError,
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


version_strategy = st.integers(min_value=1, max_value=100)
api_key_strategy = st.text(
    min_size=8,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
)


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


class TestRotationConcurrency:
    """Rotation Concurrency."""

    @settings(max_examples=100)
    @given(current_version=version_strategy, api_key=api_key_strategy)
    def test_first_rotation_succeeds(self, current_version: int, api_key: str) -> None:
        """The first rotation attempt acquires the lock and succeeds."""
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        repo.update.return_value = {
            **_active_record(version=current_version + 1),
            "status": "rotating",
        }

        secrets = MagicMock()
        secrets.rotate_secret.return_value = ("new-version-id", "AWSCURRENT")

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=secrets,
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        result = svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": api_key})

        assert result.integration_id == "int-001"
        assert result.secret_version == "new-version-id"
        assert result.version_stage == "AWSCURRENT"

    @settings(max_examples=100)
    @given(current_version=version_strategy, api_key=api_key_strategy)
    def test_concurrent_rotation_rejected(self, current_version: int, api_key: str) -> None:
        """When the lock acquisition fails (simulating a concurrent rotation),
        the second attempt is rejected with RotationInProgressError.

        """
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        # Simulate lock acquisition failure (concurrent rotation)
        repo.update.side_effect = Exception("ConditionalCheckFailedException")

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(RotationInProgressError):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": api_key})

    @settings(max_examples=50)
    @given(current_version=version_strategy, api_key=api_key_strategy)
    def test_exactly_one_succeeds_one_fails(self, current_version: int, api_key: str) -> None:
        """Simulating two concurrent rotations: exactly one succeeds and the
        other is rejected. The integration does not remain in rotating status.

        """
        successes = 0
        failures = 0

        # --- First rotation attempt (succeeds) ---
        repo1 = MagicMock()
        repo1.get_by_id.return_value = _active_record(version=current_version)
        repo1.update.return_value = {
            **_active_record(version=current_version + 1),
            "status": "active",
        }

        secrets1 = MagicMock()
        secrets1.rotate_secret.return_value = ("new-version-id", "AWSCURRENT")

        svc1 = IntegrationService(
            repository=repo1,
            secrets_gateway=secrets1,
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        try:
            svc1.rotate_credentials(FakeContext(), "int-001", {"apiKey": api_key})
            successes += 1
            # After success, status should be active (not rotating)
            final_update = repo1.update.call_args_list[-1]
            assert final_update.kwargs["updates"]["status"] == "active"
        except RotationInProgressError:
            failures += 1

        # --- Second rotation attempt (fails due to lock) ---
        repo2 = MagicMock()
        repo2.get_by_id.return_value = _active_record(version=current_version)
        repo2.update.side_effect = Exception("ConditionalCheckFailedException")

        svc2 = IntegrationService(
            repository=repo2,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        try:
            svc2.rotate_credentials(FakeContext(), "int-001", {"apiKey": api_key})
            successes += 1
        except RotationInProgressError:
            failures += 1

        assert successes == 1
        assert failures == 1

    @settings(max_examples=50)
    @given(current_version=version_strategy, api_key=api_key_strategy)
    def test_lock_released_on_failure(self, current_version: int, api_key: str) -> None:
        """When rotation fails after acquiring the lock, the lock is released
        by reverting status to active.

        """
        repo = MagicMock()
        repo.get_by_id.return_value = _active_record(version=current_version)
        # First update (lock) succeeds, second update (release) succeeds
        repo.update.side_effect = [
            {**_active_record(version=current_version + 1), "status": "rotating"},
            {**_active_record(version=current_version + 2), "status": "active"},
        ]

        secrets = MagicMock()
        secrets.rotate_secret.side_effect = RuntimeError("SM failure")

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=secrets,
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(RuntimeError, match="SM failure"):
            svc.rotate_credentials(FakeContext(), "int-001", {"apiKey": api_key})

        # Lock release should have been attempted
        assert repo.update.call_count == 2
        release_call = repo.update.call_args_list[1]
        assert release_call.kwargs["updates"]["status"] == "active"
