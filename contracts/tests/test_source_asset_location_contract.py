"""Focused conformance tests for the source asset location contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
LOCATION_DIR = CONTRACTS_DIR / "source-asset-location"
LOCATION_SCHEMA = LOCATION_DIR / "source-asset-location.schema.json"
LOCATION_FIXTURE = LOCATION_DIR / "fixtures" / "source-asset-location.valid.json"
RENDITION_FIXTURE = LOCATION_DIR / "fixtures" / "source-asset-location.rendition.valid.json"
RENDITION_COMPONENT_FIXTURE = (
    LOCATION_DIR / "fixtures" / "source-asset-location.rendition-component.valid.json"
)
RENDITION_INVALID_FIXTURE = (
    LOCATION_DIR / "fixtures" / "source-asset-location.rendition.invalid.json"
)
CONSUMER_MANIFEST = CONTRACTS_DIR / "consumers.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_load(LOCATION_SCHEMA), format_checker=FormatChecker())


def test_asset_location_schema_and_fixture_are_valid():
    schema = _load(LOCATION_SCHEMA)
    Draft202012Validator.check_schema(schema)
    _validator().validate(_load(LOCATION_FIXTURE))


def test_asset_location_names_a_kind_of_location_not_a_connector_type():
    schema = _load(LOCATION_SCHEMA)
    assert schema["properties"]["provider"] == {
        "const": "source",
        "description": schema["properties"]["provider"]["description"],
    }
    assert "tams" not in json.dumps(schema).lower()
    assert "tams" not in json.dumps(_load(LOCATION_FIXTURE)).lower()


def test_asset_location_uses_store_and_source_ref_identity_and_keeps_hints_as_locator_data():
    location = _load(LOCATION_FIXTURE)
    locator = location["locator"]

    store = location["uri"][len("source://") :].split("/", 1)[0]
    assert location["uri"] == f"source://{store}/{locator['sourceRef']}"
    for key, hint in locator.items():
        if key != "sourceRef":
            assert str(hint) not in location["uri"]


def test_asset_location_fixture_contains_no_credentials_or_storage_url():
    locator = _load(LOCATION_FIXTURE)["locator"]
    forbidden_fragments = ("secret", "token", "password", "credential")

    assert not any(fragment in key.lower() for key in locator for fragment in forbidden_fragments)
    assert not any(str(v).lower().startswith("s3://") for v in locator.values())


def test_asset_location_is_open_content():
    location = _load(LOCATION_FIXTURE)
    location["locator"]["x_future_resolution_hint"] = "opaque"
    _validator().validate(location)


@pytest.mark.parametrize(
    "uri",
    (
        "source://store",
        "source:///ref",
        "source://Store/ref",
        "source://store/ref with space",
        "tams-source://33333333-3333-4333-8333-333333333333",
        "s3://bucket/key",
    ),
)
def test_asset_location_refuses_a_uri_outside_the_identity_rule(uri: str):
    location = _load(LOCATION_FIXTURE)
    location["uri"] = uri
    assert not _validator().is_valid(location)


def test_asset_location_changes_are_watched_by_consumer_change_control():
    manifest = _load(CONSUMER_MANIFEST)
    assert "contracts/source-asset-location/**" in manifest["watch"]


@pytest.mark.parametrize("field", ("provider", "uri", "locator", "storageStatus"))
def test_asset_location_requires_every_shared_field(field: str):
    location = _load(LOCATION_FIXTURE)
    location.pop(field)

    assert not _validator().is_valid(location)


def test_asset_location_requires_the_source_ref():
    location = _load(LOCATION_FIXTURE)
    location["locator"].pop("sourceRef")

    assert not _validator().is_valid(location)


@pytest.mark.parametrize("fixture", (RENDITION_FIXTURE, RENDITION_COMPONENT_FIXTURE))
def test_rendition_location_fixtures_are_valid(fixture: Path):
    location = _load(fixture)
    _validator().validate(location)
    assert "tams" not in json.dumps(location).lower()


def test_rendition_location_requires_the_external_id():
    assert not _validator().is_valid(_load(RENDITION_INVALID_FIXTURE))


def test_two_token_rendition_location_requires_the_component_external_id():
    location = _load(RENDITION_COMPONENT_FIXTURE)
    location["locator"].pop("componentExternalId")
    assert not _validator().is_valid(location)


@pytest.mark.parametrize(
    "uri",
    (
        "source://store/ref/renditions",
        "source://store/ref/renditions/",
        "source://store/ref/renditions/a/b/c",
        "source://store/ref/other/a",
        "source://store/ref/renditions/A",
    ),
)
def test_rendition_location_refuses_a_malformed_uri(uri: str):
    location = _load(RENDITION_FIXTURE)
    location["uri"] = uri
    assert not _validator().is_valid(location)
