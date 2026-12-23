"""The one rule for an object (design 4.9 compare table), the patterns and the settings."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from shared_utilities.checksum import Checksum
from shared_utilities.copy_worker.decide import (
    COPY_NEW,
    COPY_VERSION,
    IGNORED,
    NOTHING,
    QUEUED_STALE_AFTER,
    REMOVED_AT_SOURCE,
    RESTORED,
    SAME_BYTES,
    decide,
)
from shared_utilities.copy_worker.patterns import matches_filter
from shared_utilities.copy_worker.settings import (
    ConfigError,
    common_settings,
    parse_json,
)
from shared_utilities.copy_worker.state import file_id_of
from shared_utilities.copy_worker.store import ObjectFacts

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def facts(version: str = "2", name: str = "a/b.mov") -> ObjectFacts:
    return ObjectFacts(name=name, version=version, size=3)


def go(row, f, name="a/b.mov", name_filter=None, force=False, now=NOW):
    return decide(row, f, name=name, name_filter=name_filter, now=now, force=force)


# ------------------------------------------------------------ compare table


def test_present_with_no_row_is_a_new_copy():
    assert go(None, facts()).action == COPY_NEW


def test_present_with_a_different_version_is_a_new_version():
    row = {"status": "copied", "copied_version_id": "1"}
    assert go(row, facts("2")).action == COPY_VERSION


def test_present_with_the_copied_version_is_nothing():
    row = {"status": "copied", "copied_version_id": "2"}
    assert go(row, facts("2")).action == NOTHING


def test_a_removed_object_that_is_back_at_its_copied_version_is_restored():
    row = {"status": "removed", "copied_version_id": "2"}
    assert go(row, facts("2")).action == RESTORED


def test_a_removed_object_back_as_a_new_version_is_copied_as_a_new_version():
    row = {"status": "removed", "copied_version_id": "1"}
    assert go(row, facts("2")).action == COPY_VERSION


MD5 = "9e107d9d372bb6826bd81d3542a419d6"
OTHER_MD5 = "e4d909c290d0fb1ca068ffaddf22cbd0"


def hashed(version: str, value: str = MD5, size: int = 3, algorithm: str = "md5") -> ObjectFacts:
    return ObjectFacts(
        name="a/b.mov", version=version, size=size, checksum=Checksum(algorithm, value)
    )


def copied_row(status: str = "copied", checksum: str = f"md5:{MD5}", size: object = 3) -> dict:
    return {
        "status": status,
        "copied_version_id": "1",
        "copied_checksum": checksum,
        "size": size,
    }


def test_a_new_version_with_the_copys_content_hash_and_size_is_the_same_bytes():
    assert go(copied_row(), hashed("2")).action == SAME_BYTES
    # The table gives the size as a Decimal.
    assert go(copied_row(size=Decimal(3)), hashed("2")).action == SAME_BYTES


def test_a_removed_object_back_with_the_same_bytes_is_the_same_bytes():
    assert go(copied_row("removed"), hashed("2")).action == SAME_BYTES


def test_a_new_version_with_other_bytes_is_copied():
    assert go(copied_row(), hashed("2", OTHER_MD5)).action == COPY_VERSION
    assert go(copied_row(), hashed("2", size=4)).action == COPY_VERSION


def test_a_transfer_check_alone_never_says_the_same_bytes():
    row = copied_row(checksum="crc32c:0a1b2c3d")
    assert go(row, hashed("2", "0a1b2c3d", algorithm="crc32c")).action == COPY_VERSION


def test_without_a_hash_on_either_side_a_new_version_is_copied():
    assert go(copied_row(), facts("2")).action == COPY_VERSION  # the store gave none
    assert go(copied_row(checksum=""), hashed("2")).action == COPY_VERSION  # the copy had none
    row = copied_row()
    del row["size"]
    assert go(row, hashed("2")).action == COPY_VERSION


def test_only_a_copied_or_removed_row_is_compared():
    queued = {
        **copied_row("queued"),
        "queued_version_id": "5",
        "queued_at": (NOW - timedelta(minutes=5)).isoformat(),
    }
    assert go(queued, hashed("2")).action == COPY_VERSION  # its size is the queued version's
    failed = {**copied_row("failed"), "failed_version_id": "5"}
    assert go(failed, hashed("2")).action == COPY_VERSION


def test_the_same_version_is_still_nothing_whatever_the_hash():
    row = {**copied_row(), "copied_version_id": "2"}
    assert go(row, hashed("2", OTHER_MD5)).action == NOTHING


def test_absent_with_a_row_is_removed_and_absent_without_one_is_ignored():
    assert go({"status": "copied", "copied_version_id": "1"}, None).action == REMOVED_AT_SOURCE
    assert go(None, None).action == IGNORED
    assert go({"status": "removed"}, None).action == IGNORED


def test_a_queued_version_is_not_queued_twice_until_it_is_stale():
    row = {
        "status": "queued",
        "queued_version_id": "2",
        "queued_at": (NOW - timedelta(minutes=5)).isoformat(),
    }
    assert go(row, facts("2")).action == NOTHING
    old = {**row, "queued_at": (NOW - QUEUED_STALE_AFTER - timedelta(seconds=1)).isoformat()}
    assert go(old, facts("2")).action == COPY_NEW


def test_a_failed_version_waits_for_force():
    row = {"status": "failed", "failed_version_id": "2"}
    assert go(row, facts("2")).action == NOTHING
    assert go(row, facts("2"), force=True).action == COPY_NEW
    assert go(row, facts("3")).action == COPY_NEW


def test_a_folder_marker_is_never_copied():
    assert go(None, facts(name="dir/"), name="dir/").reason == "folder_marker"


# ------------------------------------------------------------------ patterns


@pytest.mark.parametrize(
    ("name", "name_filter", "expected"),
    [
        ("raw/a.mov", {"include": ["raw/"]}, True),
        ("proxy/a.mov", {"include": ["raw/"]}, False),
        ("raw/a.tmp", {"include": ["raw/"], "exclude": ["*.tmp"]}, False),
        ("raw/a.TMP", {"exclude": ["*.tmp"]}, True),
        ("raw/a.mov", {"include": ["  "]}, True),
        ("raw/a.mov", {"exclude": [""]}, True),
        ("a.mov", None, True),
    ],
)
def test_the_patterns_follow_the_s3_connectors_rules(name, name_filter, expected):
    assert matches_filter(name, name_filter) is expected


def test_an_excluded_object_is_ignored_even_with_a_row():
    row = {"status": "copied", "copied_version_id": "1"}
    flt = {"exclude": ["a/"]}
    assert go(row, facts("2"), name_filter=flt).reason == "excluded"
    assert go(None, facts("2"), name_filter=flt).action == IGNORED


# ------------------------------------------------------------------ settings


def test_settings_defaults_and_bounds():
    settings = common_settings({"sourceBucket": "b"}, source="b")
    assert (settings.full_sync_schedule, settings.max_copy_runs, settings.on_source_delete) == (
        "daily",
        8,
        "keep",
    )
    for bad in (
        {"maxCopyRuns": 1},
        {"maxCopyRuns": 2.5},
        {"fullSyncSchedule": "hourly"},
        {"onSourceDelete": "purge"},
        {"include": "x"},
        {"include": ["x"] * 101},
        {"deepVerify": "yes"},
    ):
        with pytest.raises(ConfigError):
            common_settings(bad, source="b")


def test_parse_json_refuses_unusable_config():
    for raw in (None, "", "{", "[]"):
        with pytest.raises(ConfigError):
            parse_json(raw)
    assert parse_json(json.dumps({"a": 1})) == {"a": 1}


def test_the_file_id_is_the_sha256_of_the_name():
    assert file_id_of("a") == "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"
