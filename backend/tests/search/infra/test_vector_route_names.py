"""``route_names``: the best-effort channel-label lookup on the search hot path."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from infra import vector_route_gateway as gw


@pytest.fixture(autouse=True)
def _fresh_cache():
    gw._name_cache.clear()
    yield
    gw._name_cache.clear()


def _ok(items):
    return SimpleNamespace(status_code=200, json=lambda: {"data": {"items": items}})


def _lookup(clock: float, **signed):
    with (
        patch.object(gw, "base_url_configured", return_value=True),
        patch.object(gw, "service_url", return_value="https://indexes.test/vector-routes"),
        patch.object(gw.time, "monotonic", return_value=clock),
        patch("infra.sigv4.signed_request", **signed) as call,
    ):
        return gw.route_names("t-1"), call.call_count


def test_names_are_cached_per_tenant_for_the_ttl():
    names, calls = _lookup(0.0, return_value=_ok([{"alias": "a", "name": "A"}]))
    assert (names, calls) == ({"a": "A"}, 1)
    names, calls = _lookup(100.0, return_value=_ok([]))
    assert (names, calls) == ({"a": "A"}, 0)
    _, calls = _lookup(gw._NAME_CACHE_TTL_SECONDS + 1, return_value=_ok([]))
    assert calls == 1


@pytest.mark.parametrize(
    "signed",
    [
        {"side_effect": TimeoutError("slow")},
        {"return_value": SimpleNamespace(status_code=503, json=lambda: {})},
    ],
)
def test_a_failed_lookup_is_not_retried_on_every_search(signed):
    """An Indexes outage must not add the lookup timeout to every query."""
    assert _lookup(0.0, **signed) == ({}, 1)
    assert _lookup(5.0, **signed) == ({}, 0)
    # Retried once the short failure window passes, so labels come back on recovery.
    names, calls = _lookup(
        gw._NAME_FAILURE_TTL_SECONDS + 1, return_value=_ok([{"alias": "a", "name": "A"}])
    )
    assert (names, calls) == ({"a": "A"}, 1)
