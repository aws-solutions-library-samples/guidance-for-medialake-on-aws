"""The source asset location contract on the asset side (registration + safe read)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.register_request import RegisterAssetRequest
from domain.source_location import (
    SourceLocationInvalid,
    is_rendition_uri,
    is_source_location,
    normalize_source_locator,
    parse_any_source_uri,
    parse_source_rendition_uri,
    parse_source_uri,
    rendition_uri,
    safe_locator,
    source_ref_of,
)
from domain.source_playback import playback_descriptor
from domain.source_renditions import rendition_token
from pydantic import ValidationError

from models import LocationResponse

SRC = "33333333-3333-4333-8333-333333333333"
FLOW = "44444444-4444-4444-8444-444444444444"
STORE = "store.example.test"
URI = f"source://{STORE}/{SRC}"
LOCATOR = {"sourceRef": SRC, "endpoint": "https://store.example.test/Prod", "flowId": FLOW}

_FIXTURE = (
    Path(__file__).resolve().parents[4]
    / "contracts"
    / "source-asset-location"
    / "fixtures"
    / "source-asset-location.valid.json"
)


def _body(**overrides) -> dict:
    body = {
        "source": "connector",
        "connectorId": "conn-1",
        "title": "Studio A",
        "storageLocation": {"provider": "source", "uri": URI, "locator": dict(LOCATOR)},
        "classification": {"mediaType": "video"},
    }
    body.update(overrides)
    return body


def test_contract_fixture_registers():
    fixture = json.loads(_FIXTURE.read_text())
    req = RegisterAssetRequest.model_validate(
        _body(
            storageLocation={
                "provider": fixture["provider"],
                "uri": fixture["uri"],
                "locator": fixture["locator"],
                "storageStatus": fixture["storageStatus"],
            }
        )
    )
    assert req.storage_location.locator == fixture["locator"]


def test_registration_keeps_the_connectors_opaque_hints_verbatim():
    locator = {**LOCATOR, "trackId": "t-9", "x_future_hint": {"nested": True}}
    req = RegisterAssetRequest.model_validate(
        _body(storageLocation={"provider": "source", "uri": URI, "locator": locator})
    )
    assert req.storage_location.locator == locator


@pytest.mark.parametrize(
    "location",
    [
        # uri outside the identity rule
        {"provider": "source", "uri": "source://no-ref", "locator": LOCATOR},
        {"provider": "source", "uri": f"source://{STORE}/", "locator": LOCATOR},
        {"provider": "source", "uri": f"source://{STORE.upper()}/{SRC}", "locator": LOCATOR},
        {"provider": "source", "uri": f"source://{STORE}/{SRC} x", "locator": LOCATOR},
        {"provider": "source", "uri": f"tams-source://{SRC}", "locator": LOCATOR},
        {"provider": "source", "uri": f"source://{'a' * 129}/{SRC}", "locator": LOCATOR},
        # locator does not name the uri's source
        {"provider": "source", "uri": URI, "locator": {**LOCATOR, "sourceRef": FLOW}},
        {"provider": "source", "uri": URI, "locator": {"endpoint": "https://x"}},
        {"provider": "source", "uri": URI, "locator": None},
        # a credential or a storage URL in the locator
        {"provider": "source", "uri": URI, "locator": {**LOCATOR, "clientSecret": "s3cr3t"}},
        {"provider": "source", "uri": URI, "locator": {**LOCATOR, "accessToken": "t"}},
        {"provider": "source", "uri": URI, "locator": {**LOCATOR, "Password": "p"}},
        {"provider": "source", "uri": URI, "locator": {**LOCATOR, "object": "s3://b/k.ts"}},
    ],
)
def test_a_location_outside_the_contract_is_refused(location):
    with pytest.raises(ValidationError):
        RegisterAssetRequest.model_validate(_body(storageLocation=location))


def test_a_source_location_needs_its_connector_and_has_no_object():
    with pytest.raises(ValidationError, match="connectorId"):
        RegisterAssetRequest.model_validate(_body(connectorId=None))
    with pytest.raises(ValidationError, match="no object"):
        RegisterAssetRequest.model_validate(_body(checksum={"value": "abc"}))
    with pytest.raises(ValidationError, match="no object"):
        RegisterAssetRequest.model_validate(_body(objectTags={"medialake-asset-id": "x"}))


def test_s3_registration_is_untouched_by_the_source_contract():
    # An object is named by storage root and key; the source fields stay empty.
    req = RegisterAssetRequest.model_validate(
        {
            "storageLocation": {"rootId": "r-b", "key": "k.mp4"},
            "classification": {"mediaType": "video"},
            "checksum": {"value": "h"},
        }
    )
    assert not req.storage_location.is_source
    assert req.storage_location.locator == {}
    # ...and the source form's fields are refused on an object location.
    with pytest.raises(ValueError, match="belong to a source location"):
        RegisterAssetRequest.model_validate(
            {
                "storageLocation": {"uri": "s3://b/k.mp4", "locator": {"region": "us-east-1"}},
                "classification": {"mediaType": "video"},
                "checksum": {"value": "h"},
            }
        )


def test_parse_source_uri():
    assert parse_source_uri(URI) == (STORE, SRC)
    assert parse_source_uri("source://a/b.c_d~e-f") == ("a", "b.c_d~e-f")
    for bad in ("source://a", "source:///b", "source://A/b", "s3://a/b", "", None):
        with pytest.raises(SourceLocationInvalid):
            parse_source_uri(bad)


def test_safe_locator_and_source_ref():
    assert safe_locator("source", URI, LOCATOR) == LOCATOR
    assert safe_locator("source", f"source://{STORE}/{FLOW}", LOCATOR) is None
    assert safe_locator("source", URI, {**LOCATOR, "token": "t"}) is None
    assert safe_locator("s3", "s3://b/k", {"region": "x"}) is None
    assert safe_locator("tams", URI, LOCATOR) is None
    assert source_ref_of("source", URI, LOCATOR) == SRC
    assert source_ref_of("s3", "s3://b/k", {}) is None
    assert is_source_location({"provider": "source"})
    assert not is_source_location({"provider": "s3"})
    assert not is_source_location({"provider": "tams"})
    assert not is_source_location(None)
    assert normalize_source_locator("source", URI, LOCATOR)["flowId"] == FLOW


def test_location_response_shows_a_consistent_source_locator_only():
    shown = LocationResponse.model_validate(
        {"location_id": "l", "provider": "source", "uri": URI, "locator": LOCATOR}
    ).model_dump(by_alias=True)
    assert shown["locator"] == LOCATOR
    inconsistent = LocationResponse.model_validate(
        {
            "location_id": "l",
            "provider": "source",
            "uri": f"source://{STORE}/{FLOW}",
            "locator": LOCATOR,
        }
    ).model_dump(by_alias=True)
    assert "locator" not in inconsistent
    s3 = LocationResponse.model_validate(
        {"location_id": "l", "provider": "s3", "uri": "s3://b/k", "locator": {"region": "r"}}
    ).model_dump(by_alias=True)
    assert "locator" not in s3


def test_a_long_complete_source_plays_its_last_hour_on_demand():
    """Not its whole timeline: the player lists every segment of what it loads."""
    hour = 3600 * 1_000_000_000
    start, end = 1_000_000_000_000_000_000, 1_000_000_000_000_000_000 + 30 * 24 * hour
    descriptor = playback_descriptor("a1", "s1", {"start": str(start), "end": str(end)})
    assert descriptor["live"] is False
    assert descriptor["origin"] == "1000000000:0"
    assert descriptor["timerange"] == "[1002588400:0_1002592000:0)"


def test_a_short_source_plays_a_sliding_live_hour_then_all_of_it():
    assert playback_descriptor("a1", "s1", None) == {
        "kind": "tams",
        "url": "media/tams/a1/sources/s1",
        "live": True,
        "windowSeconds": 3600,
    }
    growing = playback_descriptor("a1", "s1", {"start": "1000000000", "head": "2000000000"})
    assert growing["live"] is True and growing["origin"] == "1:0"
    assert playback_descriptor(
        "a1", "s1", {"start": "1000000000", "head": "2500000000", "end": "2500000000"}
    ) == {
        "kind": "tams",
        "url": "media/tams/a1/sources/s1",
        "live": False,
        "origin": "1:0",
        "timerange": "[1:0_2:500000000)",
    }


def test_a_cut_plays_its_own_range_start_over_while_on_air():
    record = {"rule_id": "r", "method": "interval", "start": "3000000000", "end": "6000000000"}
    on_air = playback_descriptor("d1", "s1", {"start": "3000000000", "end": None}, record)
    assert on_air == {
        "kind": "tams",
        "url": "media/tams/d1/sources/s1",
        "live": True,
        "origin": "3:0",
        "timerange": "[3:0_",
    }
    done = playback_descriptor("d1", "s1", {"start": "3000000000", "end": "6000000000"}, record)
    assert done["live"] is False and done["timerange"] == "[3:0_6:0)"


def test_a_playing_rendition_plays_its_flow_as_the_player_reads_it():
    flow = "media/tams/a1/flows/f1?include_timerange=true"
    assert playback_descriptor("a1", "s1", None, playback_ref="f1")["url"] == flow


def test_a_cut_plays_its_playing_rendition_over_its_own_range():
    record = {"rule_id": "r", "method": "interval", "start": "3000000000", "end": "6000000000"}
    timeline = {"start": "3000000000", "end": "6000000000"}
    assert playback_descriptor("d1", "s1", timeline, record, playback_ref="f/1") == {
        "kind": "tams",
        "url": "media/tams/d1/flows/f%2F1?include_timerange=true",
        "live": False,
        "origin": "3:0",
        "timerange": "[3:0_6:0)",
    }


def test_ids_are_path_escaped():
    assert playback_descriptor("a/1", "s 1", None)["url"] == "media/tams/a%2F1/sources/s%201"


# --- the rendition location form ---------------------

_RENDITION_FIXTURES = _FIXTURE.parent


def test_rendition_uri_one_and_two_token_forms():
    assert rendition_uri(STORE, SRC, FLOW) == f"{URI}/renditions/{FLOW}"
    assert rendition_uri(STORE, SRC, FLOW, FLOW) == f"{URI}/renditions/{FLOW}"
    other = "55555555-5555-4555-8555-555555555555"
    assert rendition_uri(STORE, SRC, FLOW, other) == f"{URI}/renditions/{FLOW}/{other}"


def test_an_external_id_outside_the_token_rule_is_hashed():
    token = rendition_token("Variant 1080p/AAC")
    assert token.startswith("x-") and len(token) == 34
    assert rendition_uri(STORE, SRC, "Variant 1080p/AAC").endswith(f"/renditions/{token}")


def test_parse_source_rendition_uri():
    assert parse_source_rendition_uri(f"{URI}/renditions/{FLOW}") == (STORE, SRC, FLOW, None)
    assert parse_source_rendition_uri(f"{URI}/renditions/{FLOW}/x-ab") == (STORE, SRC, FLOW, "x-ab")
    for bad in (
        URI,
        f"{URI}/renditions",
        f"{URI}/other/{FLOW}",
        f"{URI}/renditions/A",
        f"{URI}/renditions/a/b/c",
    ):
        with pytest.raises(SourceLocationInvalid):
            parse_source_rendition_uri(bad)
    assert is_rendition_uri(f"{URI}/renditions/{FLOW}") and not is_rendition_uri(URI)


def test_parse_any_source_uri_names_the_store_of_either_form():
    assert parse_any_source_uri(URI) == (STORE, SRC)
    assert parse_any_source_uri(f"{URI}/renditions/{FLOW}") == (STORE, SRC)
    with pytest.raises(SourceLocationInvalid):
        parse_any_source_uri("s3://b/k")


def test_registration_refuses_the_rendition_form():
    locator = {"sourceRef": SRC, "externalId": FLOW}
    with pytest.raises(SourceLocationInvalid):
        normalize_source_locator("source", f"{URI}/renditions/{FLOW}", locator)
    assert (
        normalize_source_locator(
            "source", f"{URI}/renditions/{FLOW}", locator, allow_rendition=True
        )
        == locator
    )


@pytest.mark.parametrize(
    ("uri", "locator"),
    (
        (f"{URI}/renditions/{FLOW}", {"sourceRef": SRC}),
        (f"{URI}/renditions/{FLOW}", {"sourceRef": SRC, "externalId": "other"}),
        (f"{URI}/renditions/{FLOW}/{FLOW}", {"sourceRef": SRC, "externalId": FLOW}),
        (
            f"{URI}/renditions/{FLOW}/abc",
            {"sourceRef": SRC, "externalId": FLOW, "componentExternalId": "abd"},
        ),
        (f"{URI}/renditions/{FLOW}", {"sourceRef": "other", "externalId": FLOW}),
        (f"{URI}/renditions/{FLOW}", {"sourceRef": SRC, "externalId": FLOW, "token": "t"}),
    ),
)
def test_a_rendition_locator_must_match_its_tokens(uri, locator):
    with pytest.raises(SourceLocationInvalid):
        normalize_source_locator("source", uri, locator, allow_rendition=True)


def test_safe_locator_shows_a_consistent_rendition_locator():
    locator = {"sourceRef": SRC, "externalId": FLOW, "endpoint": "https://store.example.test/Prod"}
    assert safe_locator("source", f"{URI}/renditions/{FLOW}", locator) == locator
    assert safe_locator("source", f"{URI}/renditions/{FLOW}", {"sourceRef": SRC}) is None


@pytest.mark.parametrize(
    "name",
    (
        "source-asset-location.rendition.valid.json",
        "source-asset-location.rendition-component.valid.json",
    ),
)
def test_rendition_contract_fixtures_satisfy_the_asset_side(name):
    location = json.loads((_RENDITION_FIXTURES / name).read_text())
    assert (
        normalize_source_locator(
            location["provider"], location["uri"], location["locator"], allow_rendition=True
        )
        == location["locator"]
    )


def test_the_invalid_rendition_fixture_is_refused_on_the_asset_side():
    location = json.loads(
        (_RENDITION_FIXTURES / "source-asset-location.rendition.invalid.json").read_text()
    )
    with pytest.raises(SourceLocationInvalid):
        normalize_source_locator(
            location["provider"], location["uri"], location["locator"], allow_rendition=True
        )
