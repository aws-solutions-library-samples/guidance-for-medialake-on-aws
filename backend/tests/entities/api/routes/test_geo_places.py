"""``/entities/geo/*`` lookup + parse routes.

Pins the proxy contract: the browser sends ordinary API calls, the route calls
the Places gateway with the Lambda's role, and the three typed degradations
(GEO-001 unavailable, GEO-002 denied, GEO-003 malformed coordinate) come back
as such rather than as 500s. The parse route is the shared "other ways in" —
pasted text and EXIF — through the domain parsers.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import api.handler  # noqa: F401
import pytest
from domain.geo import GeoPoint, LocationValue
from infra.places_gateway import PlacesAccessDenied, PlacesUnavailable


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")


def _event(method, path, *, query=None, body=None, path_params=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event, lambda_context):
    from api.handler import handler

    resp = handler(event, lambda_context)
    return resp["statusCode"], json.loads(resp["body"])


PLACE_VALUE = LocationValue(
    address="Eiffel Tower, Paris, France",
    coordinates=GeoPoint(48.85837, 2.294481),
    country="France",
    country_code="FR",
    region="Île-de-France",
    locality="Paris",
    postal_code="75007",
    timezone="Europe/Paris",
    place_id="p-eiffel",
    place_provider="amazon-location",
)


class TestSuggest:
    @patch("routes.geo_places._gateway")
    def test_passes_query_bias_lang_limit_and_returns_items(self, gateway, lambda_context):
        gateway.suggest.return_value = [{"placeId": "p-1", "title": "Eiffel Tower"}]
        status, body = _call(
            _event(
                "GET",
                "/entities/geo/suggest",
                query={"q": "eiffel", "bias": "2.35,48.85", "lang": "fr", "limit": "3"},
            ),
            lambda_context,
        )
        assert status == 200
        assert body["data"]["items"] == [{"placeId": "p-1", "title": "Eiffel Tower"}]
        kwargs = gateway.suggest.call_args.kwargs
        assert gateway.suggest.call_args.args == ("eiffel",)
        assert kwargs["bias"] == GeoPoint(48.85, 2.35)
        assert kwargs["language"] == "fr"
        assert kwargs["max_results"] == 3

    @patch("routes.geo_places._gateway")
    def test_defaults_to_english_so_stored_names_share_one_language(self, gateway, lambda_context):
        """Without a Language, the provider answered "Deutschland" and "日本" beside "China"."""
        gateway.suggest.return_value = []
        _call(_event("GET", "/entities/geo/suggest", query={"q": "berlin"}), lambda_context)
        assert gateway.suggest.call_args.kwargs["language"] == "en"

    @patch("routes.geo_places._gateway")
    def test_missing_q_is_400(self, gateway, lambda_context):
        status, _ = _call(_event("GET", "/entities/geo/suggest", query={}), lambda_context)
        assert status == 400
        gateway.suggest.assert_not_called()

    @patch("routes.geo_places._gateway")
    def test_malformed_bias_is_400(self, gateway, lambda_context):
        status, _ = _call(
            _event("GET", "/entities/geo/suggest", query={"q": "x", "bias": "nope"}),
            lambda_context,
        )
        assert status == 400
        gateway.suggest.assert_not_called()

    @patch("routes.geo_places._gateway")
    def test_unavailable_is_404_geo_001(self, gateway, lambda_context):
        gateway.suggest.side_effect = PlacesUnavailable("no sdk")
        status, body = _call(
            _event("GET", "/entities/geo/suggest", query={"q": "x"}), lambda_context
        )
        assert status == 404
        assert body["error"]["code"] == "GEO-001"

    @patch("routes.geo_places._gateway")
    def test_denied_is_503_geo_002_naming_the_action(self, gateway, lambda_context):
        gateway.suggest.side_effect = PlacesAccessDenied("geo-places:Suggest is not granted")
        status, body = _call(
            _event("GET", "/entities/geo/suggest", query={"q": "x"}), lambda_context
        )
        assert status == 503
        assert body["error"]["code"] == "GEO-002"
        assert "geo-places:Suggest" in body["error"]["message"]


class TestPlaceAndGeocode:
    @patch("routes.geo_places._gateway")
    def test_get_place_returns_the_full_wire_value(self, gateway, lambda_context):
        gateway.get_place.return_value = PLACE_VALUE
        status, body = _call(
            _event(
                "GET",
                "/entities/geo/places/p-eiffel",
                query={"lang": "en"},
                path_params={"place_id": "p-eiffel"},
            ),
            lambda_context,
        )
        assert status == 200
        data = body["data"]
        assert data["placeId"] == "p-eiffel"
        assert data["countryCode"] == "FR"
        assert data["coordinates"] == {"lat": 48.85837, "lon": 2.294481}
        gateway.get_place.assert_called_once_with("p-eiffel", language="en")

    @patch("routes.geo_places._gateway")
    def test_a_literal_geo_path_is_not_swallowed_by_the_entity_id_matcher(
        self, gateway, lambda_context
    ):
        """``/entities/geo/places/x`` is 4 segments like ``/entities/<id>/…``
        routes; first-registered wins, and geo_places is imported early."""
        gateway.get_place.return_value = PLACE_VALUE
        status, body = _call(
            _event("GET", "/entities/geo/places/p-1", path_params={"place_id": "p-1"}),
            lambda_context,
        )
        assert status == 200
        assert body["data"]["placeId"] == "p-eiffel"

    @patch("routes.geo_places._gateway")
    def test_geocode_returns_candidates_with_their_match_scores(self, gateway, lambda_context):
        from infra.places_gateway import GeocodeMatch

        gateway.geocode.return_value = [
            GeocodeMatch(location=PLACE_VALUE, match_score=1.0),
            GeocodeMatch(location=PLACE_VALUE, match_score=0.4),
        ]
        status, body = _call(
            _event("GET", "/entities/geo/geocode", query={"q": "eiffel tower"}), lambda_context
        )
        assert status == 200
        items = body["data"]["items"]
        assert [i["placeId"] for i in items] == ["p-eiffel", "p-eiffel"]
        # Automated resolution gates on this; without it every candidate looks equal.
        assert [i["matchScore"] for i in items] == [1.0, 0.4]


class TestReverse:
    @patch("routes.geo_places._gateway")
    def test_reverse_returns_the_place_for_a_pin(self, gateway, lambda_context):
        gateway.reverse_geocode.return_value = PLACE_VALUE
        status, body = _call(
            _event("GET", "/entities/geo/reverse", query={"lat": "48.858", "lon": "2.2946"}),
            lambda_context,
        )
        assert status == 200
        assert body["data"]["address"] == "Eiffel Tower, Paris, France"
        assert gateway.reverse_geocode.call_args.args == (GeoPoint(48.858, 2.2946),)

    @patch("routes.geo_places._gateway")
    def test_reverse_open_ocean_keeps_the_pin_with_no_address(self, gateway, lambda_context):
        gateway.reverse_geocode.return_value = None
        status, body = _call(
            _event("GET", "/entities/geo/reverse", query={"lat": "0", "lon": "0"}),
            lambda_context,
        )
        assert status == 200
        assert body["data"] == {"coordinates": {"lat": 0.0, "lon": 0.0}, "address": None}

    @patch("routes.geo_places._gateway")
    def test_out_of_bounds_pin_is_400_geo_003(self, gateway, lambda_context):
        status, body = _call(
            _event("GET", "/entities/geo/reverse", query={"lat": "95", "lon": "0"}),
            lambda_context,
        )
        assert status == 400
        assert body["error"]["code"] == "GEO-003"
        gateway.reverse_geocode.assert_not_called()


class TestParse:
    @pytest.mark.parametrize(
        "text",
        [
            "48.858370, 2.294481",
            "https://www.google.com/maps?q=48.858370,2.294481",
            "geo:48.858370,2.294481",
        ],
    )
    def test_pasted_text_resolves_to_a_point(self, text, lambda_context):
        status, body = _call(
            _event("POST", "/entities/geo/parse", body={"text": text}), lambda_context
        )
        assert status == 200
        assert body["data"] == {
            "coordinates": {"lat": 48.85837, "lon": 2.294481},
            "source": "text",
        }

    def test_an_address_is_not_a_coordinate(self, lambda_context):
        status, body = _call(
            _event("POST", "/entities/geo/parse", body={"text": "Paris, France"}), lambda_context
        )
        assert status == 200
        assert body["data"] == {"coordinates": None, "source": None}

    def test_exif_block_off_an_asset(self, lambda_context):
        exif = {
            "exif-ifd3-GPSLatitude": "48/1 51/1 3013/100 (…)",
            "exif-ifd3-GPSLatitudeRef": "N (…)",
            "exif-ifd3-GPSLongitude": "2/1 17/1 4013/100 (…)",
            "exif-ifd3-GPSLongitudeRef": "E (…)",
        }
        status, body = _call(
            _event("POST", "/entities/geo/parse", body={"exif": exif}), lambda_context
        )
        assert status == 200
        assert body["data"]["source"] == "exif"
        assert abs(body["data"]["coordinates"]["lat"] - 48.858369) < 1e-5

    def test_out_of_bounds_text_is_400_geo_003(self, lambda_context):
        status, body = _call(
            _event("POST", "/entities/geo/parse", body={"text": "148.85, 2.29"}), lambda_context
        )
        assert status == 400
        assert body["error"]["code"] == "GEO-003"

    def test_empty_body_is_400(self, lambda_context):
        status, _ = _call(_event("POST", "/entities/geo/parse", body={}), lambda_context)
        assert status == 400
