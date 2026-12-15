"""The source-copy-tags module matches ``contracts/source-copy-tags``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from shared_utilities import source_copy_tags as sct

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "source-copy-tags"
SCHEMA = json.loads((CONTRACT / "source-copy-tags.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def _fixture(name: str) -> dict:
    return json.loads((CONTRACT / "fixtures" / name).read_text())


def test_constants_are_the_schema_keys():
    assert set(sct.ALL_TAGS) == set(SCHEMA["properties"])
    assert set(sct.REQUIRED_TAGS) == set(SCHEMA["required"])
    assert all(key.startswith(sct.TAG_PREFIX) for key in sct.ALL_TAGS)


def test_tags_fit_s3_limits():
    assert sct.TAGS_USED <= 10
    assert all(len(key) <= 128 for key in sct.ALL_TAGS)


@pytest.mark.parametrize(
    "name", ["source-copy-tags.valid.json", "source-copy-tags.minimal.valid.json"]
)
def test_valid_fixtures_validate_and_parse(name):
    tags = _fixture(name)
    VALIDATOR.validate(tags)
    parsed = sct.parse_source_copy_tags(tags)
    assert parsed is not None
    assert parsed.source_system == tags[sct.TAG_SOURCE_SYSTEM]
    assert parsed.sha1 == tags.get(sct.TAG_SHA1)


def test_invalid_fixture_fails_both():
    tags = _fixture("source-copy-tags.invalid.json")
    assert not VALIDATOR.is_valid(tags)
    assert sct.parse_source_copy_tags(tags) is None


def test_build_round_trips_and_validates():
    parsed = sct.parse_source_copy_tags(_fixture("source-copy-tags.valid.json"))
    built = sct.build_source_copy_tags(parsed)
    VALIDATOR.validate(built)
    assert sct.parse_source_copy_tags(built) == parsed


def test_build_refuses_a_bad_value():
    with pytest.raises(ValueError):
        sct.build_source_copy_tags(sct.SourceCopyTags("Box", "c", "f", "v"))


def test_a_malformed_sha1_is_dropped_not_fatal():
    tags = {**_fixture("source-copy-tags.minimal.valid.json"), sct.TAG_SHA1: "nope"}
    parsed = sct.parse_source_copy_tags(tags)
    assert parsed is not None and parsed.sha1 is None


def test_no_tags_is_none():
    assert sct.parse_source_copy_tags(None) is None
    assert sct.parse_source_copy_tags({}) is None
