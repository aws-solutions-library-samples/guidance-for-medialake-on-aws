"""Location value object + coordinate parsers.

Pins: the compiled geoPoint wire shape; the Places → LocationValue mapping
(GeoJSON ``[lon, lat]`` order, ``Code2`` → ``countryCode``); the provenance
rule (a hand edit of address/point clears ``placeId`` unless the edit asserts
one); and every "other way in" a coordinate can arrive — pasted pair, map URL,
``geo:`` URI, EXIF GPS in each shape seen in the wild.
"""

from __future__ import annotations

from fractions import Fraction

import pytest
from domain.geo import (
    FIELD_ADDRESS,
    FIELD_COORDINATES,
    FIELD_PLACE_ID,
    FIELD_PLACE_PROVIDER,
    LOCATION_FIELDS,
    PROVIDER_AMAZON_LOCATION,
    GeoPoint,
    InvalidCoordinateError,
    LocationValue,
    apply_manual_edit,
    geo_point_from_exif,
    parse_coordinate_text,
)

EIFFEL = {"lat": 48.858370, "lon": 2.294481}


class TestGeoPoint:
    def test_of_enforces_wgs84_bounds(self):
        assert GeoPoint.of("48.8", "2.3") == GeoPoint(48.8, 2.3)
        with pytest.raises(InvalidCoordinateError, match="lat must be in"):
            GeoPoint.of(91, 0)
        with pytest.raises(InvalidCoordinateError, match="lon must be in"):
            GeoPoint.of(0, -181)

    @pytest.mark.parametrize("bad", ["abc", None, float("nan"), float("inf"), True])
    def test_of_rejects_non_numbers(self, bad):
        with pytest.raises(InvalidCoordinateError):
            GeoPoint.of(bad, 0)

    def test_from_value_reads_only_the_compiled_lat_lon_contract(self):
        assert GeoPoint.from_value(EIFFEL).to_value() == EIFFEL
        # The removed legacy spellings are refused, naming the canonical keys.
        for legacy in ({"latitude": 1, "longitude": 2}, {"lat": 1, "lng": 2}):
            with pytest.raises(InvalidCoordinateError, match="not latitude/longitude/lng"):
                GeoPoint.from_value(legacy)

    def test_from_value_none_is_absent_not_error(self):
        assert GeoPoint.from_value(None) is None

    @pytest.mark.parametrize("bad", ["48.8,2.3", [48.8, 2.3], {"lat": 48.8}, {"lon": 2.3}])
    def test_from_value_rejects_non_object_or_half_point(self, bad):
        with pytest.raises(InvalidCoordinateError):
            GeoPoint.from_value(bad)


class TestLocationValueFromPatch:
    def test_only_location_fields_are_accepted(self):
        with pytest.raises(ValueError, match="not a location field: keyArt"):
            LocationValue.from_patch({"address": "x", "keyArt": "y"})

    def test_touched_records_presence_including_explicit_clear(self):
        value = LocationValue.from_patch({"address": None, "region": " Île-de-France "})
        assert value.touched == {"address", "region"}
        assert value.address is None
        assert value.region == "Île-de-France"
        assert value.to_patch() == {"address": None, "region": "Île-de-France"}

    def test_country_code_is_upper_cased_alpha2_only(self):
        assert LocationValue.from_patch({"countryCode": "fr"}).country_code == "FR"
        # Not silently truncated — the schema (if closed) is what rejects it.
        assert LocationValue.from_patch({"countryCode": "FRA"}).country_code == "FRA"

    def test_coordinates_round_trip_in_compiled_shape(self):
        value = LocationValue.from_patch({"coordinates": EIFFEL})
        assert value.to_patch() == {"coordinates": EIFFEL}


class TestLocationValueFromPlace:
    PLACE = {
        "PlaceId": "AQAAAHgA...",
        "PlaceType": "PointOfInterest",
        "Title": "Eiffel Tower",
        "Address": {
            "Label": "Eiffel Tower, 5 Avenue Anatole France, 75007 Paris, France",
            "Country": {"Code2": "FR", "Code3": "FRA", "Name": "France"},
            "Region": {"Code": "IDF", "Name": "Île-de-France"},
            "Locality": "Paris",
            "PostalCode": "75007",
        },
        "Position": [2.294481, 48.858370],  # GeoJSON: [lon, lat]
        "TimeZone": {"Name": "Europe/Paris", "Offset": "+02:00"},
        "MapView": [2.29, 48.85, 2.30, 48.86],
    }

    def test_maps_every_field_and_swaps_geojson_order(self):
        value = LocationValue.from_amazon_location_place(self.PLACE)
        assert value.address.startswith("Eiffel Tower, 5 Avenue")
        assert value.coordinates == GeoPoint(48.85837, 2.294481)
        assert value.country == "France"
        assert value.country_code == "FR"
        assert value.region == "Île-de-France"
        assert value.locality == "Paris"
        assert value.postal_code == "75007"
        assert value.timezone == "Europe/Paris"
        assert value.place_id == "AQAAAHgA..."
        assert value.place_provider == PROVIDER_AMAZON_LOCATION

    def test_maps_the_place_type_and_extent(self):
        """A provider answers a COUNTRY query with a representative POINT (ALS gives
        Washington DC for "United States"), so the extent is what lets a map show the
        country rather than a city inside it."""
        value = LocationValue.from_amazon_location_place(self.PLACE)
        assert value.place_type == "PointOfInterest"
        assert value.map_view == (2.29, 48.85, 2.30, 48.86)
        assert value.to_wire()["mapView"] == [2.29, 48.85, 2.30, 48.86]

    @pytest.mark.parametrize(
        "bad",
        [
            [1, 2, 3],  # not four numbers
            [0, 10, 0, 20],  # zero width
            [0, 30, 10, 20],  # south above north
            [-200, 0, 10, 20],  # out of range
            ["a", 0, 1, 2],  # not numeric
            None,
        ],
    )
    def test_a_bad_extent_is_dropped_rather_than_stored(self, bad):
        """A broken box would make a map fit to nothing — worse than no box, which
        falls back to the point."""
        value = LocationValue.from_amazon_location_place({**self.PLACE, "MapView": bad})
        assert value.map_view is None

    def test_a_lookup_touches_every_field_so_it_replaces_not_nudges(self):
        value = LocationValue.from_amazon_location_place(self.PLACE)
        assert value.touched == LOCATION_FIELDS
        assert set(value.to_patch()) == LOCATION_FIELDS

    def test_missing_members_are_none_and_provider_follows_place_id(self):
        value = LocationValue.from_amazon_location_place({"Position": [2.0, 48.0]})
        assert value.address is None
        assert value.place_id is None
        assert value.place_provider is None
        assert value.coordinates == GeoPoint(48.0, 2.0)


class TestApplyManualEdit:
    def test_hand_edited_address_clears_place_provenance(self):
        edit = LocationValue.from_patch({FIELD_ADDRESS: "Somewhere else"})
        out = apply_manual_edit(edit)
        # The grain and the extent are the PROVIDER's description of the place, so they
        # are cleared with the provenance: a hand-typed address is not a `Country`, and
        # the country box that came with the lookup does not describe it.
        assert out.to_patch() == {
            FIELD_ADDRESS: "Somewhere else",
            FIELD_PLACE_ID: None,
            FIELD_PLACE_PROVIDER: None,
            "placeType": None,
            "mapView": None,
        }

    def test_moved_pin_clears_place_provenance(self):
        out = apply_manual_edit(LocationValue.from_patch({FIELD_COORDINATES: EIFFEL}))
        assert out.place_id is None
        assert FIELD_PLACE_ID in out.touched and FIELD_PLACE_PROVIDER in out.touched
        # A moved pin also drops the provider's grain and extent.
        assert out.place_type is None and out.map_view is None
        assert {"placeType", "mapView"} <= out.touched

    def test_editing_country_or_timezone_leaves_provenance_alone(self):
        out = apply_manual_edit(LocationValue.from_patch({"timezone": "Europe/Paris"}))
        assert out.to_patch() == {"timezone": "Europe/Paris"}

    def test_an_applied_suggestion_keeps_the_provenance_it_asserts(self):
        edit = LocationValue.from_patch(
            {FIELD_ADDRESS: "Eiffel Tower", FIELD_COORDINATES: EIFFEL, FIELD_PLACE_ID: "p-1"}
        )
        assert apply_manual_edit(edit) is edit

    def test_explicitly_clearing_place_id_alongside_an_edit_is_honoured(self):
        edit = LocationValue.from_patch({FIELD_ADDRESS: "x", FIELD_PLACE_ID: None})
        out = apply_manual_edit(edit)
        assert out.to_patch()[FIELD_PLACE_ID] is None
        assert out.to_patch()[FIELD_PLACE_PROVIDER] is None


class TestParseCoordinateText:
    @pytest.mark.parametrize(
        "text",
        [
            "48.858370, 2.294481",
            "48.858370,2.294481",
            "48.858370 2.294481",
            "48.858370; 2.294481",
            "48.858370° N, 2.294481° E",
            "48.85837N 2.294481E",
            "geo:48.858370,2.294481",
            "https://www.google.com/maps/place/Eiffel+Tower/@48.8583701,2.2944813,17z/data=!3d48.858370!4d2.294481",
            "https://www.google.com/maps?q=48.858370,2.294481",
            "https://www.google.com/maps/search/?api=1&query=48.858370,2.294481",
            "https://maps.apple.com/?ll=48.858370,2.294481",
            "https://www.openstreetmap.org/?mlat=48.858370&mlon=2.294481#map=17/48.858370/2.294481",
            "https://www.openstreetmap.org/#map=17/48.858370/2.294481",
            "https://www.bing.com/maps?cp=48.858370~2.294481",
        ],
    )
    def test_every_paste_shape_resolves_to_the_same_point(self, text):
        assert parse_coordinate_text(text) == GeoPoint(48.85837, 2.294481)

    def test_google_pin_beats_viewport_centre(self):
        url = "https://www.google.com/maps/place/X/@40.0,-70.0,12z/data=!3d48.858370!4d2.294481"
        assert parse_coordinate_text(url) == GeoPoint(48.85837, 2.294481)

    def test_southern_and_western_hemispheres_are_negative(self):
        assert parse_coordinate_text("33.8688 S, 151.2093 E") == GeoPoint(-33.8688, 151.2093)
        assert parse_coordinate_text("40.7128 N 74.0060 W") == GeoPoint(40.7128, -74.006)

    @pytest.mark.parametrize("text", ["", "   ", "Paris, France", "https://example.com/no-coords"])
    def test_non_coordinates_are_none_not_errors(self, text):
        assert parse_coordinate_text(text) is None

    def test_a_coordinate_out_of_bounds_is_an_error_not_a_fallthrough(self):
        with pytest.raises(InvalidCoordinateError):
            parse_coordinate_text("148.85, 2.29")


class TestGeoPointFromExif:
    def test_signed_decimals(self):
        assert geo_point_from_exif({"GPSLatitude": -33.8688, "GPSLongitude": 151.2093}) == GeoPoint(
            -33.8688, 151.2093
        )

    def test_dms_number_triples_with_refs(self):
        gps = {
            "GPSLatitude": (48, 51, 30.132),
            "GPSLatitudeRef": "N",
            "GPSLongitude": (2, 17, 40.1316),
            "GPSLongitudeRef": "E",
        }
        assert geo_point_from_exif(gps) == GeoPoint(48.85837, 2.294481)

    def test_dms_rational_pairs_and_fraction_objects(self):
        gps = {
            "GPSLatitude": ((48, 1), (51, 1), (30132, 1000)),
            "GPSLatitudeRef": "S",
            "GPSLongitude": (Fraction(2), Fraction(17), Fraction(401316, 10000)),
            "GPSLongitudeRef": "W",
        }
        assert geo_point_from_exif(gps) == GeoPoint(-48.85837, -2.294481)

    def test_exiftool_string_form(self):
        gps = {
            "GPSLatitude": "48 deg 51' 30.13\" N",
            "GPSLongitude": "2 deg 17' 40.13\" E",
        }
        point = geo_point_from_exif(gps)
        assert point is not None
        assert abs(point.lat - 48.85837) < 1e-4 and abs(point.lon - 2.294481) < 1e-4

    def test_libvips_prefixed_keys_with_annotated_rational_strings(self):
        """The shape the platform's own ``image-metadata`` node stores."""
        gps = {
            "exif-ifd3-GPSLatitude": "48/1 51/1 3013/100 (48/1 51/1 3013/100, Rational, 3 components, 24 bytes)",
            "exif-ifd3-GPSLatitudeRef": "N (N, ASCII, 2 components, 2 bytes)",
            "exif-ifd3-GPSLongitude": "2/1 17/1 4013/100 (2/1 17/1 4013/100, Rational, 3 components, 24 bytes)",
            "exif-ifd3-GPSLongitudeRef": "E (E, ASCII, 2 components, 2 bytes)",
            "exif-ifd0-Make": "Canon (Canon, ASCII, 6 components, 6 bytes)",
        }
        point = geo_point_from_exif(gps)
        assert point is not None
        assert abs(point.lat - 48.858369) < 1e-5 and abs(point.lon - 2.294481) < 1e-5

    def test_pillow_gpsinfo_numeric_tag_ids_nested_or_flat(self):
        info = {1: "S", 2: (33.0, 52.0, 7.68), 3: "E", 4: (151.0, 12.0, 33.48)}
        expected = GeoPoint(-33.868800, 151.209300)
        assert geo_point_from_exif({"GPSInfo": info}) == expected
        assert geo_point_from_exif(info) == expected
        # JSON round-trips turn the int tag ids into strings.
        assert geo_point_from_exif({str(k): v for k, v in info.items()}) == expected

    def test_missing_or_broken_tags_are_none(self):
        assert geo_point_from_exif({}) is None
        assert geo_point_from_exif({"GPSLatitude": "garbage", "GPSLongitude": 1}) is None
        assert geo_point_from_exif({"GPSLatitude": ((1, 0),), "GPSLongitude": 1}) is None
        assert geo_point_from_exif({"GPSLatitude": 95, "GPSLongitude": 1}) is None


class TestTypedDmsAndPrefixedHemispheres:
    """Shapes a person actually pastes, found missing by post-deploy testing.

    DMS mattered because this module already reads DMS from EXIF, so the same
    notation typed by a human being rejected was an inconsistency rather than a
    decision — and DMS is what Wikipedia and most gazetteers put on the clipboard.
    """

    @pytest.mark.parametrize(
        ("text", "lat", "lon"),
        [
            # Prime/double-prime and ASCII quote forms, comma-separated or not.
            ("48\u00b051'30.1\"N 2\u00b017'40.2\"E", 48.858361, 2.2945),
            ("48\u00b051'30.1\"N, 2\u00b017'40.2\"E", 48.858361, 2.2945),
            ("48\u00b051\u203230\u2033N 2\u00b017\u203240\u2033E", 48.858333, 2.294444),
            # "deg" spelled out, and a western/negative longitude.
            ("40 deg 44' 54.36\" N, 73 deg 59' 8.36\" W", 40.748433, -73.985656),
            # Southern hemisphere from DMS.
            ("33\u00b051'24.5\"S, 151\u00b012'54.5\"E", -33.856806, 151.215139),
        ],
    )
    def test_typed_dms_pairs(self, text, lat, lon):
        point = parse_coordinate_text(text)
        assert point is not None
        assert point.lat == pytest.approx(lat, abs=1e-6)
        assert point.lon == pytest.approx(lon, abs=1e-6)

    @pytest.mark.parametrize(
        ("text", "lat", "lon"),
        [
            ("S 33.8568, E 151.2153", -33.8568, 151.2153),
            ("N 48.8584, W 2.2945", 48.8584, -2.2945),
            # Trailing form must keep working — it is the one that already shipped.
            ("33.8568 S, 151.2153 E", -33.8568, 151.2153),
        ],
    )
    def test_hemisphere_may_lead_or_trail(self, text, lat, lon):
        point = parse_coordinate_text(text)
        assert point is not None
        assert (point.lat, point.lon) == (lat, lon)

    def test_a_decimal_pair_is_not_mistaken_for_dms(self):
        """No degree marks, so it must stay on the decimal path."""
        point = parse_coordinate_text("48.8584 2.2945")
        assert point is not None and (point.lat, point.lon) == (48.8584, 2.2945)

    def test_an_address_still_falls_through_to_geocoding(self):
        assert parse_coordinate_text("Eiffel Tower, Paris") is None
        assert parse_coordinate_text("12 Rue de l'Eglise") is None

    def test_out_of_bounds_dms_is_refused_not_ignored(self):
        """Same contract as the decimal path: a typo the user must see."""
        with pytest.raises(InvalidCoordinateError):
            parse_coordinate_text("91\u00b00'0\"N 0\u00b00'0\"E")
