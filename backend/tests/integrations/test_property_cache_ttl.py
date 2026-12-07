"""Property-based tests for cache TTL and invalidation.

**Cache TTL and Invalidation** — Cached entries are returned
within the 15-minute TTL; a miss follows expiry; explicit invalidation causes an
immediate miss.

"""

from __future__ import annotations

import time
from dataclasses import dataclass
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import (
    AuthMethod,
    IntegrationStatus,
    ResolvedCredential,
)
from integrations.domain.services import (
    CACHE_TTL_SECONDS,
    IntegrationService,
    _credential_cache,
    invalidate_credential_cache,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_ID_COUNTER = 0


def _fake_new_id() -> str:
    global _ID_COUNTER
    _ID_COUNTER += 1
    return f"id-{_ID_COUNTER:04d}"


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


@dataclass
class FakeContext:
    tenant_id: str = "t-001"
    user_id: str = "user-001"


def _active_record(integration_id: str = "int-001", name: str = "my-integration") -> dict:
    return {
        "tenant_id": "t-001",
        "integration_id": integration_id,
        "name": name,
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
    global _ID_COUNTER
    _ID_COUNTER = 0
    _credential_cache.clear()
    yield
    _credential_cache.clear()


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestCacheTTL:
    """Cache TTL and Invalidation."""

    def test_cache_ttl_is_fifteen_minutes(self) -> None:
        """The cache TTL is 15 minutes.

        Raised from 60s to match the agreed node-side cache window (warm-container
        lifetime). This is also the accepted upper bound on how long a revoked or
        rotated credential stays usable from a warm caller; rotation additionally
        busts the cache explicitly, so the window only applies to callers that
        never see the invalidation.

        """
        assert CACHE_TTL_SECONDS == 15 * 60

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        name=integration_name_strategy,
        integration_id=integration_id_strategy,
    )
    def test_cached_entry_returned_before_ttl(
        self, tenant_id: str, name: str, integration_id: str
    ) -> None:
        """Cached entries are returned without querying the repository when
        TTL has not expired.

        """
        _credential_cache.clear()

        repo = MagicMock()
        record = _active_record(integration_id=integration_id, name=name)
        record["tenant_id"] = tenant_id
        repo.get_by_name.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        # First call — cache miss
        result1 = svc.resolve_by_name(tenant_id, name)
        assert result1.integration_id == integration_id
        assert repo.get_by_name.call_count == 1

        # Second call — cache hit (no additional repo call)
        result2 = svc.resolve_by_name(tenant_id, name)
        assert result2.integration_id == integration_id
        assert repo.get_by_name.call_count == 1

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        name=integration_name_strategy,
        integration_id=integration_id_strategy,
    )
    def test_cache_miss_after_ttl_expiry(
        self, tenant_id: str, name: str, integration_id: str
    ) -> None:
        """After TTL expiry, the cache entry is evicted and the repository
        is queried again.

        """
        _credential_cache.clear()

        repo = MagicMock()
        record = _active_record(integration_id=integration_id, name=name)
        record["tenant_id"] = tenant_id
        repo.get_by_name.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        # Populate cache
        svc.resolve_by_name(tenant_id, name)
        assert repo.get_by_name.call_count == 1

        # Manually expire the cache entry
        cache_key = f"{tenant_id}:{name}"
        cached_result, _ = _credential_cache[cache_key]
        _credential_cache[cache_key] = (cached_result, time.time() - 1)

        # Next call should miss cache
        svc.resolve_by_name(tenant_id, name)
        assert repo.get_by_name.call_count == 2

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        name=integration_name_strategy,
        integration_id=integration_id_strategy,
    )
    def test_explicit_invalidation_causes_cache_miss(
        self, tenant_id: str, name: str, integration_id: str
    ) -> None:
        """Explicit invalidation removes the cache entry, causing the next
        resolve to query the repository.

        """
        _credential_cache.clear()

        repo = MagicMock()
        record = _active_record(integration_id=integration_id, name=name)
        record["tenant_id"] = tenant_id
        repo.get_by_name.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        # Populate cache
        svc.resolve_by_name(tenant_id, name)
        cache_key = f"{tenant_id}:{name}"
        assert cache_key in _credential_cache

        # Invalidate
        invalidate_credential_cache(tenant_id, integration_id)
        assert cache_key not in _credential_cache

        # Next call should miss cache
        svc.resolve_by_name(tenant_id, name)
        assert repo.get_by_name.call_count == 2

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        integration_id=integration_id_strategy,
    )
    def test_get_credentials_cache_hit(self, tenant_id: str, integration_id: str) -> None:
        """get_credentials also uses the cache — second call is a cache hit."""
        _credential_cache.clear()

        repo = MagicMock()
        record = _active_record(integration_id=integration_id)
        record["tenant_id"] = tenant_id
        repo.get_by_id.return_value = record

        svc = IntegrationService(
            repository=repo,
            secrets_gateway=MagicMock(),
            event_publisher=MagicMock(),
            id_generator=_fake_new_id,
        )

        # First call — cache miss
        result1 = svc.get_credentials(tenant_id, integration_id, "service:test")
        assert result1.integration_id == integration_id
        assert repo.get_by_id.call_count == 1

        # Second call — cache hit
        result2 = svc.get_credentials(tenant_id, integration_id, "service:test")
        assert result2.integration_id == integration_id
        assert repo.get_by_id.call_count == 1

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        integration_id_a=integration_id_strategy,
        integration_id_b=integration_id_strategy,
    )
    def test_invalidation_only_affects_target_integration(
        self, tenant_id: str, integration_id_a: str, integration_id_b: str
    ) -> None:
        """Invalidation only removes cache entries for the specified
        integration, leaving others intact.

        """
        _credential_cache.clear()

        if integration_id_a == integration_id_b:
            return  # Skip when IDs collide

        # Manually populate cache with two entries
        result_a = ResolvedCredential(
            integration_id=integration_id_a,
            secret_arn="arn:a",
            auth_method=AuthMethod.API_KEY,
            status=IntegrationStatus.ACTIVE,
        )
        result_b = ResolvedCredential(
            integration_id=integration_id_b,
            secret_arn="arn:b",
            auth_method=AuthMethod.API_KEY,
            status=IntegrationStatus.ACTIVE,
        )
        key_a = f"{tenant_id}:name-a"
        key_b = f"{tenant_id}:name-b"
        _credential_cache[key_a] = (result_a, time.time() + 60)
        _credential_cache[key_b] = (result_b, time.time() + 60)

        # Invalidate only integration A
        invalidate_credential_cache(tenant_id, integration_id_a)

        assert key_a not in _credential_cache
        assert key_b in _credential_cache
