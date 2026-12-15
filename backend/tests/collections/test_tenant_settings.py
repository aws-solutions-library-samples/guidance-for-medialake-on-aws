"""Collections reads the tenant's settings through the Tenants API, with a 60 s cache.

The safe values: a failed read turns tenant-wide grants OFF (nobody gets more access than the
setting allows) and leaves the soft quota at its default (an unreadable setting must not stop
every tenant from creating collections).
"""

from __future__ import annotations

import pytest
from api import container
from infra.tenant_settings import (
    CACHE_TTL_SECONDS,
    DEFAULT_MAX_COLLECTIONS,
    ERROR_TTL_SECONDS,
    TenantsApiSettings,
)

TENANT = "tenant-1"


@pytest.fixture(autouse=True)
def _platform_url(monkeypatch):
    from shared_utilities import service_urls

    monkeypatch.setenv(
        "PLATFORM_API_BASE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
    )
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _settings(answer, clock=None, configured=True):
    calls: list[tuple[str, str]] = []

    def fetch(url, tenant_id):
        calls.append((url, tenant_id))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return (
        TenantsApiSettings(fetch=fetch, configured=lambda: configured, clock=clock or _Clock()),
        calls,
    )


def _answer(grants=True, limit=100_000):
    return {
        "tenantId": TENANT,
        "collections": {"tenantWideGrantsEnabled": grants, "maxPerTenant": limit},
    }


def test_it_calls_the_tenants_settings_route_for_the_tenant():
    settings, calls = _settings(_answer())
    settings.tenant_wide_grants_allowed(TENANT)
    assert len(calls) == 1
    assert calls[0][0].endswith("/tenants/tenant-1/settings")
    assert calls[0][1] == TENANT


@pytest.mark.parametrize("flag", [True, False])
def test_it_returns_the_stored_values(flag):
    settings, _ = _settings(_answer(grants=flag, limit=7))
    assert settings.tenant_wide_grants_allowed(TENANT) is flag
    assert settings.max_collections(TENANT) == 7


def test_it_unwraps_a_data_envelope():
    settings, _ = _settings({"data": _answer(grants=False, limit=3)})
    assert settings.tenant_wide_grants_allowed(TENANT) is False
    assert settings.max_collections(TENANT) == 3


def test_a_missing_value_gets_the_defaults():
    settings, _ = _settings({"collections": {}})
    assert settings.tenant_wide_grants_allowed(TENANT) is True
    assert settings.max_collections(TENANT) == DEFAULT_MAX_COLLECTIONS


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"collections": "x"},
        RuntimeError("boom"),
        {"collections": {"tenantWideGrantsEnabled": "yes"}},
    ],
)
def test_a_failed_or_unreadable_read_turns_grants_off_and_keeps_the_default_quota(answer):
    settings, _ = _settings(answer)
    assert settings.tenant_wide_grants_allowed(TENANT) is False
    assert settings.max_collections(TENANT) == DEFAULT_MAX_COLLECTIONS


def test_it_is_off_when_the_platform_url_is_not_configured():
    settings, calls = _settings(_answer(), configured=False)
    assert settings.tenant_wide_grants_allowed(TENANT) is False
    assert calls == []


def test_an_answer_is_cached_for_60_seconds_and_a_failure_for_5():
    clock = _Clock()
    settings, calls = _settings(_answer(), clock)
    settings.tenant_wide_grants_allowed(TENANT)
    settings.max_collections(TENANT)
    assert len(calls) == 1
    clock.now += CACHE_TTL_SECONDS + 1
    settings.tenant_wide_grants_allowed(TENANT)
    assert len(calls) == 2

    failing, fcalls = _settings(None, clock)
    failing.tenant_wide_grants_allowed(TENANT)
    clock.now += ERROR_TTL_SECONDS - 1
    failing.tenant_wide_grants_allowed(TENANT)
    assert len(fcalls) == 1
    clock.now += 2
    failing.tenant_wide_grants_allowed(TENANT)
    assert len(fcalls) == 2


def test_the_container_builds_the_api_reader_and_never_the_config_table_reader(monkeypatch):
    container._cache.pop("tenant_settings", None)
    try:
        assert isinstance(container.build_tenant_settings(), TenantsApiSettings)
    finally:
        container._cache.pop("tenant_settings", None)
