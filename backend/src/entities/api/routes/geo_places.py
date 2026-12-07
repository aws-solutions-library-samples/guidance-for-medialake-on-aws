"""Location lookup — ``/entities/geo/*``.

The assisted half of editing a location. Every route is a same-origin proxy
to Amazon Location Service Places, called with the Lambda's own role (see
``infra/places_gateway.py`` for the auth model and the ``IntendedUse`` rule),
plus one pure parser route for the "other ways in".

Routes (all GET unless noted):

- ``/entities/geo/suggest?q=&lang=&bias=lon,lat&limit=`` — typeahead. Places
  only (no category queries), ``SingleUse``.
- ``/entities/geo/places/{placeId}?lang=`` — resolve one suggestion to the
  full :class:`LocationValue` the editor prefills. ``Storage``.
- ``/entities/geo/geocode?q=&lang=&bias=&limit=`` — free-text address →
  candidates. ``Storage``.
- ``/entities/geo/reverse?lon=&lat=&lang=`` — pin → nearest address (the pin's
  own coordinates are kept, not the provider's snapped ones). ``Storage``.
- ``POST /entities/geo/parse`` ``{text?: str, exif?: object}`` — what the user
  pasted (``lat, lon``, a map URL, a ``geo:`` URI) or an EXIF GPS block off an
  asset, reduced to a point by ``domain/geo.py``'s parsers. The parsers live
  server-side so the paste flow and the "use the primary asset's GPS" flow
  share ONE tested implementation instead of a TS copy. ``{coordinates: null}``
  when the text is not a coordinate (the client should geocode it instead);
  400 ``GEO-003`` when it IS one but out of WGS-84 bounds.

Errors: 404 ``GEO-001`` when the runtime SDK lacks ``geo-places``; 503
``GEO-002`` when ALS denies the call (names the missing IAM action); 400
``GEO-003`` on a malformed coordinate. All three are typed so the UI can say
"lookup is not available here — you can still type the address" rather than
failing the whole editor.

Route paths are literal three-segment ``/entities/geo/...`` and are imported
in ``handler.py`` BEFORE the ``/entities/<entity_id>/<x>`` matchers so an
entity id can never shadow them.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.geo import (
    GeoPoint,
    InvalidCoordinateError,
    geo_point_from_exif,
    parse_coordinate_text,
)
from handler import app, tracer
from infra.places_gateway import (
    DEFAULT_SUGGESTIONS,
    PlacesAccessDenied,
    PlacesGateway,
    PlacesUnavailable,
)
from pydantic import ConfigDict, Field

from shared_utilities import json_response, parse_request_body
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

_gateway = PlacesGateway()

#: ``lang`` is passed through to ALS as a BCP-47 tag. Bounded so a header-sized
#: value cannot ride into the provider call.
_MAX_LANG = 16
#: Without a Language, Amazon Location names each place in its own local language
#: ("Deutschland", "日本") beside English ones, and those names are STORED on the
#: entity and become facet values. One default keeps stored values comparable.
_DEFAULT_LANG = "en"
_MAX_QUERY = 200


def _error(status: int, code: str, message: str) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": code, "message": message}}),
    )


def _not_available() -> Response:
    return _error(404, "GEO-001", "Location lookup is not available in this deployment.")


def _denied(exc: PlacesAccessDenied) -> Response:
    logger.warning("geo-places access denied", extra={"detail": str(exc)})
    return _error(503, "GEO-002", f"Location lookup is not permitted: {exc}")


def _bad_coordinate(exc: InvalidCoordinateError) -> Response:
    return _error(400, "GEO-003", str(exc))


def _params() -> dict[str, str]:
    return app.current_event.query_string_parameters or {}


def _query(params: dict[str, str]) -> str:
    q = (params.get("q") or "").strip()
    if not q:
        raise BadRequestError("q is required")
    return q[:_MAX_QUERY]


def _lang(params: dict[str, str]) -> str:
    lang = (params.get("lang") or "").strip()
    return lang[:_MAX_LANG] or _DEFAULT_LANG


def _limit(params: dict[str, str], default: int) -> int:
    raw = (params.get("limit") or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise BadRequestError("limit must be an integer") from exc


def _bias(params: dict[str, str]) -> GeoPoint | None:
    """``bias=lon,lat`` — the map's current centre, so "Springfield" ranks the
    nearby one first. GeoJSON order on the wire to match the tile routes."""
    raw = (params.get("bias") or "").strip()
    if not raw:
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        raise BadRequestError("bias must be lon,lat")
    return GeoPoint.of(parts[1], parts[0])


def _point_from(params: dict[str, str]) -> GeoPoint:
    lat, lon = params.get("lat"), params.get("lon")
    if not str(lat or "").strip() or not str(lon or "").strip():
        raise BadRequestError("lon and lat are required")
    return GeoPoint.of(lat, lon)


# ---------------------------------------------------------------------------
# Lookup routes
# ---------------------------------------------------------------------------


@app.get("/entities/geo/suggest")
@tracer.capture_method
def suggest_places():
    params = _params()
    query = _query(params)
    try:
        items = _gateway.suggest(
            query,
            bias=_bias(params),
            language=_lang(params),
            max_results=_limit(params, DEFAULT_SUGGESTIONS),
        )
    except InvalidCoordinateError as exc:
        return _bad_coordinate(exc)
    except PlacesUnavailable:
        return _not_available()
    except PlacesAccessDenied as exc:
        return _denied(exc)
    return json_response({"items": items}, convert_case=False)


@app.get("/entities/geo/places/<place_id>")
@tracer.capture_method
def get_place(place_id: str):
    if not place_id.strip():
        raise BadRequestError("placeId is required")
    try:
        value = _gateway.get_place(place_id, language=_lang(_params()))
    except PlacesUnavailable:
        return _not_available()
    except PlacesAccessDenied as exc:
        return _denied(exc)
    return json_response(value.to_wire(), convert_case=False)


@app.get("/entities/geo/geocode")
@tracer.capture_method
def geocode():
    params = _params()
    query = _query(params)
    try:
        values = _gateway.geocode(
            query, bias=_bias(params), language=_lang(params), max_results=_limit(params, 5)
        )
    except InvalidCoordinateError as exc:
        return _bad_coordinate(exc)
    except PlacesUnavailable:
        return _not_available()
    except PlacesAccessDenied as exc:
        return _denied(exc)
    # `matchScore` rides beside the location fields (not inside the value object — it
    # describes the match, not the place). Automated resolution gates on it.
    return json_response(
        {"items": [{**m.location.to_wire(), "matchScore": m.match_score} for m in values]},
        convert_case=False,
    )


@app.get("/entities/geo/reverse")
@tracer.capture_method
def reverse_geocode():
    params = _params()
    try:
        point = _point_from(params)
        value = _gateway.reverse_geocode(point, language=_lang(params))
    except InvalidCoordinateError as exc:
        return _bad_coordinate(exc)
    except PlacesUnavailable:
        return _not_available()
    except PlacesAccessDenied as exc:
        return _denied(exc)
    if value is None:
        # Open ocean / no address: the pin is still a valid location.
        return json_response(
            {"coordinates": point.rounded().to_value(), "address": None}, convert_case=False
        )
    return json_response(value.to_wire(), convert_case=False)


# ---------------------------------------------------------------------------
# Parse — the "other ways in"
# ---------------------------------------------------------------------------


class ParseCoordinateRequest(BaseRequest):
    """One of ``text`` (what the user pasted) or ``exif`` (a GPS IFD off an asset)."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, max_length=2048)
    exif: dict[str, Any] | None = None


@app.post("/entities/geo/parse")
@tracer.capture_method
def parse_coordinate():
    req = parse_request_body(app, ParseCoordinateRequest)
    if req.text is None and req.exif is None:
        raise BadRequestError("one of text or exif is required")
    try:
        point = geo_point_from_exif(req.exif) if req.exif is not None else None
        if point is None and req.text is not None:
            point = parse_coordinate_text(req.text)
    except InvalidCoordinateError as exc:
        return _bad_coordinate(exc)
    return json_response(
        {
            "coordinates": point.to_value() if point else None,
            "source": ("exif" if req.exif is not None and point else "text" if point else None),
        },
        convert_case=False,
    )
