"""The source-copy-tags module matches ``contracts/source-copy-tags``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from shared_utilities import source_copy_tags as sct
from shared_utilities.checksum import Checksum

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
    expected = tags.get(sct.TAG_CHECKSUM)
    assert (parsed.checksum.encode() if parsed.checksum else None) == expected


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


GOOD = {
    "sha1": "da39a3ee5e6b4b0d3255bfef95601890afd80709",
    "md5": "d41d8cd98f00b204e9800998ecf8427e",
    "crc32c": "e3069283",
}


@pytest.mark.parametrize("algorithm", ["sha1", "md5", "crc32c"])
def test_each_algorithm_round_trips_through_the_tag_and_the_schema(algorithm):
    base = sct.SourceCopyTags("gcs", "c1", "f1", "v1", Checksum(algorithm, GOOD[algorithm]))
    built = sct.build_source_copy_tags(base)
    assert built[sct.TAG_CHECKSUM] == f"{algorithm}:{GOOD[algorithm]}"
    VALIDATOR.validate(built)
    assert sct.parse_source_copy_tags(built) == base


@pytest.mark.parametrize(
    "text",
    [
        "nope",
        "sha1:nope",
        "sha1:" + "A" * 40,  # upper case
        "sha1:" + "a" * 32,  # an md5 shape under sha1
        "md5:" + "a" * 40,
        "crc32c:" + "a" * 7,
        "crc32c:" + "a" * 9,
        "crc32c:E3069283",
        "sha256:" + "a" * 64,  # unknown algorithm
        "crc32c:e3069283:x",
        ":e3069283",
        "",
    ],
)
def test_a_malformed_checksum_is_dropped_not_fatal(text):
    tags = {**_fixture("source-copy-tags.minimal.valid.json"), sct.TAG_CHECKSUM: text}
    parsed = sct.parse_source_copy_tags(tags)
    assert parsed is not None and parsed.checksum is None
    assert not VALIDATOR.is_valid(tags)


def test_the_old_sha1_tag_is_no_longer_read():
    tags = {
        **_fixture("source-copy-tags.minimal.valid.json"),
        "medialake-copy-sha1": GOOD["sha1"],
    }
    parsed = sct.parse_source_copy_tags(tags)
    assert parsed is not None and parsed.checksum is None


def test_build_refuses_a_checksum_that_does_not_fit_its_algorithm():
    with pytest.raises(ValueError):
        sct.build_source_copy_tags(
            sct.SourceCopyTags("box", "c", "f", "v", Checksum("crc32c", GOOD["sha1"]))
        )


def test_no_tags_is_none():
    assert sct.parse_source_copy_tags(None) is None
    assert sct.parse_source_copy_tags({}) is None
