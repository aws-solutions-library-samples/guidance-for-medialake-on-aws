"""Entity-view map proxy — GET /entities/maps/*.

Proxies Amazon Location Service basemap requests through the entities API so the
browser never signs SigV4 and never holds AWS credentials: MapLibre calls these
same-origin ``/v1/entities/maps/*`` paths with its ordinary Cognito Bearer token
(the standard API client), and this handler calls ALS with the Lambda's own role
(``geo:GetMap*``).

Routes:
- ``GET /entities/maps/style-descriptor`` — the MapLibre style JSON, with its
  internal ``sources``/``sprite``/``glyphs`` URLs REWRITTEN to the proxy paths
  below so every subsequent fetch also comes back through the API.
- ``GET /entities/maps/tiles/{z}/{x}/{y}`` — a vector tile (protobuf bytes).
- ``GET /entities/maps/sprites/{file}`` — sprite sheet (``.json`` or ``.png``).
- ``GET /entities/maps/glyphs/{fontstack}/{range}`` — a glyph PBF range.
- ``GET /entities/maps/static?lon&lat&zoom&w&h&scheme`` — one rendered PNG,
  via the STANDALONE ``geo-maps`` GetStaticMap API (Feature: entity-cards map
  art). Unlike the tile routes it needs no provisioned Map resource — the v2
  API renders its built-in styles — so it works independently of
  ``LOCATION_MAP_NAME``. Location entity CARDS use it: a grid cannot afford a
  WebGL MapLibre instance per cell, but it can afford one cached ``<img>``-
  sized PNG per distinct coordinate.

The basemap name comes from ``LOCATION_MAP_NAME`` — the deterministic
``{prefix}-{env}-basemap`` the entity service stack sets directly in this
Lambda's environment, matching what CoreStack provisions. Absent → 404, and the
card keeps its provider-pending placeholder.

Binary responses are base64-encoded; the shared API Gateway declares the matching
binary media types so API Gateway returns raw bytes to the browser.

Caching: tiles/sprites/glyphs are immutable per map version, so they carry a long
``Cache-Control``; the style descriptor is short-lived because it embeds the
(relative) proxy URLs and the active map config.
"""

import json
import os
from urllib.parse import unquote

import boto3
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from handler import app

logger = Logger(child=True)

_location = None
_geo_maps = None


def _client():
    global _location
    if _location is None:
        _location = boto3.client("location")
    return _location


def _geo_maps_client():
    """The standalone ``geo-maps`` (v2) client, or ``None`` when the runtime's
    boto3 predates the service — degrade to "not configured" rather than 500,
    exactly like an absent basemap."""
    global _geo_maps
    if _geo_maps is None:
        try:
            _geo_maps = boto3.client("geo-maps")
        except Exception:  # noqa: BLE001 — UnknownServiceError on an old runtime SDK
            logger.warning("geo-maps service unavailable in this runtime's boto3")
            return None
    return _geo_maps


def _map_name() -> str | None:
    name = os.environ.get("LOCATION_MAP_NAME", "").strip()
    return name or None


#: The proxy base every rewritten URL is anchored at. Relative so it works behind
#: CloudFront and any stage prefix without the handler knowing the public host.
_PROXY_BASE = "/v1/entities/maps"

#: Long cache for immutable, version-addressed assets; short for the descriptor.
_IMMUTABLE_CACHE = "public, max-age=86400"
_DESCRIPTOR_CACHE = "private, max-age=300"


def _not_configured() -> Response:
    return Response(
        status_code=404,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": "MAP-001", "message": "No basemap is configured."}}),
    )


def _read_blob(blob) -> bytes:
    """Normalise an ALS response Blob to bytes.

    boto3 returns map assets as a StreamingBody (``.read()``); some paths/tests
    hand back raw bytes already. Handle both without assuming one shape.
    """
    if hasattr(blob, "read"):
        return blob.read()
    if isinstance(blob, (bytes, bytearray)):
        return bytes(blob)
    return bytes(blob)


@app.get("/entities/maps/style-descriptor")
def get_style_descriptor():
    map_name = _map_name()
    if map_name is None:
        return _not_configured()

    result = _client().get_map_style_descriptor(MapName=map_name)
    style = json.loads(_read_blob(result["Blob"]).decode("utf-8"))

    # MapLibre validates the `sprite`/`glyphs` URLs at parse time and REQUIRES an
    # absolute URL for the sprite (it does not run through transformRequest). So
    # emit absolute proxy URLs built from the request's own host/proto — the
    # CloudFront origin the browser is already talking to — rather than relative
    # paths. Tiles work either way but are made absolute too for consistency.
    # MapLibre requires an ABSOLUTE sprite URL at parse time, but this handler
    # cannot know the browser-facing origin (the request Host is the API Gateway
    # host, which is a different origin from the CloudFront UI → CORS). So emit
    # RELATIVE proxy paths here and let the frontend absolutize them against the
    # page origin (see MapTile.transformStyle), which keeps every request
    # same-origin (CSP- and CORS-clean).
    for source in (style.get("sources") or {}).values():
        tiles = source.get("tiles")
        if isinstance(tiles, list):
            source["tiles"] = [f"{_PROXY_BASE}/tiles/{{z}}/{{x}}/{{y}}" for _ in tiles]
    if "sprite" in style:
        # ALS requires the sprite FileName to match ^sprites(@2x)?\.(png|json)$,
        # so the base MapLibre appends `.json`/`.png`/`@2x.png` to must be
        # `.../sprites/sprites` (plural), not `.../sprites/sprite`.
        style["sprite"] = f"{_PROXY_BASE}/sprites/sprites"
    if "glyphs" in style:
        style["glyphs"] = f"{_PROXY_BASE}/glyphs/{{fontstack}}/{{range}}"

    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(style),
        # The descriptor is served to signed-in callers; Vary keys the browser's private
        # cache to the caller, so the next user of the same browser does not get it.
        headers={"Cache-Control": _DESCRIPTOR_CACHE, "Vary": "Authorization"},
    )


def _binary(blob: bytes, content_type: str) -> Response:
    """A binary response. Powertools base64-encodes a BYTES body and sets
    ``isBase64Encoded`` automatically, and the shared API Gateway declares the
    matching binary media types, so API Gateway returns raw bytes to the browser.
    Passing bytes (not a pre-encoded string) is what makes that happen."""
    return Response(
        status_code=200,
        content_type=content_type,
        body=blob,
        headers={"Cache-Control": _IMMUTABLE_CACHE},
    )


@app.get("/entities/maps/tiles/<z>/<x>/<y>")
def get_tile(z: str, x: str, y: str):
    map_name = _map_name()
    if map_name is None:
        return _not_configured()
    result = _client().get_map_tile(MapName=map_name, Z=z, X=x, Y=y)
    return _binary(
        _read_blob(result["Blob"]), result.get("ContentType") or "application/octet-stream"
    )


@app.get("/entities/maps/sprites/<file_name>")
def get_sprites(file_name: str):
    map_name = _map_name()
    if map_name is None:
        return _not_configured()
    result = _client().get_map_sprites(MapName=map_name, FileName=file_name)
    content_type = result.get("ContentType") or "application/octet-stream"
    blob = _read_blob(result["Blob"])
    # The `.json` sprite index is text; sprite `.png` is binary.
    if file_name.endswith(".json"):
        return Response(
            status_code=200,
            content_type=content_types.APPLICATION_JSON,
            body=blob.decode("utf-8"),
            headers={"Cache-Control": _IMMUTABLE_CACHE},
        )
    return _binary(blob, content_type)


@app.get("/entities/maps/glyphs/<font_stack>/<range_name>")
def get_glyphs(font_stack: str, range_name: str):
    map_name = _map_name()
    if map_name is None:
        return _not_configured()
    # Path params arrive URL-encoded (a font stack like "Noto Sans Regular"
    # comes through as "Noto%20Sans%20Regular"); ALS wants the decoded value.
    #
    # MapLibre requests the glyph range WITHOUT the file extension (the style's
    # `glyphs` template ends `{fontstack}/{range}` and MapLibre substitutes
    # `{range}` as e.g. `0-255`), but ALS `GetMapGlyphs` validates
    # `FontUnicodeRange` against `^[0-9]+-[0-9]+\.pbf$` and 400s anything without
    # the `.pbf` suffix — which broke EVERY glyph fetch (observed live: all map
    # labels 400'd and MapLibre fell back to local codepoint rendering). Append
    # it here, tolerant of a caller that already included it.
    unicode_range = unquote(range_name)
    if not unicode_range.endswith(".pbf"):
        unicode_range = f"{unicode_range}.pbf"
    result = _client().get_map_glyphs(
        MapName=map_name,
        FontStack=unquote(font_stack),
        FontUnicodeRange=unicode_range,
    )
    return _binary(
        _read_blob(result["Blob"]), result.get("ContentType") or "application/octet-stream"
    )


# ---------------------------------------------------------------------------
# Static map (entity-card map art)
# ---------------------------------------------------------------------------

#: Rendered-size bounds. The floor is the API's own minimum; the ceiling keeps a
#: card thumbnail request from becoming a poster-render bill.
_STATIC_MIN_PX = 64
_STATIC_MAX_PX = 1024
_STATIC_DEFAULT_PX = 512
_STATIC_DEFAULT_ZOOM = 12.0


def _static_param(params: dict, key: str, *, default: float, lo: float, hi: float) -> float:
    """Parse one numeric query param, clamped to [lo, hi]. Typed 400 on garbage."""
    raw = params.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise BadRequestError(f"{key} must be a number") from exc
    return min(max(value, lo), hi)


@app.get("/entities/maps/static")
def get_static_map():
    """One rendered map PNG centred on a coordinate — the card-art tile.

    Query: ``lon``/``lat`` (required), ``zoom`` (default 12), ``w``/``h``
    (default 512, clamped 64–1024), ``scheme`` (``light``/``dark`` — matches
    the app theme so a map card is not a white hole in a dark grid).

    Deterministic for its inputs, so it carries the long cache the tile routes
    use; the browser fetches it once per distinct coordinate per session.

    Raises:
        BadRequestError: 400 on a missing or non-numeric coordinate.
    """
    params = app.current_event.query_string_parameters or {}
    if not str(params.get("lon", "")).strip() or not str(params.get("lat", "")).strip():
        raise BadRequestError("lon and lat are required")
    lon = _static_param(params, "lon", default=0.0, lo=-180.0, hi=180.0)
    lat = _static_param(params, "lat", default=0.0, lo=-90.0, hi=90.0)
    zoom = _static_param(params, "zoom", default=_STATIC_DEFAULT_ZOOM, lo=1.0, hi=20.0)
    width = int(
        _static_param(params, "w", default=_STATIC_DEFAULT_PX, lo=_STATIC_MIN_PX, hi=_STATIC_MAX_PX)
    )
    height = int(
        _static_param(params, "h", default=_STATIC_DEFAULT_PX, lo=_STATIC_MIN_PX, hi=_STATIC_MAX_PX)
    )
    scheme = "Dark" if str(params.get("scheme", "")).strip().lower() == "dark" else "Light"

    client = _geo_maps_client()
    if client is None:
        return _not_configured()

    result = client.get_static_map(
        # The v2 API centres on a "longitude,latitude" string. FileName is a URI
        # segment the API constrains to ^map(@2x)?$ — it names the rendition, not
        # a stored object, so it is the literal ``map`` (``map@2x`` = retina).
        Center=f"{lon},{lat}",
        Zoom=zoom,
        Width=width,
        Height=height,
        # ``Standard`` explicitly: the account default is ``Satellite``, and the
        # API rejects ColorScheme on Satellite ("must not be set when Style has
        # value Satellite"). A location card wants a light/dark street map that
        # matches the app theme, not imagery — so name the raster style that
        # honours ColorScheme.
        Style="Standard",
        ColorScheme=scheme,
        FileName="map",
    )
    # Return as application/octet-stream, NOT image/png. Both are in the API's
    # binaryMediaTypes, but API Gateway's base64→binary decode keys on the
    # REQUEST Accept matching a configured type, and the ky client's request did
    # not reliably present image/png through CloudFront — the response came back
    # as undecoded base64 text and the <img> could not decode it. octet-stream is
    # the type the working tile/sprite routes use and it decodes reliably; the
    # browser sniffs the PNG magic bytes and renders it regardless of the MIME.
    return _binary(_read_blob(result["Blob"]), "application/octet-stream")
