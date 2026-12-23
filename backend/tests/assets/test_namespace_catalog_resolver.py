"""Segment namespace display-overlay resolver.

Two properties matter, and they pull in opposite directions:

1. **Every failure degrades to an empty catalog.** Lane names and colours are
   decoration; a timeout, 5xx, 403 or unset base URL must leave lanes rendering
   their derived names rather than fail the marker-bar read.
2. **It is cached per tenant.** One asset with twelve lanes must be one
   cross-service call, not twelve — and one tenant's catalog must never be served
   to another.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from infra.namespace_catalog_resolver import (
    CATALOG_CACHE_TTL_SECONDS,
    SegmentNamespaceCatalogResolver,
    _index_records,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, payload=None, raises=None):
        self._payload = payload if payload is not None else _envelope([])
        self._raises = raises
        self.paths: list[str] = []

    def get(self, path):
        self.paths.append(path)
        if self._raises:
            raise self._raises
        return FakeResponse(self._payload)


def _envelope(items):
    return {"data": {"items": items}}


def _record(namespace="audio.transcript", **over):
    rec = {
        "namespace": namespace,
        "displayName": "Transcript",
        "group": "Audio",
        "groupOrder": 2,
        "order": 1,
        "icon": "audio-lines",
        "color": "sky",
    }
    rec.update(over)
    return rec


@pytest.fixture(autouse=True)
def _tenant():
    """Pin the ambient tenant the resolver reads for cache keying."""
    with patch("infra.namespace_catalog_resolver.get_request_context") as ctx:
        ctx.return_value.tenant_id = "t1"
        yield ctx


class TestFetchAndIndex:
    def test_indexes_records_by_namespace(self, _tenant):
        client = FakeClient(_envelope([_record()]))
        resolver = SegmentNamespaceCatalogResolver(http_client=client)
        records = resolver.resolve()
        assert set(records) == {"audio.transcript"}
        assert records["audio.transcript"]["displayName"] == "Transcript"

    def test_requests_the_asset_scope_on_the_segment_plane(self, _tenant):
        """`plane`, not `grain`. A namespace IS a block, and a block declares which family it
        serves (`scope`) and where its rows live (`plane`). `grain` has no V2 counterpart, and
        `GET /schemas/blocks` IGNORES unknown query parameters — so a stale `grain=segment`
        would return the unfiltered list and overlay asset-plane blocks onto the timeline.
        """
        client = FakeClient()
        SegmentNamespaceCatalogResolver(http_client=client).resolve()
        [path] = client.paths
        assert path.startswith("/schemas/blocks")
        assert "scope=asset" in path
        assert "plane=segment" in path
        assert "grain=" not in path

    def test_copies_only_the_fields_the_projection_uses(self, _tenant):
        # A Schema Service field addition must not silently widen this response.
        client = FakeClient(_envelope([_record(secretInternalField="leak me")]))
        records = SegmentNamespaceCatalogResolver(http_client=client).resolve()
        assert "secretInternalField" not in records["audio.transcript"]

    def test_does_not_derive_schema_authority_from_display_latest_major(self, _tenant):
        client = FakeClient(
            _envelope(
                [
                    _record(
                        blockId="transcript",
                        latestMajor=2,
                        schemaBindings=[{"schemaId": "transcript", "major": 2}],
                    )
                ]
            )
        )
        record = SegmentNamespaceCatalogResolver(http_client=client).resolve()["audio.transcript"]
        assert "schemaBindings" not in record
        assert "latestMajor" not in record

    def test_carries_levels_and_color_token_through(self, _tenant):
        levels = {"field": "sentiment", "display": "split", "values": []}
        client = FakeClient(_envelope([_record(levels=levels, colorToken="compliance")]))
        records = SegmentNamespaceCatalogResolver(http_client=client).resolve()
        assert records["audio.transcript"]["levels"] == levels
        assert records["audio.transcript"]["colorToken"] == "compliance"

    def test_the_colour_key_job_becomes_the_records_color_by(self, _tenant):
        # Per-entity colour. The lane's colour key is the field that holds the `color_key`
        # job on its display list; marker bars read it as the record's `colorBy`.
        presentation = {
            "field_display": [
                {"name": "label", "show": "card", "job": "title"},
                {"name": "personId", "show": "hidden", "job": "color_key"},
                {"name": "confidence", "show": "card", "job": "confidence"},
                {"name": "notes", "show": "card", "job": None},
            ]
        }
        client = FakeClient(_envelope([_record(presentation=presentation)]))
        record = SegmentNamespaceCatalogResolver(http_client=client).resolve()["audio.transcript"]
        assert record["colorBy"] == "personId"
        assert record["jobs"] == {
            "title": "label",
            "color_key": "personId",
            "confidence": "confidence",
        }

    def test_a_lane_with_no_colour_key_job_has_no_color_by(self, _tenant):
        presentation = {"field_display": [{"name": "label", "show": "card", "job": "title"}]}
        client = FakeClient(_envelope([_record(presentation=presentation)]))
        record = SegmentNamespaceCatalogResolver(http_client=client).resolve()["audio.transcript"]
        assert "colorBy" not in record
        assert record["jobs"] == {"title": "label"}

    def test_a_stored_color_by_key_is_not_read(self, _tenant):
        client = FakeClient(
            _envelope([_record(colorBy="personId", presentation={"color_by": "personId"})])
        )
        record = SegmentNamespaceCatalogResolver(http_client=client).resolve()["audio.transcript"]
        assert "colorBy" not in record

    def test_skips_records_with_no_namespace(self, _tenant):
        client = FakeClient(_envelope([{"displayName": "orphan"}, _record()]))
        records = SegmentNamespaceCatalogResolver(http_client=client).resolve()
        assert set(records) == {"audio.transcript"}

    def test_skips_non_dict_items(self, _tenant):
        client = FakeClient(_envelope(["nope", None, 7, _record()]))
        records = SegmentNamespaceCatalogResolver(http_client=client).resolve()
        assert set(records) == {"audio.transcript"}


class TestEnvelopeShapes:
    """The envelope helper has changed shape before; lane names must not vanish."""

    @pytest.mark.parametrize(
        "payload",
        [
            {"data": {"items": [_record()]}},
            {"items": [_record()]},
            [_record()],
            {"data": [_record()]},
            {"data": {"namespaces": [_record()]}},
        ],
    )
    def test_reads_every_plausible_list_shape(self, payload):
        assert set(_index_records(payload)) == {"audio.transcript"}

    @pytest.mark.parametrize("payload", [None, "", 7, {}, {"data": {}}, {"data": None}])
    def test_degrades_on_a_shape_it_cannot_read(self, payload):
        assert _index_records(payload) == {}


class TestDegradation:
    @pytest.mark.parametrize(
        "error",
        [RuntimeError("HTTP 500"), TimeoutError("timeout"), ValueError("bad json")],
    )
    def test_any_failure_yields_an_empty_catalog(self, _tenant, error):
        # Decoration, never a gate: the caller then derives labels from the
        # namespace itself.
        resolver = SegmentNamespaceCatalogResolver(http_client=FakeClient(raises=error))
        assert resolver.resolve() == {}

    def test_no_base_url_configured_is_not_an_error(self, _tenant):
        # The normal local/test state. Must not raise and must not log a warning
        # on every request.
        with patch("infra.namespace_catalog_resolver.base_url_configured", return_value=False):
            resolver = SegmentNamespaceCatalogResolver()
            assert resolver.resolve() == {}

    def test_an_empty_base_url_is_treated_as_unconfigured(self, _tenant):
        with (
            patch("infra.namespace_catalog_resolver.base_url_configured", return_value=True),
            patch("infra.namespace_catalog_resolver.get_base_url", return_value=""),
        ):
            resolver = SegmentNamespaceCatalogResolver()
            assert resolver.resolve() == {}


class TestCaching:
    def test_serves_repeat_reads_from_cache(self, _tenant):
        # One asset with twelve lanes must be ONE cross-service call.
        client = FakeClient(_envelope([_record()]))
        resolver = SegmentNamespaceCatalogResolver(http_client=client, clock=FakeClock())
        for _ in range(5):
            resolver.resolve()
        assert len(client.paths) == 1

    def test_refetches_after_the_ttl(self, _tenant):
        client = FakeClient(_envelope([_record()]))
        clock = FakeClock()
        resolver = SegmentNamespaceCatalogResolver(http_client=client, clock=clock)
        resolver.resolve()
        clock.advance(CATALOG_CACHE_TTL_SECONDS + 1)
        resolver.resolve()
        assert len(client.paths) == 2

    def test_holds_the_cache_right_up_to_the_ttl(self, _tenant):
        client = FakeClient(_envelope([_record()]))
        clock = FakeClock()
        resolver = SegmentNamespaceCatalogResolver(http_client=client, clock=clock)
        resolver.resolve()
        clock.advance(CATALOG_CACHE_TTL_SECONDS - 1)
        resolver.resolve()
        assert len(client.paths) == 1

    def test_caches_per_tenant(self, _tenant):
        # A cross-tenant cache hit would leak one tenant's lane names to another.
        client = FakeClient(_envelope([_record()]))
        resolver = SegmentNamespaceCatalogResolver(http_client=client, clock=FakeClock())
        resolver.resolve()
        _tenant.return_value.tenant_id = "t2"
        resolver.resolve()
        assert len(client.paths) == 2

    def test_caches_a_failed_read_too(self, _tenant):
        # Deliberate: an unavailable Schema Service must not turn into a retry
        # storm from every marker-bars request, and the empty result is usable.
        client = FakeClient(raises=RuntimeError("down"))
        resolver = SegmentNamespaceCatalogResolver(http_client=client, clock=FakeClock())
        resolver.resolve()
        resolver.resolve()
        assert len(client.paths) == 1

    def test_default_ttl_is_longer_than_the_config_resolver(self, _tenant):
        # The config resolver is 60s because writeMode gates writes; nothing here
        # gates anything, so the horizon is chosen for churn, not safety.
        from infra.namespace_config_resolver import CONFIG_CACHE_TTL_SECONDS

        assert CATALOG_CACHE_TTL_SECONDS > CONFIG_CACHE_TTL_SECONDS
