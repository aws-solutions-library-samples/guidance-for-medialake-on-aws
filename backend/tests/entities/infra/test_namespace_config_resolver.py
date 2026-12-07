"""B3.5 — entity namespace-config resolver fail-closed taxonomy + TTL cache.

parity. Each error shape is pinned: authoritative 404 → direct
(ungoverned); timeouts, 5xx, auth failures, network errors, and unexpected
client exceptions all fail closed to candidate (write_mode=None → gate routes to
candidate).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver

from shared_utilities.http_exceptions import (
    HttpNetworkError,
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)


@pytest.fixture(autouse=True)
def _ctx():
    with patch(
        "infra.namespace_config_resolver.get_request_context",
        return_value=MagicMock(tenant_id="t1"),
    ):
        yield


def _resolver(client):
    # ttl 0 so each resolve re-fetches unless we test caching explicitly.
    return NamespaceConfigWriteModeResolver(http_client=client, ttl_seconds=0)


def _client_returning(config):
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {"data": config}
    client.get.return_value = resp
    return client


def test_authoritative_404_resolves_direct():
    client = MagicMock()
    client.get.side_effect = HttpNotFoundError(message="not found")
    cfg = _resolver(client).resolve([], "ungoverned-ns")
    assert cfg["write_mode"] == "direct"


@pytest.mark.parametrize(
    "exc",
    [
        HttpTimeoutError(message="timeout"),
        HttpServerError(message="5xx"),
        HttpUnauthorizedError(message="401"),
        HttpNetworkError(message="conn reset"),
        RuntimeError("unexpected client bug"),
    ],
)
def test_error_shapes_fail_closed_to_candidate(exc):
    client = MagicMock()
    client.get.side_effect = exc
    cfg = _resolver(client).resolve([], "person-core")
    # write_mode None is the gate's fail-closed sentinel (→ candidate).
    assert cfg["write_mode"] is None


def test_no_client_configured_fails_closed():
    resolver = NamespaceConfigWriteModeResolver(http_client=None, ttl_seconds=0)
    # The base URL now comes from shared_utilities.service_urls, so "not
    # configured" is expressed by that guard rather than a bare os.environ read.
    with patch("infra.namespace_config_resolver.base_url_configured", return_value=False):
        cfg = resolver.resolve([], "person-core")
    assert cfg["write_mode"] is None


def test_2xx_without_data_body_fails_closed():
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {}
    client.get.return_value = resp
    cfg = _resolver(client).resolve([], "person-core")
    assert cfg["write_mode"] is None


def test_config_projected_fields_surface():
    # The V2 block-config shape: the four promotion inputs are NESTED under
    # `promotionPolicy`. `versioningEnabled` stays top-level because it governs the
    # instance-version plane rather than the promotion gate.
    client = _client_returning(
        {
            "promotionPolicy": {
                "writeMode": "gated",
                "confidenceThreshold": 0.9,
                "requireCompliant": True,
                "requireDistinctPromoter": True,
            },
            "versioningEnabled": False,
        }
    )
    cfg = _resolver(client).resolve([], "person-core")
    assert cfg["write_mode"] == "gated"
    assert cfg["confidence_threshold"] == 0.9
    assert cfg["require_compliant"] is True
    assert cfg["versioning_enabled"] is False
    assert cfg["require_distinct_promoter"] is True


def test_short_ttl_cache_hits_within_horizon():
    client = _client_returning({"promotionPolicy": {"writeMode": "review"}})
    ticks = iter([100.0, 130.0])  # second read within the 60s TTL
    resolver = NamespaceConfigWriteModeResolver(
        http_client=client, ttl_seconds=60, clock=lambda: next(ticks)
    )
    resolver.resolve([], "person-core")
    resolver.resolve([], "person-core")
    assert client.get.call_count == 1  # second read served from cache


def test_cache_expires_after_ttl():
    client = _client_returning({"promotionPolicy": {"writeMode": "review"}})
    ticks = iter([100.0, 200.0])  # second read is past the 60s TTL
    resolver = NamespaceConfigWriteModeResolver(
        http_client=client, ttl_seconds=60, clock=lambda: next(ticks)
    )
    resolver.resolve([], "person-core")
    resolver.resolve([], "person-core")
    assert client.get.call_count == 2  # re-fetched after expiry


def test_the_binding_is_derived_from_the_block_and_active_major():
    """V2 has no `schemaBindings` — a namespace IS a block.

    So the binding the write path consumes is derived from the two facts the config returns
    rather than read off the wire, which removes the possibility of a stored list disagreeing
    with the block that actually governs the namespace.
    """
    client = _client_returning(
        {
            "promotionPolicy": {"writeMode": "direct"},
            "blockId": "blk-person-core",
            "activeMajor": 2,
        }
    )
    cfg = _resolver(client).resolve([], "person-core")
    assert cfg["schema_bindings"] == [{"schemaId": "blk-person-core", "major": 2}]


def test_no_active_major_yields_no_binding():
    cfg = _resolver(_client_returning({"promotionPolicy": {"writeMode": "direct"}})).resolve(
        [], "person-core"
    )
    assert cfg["schema_bindings"] == []


def test_a_malformed_promotion_policy_fails_closed_rather_than_500ing():
    """`AttributeError` is not in the caught set, so an unguarded chained `.get()` here
    would 500 every write to the namespace instead of routing it to candidate."""
    from infra.namespace_config_resolver import _FAIL_CLOSED

    cfg = _resolver(_client_returning({"promotionPolicy": "direct"})).resolve([], "person-core")
    assert cfg == dict(_FAIL_CLOSED)


def test_a_malformed_active_major_fails_closed():
    from infra.namespace_config_resolver import _FAIL_CLOSED

    client = _client_returning(
        {
            "promotionPolicy": {"writeMode": "direct"},
            "blockId": "blk-person-core",
            "activeMajor": "2",
        }
    )
    assert _resolver(client).resolve([], "person-core") == dict(_FAIL_CLOSED)
