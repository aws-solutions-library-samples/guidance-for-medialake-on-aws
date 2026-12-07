"""Amazon Location Service Places (v2 ``geo-places``) adapter.

The infra half of the location lookup. The
browser never calls ALS: the entities API proxies with the Lambda's own role
(``geo-places:Suggest`` / ``Autocomplete`` / ``GetPlace`` / ``Geocode`` /
``ReverseGeocode`` on
the region's ``provider/default`` — see ``EntityServiceStack``), exactly as
``routes/maps_proxy.py`` does for basemap tiles. Same auth model, same reason:
ALS API keys are denied by SCP and the browser holds no AWS credentials.

## IntendedUse is the one thing this module must never get wrong

The v2 Places APIs take ``IntendedUse``: ``SingleUse`` (display once, discard)
or ``Storage`` (the caller may persist the result). Persisting a ``SingleUse``
result violates the data-provider terms; ``Storage`` is billed at a different
rate. The split here follows what the CALLER does with the answer:

* :meth:`suggest` is typeahead (``Suggest`` with a bias, ``Autocomplete``
  without) — the user sees a list and picks one; nothing is stored.
  ``SingleUse``, the only value either operation accepts.
* :meth:`get_place`, :meth:`geocode`, :meth:`reverse_geocode` return values the
  UI offers to WRITE onto the entity. ``Storage``, always, even when the user
  ends up not saving — the API has no "maybe" and the route cannot know.

The route layer therefore never passes ``IntendedUse``; the method it calls
decides. That is the point of an adapter rather than a bare client.

## Degradation

``geo-places`` arrived in boto3 1.35.x. On a runtime whose SDK predates it,
``boto3.client("geo-places")`` raises ``UnknownServiceError``; the gateway
reports itself unavailable and the routes 404 with ``GEO-001`` — the same
"not configured" shape the map proxy uses — instead of a 500. Access denied
from ALS surfaces as :class:`PlacesAccessDenied` so the route can 503 with a
message that names the missing grant rather than a generic failure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.geo import GeoPoint, LocationValue

logger = Logger(child=True)

#: The v2 Places time-zone enrichment. Without it ``TimeZone`` is absent from
#: every result and the location's ``timezone`` field would never be filled by
#: a lookup.
_TIME_ZONE_FEATURE = "TimeZone"

#: Suggest/typeahead ceiling. The UI shows a short list; a long one is noise
#: and cost.
MAX_SUGGESTIONS = 10
DEFAULT_SUGGESTIONS = 6


@dataclass(frozen=True)
class GeocodeMatch:
    """One geocode candidate: the place, and how well it matched the query.

    The score is deliberately NOT a field of :class:`LocationValue`: it describes the
    MATCH, not the place, and a value object that carried it could write it onto an
    entity. Automated resolution needs it (see the ``resolve-entity-location`` node),
    which is why it travels beside the location rather than inside it.

    ``match_score`` is Amazon Location's ``MatchScores.Overall`` (0.0–1.0), or ``None``
    when the provider returned none — the caller must treat absent as "unknown", never
    as "good".
    """

    location: LocationValue
    match_score: float | None = None


class PlacesUnavailable(RuntimeError):
    """The Places client cannot be constructed (SDK predates the service)."""


class PlacesAccessDenied(RuntimeError):
    """ALS refused the call — the Lambda role lacks the ``geo-places`` grant."""


class PlacesGateway:
    """Thin, typed wrapper over the ``geo-places`` client."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client
        self._probed = client is not None

    # -- client ------------------------------------------------------------

    def _places(self) -> Any:
        if not self._probed:
            self._probed = True
            try:
                self._client = boto3.client("geo-places")
            except Exception:  # noqa: BLE001 — UnknownServiceError on an old runtime SDK
                logger.warning("geo-places service unavailable in this runtime's boto3")
                self._client = None
        if self._client is None:
            raise PlacesUnavailable("geo-places is not available in this runtime")
        return self._client

    @property
    def available(self) -> bool:
        try:
            self._places()
        except PlacesUnavailable:
            return False
        return True

    # -- calls -------------------------------------------------------------

    def suggest(
        self,
        query: str,
        *,
        bias: GeoPoint | None = None,
        language: str | None = None,
        max_results: int = DEFAULT_SUGGESTIONS,
    ) -> list[dict[str, Any]]:
        """Typeahead. ``SingleUse`` — the result is shown, never stored.

        Returns a list of ``{placeId, title, address, placeType, coordinates}``.

        Two ALS operations behind one method, chosen by whether a bias exists:

        * WITH a bias point → ``Suggest`` — POIs as well as addresses ("Eiffel
          Tower"), ranked around the map. ``Suggest`` REQUIRES exactly one of
          ``BiasPosition`` / ``Filter.BoundingBox`` / ``Filter.Circle``; the
          service rejects an unbiased call with a 400 (found on the first dev
          deploy — the botocore model marks every input optional, so nothing
          local could say so).
        * WITHOUT one → ``Autocomplete`` — address completion, no bias needed.
          A location being created has no point yet, and that is precisely
          when the user is typing an address to find one.

        ``Suggest`` also returns ``Query`` items ("search for cafés near here");
        those are not places and are dropped.
        """
        params: dict[str, Any] = {
            "QueryText": query,
            "MaxResults": max(1, min(int(max_results), MAX_SUGGESTIONS)),
            "IntendedUse": "SingleUse",
        }
        if language:
            params["Language"] = language
        if bias is not None:
            params["BiasPosition"] = [bias.lon, bias.lat]  # GeoJSON order
            result = self._call("suggest", **params)
            raw_items = [
                item.get("Place")
                for item in (result.get("ResultItems") or [])
                if isinstance(item, dict)
            ]
            titles = [item.get("Title") for item in (result.get("ResultItems") or [])]
        else:
            result = self._call("autocomplete", **params)
            raw_items = list(result.get("ResultItems") or [])
            titles = [item.get("Title") for item in raw_items]

        items: list[dict[str, Any]] = []
        for place, title in zip(raw_items, titles, strict=True):
            if not isinstance(place, dict) or not place.get("PlaceId"):
                continue
            position = place.get("Position")
            point = None
            if isinstance(position, (list, tuple)) and len(position) == 2:
                point = GeoPoint.of(position[1], position[0]).rounded().to_value()
            address = (place.get("Address") or {}).get("Label")
            items.append(
                {
                    "placeId": place["PlaceId"],
                    # Autocomplete items have no Title of their own; the address
                    # label IS the completion.
                    "title": title or place.get("Title") or address or "",
                    "address": address,
                    "placeType": place.get("PlaceType"),
                    "coordinates": point,
                }
            )
        return items

    def get_place(self, place_id: str, *, language: str | None = None) -> LocationValue:
        """Resolve a suggestion to the full place. ``Storage`` — the UI may save it."""
        params: dict[str, Any] = {
            "PlaceId": place_id,
            "IntendedUse": "Storage",
            "AdditionalFeatures": [_TIME_ZONE_FEATURE],
        }
        if language:
            params["Language"] = language
        return LocationValue.from_amazon_location_place(self._call("get_place", **params))

    def geocode(
        self,
        query: str,
        *,
        bias: GeoPoint | None = None,
        language: str | None = None,
        max_results: int = 5,
    ) -> list[GeocodeMatch]:
        """Free-text address → candidate places with their match scores. ``Storage``."""
        params: dict[str, Any] = {
            "QueryText": query,
            "MaxResults": max(1, min(int(max_results), MAX_SUGGESTIONS)),
            "IntendedUse": "Storage",
            "AdditionalFeatures": [_TIME_ZONE_FEATURE],
        }
        if bias is not None:
            params["BiasPosition"] = [bias.lon, bias.lat]
        if language:
            params["Language"] = language
        result = self._call("geocode", **params)
        matches: list[GeocodeMatch] = []
        for item in result.get("ResultItems") or []:
            if not isinstance(item, dict):
                continue
            raw = (item.get("MatchScores") or {}).get("Overall")
            try:
                score = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                score = None
            matches.append(
                GeocodeMatch(
                    location=LocationValue.from_amazon_location_place(item),
                    match_score=score,
                )
            )
        return matches

    def reverse_geocode(
        self, point: GeoPoint, *, language: str | None = None
    ) -> LocationValue | None:
        """Point → the nearest address, or ``None`` in the open ocean. ``Storage``."""
        params: dict[str, Any] = {
            "QueryPosition": [point.lon, point.lat],
            "MaxResults": 1,
            "IntendedUse": "Storage",
            "AdditionalFeatures": [_TIME_ZONE_FEATURE],
        }
        if language:
            params["Language"] = language
        result = self._call("reverse_geocode", **params)
        items = result.get("ResultItems") or []
        if not items or not isinstance(items[0], dict):
            return None
        value = LocationValue.from_amazon_location_place(items[0])
        # The stored point is where the USER put the pin, not where the
        # provider snapped the address to. Keep the pin; take everything else.
        return LocationValue(
            address=value.address,
            coordinates=point.rounded(),
            country=value.country,
            country_code=value.country_code,
            region=value.region,
            locality=value.locality,
            postal_code=value.postal_code,
            timezone=value.timezone,
            place_id=value.place_id,
            place_provider=value.place_provider,
            touched=value.touched,
        )

    # -- plumbing ----------------------------------------------------------

    def _call(self, operation: str, **params: Any) -> dict[str, Any]:
        client = self._places()
        try:
            return getattr(client, operation)(**params)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("AccessDeniedException", "UnauthorizedException"):
                raise PlacesAccessDenied(
                    f"geo-places:{_action_name(operation)} is not granted to this role"
                ) from exc
            raise


def _action_name(operation: str) -> str:
    """``reverse_geocode`` → ``ReverseGeocode`` — the IAM action spelling."""
    return "".join(part.capitalize() for part in operation.split("_"))
