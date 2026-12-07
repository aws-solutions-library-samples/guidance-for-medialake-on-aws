"""Property-based tests for non-resolvable resolution rejection.

**Non-Active Resolution Rejection** — For any integration whose
status is not resolvable, credential resolution is rejected with an error.
Resolvable means ``active`` or ``rotating``: the ARN is stable across a rotation
and ``AWSCURRENT`` is always a complete value, so a mid-rotation caller still gets
a working credential (see ``RESOLVABLE_STATUSES``).

"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import IntegrationStatus
from integrations.domain.services import (
    RESOLVABLE_STATUSES,
    IntegrationNotActiveError,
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


# Every status a consumer must NOT be able to resolve.
non_active_statuses = [s for s in IntegrationStatus if s.value not in RESOLVABLE_STATUSES]
non_active_status_strategy = st.sampled_from(non_active_statuses)

tenant_id_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

integration_name_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

integration_id_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _record_with_status(
    status: IntegrationStatus,
    integration_id: str = "int-001",
    name: str = "my-integration",
) -> dict:
    return {
        "tenant_id": "t-001",
        "integration_id": integration_id,
        "name": name,
        "display_name": "My Integration",
        "type": "inference_provider",
        "auth_method": "api_key",
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123:secret:test",
        "secret_version": "v1",
        "status": status.value,
        "version": 1,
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


class TestNonActiveResolutionRejection:
    """Non-Active Resolution Rejection."""

    @settings(max_examples=100)
    @given(status=non_active_status_strategy)
    def test_resolve_by_name_rejects_non_active(self, status: IntegrationStatus) -> None:
        """resolve_by_name rejects any integration with a non-active status."""
        repo = MagicMock()
        repo.get_by_name.return_value = _record_with_status(status)

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(IntegrationNotActiveError):
            svc.resolve_by_name("t-001", "my-integration")

    @settings(max_examples=100)
    @given(status=non_active_status_strategy)
    def test_get_credentials_rejects_non_active(self, status: IntegrationStatus) -> None:
        """get_credentials rejects any integration with a non-active status."""
        repo = MagicMock()
        repo.get_by_id.return_value = _record_with_status(status)

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(IntegrationNotActiveError):
            svc.get_credentials("t-001", "int-001", "service:test")

    @settings(max_examples=100)
    @given(
        status=non_active_status_strategy,
        tenant_id=tenant_id_strategy,
        name=integration_name_strategy,
    )
    def test_resolve_by_name_rejects_all_non_active_for_any_tenant(
        self, status: IntegrationStatus, tenant_id: str, name: str
    ) -> None:
        """For any tenant and name, resolve_by_name rejects non-active
        integrations regardless of tenant or name values.

        """
        repo = MagicMock()
        record = _record_with_status(status, name=name)
        record["tenant_id"] = tenant_id
        repo.get_by_name.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(IntegrationNotActiveError):
            svc.resolve_by_name(tenant_id, name)

    @settings(max_examples=100)
    @given(
        status=non_active_status_strategy,
        tenant_id=tenant_id_strategy,
        integration_id=integration_id_strategy,
    )
    def test_get_credentials_rejects_all_non_active_for_any_tenant(
        self, status: IntegrationStatus, tenant_id: str, integration_id: str
    ) -> None:
        """For any tenant and integration ID, get_credentials rejects
        non-active integrations.

        """
        repo = MagicMock()
        record = _record_with_status(status, integration_id=integration_id)
        record["tenant_id"] = tenant_id
        repo.get_by_id.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        with pytest.raises(IntegrationNotActiveError):
            svc.get_credentials(tenant_id, integration_id, "service:test")

    def test_active_status_accepted_by_resolve(self) -> None:
        """Confirm that active status is accepted (control test)."""
        repo = MagicMock()
        repo.get_by_name.return_value = _record_with_status(IntegrationStatus.ACTIVE)

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        result = svc.resolve_by_name("t-001", "my-integration")
        assert result.integration_id == "int-001"

    def test_active_status_accepted_by_get_credentials(self) -> None:
        """Confirm that active status is accepted for get_credentials (control test)."""
        repo = MagicMock()
        repo.get_by_id.return_value = _record_with_status(IntegrationStatus.ACTIVE)

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        result = svc.get_credentials("t-001", "int-001", "service:test")
        assert result.integration_id == "int-001"


class TestResolvableStatuses:
    """The exact resolvable set, pinned so a later edit cannot widen it quietly."""

    def test_only_active_and_rotating_resolve(self) -> None:
        assert frozenset({"active", "rotating"}) == RESOLVABLE_STATUSES

    @pytest.mark.parametrize("resolver", ["resolve_by_name", "get_credentials"])
    def test_a_rotating_integration_still_resolves_to_its_arn(self, resolver: str) -> None:
        # A deploy or model call that lands mid-rotation — or after a rotation died
        # holding the lock — must still get the (unchanged) ARN.
        repo = MagicMock()
        record = _record_with_status(IntegrationStatus.ROTATING)
        repo.get_by_name.return_value = record
        repo.get_by_id.return_value = record
        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        if resolver == "resolve_by_name":
            result = svc.resolve_by_name("t-001", "my-integration")
        else:
            result = svc.get_credentials("t-001", "int-001", "service:test")

        assert result.secret_arn == record["secret_arn"]
        assert result.status == IntegrationStatus.ROTATING
