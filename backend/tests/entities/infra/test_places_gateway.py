"""Places gateway.

Pins the one thing the adapter exists for — ``IntendedUse`` follows what the
caller does with the answer (typeahead is ``SingleUse``, anything the UI may
save is ``Storage``) — plus GeoJSON ``[lon, lat]`` ordering on the wire, the
time-zone enrichment, the "reverse keeps the user's pin" rule, and the two
degradations (SDK predates the service → unavailable; ALS AccessDenied → a
typed error naming the IAM action).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.geo import GeoPoint
from infra.places_gateway import (
    MAX_SUGGESTIONS,
    PlacesAccessDenied,
    PlacesGateway,
    PlacesUnavailable,
)

PLACE = {
    "PlaceId": "p-eiffel",
    "Title": "Eiffel Tower",
    "PlaceType": "PointOfInterest",
    "Address": {
        "Label": "Eiffel Tower, Paris, France",
        "Country": {"Code2": "FR", "Name": "France"},
        "Region": {"Name": "Île-de-France"},
        "Locality": "Paris",
        "PostalCode": "75007",
    },
    "Position": [2.294481, 48.858370],
    "TimeZone": {"Name": "Europe/Paris"},
}


@pytest.fixture
def gw():
    client = MagicMock()
    return PlacesGateway(client), client


class TestSuggest:
    def test_is_single_use_and_drops_query_items(self, gw):
        gateway, client = gw
        client.suggest.return_value = {
            "ResultItems": [
                {"Title": "Eiffel Tower", "Place": PLACE},
                {"Title": "Cafés nearby", "Query": {"QueryId": "q-1"}},
                {"Title": "no id", "Place": {"Title": "x"}},
            ]
        }
        items = gateway.suggest("eiffel", bias=GeoPoint(48.85, 2.35), language="fr", max_results=3)

        kwargs = client.suggest.call_args.kwargs
        assert kwargs["IntendedUse"] == "SingleUse"
        assert kwargs["BiasPosition"] == [2.35, 48.85]  # GeoJSON: lon, lat
        assert kwargs["Language"] == "fr"
        assert kwargs["MaxResults"] == 3
        assert items == [
            {
                "placeId": "p-eiffel",
                "title": "Eiffel Tower",
                "address": "Eiffel Tower, Paris, France",
                "placeType": "PointOfInterest",
                "coordinates": {"lat": 48.85837, "lon": 2.294481},
            }
        ]

    def test_max_results_is_clamped(self, gw):
        gateway, client = gw
        client.suggest.return_value = {"ResultItems": []}
        gateway.suggest("x", bias=GeoPoint(1, 2), max_results=500)
        assert client.suggest.call_args.kwargs["MaxResults"] == MAX_SUGGESTIONS
        gateway.suggest("x", bias=GeoPoint(1, 2), max_results=0)
        assert client.suggest.call_args.kwargs["MaxResults"] == 1

    def test_without_a_bias_it_uses_autocomplete_which_needs_none(self, gw):
        """Found live on a test deployment: Suggest 400s without exactly one of BiasPosition /
        Filter.BoundingBox / Filter.Circle. A location being created has no
        point yet, so the unbiased typeahead is Autocomplete (address completion)."""
        gateway, client = gw
        client.autocomplete.return_value = {
            "ResultItems": [
                {
                    "PlaceId": "p-addr",
                    "Title": "1600 Pennsylvania Ave NW, Washington, DC",
                    "PlaceType": "PointAddress",
                    "Address": {"Label": "1600 Pennsylvania Ave NW, Washington, DC 20500"},
                },
                {"Title": "no place id"},
            ]
        }
        items = gateway.suggest("1600 penn", language="en")
        client.suggest.assert_not_called()
        kwargs = client.autocomplete.call_args.kwargs
        assert kwargs["IntendedUse"] == "SingleUse"
        assert "BiasPosition" not in kwargs
        assert kwargs["Language"] == "en"
        assert items == [
            {
                "placeId": "p-addr",
                "title": "1600 Pennsylvania Ave NW, Washington, DC",
                "address": "1600 Pennsylvania Ave NW, Washington, DC 20500",
                "placeType": "PointAddress",
                "coordinates": None,
            }
        ]


class TestStorageCalls:
    def test_get_place_is_storage_with_time_zone(self, gw):
        gateway, client = gw
        client.get_place.return_value = PLACE
        value = gateway.get_place("p-eiffel", language="en")
        kwargs = client.get_place.call_args.kwargs
        assert kwargs == {
            "PlaceId": "p-eiffel",
            "IntendedUse": "Storage",
            "AdditionalFeatures": ["TimeZone"],
            "Language": "en",
        }
        assert value.place_id == "p-eiffel"
        assert value.timezone == "Europe/Paris"
        assert value.coordinates == GeoPoint(48.85837, 2.294481)

    def test_geocode_is_storage_and_maps_every_item_with_its_score(self, gw):
        gateway, client = gw
        client.geocode.return_value = {
            "ResultItems": [
                {**PLACE, "MatchScores": {"Overall": 1.0}},
                {**PLACE, "PlaceId": "p-2", "MatchScores": {"Overall": 0.4}},
            ]
        }
        values = gateway.geocode("eiffel tower", bias=GeoPoint(1, 2))
        kwargs = client.geocode.call_args.kwargs
        assert kwargs["IntendedUse"] == "Storage"
        assert kwargs["AdditionalFeatures"] == ["TimeZone"]
        assert kwargs["BiasPosition"] == [2.0, 1.0]
        assert [m.location.place_id for m in values] == ["p-eiffel", "p-2"]
        # The score describes the MATCH and travels beside the place, not inside it.
        assert [m.match_score for m in values] == [1.0, 0.4]

    def test_a_missing_or_unusable_score_is_None_not_zero(self, gw):
        """`None` means the provider said nothing about fit. A caller must be able to
        tell that from a real low score, so it is not coerced to 0.0 here."""
        gateway, client = gw
        client.geocode.return_value = {
            "ResultItems": [PLACE, {**PLACE, "MatchScores": {"Overall": "nonsense"}}]
        }
        assert [m.match_score for m in gateway.geocode("x")] == [None, None]

    def test_reverse_geocode_keeps_the_users_pin_not_the_snapped_point(self, gw):
        gateway, client = gw
        client.reverse_geocode.return_value = {"ResultItems": [PLACE]}
        pin = GeoPoint(48.858, 2.2946)
        value = gateway.reverse_geocode(pin)
        kwargs = client.reverse_geocode.call_args.kwargs
        assert kwargs["QueryPosition"] == [2.2946, 48.858]
        assert kwargs["IntendedUse"] == "Storage"
        assert kwargs["MaxResults"] == 1
        assert value is not None
        assert value.coordinates == pin
        assert value.address == "Eiffel Tower, Paris, France"
        assert value.place_id == "p-eiffel"

    def test_reverse_geocode_open_ocean_is_none(self, gw):
        gateway, client = gw
        client.reverse_geocode.return_value = {"ResultItems": []}
        assert gateway.reverse_geocode(GeoPoint(0, 0)) is None


class TestDegradation:
    def test_missing_sdk_service_is_unavailable_not_500(self, monkeypatch):
        import infra.places_gateway as module

        def _boom(_name):
            raise module.boto3.exceptions.UnknownServiceError(
                service_name="geo-places", known_service_names="geo"
            )

        monkeypatch.setattr(module.boto3, "client", _boom)
        gateway = PlacesGateway()
        assert gateway.available is False
        with pytest.raises(PlacesUnavailable):
            gateway.suggest("x")

    def test_access_denied_names_the_iam_action(self, gw):
        gateway, client = gw
        client.reverse_geocode.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "nope"}}, "ReverseGeocode"
        )
        with pytest.raises(PlacesAccessDenied, match="geo-places:ReverseGeocode"):
            gateway.reverse_geocode(GeoPoint(1, 1))

    def test_other_client_errors_propagate(self, gw):
        gateway, client = gw
        client.suggest.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Suggest"
        )
        with pytest.raises(ClientError):
            gateway.suggest("x", bias=GeoPoint(1, 2))
