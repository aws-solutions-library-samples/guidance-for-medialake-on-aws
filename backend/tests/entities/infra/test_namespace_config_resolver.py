"""Entity namespace-config resolver: the namespace rule + TTL cache.

Parity with the assets resolver. An authoritative 404 raises ``NamespaceNotGoverned`` (422); a
block with no usable major raises ``NamespaceNoUsableMajor`` (422); timeouts, 5xx, auth
failures, network errors, unexpected client exceptions and unreadable bodies raise
``SchemaUnavailableError`` (503). Nothing is answered ``direct`` for a namespace that could not
be read.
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
from shared_utilities.namespace_governance import NamespaceNotGoverned, NamespaceNoUsableMajor
from shared_utilities.schema_client import SchemaUnavailableError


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
    # A block with a usable major unless the case says otherwise.
    resp.json.return_value = {"data": {"blockId": "blk-1", "resolvableMajor": 1, **config}}
    client.get.return_value = resp
    return client


def test_authoritative_404_is_not_governed_and_never_direct():
    client = MagicMock()
    client.get.side_effect = HttpNotFoundError(message="not found")
    with pytest.raises(NamespaceNotGoverned) as raised:
        _resolver(client).resolve([], "ungoverned-ns")
    assert (raised.value.status_code, raised.value.error_code) == (
        422,
        "METADATA_NAMESPACE_NOT_GOVERNED",
    )


def test_a_404_is_not_cached():
    client = MagicMock()
    client.get.side_effect = HttpNotFoundError(message="not found")
    resolver = NamespaceConfigWriteModeResolver(http_client=client, ttl_seconds=60)
    with pytest.raises(NamespaceNotGoverned):
        resolver.resolve([], "ns")
    with pytest.raises(NamespaceNotGoverned):
        resolver.resolve([], "ns")
    assert client.get.call_count == 2


@pytest.mark.parametrize(
    "config",
    [
        {"blockId": "b", "activeMajor": None, "resolvableMajor": None},
        {"blockId": "b"},
        {"blockId": "b", "status": "archived", "resolvableMajor": 2},
    ],
    ids=["draft-only", "no-major-keys", "archived"],
)
def test_a_block_with_no_usable_major_is_refused(config):
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {"data": config}
    client.get.return_value = resp
    with pytest.raises(NamespaceNoUsableMajor) as raised:
        _resolver(client).resolve([], "person-core")
    assert raised.value.error_code == "METADATA_NAMESPACE_NO_USABLE_MAJOR"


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
def test_error_shapes_are_unavailable_503(exc):
    client = MagicMock()
    client.get.side_effect = exc
    with pytest.raises(SchemaUnavailableError) as raised:
        _resolver(client).resolve([], "person-core")
    assert (raised.value.status_code, raised.value.error_code) == (503, "SCHEMA_UNAVAILABLE")


def test_no_client_configured_is_unavailable():
    resolver = NamespaceConfigWriteModeResolver(http_client=None, ttl_seconds=0)
    # The base URL now comes from shared_utilities.service_urls, so "not
    # configured" is expressed by that guard rather than a bare os.environ read.
    with (
        patch("infra.namespace_config_resolver.base_url_configured", return_value=False),
        pytest.raises(SchemaUnavailableError),
    ):
        resolver.resolve([], "person-core")


def test_2xx_without_data_body_is_unavailable():
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {}
    client.get.return_value = resp
    with pytest.raises(SchemaUnavailableError):
        _resolver(client).resolve([], "person-core")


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


def test_the_block_scope_is_projected():
    cfg = _resolver(_client_returning({"scope": "entity"})).resolve([], "person-core")
    assert cfg["scope"] == "entity"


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
            "resolvableMajor": 2,
        }
    )
    cfg = _resolver(client).resolve([], "person-core")
    assert cfg["schema_bindings"] == [{"schemaId": "blk-person-core", "major": 2}]


def test_a_deprecated_only_block_binds_to_its_resolvable_major():
    client = _client_returning({"activeMajor": None, "resolvableMajor": 3, "blockId": "blk-pc"})
    cfg = _resolver(client).resolve([], "person-core")
    assert cfg["schema_bindings"] == [{"schemaId": "blk-pc", "major": 3}]


def test_a_malformed_promotion_policy_is_a_503_rather_than_a_500():
    """`AttributeError` is not in the caught set, so an unguarded chained `.get()` here
    would 500 every write to the namespace instead of answering 503."""
    with pytest.raises(SchemaUnavailableError):
        _resolver(_client_returning({"promotionPolicy": "direct"})).resolve([], "person-core")


def test_a_malformed_major_is_a_503():
    client = _client_returning({"promotionPolicy": {"writeMode": "direct"}, "resolvableMajor": "2"})
    with pytest.raises(SchemaUnavailableError):
        _resolver(client).resolve([], "person-core")
