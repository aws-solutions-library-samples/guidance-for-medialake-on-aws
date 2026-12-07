"""Property-based tests for name uniqueness enforcement.

**Name Uniqueness** — For any tenant and name, if an active
integration with that name exists, creating a second with the same name
is rejected with INTEGRATION_NAME_CONFLICT.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import (
    AuthMethod,
    CreateIntegrationRequest,
    IntegrationType,
)
from integrations.domain.services import (
    IntegrationNameConflictError,
    IntegrationService,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_ID_COUNTER = 0


def _fake_new_id() -> str:
    global _ID_COUNTER
    _ID_COUNTER += 1
    return f"id-{_ID_COUNTER:04d}"


valid_name_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

tenant_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class FakeContext:
    tenant_id: str = "t-001"
    user_id: str = "user-001"


def _make_service(repo: Any = None) -> IntegrationService:
    return IntegrationService(
        repository=repo or MagicMock(),
        secrets_gateway=MagicMock(),
        event_publisher=MagicMock(),
        id_generator=_fake_new_id,
    )


def _create_request(name: str) -> CreateIntegrationRequest:
    return CreateIntegrationRequest(
        name=name,
        type=IntegrationType.INFERENCE_PROVIDER,
        auth_method=AuthMethod.API_KEY,
        credentials={"apiKey": "sk-test-key-12345678"},
    )


@pytest.fixture(autouse=True)
def _reset_counter():
    global _ID_COUNTER
    _ID_COUNTER = 0
    yield


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestNameUniqueness:
    """Name Uniqueness."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, name=valid_name_strategy)
    def test_duplicate_name_rejected(self, tenant_id: str, name: str) -> None:
        """For any tenant and name, if an active integration with that name
        exists, creating a second with the same name is rejected with
        IntegrationNameConflictError.

        """
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = {"name": name, "status": "active"}

        svc = _make_service(repo=repo)
        ctx = FakeContext(tenant_id=tenant_id)

        with pytest.raises(IntegrationNameConflictError):
            svc.create_integration(ctx, _create_request(name))

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, name=valid_name_strategy)
    def test_unique_name_accepted(self, tenant_id: str, name: str) -> None:
        """For any tenant and name, if no integration with that name exists,
        creation succeeds.

        """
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
        ctx = FakeContext(tenant_id=tenant_id)

        result = svc.create_integration(ctx, _create_request(name))
        assert result.name == name
        assert result.tenant_id == tenant_id

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        name_a=valid_name_strategy,
        name_b=valid_name_strategy,
    )
    def test_different_names_both_accepted(self, tenant_id: str, name_a: str, name_b: str) -> None:
        """Two integrations with different names for the same tenant are both
        accepted.

        """
        if name_a == name_b:
            return  # Skip when names collide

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
        ctx = FakeContext(tenant_id=tenant_id)

        result_a = svc.create_integration(ctx, _create_request(name_a))
        result_b = svc.create_integration(ctx, _create_request(name_b))

        assert result_a.name == name_a
        assert result_b.name == name_b
