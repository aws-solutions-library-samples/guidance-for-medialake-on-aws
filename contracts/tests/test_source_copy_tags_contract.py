"""Focused conformance tests for the source copy tags contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACT_DIR = Path(__file__).resolve().parent.parent / "source-copy-tags"
SCHEMA = json.loads((CONTRACT_DIR / "source-copy-tags.schema.json").read_text())


def _fixture(name: str) -> dict:
    return json.loads((CONTRACT_DIR / "fixtures" / name).read_text())


def test_schema_is_valid():
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize(
    "name", ["source-copy-tags.valid.json", "source-copy-tags.minimal.valid.json"]
)
def test_valid_fixtures_validate(name):
    Draft202012Validator(SCHEMA).validate(_fixture(name))


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("sha1:da39a3ee5e6b4b0d3255bfef95601890afd80709", True),
        ("md5:d41d8cd98f00b204e9800998ecf8427e", True),
        ("crc32c:e3069283", True),
        ("crc32c:E3069283", False),
        ("crc32c:e306928", False),
        ("md5:da39a3ee5e6b4b0d3255bfef95601890afd80709", False),
        ("sha256:" + "a" * 64, False),
        ("da39a3ee5e6b4b0d3255bfef95601890afd80709", False),
    ],
)
def test_checksum_tag_is_checked_per_algorithm(value, valid):
    tags = {**_fixture("source-copy-tags.minimal.valid.json"), "medialake-copy-checksum": value}
    assert Draft202012Validator(SCHEMA).is_valid(tags) is valid


def test_invalid_fixture_is_refused():
    assert not Draft202012Validator(SCHEMA).is_valid(_fixture("source-copy-tags.invalid.json"))


def test_every_key_fits_s3_and_uses_the_reserved_prefix():
    assert len(SCHEMA["properties"]) <= 10
    for key in SCHEMA["properties"]:
        assert key.startswith("medialake-copy-")
        assert len(key) <= 128


def test_the_contract_names_no_source_system():
    shape = {key: spec.get("pattern") for key, spec in SCHEMA["properties"].items()}
    assert "box" not in json.dumps([list(shape), list(shape.values())]).lower()
