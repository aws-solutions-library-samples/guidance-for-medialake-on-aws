"""Entity-view map proxy route.

Pins the proxy contract: it calls Amazon Location with the Lambda's own role
(the browser signs nothing), rewrites the style descriptor's internal URLs to the
same-origin proxy paths, streams tiles/sprites/glyphs, and 404s when no basemap
is configured.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_SRC = str(Path(__file__).resolve().parents[3] / "src" / "entities")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


@pytest.fixture
def maps(monkeypatch):
    """Import the route module with a stubbed boto3 Location client + map name."""
    monkeypatch.setenv("LOCATION_MAP_NAME", "m2-dev-basemap")
    from api.routes import maps_proxy  # noqa: E402

    importlib.reload(maps_proxy)
    client = MagicMock()
    monkeypatch.setattr(maps_proxy, "_location", client)
    monkeypatch.setattr(maps_proxy, "_client", lambda: client)
    return maps_proxy, client


class TestStyleDescriptor:
    def test_rewrites_internal_urls_to_the_proxy(self, maps):
        module, client = maps
        style = {
            "sources": {"esri": {"type": "vector", "tiles": ["https://maps.geo.../{z}/{x}/{y}"]}},
            "sprite": "https://maps.geo.../sprites/sprite",
            "glyphs": "https://maps.geo.../glyphs/{fontstack}/{range}",
        }
        client.get_map_style_descriptor.return_value = {"Blob": json.dumps(style).encode("utf-8")}

        resp = module.get_style_descriptor()
        body = json.loads(resp.body)

        assert resp.status_code == 200
        assert body["sources"]["esri"]["tiles"] == ["/v1/entities/maps/tiles/{z}/{x}/{y}"]
        assert body["sprite"] == "/v1/entities/maps/sprites/sprites"
        assert body["glyphs"] == "/v1/entities/maps/glyphs/{fontstack}/{range}"
        # Privately cacheable per signed-in caller, never across callers.
        assert resp.headers["Cache-Control"] == "private, max-age=300"
        assert resp.headers["Vary"] == "Authorization"

    def test_404_when_unconfigured(self, maps, monkeypatch):
        module, _ = maps
        monkeypatch.delenv("LOCATION_MAP_NAME", raising=False)
        resp = module.get_style_descriptor()
        assert resp.status_code == 404


class TestBinaryAssets:
    def test_tile_is_base64_bytes_from_als(self, maps):
        module, client = maps
        client.get_map_tile.return_value = {
            "Blob": b"\x1a\x2b\x3c",
            "ContentType": "application/x-protobuf",
        }
        resp = module.get_tile("14", "2620", "6333")
        client.get_map_tile.assert_called_once_with(
            MapName="m2-dev-basemap", Z="14", X="2620", Y="6333"
        )
        assert resp.body == b"\x1a\x2b\x3c"
        assert resp.content_type == "application/x-protobuf"

    def test_sprite_json_is_text(self, maps):
        module, client = maps
        client.get_map_sprites.return_value = {
            "Blob": b'{"icon":{}}',
            "ContentType": "application/json",
        }
        resp = module.get_sprites("sprite.json")
        assert json.loads(resp.body) == {"icon": {}}

    def test_glyphs_are_base64(self, maps):
        module, client = maps
        client.get_map_glyphs.return_value = {
            "Blob": b"\x00\x01",
            "ContentType": "application/octet-stream",
        }
        resp = module.get_glyphs("Arial", "0-255.pbf")
        assert resp.body == b"\x00\x01"

    def test_glyph_range_gets_pbf_suffix_for_als(self, maps):
        """MapLibre requests `{range}` WITHOUT an extension (e.g. `0-255`), but ALS
        `GetMapGlyphs` validates `FontUnicodeRange` against `^[0-9]+-[0-9]+\\.pbf$`
        and 400s otherwise — every map label 400'd live until the handler appended
        `.pbf`. Pin the value actually sent to ALS, not just the response body."""
        module, client = maps
        client.get_map_glyphs.return_value = {
            "Blob": b"\x00\x01",
            "ContentType": "application/octet-stream",
        }
        # A font stack MapLibre sends URL-encoded, and a range with no extension.
        resp = module.get_glyphs("Arial%20Bold", "0-255")
        assert resp.body == b"\x00\x01"
        _, kwargs = client.get_map_glyphs.call_args
        assert kwargs["FontStack"] == "Arial Bold"
        assert kwargs["FontUnicodeRange"] == "0-255.pbf"

    def test_glyph_range_pbf_not_doubled(self, maps):
        """A caller that already included `.pbf` must not become `.pbf.pbf`."""
        module, client = maps
        client.get_map_glyphs.return_value = {
            "Blob": b"\x00\x01",
            "ContentType": "application/octet-stream",
        }
        module.get_glyphs("Arial", "0-255.pbf")
        _, kwargs = client.get_map_glyphs.call_args
        assert kwargs["FontUnicodeRange"] == "0-255.pbf"


class TestStaticMap:
    """GET /entities/maps/static — the entity-card map-art render.

    Uses the STANDALONE geo-maps (v2) API: no provisioned Map resource, so it
    works whether or not ``LOCATION_MAP_NAME`` is set. What's pinned: parameter
    validation is a typed 400, sizes/zoom are clamped (a card request must not
    become a poster-render bill), the theme scheme maps to the API's vocabulary,
    and an old runtime SDK degrades to 404 rather than a 500.
    """

    def _arm(self, module, monkeypatch, params: dict, blob: bytes = b"\x89PNG"):
        fake_app = MagicMock()
        fake_app.current_event.query_string_parameters = params
        monkeypatch.setattr(module, "app", fake_app)
        geo = MagicMock()
        geo.get_static_map.return_value = {"Blob": blob, "ContentType": "image/png"}
        monkeypatch.setattr(module, "_geo_maps", geo)
        return geo

    def test_renders_a_png_centred_on_the_coordinate(self, maps, monkeypatch):
        module, _ = maps
        geo = self._arm(module, monkeypatch, {"lon": "-118.3263", "lat": "34.1025"})

        resp = module.get_static_map()

        geo.get_static_map.assert_called_once_with(
            Center="-118.3263,34.1025",
            Zoom=12.0,
            Width=512,
            Height=512,
            Style="Standard",
            ColorScheme="Light",
            FileName="map",
        )
        assert resp.status_code == 200
        assert resp.body == b"\x89PNG"
        # octet-stream, not image/png: API Gateway's base64->binary decode keys
        # on the request Accept, which did not reliably present image/png through
        # CloudFront — the response arrived as base64 text and the <img> could
        # not decode it. octet-stream is the type the tile/sprite routes decode
        # reliably; the browser sniffs the PNG magic bytes regardless of MIME.
        assert resp.content_type == "application/octet-stream"
        # Deterministic for its inputs — long cache like the tile routes.
        assert resp.headers["Cache-Control"] == module._IMMUTABLE_CACHE

    def test_scheme_dark_maps_to_the_api_vocabulary(self, maps, monkeypatch):
        module, _ = maps
        geo = self._arm(module, monkeypatch, {"lon": "2.35", "lat": "48.85", "scheme": "dark"})

        module.get_static_map()

        assert geo.get_static_map.call_args.kwargs["ColorScheme"] == "Dark"

    def test_uses_a_raster_style_that_accepts_colorscheme(self, maps, monkeypatch):
        """The account default style is Satellite, which rejects ColorScheme.
        A themed street map must name Standard explicitly (live 400 otherwise)."""
        module, _ = maps
        geo = self._arm(module, monkeypatch, {"lon": "0", "lat": "0", "scheme": "dark"})

        module.get_static_map()

        kwargs = geo.get_static_map.call_args.kwargs
        assert kwargs["Style"] == "Standard"
        assert kwargs["ColorScheme"] == "Dark"

    def test_filename_is_the_api_required_literal(self, maps, monkeypatch):
        """geo-maps GetStaticMap constrains FileName to ^map(@2x)?$ — it names the
        rendition, not a stored object. A non-matching value (the first cut used
        'card') is a live 400 the browser surfaced, so pin the literal."""
        import re

        module, _ = maps
        geo = self._arm(module, monkeypatch, {"lon": "0", "lat": "0"})

        module.get_static_map()

        fn = geo.get_static_map.call_args.kwargs["FileName"]
        assert re.fullmatch(r"map(@2x)?", fn), f"FileName {fn!r} violates the API contract"

    def test_sizes_and_zoom_are_clamped_not_trusted(self, maps, monkeypatch):
        module, _ = maps
        geo = self._arm(
            module,
            monkeypatch,
            {"lon": "0", "lat": "0", "w": "99999", "h": "1", "zoom": "99"},
        )

        module.get_static_map()

        kwargs = geo.get_static_map.call_args.kwargs
        assert kwargs["Width"] == module._STATIC_MAX_PX
        assert kwargs["Height"] == module._STATIC_MIN_PX
        assert kwargs["Zoom"] == 20.0

    def test_missing_coordinates_are_a_typed_400(self, maps, monkeypatch):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        module, _ = maps
        self._arm(module, monkeypatch, {"lat": "34.1"})

        with pytest.raises(BadRequestError):
            module.get_static_map()

    def test_non_numeric_coordinates_are_a_typed_400(self, maps, monkeypatch):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        module, _ = maps
        self._arm(module, monkeypatch, {"lon": "east-ish", "lat": "34.1"})

        with pytest.raises(BadRequestError):
            module.get_static_map()

    def test_an_sdk_without_geo_maps_degrades_to_404_not_500(self, maps, monkeypatch):
        module, _ = maps
        fake_app = MagicMock()
        fake_app.current_event.query_string_parameters = {"lon": "0", "lat": "0"}
        monkeypatch.setattr(module, "app", fake_app)
        monkeypatch.setattr(module, "_geo_maps_client", lambda: None)

        resp = module.get_static_map()

        assert resp.status_code == 404
