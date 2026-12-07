"""Location value object and coordinate parsing — pure Python, no AWS imports.

A *location* on an entity is not one field but a SET of fields that must agree:
an ``address`` string, a ``coordinates`` geoPoint, and the ``country`` /
``countryCode`` / ``region`` / ``timezone`` the point sits in. The seeded
``location`` type (``sch-system-entity-location``) declares them as flat
siblings because the capabilities document cannot see inside a nested object
(see the seeder's comment on ``address``). This module is the ONE place that
knows they belong together, so that:

* an assisted lookup (Amazon Location Service Places) and a manual edit produce
  the same shape — :class:`LocationValue` — and the route writes it as ONE
  namespace patch, so ``address`` and ``coordinates`` can never land in two
  different metadata versions;
* provenance is honest: ``placeId`` / ``placeProvider`` say WHICH looked-up
  place the stored fields came from, and :func:`apply_manual_edit` clears them
  the moment a human overrides the address or the point, because the stored
  value no longer corresponds to that place;
* the "other ways in" — a pasted ``lat, lon`` pair, a Google Maps URL, an EXIF
  GPS tag off the primary asset — all reduce to a :class:`GeoPoint` here, where
  they can be unit-tested without a browser or a Lambda.

The wire shape of ``coordinates`` is the compiled ``geoPoint`` contract
(``schema/domain/compiler.py``): ``{"lat": number, "lon": number}``, both
required, WGS-84 bounds. OpenSearch ``geo_point`` accepts that object natively.

"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any

# ---------------------------------------------------------------------------
# Field names — the seeded location type's flat siblings
# ---------------------------------------------------------------------------

FIELD_ADDRESS = "address"
FIELD_COORDINATES = "coordinates"
FIELD_COUNTRY = "country"
FIELD_COUNTRY_CODE = "countryCode"
FIELD_REGION = "region"
FIELD_LOCALITY = "locality"
FIELD_POSTAL_CODE = "postalCode"
FIELD_TIMEZONE = "timezone"
FIELD_PLACE_ID = "placeId"
FIELD_PLACE_PROVIDER = "placeProvider"
#: The place's granularity as the provider classified it (``Country``, ``Region``,
#: ``Locality``, ``PointAddress``, …) and its extent as a WGS-84 bounding box
#: ``[west, south, east, north]``.
#:
#: These exist because a provider answers a COUNTRY query with a representative
#: POINT — ALS returns Washington DC for "United States" and Paris for "France" —
#: so a map centred on the point alone shows a city and claims it is the country.
#: The extent is the fact that makes the map honest, and the type is what tells a
#: reader (and a future zoom policy) which grain they are looking at.
FIELD_PLACE_TYPE = "placeType"
FIELD_MAP_VIEW = "mapView"
#: The type's own classification field ("Location Type"), shown as the card subtitle,
#: a header badge and a list column. A place lookup never sets it; it is derived from
#: the lookup's ``placeType`` (see :func:`location_type_for`).
FIELD_LOCATION_TYPE = "locationType"

#: Amazon Location ``PlaceType`` → the readable ``locationType`` value. The provider's
#: grain is a precise but technical word ("SubRegion", "PointAddress"); the type field
#: is what a person filters and reads, so it gets the plain one.
LOCATION_TYPE_BY_PLACE_TYPE: dict[str, str] = {
    "Country": "Country",
    "Region": "Region",
    "SubRegion": "County",
    "Locality": "City",
    "District": "District",
    "SubDistrict": "Neighborhood",
    "PostalCode": "Postal area",
    "PointOfInterest": "Point of interest",
    "Street": "Street",
    "Intersection": "Address",
    "Block": "Address",
    "SubBlock": "Address",
    "PointAddress": "Address",
    "InterpolatedAddress": "Address",
}


def location_type_for(place_type: str | None) -> str | None:
    """The readable ``locationType`` for a provider ``placeType``, or ``None``.

    An unknown grain is passed through as written rather than dropped, so a provider
    adding a type still classifies the entity.
    """
    if not place_type or not str(place_type).strip():
        return None
    key = str(place_type).strip()
    return LOCATION_TYPE_BY_PLACE_TYPE.get(key, key)


#: Every field a location write may carry. Anything else in a location patch is
#: rejected at the route: the route exists to keep these siblings consistent,
#: and a stray ``keyArt`` in the same body would ride the atomicity guarantee
#: for free while belonging to a different concern.
LOCATION_FIELDS: frozenset[str] = frozenset(
    {
        FIELD_ADDRESS,
        FIELD_COORDINATES,
        FIELD_COUNTRY,
        FIELD_COUNTRY_CODE,
        FIELD_REGION,
        FIELD_LOCALITY,
        FIELD_POSTAL_CODE,
        FIELD_TIMEZONE,
        FIELD_PLACE_ID,
        FIELD_PLACE_PROVIDER,
        FIELD_PLACE_TYPE,
        FIELD_MAP_VIEW,
    }
)

#: The two fields a human override invalidates provenance for. Changing the
#: country or timezone by hand does not make the place lookup wrong; moving the
#: pin or rewriting the address does.
_PROVENANCE_BEARING_FIELDS: frozenset[str] = frozenset({FIELD_ADDRESS, FIELD_COORDINATES})

#: The provider token stored in ``placeProvider`` for Amazon Location Service
#: Places (v2 ``geo-places``). A closed vocabulary of one today; a second
#: provider adds a token here, not a free-text string on the wire.
PROVIDER_AMAZON_LOCATION = "amazon-location"

LAT_MIN, LAT_MAX = -90.0, 90.0
LON_MIN, LON_MAX = -180.0, 180.0


class InvalidCoordinateError(ValueError):
    """A coordinate that is not a finite WGS-84 point. Routes map it to 400."""


# ---------------------------------------------------------------------------
# GeoPoint
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GeoPoint:
    """A WGS-84 point. Constructed only through :meth:`of` so bounds hold."""

    lat: float
    lon: float

    @classmethod
    def of(cls, lat: Any, lon: Any) -> GeoPoint:
        """Build a point from anything numeric-ish, enforcing finiteness + bounds.

        Raises:
            InvalidCoordinateError: not a number, NaN/inf, or outside WGS-84.
        """
        return cls(_coord(lat, "lat", LAT_MIN, LAT_MAX), _coord(lon, "lon", LON_MIN, LON_MAX))

    @classmethod
    def from_value(cls, value: Any) -> GeoPoint | None:
        """Parse the compiled geoPoint wire shape ``{"lat", "lon"}``; ``None`` if absent.

        ``lat``/``lon`` ONLY — the compiled contract's property names
        (``schema/domain/compiler.py``). ``latitude``/``longitude``/``lng`` are not
        read: they were the frontend's removed legacy string convention, and accepting them here would let a client keep writing a
        shape the map cannot plot and the index cannot map. A value under those
        keys is rejected with a message that names the canonical ones.

        Raises:
            InvalidCoordinateError: present but not a valid point.
        """
        if value is None:
            return None
        if not isinstance(value, dict):
            raise InvalidCoordinateError("coordinates must be an object with lat and lon")
        lat = value.get("lat")
        lon = value.get("lon")
        if lat is None or lon is None:
            raise InvalidCoordinateError(
                "coordinates must carry both lat and lon (not latitude/longitude/lng)"
            )
        return cls.of(lat, lon)

    def to_value(self) -> dict[str, float]:
        """The compiled geoPoint wire shape — canonical keys, floats."""
        return {"lat": self.lat, "lon": self.lon}

    def rounded(self, places: int = 6) -> GeoPoint:
        """~11cm at 6 places; enough for any editorial use and stable to display."""
        return GeoPoint(round(self.lat, places), round(self.lon, places))


def _coord(raw: Any, name: str, lo: float, hi: float) -> float:
    if isinstance(raw, bool):
        raise InvalidCoordinateError(f"{name} must be a number")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidCoordinateError(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise InvalidCoordinateError(f"{name} must be a finite number")
    if value < lo or value > hi:
        raise InvalidCoordinateError(f"{name} must be in [{lo:g}, {hi:g}], got {value}")
    return value


# ---------------------------------------------------------------------------
# LocationValue
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocationValue:
    """The set of location fields, as ONE value.

    Every member is optional: a location entity may know only a name, only an
    address, or only a point. What the value object guarantees is that whatever
    IS known is written together and that provenance is only claimed when it
    is true.
    """

    address: str | None = None
    coordinates: GeoPoint | None = None
    country: str | None = None
    country_code: str | None = None
    region: str | None = None
    locality: str | None = None
    postal_code: str | None = None
    timezone: str | None = None
    place_id: str | None = None
    place_provider: str | None = None
    place_type: str | None = None
    #: ``[west, south, east, north]`` in WGS-84, or ``None``.
    map_view: tuple[float, float, float, float] | None = None
    #: Fields the caller EXPLICITLY set (even to ``None``, meaning "clear"). A
    #: patch only carries these; an unset member is "leave as is". Populated by
    #: :meth:`from_patch`; a value built from a Place carries every field.
    touched: frozenset[str] = field(default=frozenset(), compare=False)

    # -- construction -------------------------------------------------------

    @classmethod
    def from_patch(cls, patch: dict[str, Any]) -> LocationValue:
        """Build from a camelCase wire patch of location fields.

        Only keys in :data:`LOCATION_FIELDS` are accepted; a key present with a
        ``None`` value is a deliberate clear and is recorded in ``touched``.

        Raises:
            ValueError: an unknown field (names it).
            InvalidCoordinateError: a malformed ``coordinates`` value.
        """
        unknown = sorted(set(patch) - LOCATION_FIELDS)
        if unknown:
            raise ValueError(f"not a location field: {', '.join(unknown)}")
        return cls(
            address=_text(patch.get(FIELD_ADDRESS)),
            coordinates=GeoPoint.from_value(patch.get(FIELD_COORDINATES)),
            country=_text(patch.get(FIELD_COUNTRY)),
            country_code=_country_code(patch.get(FIELD_COUNTRY_CODE)),
            region=_text(patch.get(FIELD_REGION)),
            locality=_text(patch.get(FIELD_LOCALITY)),
            postal_code=_text(patch.get(FIELD_POSTAL_CODE)),
            timezone=_text(patch.get(FIELD_TIMEZONE)),
            place_id=_text(patch.get(FIELD_PLACE_ID)),
            place_provider=_text(patch.get(FIELD_PLACE_PROVIDER)),
            place_type=_text(patch.get(FIELD_PLACE_TYPE)),
            map_view=_bbox(patch.get(FIELD_MAP_VIEW)),
            touched=frozenset(patch),
        )

    @classmethod
    def from_amazon_location_place(cls, place: dict[str, Any]) -> LocationValue:
        """Map an Amazon Location Service Places v2 ``Place`` document.

        Reads the ``GetPlace`` / ``Geocode`` / ``ReverseGeocode`` result item
        shape: ``PlaceId``, ``Address.Label``, ``Address.Country.{Code2,Name}``,
        ``Address.Region.Name``, ``Address.Locality``, ``Address.PostalCode``,
        ``Position`` (``[lon, lat]`` — the API is GeoJSON-ordered) and
        ``TimeZone.Name``. Every field is touched, because a lookup REPLACES the
        location rather than nudging one member of it.
        """
        address = place.get("Address") or {}
        country = address.get("Country") or {}
        region = address.get("Region") or {}
        position = place.get("Position")
        point: GeoPoint | None = None
        if isinstance(position, (list, tuple)) and len(position) == 2:
            # GeoJSON order: [longitude, latitude].
            point = GeoPoint.of(position[1], position[0]).rounded()
        timezone = (place.get("TimeZone") or {}).get("Name")
        return cls(
            address=_text(address.get("Label")),
            coordinates=point,
            country=_text(country.get("Name")),
            country_code=_country_code(country.get("Code2")),
            region=_text(region.get("Name")),
            locality=_text(address.get("Locality")),
            postal_code=_text(address.get("PostalCode")),
            timezone=_text(timezone),
            place_id=_text(place.get("PlaceId")),
            place_provider=PROVIDER_AMAZON_LOCATION if place.get("PlaceId") else None,
            place_type=_text(place.get("PlaceType")),
            map_view=_bbox(place.get("MapView")),
            touched=LOCATION_FIELDS,
        )

    # -- serialisation ------------------------------------------------------

    def to_patch(self) -> dict[str, Any]:
        """The camelCase namespace patch — ONLY the touched fields.

        ``None`` for a touched field means "clear it", which the versioned
        metadata write merges as a literal ``null`` — the compiled schema
        does not list any location field as required, so a null passes.
        """
        values: dict[str, Any] = {
            FIELD_ADDRESS: self.address,
            FIELD_COORDINATES: self.coordinates.to_value() if self.coordinates else None,
            FIELD_COUNTRY: self.country,
            FIELD_COUNTRY_CODE: self.country_code,
            FIELD_REGION: self.region,
            FIELD_LOCALITY: self.locality,
            FIELD_POSTAL_CODE: self.postal_code,
            FIELD_TIMEZONE: self.timezone,
            FIELD_PLACE_ID: self.place_id,
            FIELD_PLACE_PROVIDER: self.place_provider,
            FIELD_PLACE_TYPE: self.place_type,
            FIELD_MAP_VIEW: list(self.map_view) if self.map_view else None,
        }
        return {name: value for name, value in values.items() if name in self.touched}

    def to_wire(self) -> dict[str, Any]:
        """Every field, for a lookup RESPONSE (the client sees the whole place)."""
        return {
            FIELD_ADDRESS: self.address,
            FIELD_COORDINATES: self.coordinates.to_value() if self.coordinates else None,
            FIELD_COUNTRY: self.country,
            FIELD_COUNTRY_CODE: self.country_code,
            FIELD_REGION: self.region,
            FIELD_LOCALITY: self.locality,
            FIELD_POSTAL_CODE: self.postal_code,
            FIELD_TIMEZONE: self.timezone,
            FIELD_PLACE_ID: self.place_id,
            FIELD_PLACE_PROVIDER: self.place_provider,
            FIELD_PLACE_TYPE: self.place_type,
            FIELD_MAP_VIEW: list(self.map_view) if self.map_view else None,
        }


def apply_manual_edit(edit: LocationValue) -> LocationValue:
    """The provenance rule: a hand-edited address or point invalidates ``placeId``.

    Applied to a patch the CALLER authored (as opposed to one produced by
    :meth:`LocationValue.from_amazon_location_place`). If the edit touches a
    provenance-bearing field WITHOUT asserting a provenance of its own, the
    stored ``placeId`` / ``placeProvider`` are cleared in the same write. A
    client that applies a suggestion sends the place fields along with the
    address/point, so its provenance survives — it said where the values came
    from. A client that types a new address did not, and the old placeId must
    not keep claiming it.
    """
    touches_provenance_bearing = bool(edit.touched & _PROVENANCE_BEARING_FIELDS)
    asserts_provenance = FIELD_PLACE_ID in edit.touched and edit.place_id is not None
    if not touches_provenance_bearing or asserts_provenance:
        return edit
    # The grain and the extent are the PROVIDER's description of a place, so they go
    # with the provenance: a hand-placed pin is not a `Country`, and the country box
    # that came with the lookup does not describe it. Leaving `mapView` behind would
    # keep fitting the map to a country the point is no longer the centre of.
    return replace(
        edit,
        place_id=None,
        place_provider=None,
        place_type=None,
        map_view=None,
        touched=edit.touched
        | {FIELD_PLACE_ID, FIELD_PLACE_PROVIDER, FIELD_PLACE_TYPE, FIELD_MAP_VIEW},
    )


# ---------------------------------------------------------------------------
# Coordinate parsers — "the other ways in"
# ---------------------------------------------------------------------------

_NUM = r"[-+]?\d+(?:\.\d+)?"
#: ``48.8584, 2.2945`` / ``48.8584 2.2945`` / ``48.8584;2.2945``. A hemisphere
#: letter may TRAIL its number (``33.8568 S``) or LEAD it (``S 33.8568``) —
#: both are in the wild, and a paste that silently failed sent the user to a
#: geocode of a number. :func:`_signed` applies whichever side carried it.
_PAIR_RE = re.compile(
    rf"^\s*(?P<lat_hp>[NSns])?\s*(?P<lat>{_NUM})\s*°?\s*(?P<lat_h>[NSns])?\s*[,;\s]\s*"
    rf"(?P<lon_hp>[EWew])?\s*(?P<lon>{_NUM})\s*°?\s*(?P<lon_h>[EWew])?\s*$"
)
#: Google Maps carries the viewport centre as ``@lat,lon,zoom`` and a pinned
#: place as ``!3dLAT!4dLON`` in the data blob; ``?q=lat,lon`` and
#: ``?query=lat,lon`` are the share/search forms. Apple/OSM/Bing use ``ll=``,
#: ``mlat``/``mlon`` and ``cp=lat~lon``. Checked in that order; the pin
#: (``!3d!4d``) beats the viewport centre because the centre is where the map
#: was LOOKING, not where the place IS.
_URL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"!3d(?P<lat>{_NUM})!4d(?P<lon>{_NUM})"),
    re.compile(rf"[?&](?:q|query|ll|sll|center|destination)=(?P<lat>{_NUM})\s*,\s*(?P<lon>{_NUM})"),
    re.compile(rf"[?&]mlat=(?P<lat>{_NUM})&mlon=(?P<lon>{_NUM})"),
    re.compile(rf"[?&]cp=(?P<lat>{_NUM})~(?P<lon>{_NUM})"),
    re.compile(rf"@(?P<lat>{_NUM}),(?P<lon>{_NUM})"),
    re.compile(rf"#map=\d+/(?P<lat>{_NUM})/(?P<lon>{_NUM})"),
)
#: Plain ``geo:lat,lon`` URI (RFC 5870), the form Android shares.
_GEO_URI_RE = re.compile(rf"^\s*geo:(?P<lat>{_NUM}),(?P<lon>{_NUM})")


def parse_coordinate_text(text: str) -> GeoPoint | None:
    """Turn what a user PASTED into a point, or ``None`` if it is not one.

    Handles, in order: a ``geo:`` URI; a map URL (Google, Apple, OpenStreetMap,
    Bing); a degrees/minutes/seconds pair (``48°51'30.1"N 2°17'40.2"E``); a bare
    ``lat, lon`` pair with optional degree signs and leading or trailing N/S/E/W
    hemisphere letters. Returns ``None`` — never raises — for text that is
    simply not a coordinate (an address the caller should geocode instead).

    DMS is accepted because this module ALREADY reads it from EXIF
    (:func:`_exif_decimal`), so rejecting the same notation typed by a human was
    an inconsistency, not a policy — and DMS is the form Wikipedia and most
    gazetteers put on the clipboard.

    Raises:
        InvalidCoordinateError: the text IS a coordinate but out of WGS-84
            bounds — a typo the user should see, not a silent fall-through to
            geocoding ``"148.85, 2.29"`` as a street address.
    """
    if not text or not text.strip():
        return None
    candidate = text.strip()

    match = _GEO_URI_RE.match(candidate)
    if match:
        return GeoPoint.of(match["lat"], match["lon"]).rounded()

    if "://" in candidate or candidate.startswith("www."):
        for pattern in _URL_PATTERNS:
            match = pattern.search(candidate)
            if match:
                return GeoPoint.of(match["lat"], match["lon"]).rounded()
        return None

    point = _dms_pair(candidate)
    if point is not None:
        return point

    match = _PAIR_RE.match(candidate)
    if match:
        lat = _signed(match["lat"], match["lat_h"] or match["lat_hp"], negative_for="Ss")
        lon = _signed(match["lon"], match["lon_h"] or match["lon_hp"], negative_for="Ww")
        return GeoPoint.of(lat, lon).rounded()
    return None


#: Marks that make a string DMS rather than a decimal pair. Required before the
#: split is attempted, so ``"48.8584 2.2945"`` stays on the decimal path.
_DMS_MARKS = ("°", "'", "\u2032", '"', "\u2033", "deg")


def _dms_pair(text: str) -> GeoPoint | None:
    """A point from a typed degrees/minutes/seconds pair, or ``None``.

    Splits the two halves on a comma/semicolon, or on the boundary after the
    latitude's hemisphere letter (``…30.1"N 2°17'…``), then reuses
    :func:`_exif_decimal` — the same collapse the EXIF path runs, so one notation
    cannot be read two ways.

    Raises:
        InvalidCoordinateError: the halves parse but fall outside WGS-84 bounds,
            same contract as the rest of :func:`parse_coordinate_text`.
    """
    if not any(mark in text for mark in _DMS_MARKS):
        return None

    halves: list[str] = []
    for sep in (",", ";"):
        if sep in text:
            halves = [part.strip() for part in text.split(sep, 1)]
            break
    else:
        split = re.split(r"(?<=[NSns])\s+", text.strip(), maxsplit=1)
        if len(split) == 2:
            halves = [part.strip() for part in split]

    if len(halves) != 2 or not all(halves):
        return None

    lat = _exif_decimal(halves[0])
    lon = _exif_decimal(halves[1])
    if lat is None or lon is None:
        return None
    return GeoPoint.of(lat, lon).rounded()


def _signed(number: str, hemisphere: str | None, *, negative_for: str) -> float:
    value = float(number)
    if hemisphere and hemisphere in negative_for:
        value = -abs(value)
    return value


def geo_point_from_exif(gps: dict[str, Any]) -> GeoPoint | None:
    """A point from an EXIF GPS block, or ``None`` when the tags are absent/unusable.

    Accepts every shape this platform's own extractors emit plus the common
    external ones:

    * exiftool / Pillow-named keys — ``GPSLatitude``, ``GPSLatitudeRef``,
      ``GPSLongitude``, ``GPSLongitudeRef``;
    * libvips-prefixed keys as the ``image-metadata`` node stores them —
      ``exif-ifd3-GPSLatitude`` — with the value in libvips' annotated rational
      string form ``"48/1 51/1 3013/100 (48/1 51/1 3013/100, Rational, 3
      components, 24 bytes)"``;
    * Pillow's raw ``GPSInfo`` IFD keyed by NUMERIC tag id (``1``=LatRef,
      ``2``=Lat, ``3``=LonRef, ``4``=Lon), either as the block itself or nested
      under a ``GPSInfo`` key;
    * values as a signed decimal, a ``(deg, min, sec)`` triple of numbers or of
      ``(num, den)`` rationals, or a ``"48 deg 51' 30.24\\""`` string.

    The ``Ref`` letter applies the sign; a decimal that is ALREADY negative
    keeps its sign even if the Ref is missing. ``None`` rather than an error for
    missing tags: most assets have no GPS, and that is not a fault.
    """
    block = _normalise_gps_block(gps)
    lat_raw = block.get("latitude")
    lon_raw = block.get("longitude")
    if lat_raw is None or lon_raw is None:
        return None
    lat = _exif_decimal(lat_raw)
    lon = _exif_decimal(lon_raw)
    if lat is None or lon is None:
        return None
    lat_ref = str(block.get("latitude_ref") or "").strip().upper()
    lon_ref = str(block.get("longitude_ref") or "").strip().upper()
    if lat_ref.startswith("S"):
        lat = -abs(lat)
    if lon_ref.startswith("W"):
        lon = -abs(lon)
    try:
        return GeoPoint.of(lat, lon).rounded()
    except InvalidCoordinateError:
        return None


#: Pillow's ``GPSInfo`` IFD tag ids → the role they play.
_PILLOW_GPS_TAGS = {1: "latitude_ref", 2: "latitude", 3: "longitude_ref", 4: "longitude"}
#: Key SUFFIXES (case-insensitive) → role. Suffix, because libvips prefixes
#: with ``exif-ifd3-`` and other extractors with ``GPS`` / ``gps_`` / nothing.
_GPS_KEY_ROLES = (
    ("gpslatituderef", "latitude_ref"),
    ("gpslongituderef", "longitude_ref"),
    ("gpslatitude", "latitude"),
    ("gpslongitude", "longitude"),
    ("latituderef", "latitude_ref"),
    ("longituderef", "longitude_ref"),
    ("latitude", "latitude"),
    ("longitude", "longitude"),
)


def _normalise_gps_block(gps: dict[str, Any]) -> dict[str, Any]:
    """Collapse any GPS key spelling to ``latitude`` / ``latitude_ref`` / …"""
    if not isinstance(gps, dict):
        return {}
    nested = gps.get("GPSInfo")
    if isinstance(nested, dict):
        gps = {**gps, **nested}
    out: dict[str, Any] = {}
    for key, value in gps.items():
        if value is None:
            continue
        role: str | None = None
        if isinstance(key, int) or (isinstance(key, str) and key.isdigit()):
            role = _PILLOW_GPS_TAGS.get(int(key))
        elif isinstance(key, str):
            folded = key.lower().replace("_", "").replace("-", "").replace(" ", "")
            for suffix, candidate in _GPS_KEY_ROLES:
                if folded.endswith(suffix):
                    role = candidate
                    break
            # ``lat`` / ``lon`` bare keys (the platform's own wire shape).
            if role is None and folded in ("lat",):
                role = "latitude"
            if role is None and folded in ("lon", "lng"):
                role = "longitude"
        if role is not None and role not in out:
            out[role] = value
    return out


_DMS_RE = re.compile(
    r"^\s*(?P<d>[-+]?\d+(?:\.\d+)?)\s*(?:deg|°)?\s*"
    r"(?:(?P<m>\d+(?:\.\d+)?)\s*['′]?\s*)?"
    r"(?:(?P<s>\d+(?:\.\d+)?)\s*[\"″]?\s*)?"
    r"(?P<h>[NSEWnsew])?\s*$"
)


#: libvips: ``"48/1 51/1 3013/100 (48/1 51/1 3013/100, Rational, 3 components, 24 bytes)"``.
#: The parenthesised annotation is dropped; the leading ``num/den`` tokens are
#: the degrees / minutes / seconds.
_RATIONAL_TOKEN_RE = re.compile(r"^(?P<num>[-+]?\d+(?:\.\d+)?)/(?P<den>\d+(?:\.\d+)?)$")


def _exif_decimal(raw: Any) -> float | None:
    """Collapse any EXIF coordinate representation to signed decimal degrees."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(float(raw)) else None
    if isinstance(raw, str):
        text = raw.split("(", 1)[0].strip()
        tokens = text.split()
        if tokens and all(_RATIONAL_TOKEN_RE.match(tok) for tok in tokens):
            return _exif_decimal(tuple(tok.split("/") for tok in tokens))
        match = _DMS_RE.match(text)
        if not match:
            try:
                return float(text)
            except ValueError:
                return None
        value = abs(float(match["d"])) + float(match["m"] or 0) / 60 + float(match["s"] or 0) / 3600
        if match["d"].startswith("-") or (match["h"] or "").upper() in ("S", "W"):
            value = -value
        return value
    if isinstance(raw, (list, tuple)):
        parts = [_rational(part) for part in raw]
        if not parts or any(part is None for part in parts):
            return None
        d, m, s = (list(parts) + [0.0, 0.0])[:3]  # type: ignore[list-item]
        sign = -1.0 if d < 0 else 1.0
        return sign * (abs(d) + m / 60 + s / 3600)
    return None


def _rational(part: Any) -> float | None:
    """``(num, den)`` → float; a bare number passes through; a Fraction-like too."""
    if isinstance(part, bool):
        return None
    if isinstance(part, (int, float)):
        return float(part)
    if isinstance(part, (list, tuple)) and len(part) == 2:
        try:
            num, den = float(part[0]), float(part[1])
        except (TypeError, ValueError):
            return None
        return None if den == 0 else num / den
    numerator = getattr(part, "numerator", None)
    denominator = getattr(part, "denominator", None)
    if numerator is not None and denominator:
        return float(numerator) / float(denominator)
    return None


# ---------------------------------------------------------------------------
# Small normalisers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    """A WGS-84 ``[west, south, east, north]`` box, or ``None``.

    Rejects anything that is not four finite numbers in range, and rejects a
    degenerate or inverted box (``west == east``, ``south > north``): a bad extent
    would make a map fit to nothing, which is worse than having no extent at all
    and falling back to the point.
    """
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        west, south, east, north = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        return None
    if not (LON_MIN <= west <= LON_MAX and LON_MIN <= east <= LON_MAX):
        return None
    if not (LAT_MIN <= south <= LAT_MAX and LAT_MIN <= north <= LAT_MAX):
        return None
    if south >= north or west == east:
        return None
    return (west, south, east, north)


def _country_code(value: Any) -> str | None:
    """ISO 3166-1 alpha-2, upper-cased; anything else is rejected as ``None``-safe text.

    Places returns ``Code2``; a user may type ``fr``. Both become ``FR``. A
    three-letter or longer token is NOT silently truncated — it is kept verbatim
    so the compiled schema's ``allowedValues`` (if a tenant closes the enum)
    is what rejects it, with a message naming the field.
    """
    text = _text(value)
    if text is None:
        return None
    return text.upper() if len(text) == 2 and text.isalpha() else text
