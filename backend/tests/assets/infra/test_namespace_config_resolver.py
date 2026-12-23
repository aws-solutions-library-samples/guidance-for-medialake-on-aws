"""Namespace-config resolver: the namespace rule + TTL cache.

Each shape is pinned: an authoritative 404 raises ``NamespaceNotGoverned`` (422); a block with
no usable major raises ``NamespaceNoUsableMajor`` (422); timeouts, 5xx, auth failures, network
errors, unexpected client exceptions and unreadable bodies raise ``SchemaUnavailableError``
(503). Nothing is ever answered ``direct`` for a namespace the resolver could not read.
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
    """A schema client answering a block that has a usable major unless ``config`` says not."""
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {"data": {"blockId": "blk-1", "resolvableMajor": 1, **config}}
    client.get.return_value = resp
    return client


def test_authoritative_404_is_not_governed_and_never_direct():
    client = MagicMock()
    client.get.side_effect = HttpNotFoundError(message="not found")
    with pytest.raises(NamespaceNotGoverned) as raised:
        _resolver(client).resolve([], "no-block-ns")
    assert (raised.value.status_code, raised.value.error_code) == (
        422,
        "METADATA_NAMESPACE_NOT_GOVERNED",
    )
    assert raised.value.field == "no-block-ns"


def test_a_404_is_not_cached_so_a_block_published_next_is_seen():
    client = MagicMock()
    client.get.side_effect = HttpNotFoundError(message="not found")
    resolver = NamespaceConfigWriteModeResolver(http_client=client, ttl_seconds=60)
    with pytest.raises(NamespaceNotGoverned):
        resolver.resolve([], "ns")
    client.get.side_effect = None
    resp = MagicMock()
    resp.json.return_value = {"data": {"blockId": "b", "resolvableMajor": 1}}
    client.get.return_value = resp
    assert resolver.resolve([], "ns")["write_mode"] == "direct"


@pytest.mark.parametrize(
    "config",
    [
        {"blockId": "b", "activeMajor": None, "resolvableMajor": None},  # draft only
        {"blockId": "b"},
        {"blockId": "b", "status": "archived", "resolvableMajor": 2, "activeMajor": None},
    ],
    ids=["draft-only", "no-major-keys", "archived"],
)
def test_a_block_with_no_usable_major_is_refused(config):
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {"data": config}
    client.get.return_value = resp
    with pytest.raises(NamespaceNoUsableMajor) as raised:
        _resolver(client).resolve([], "ns")
    assert (raised.value.status_code, raised.value.error_code) == (
        422,
        "METADATA_NAMESPACE_NO_USABLE_MAJOR",
    )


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
        _resolver(client).resolve([], "ns")
    assert (raised.value.status_code, raised.value.error_code) == (503, "SCHEMA_UNAVAILABLE")


def test_no_client_configured_is_unavailable():
    resolver = NamespaceConfigWriteModeResolver(http_client=None, ttl_seconds=0)
    # The base URL now comes from shared_utilities.service_urls, so "not
    # configured" is expressed by that guard rather than a bare os.environ read.
    with (
        patch("infra.namespace_config_resolver.base_url_configured", return_value=False),
        pytest.raises(SchemaUnavailableError),
    ):
        resolver.resolve([], "ns")


def test_2xx_without_data_body_is_unavailable():
    client = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {}
    client.get.return_value = resp
    with pytest.raises(SchemaUnavailableError):
        _resolver(client).resolve([], "ns")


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
    cfg = _resolver(client).resolve([], "ns")
    assert cfg["write_mode"] == "gated"
    assert cfg["confidence_threshold"] == 0.9
    assert cfg["require_compliant"] is True
    assert cfg["versioning_enabled"] is False
    assert cfg["require_distinct_promoter"] is True


@pytest.mark.parametrize(
    ("wire_value", "expected"),
    [("direct", "direct"), (" GATED ", "gated"), ("Review", "review")],
)
def test_write_mode_is_normalized_to_the_closed_vocabulary(wire_value, expected):
    cfg = _resolver(_client_returning({"promotionPolicy": {"writeMode": wire_value}})).resolve(
        [], "ns"
    )
    assert cfg["write_mode"] == expected


@pytest.mark.parametrize("wire_value", [None, "", "publish", 7, ["direct"]])
def test_malformed_write_mode_is_unavailable(wire_value):
    with pytest.raises(SchemaUnavailableError):
        _resolver(_client_returning({"promotionPolicy": {"writeMode": wire_value}})).resolve(
            [], "ns"
        )


def test_grain_segment_namespace_resolves_through_same_client():
    # A segment-plane block resolves through the SAME namespace-config client (keyed only on
    # the namespace name), so the segment write path reads the gate config identically to the
    # asset path. `grain` is projected server-side from the block's plane — V1 stored it, V2
    # derives it — and the segment route still discriminates on exactly this value.
    client = _client_returning(
        {
            "promotionPolicy": {"writeMode": "review", "requireDistinctPromoter": True},
            "grain": "segment",
        }
    )
    cfg = _resolver(client).resolve([], "audio.words")
    assert cfg["write_mode"] == "review"
    assert cfg["grain"] == "segment"
    assert cfg["require_distinct_promoter"] is True
    assert "scope" in cfg


def test_the_block_scope_is_projected():
    cfg = _resolver(_client_returning({"scope": "representation"})).resolve([], "embedded.exif")
    assert cfg["scope"] == "representation"


def test_short_ttl_cache_hits_within_horizon():
    client = _client_returning({"promotionPolicy": {"writeMode": "review"}})
    ticks = iter([100.0, 130.0])  # second read within the 60s TTL
    resolver = NamespaceConfigWriteModeResolver(
        http_client=client, ttl_seconds=60, clock=lambda: next(ticks)
    )
    resolver.resolve([], "ns")
    resolver.resolve([], "ns")
    assert client.get.call_count == 1  # second read served from cache


def test_cache_expires_after_ttl():
    client = _client_returning({"promotionPolicy": {"writeMode": "review"}})
    ticks = iter([100.0, 200.0])  # second read is past the 60s TTL
    resolver = NamespaceConfigWriteModeResolver(
        http_client=client, ttl_seconds=60, clock=lambda: next(ticks)
    )
    resolver.resolve([], "ns")
    resolver.resolve([], "ns")
    assert client.get.call_count == 2  # re-fetched after expiry


# ---------------------------------------------------------------------------
# The resolved shape
# ---------------------------------------------------------------------------
# There is no degraded shape: a resolve either returns the projected config or raises one of
# the three refusals, so a Schema service blip is a 503 and never a candidate write.


def test_resolved_shape_derives_the_binding_from_the_block_and_usable_major():
    """V2 has no `schemaBindings`, and that absence is the design.

    A namespace IS a block, so "which schema governs this namespace" is no longer a
    stored list that can disagree with reality — it is this block, at its newest major that
    still resolves. The resolver projects those two facts into the one-element list the write
    path already consumes.
    """
    client = _client_returning(
        {
            "promotionPolicy": {"writeMode": "direct"},
            "grain": "segment",
            "blockId": "blk-audio-transcript",
            "activeMajor": 1,
            "resolvableMajor": 1,
        }
    )
    cfg = _resolver(client).resolve([], "audio.transcript")
    assert cfg["schema_bindings"] == [{"schemaId": "blk-audio-transcript", "major": 1}]


def test_a_deprecated_only_block_binds_to_its_resolvable_major():
    cfg = _resolver(
        _client_returning({"activeMajor": None, "resolvableMajor": 3, "blockId": "blk-1"})
    ).resolve([], "ns")
    assert cfg["schema_bindings"] == [{"schemaId": "blk-1", "major": 3}]


class TestGranularityPolicyProjection:
    """The camelCase→snake_case seam for the granularity policy.

    The Schema Service emits camelCase; ``domain.segment_units`` reads snake_case. If
    this translation missed a key the policy would silently arrive with that key's
    DEFAULT — and every default is a wrong answer that looks like a working one: no
    ``correlation_fields`` lets a unit span two speakers and over-match, no
    ``phrase_padding_ms`` drops boundary-straddling phrases, no ``aggregate_fields``
    leaves a numeric multi-valued so a range filter matches on any member.

    Asserted as an EXACT dict on purpose. A subset check would pass while silently
    tolerating exactly the omission this test exists to catch.
    """

    def test_every_policy_field_survives_the_projection(self):
        from infra.namespace_config_resolver import _gate_cfg_from_config

        cfg = _gate_cfg_from_config(
            {
                "promotionPolicy": {"writeMode": "direct"},
                "grain": "segment",
                "granularity": {
                    "enabled": True,
                    "policyVersion": 7,
                    "targetDurationMs": 20000,
                    "phrasePaddingMs": 5000,
                    "minimumDurationMs": 4000,
                    "maximumDurationMs": 45000,
                    "boundaryStrategy": "source_aligned",
                    "boundarySnapToleranceMs": 1500,
                    "inclusionThreshold": 0.2,
                    "emitPartialFinalUnit": False,
                    "textFields": ["label", "notes"],
                    "correlationFields": ["speaker", "language"],
                    "aggregateFields": {"confidence": "mean"},
                    "memberFields": ["timerange"],
                },
            }
        )
        assert cfg["granularity"] == {
            "enabled": True,
            "policy_version": 7,
            "target_duration_ms": 20000,
            "phrase_padding_ms": 5000,
            "minimum_duration_ms": 4000,
            "maximum_duration_ms": 45000,
            "boundary_strategy": "source_aligned",
            "boundary_snap_tolerance_ms": 1500,
            "inclusion_threshold": 0.2,
            "emit_partial_final_unit": False,
            "correlation_fields": ["speaker", "language"],
            "aggregate_fields": {"confidence": "mean"},
            "member_fields": ["timerange"],
            # Missing this key leaves chunks structurally correct and searchably
            # inert, which is the defect textFields exists to fix.
            "text_fields": ["label", "notes"],
        }

    def test_the_projected_policy_actually_drives_the_builder(self):
        """End-to-end at the seam: a policy through the projection must produce units.

        A key-name mismatch would leave the builder seeing target 0 — or, worse, no
        correlation fields, which coalesces across speakers and over-matches silently.
        """
        from domain.segment_units import build_units
        from infra.namespace_config_resolver import _gate_cfg_from_config

        cfg = _gate_cfg_from_config(
            {
                "grain": "segment",
                "granularity": {
                    "enabled": True,
                    "targetDurationMs": 20000,
                    "phrasePaddingMs": 5000,
                    "boundaryStrategy": "fixed",
                    "correlationFields": ["speaker"],
                },
            }
        )
        facts = [
            {
                "segment_id": f"s{i}",
                "payload": {
                    "timerange": {
                        "start_time": {"value": i * 5, "rate": 1},
                        "duration": {"value": 1, "rate": 1},
                    },
                    # Two speakers, so the projection's `correlationFields` is load
                    # bearing: dropped, everything coalesces into one unit.
                    "speaker": "sp0" if i < 6 else "sp1",
                },
            }
            for i in range(12)
        ]
        units = build_units(facts, cfg["granularity"])
        assert units, "the projected policy produced no units"
        assert all(u["end_ms"] - u["start_ms"] <= 20000 for u in units)
        speakers = [u["payload"]["speaker"] for u in units]
        assert len(set(speakers)) == 2, "correlation fields did not survive the projection"

    def test_an_absent_policy_projects_to_none_not_a_disabled_default(self):
        from infra.namespace_config_resolver import _gate_cfg_from_config

        assert _gate_cfg_from_config({"grain": "segment"})["granularity"] is None
