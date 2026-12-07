"""Tests for ``shared_utilities.release`` — the release.yaml contract."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from shared_utilities.models import SourceManifestModel
from shared_utilities.release import (
    ChangeKind,
    DateSource,
    ReleaseRecord,
    ReleaseRecordError,
    expected_change_kind,
    parse_release_record,
    parse_semver,
)


def _record(**overrides):
    base = {
        "api_version": "medialake.release/v1",
        "released_at": date(2026, 9, 6),
        "change_kind": "fix",
        "notes": "Fixes the thing.",
    }
    base.update(overrides)
    return base


class TestParsing:
    def test_minimal_record_parses(self) -> None:
        rec = parse_release_record(_record())
        assert rec.released_at == date(2026, 9, 6)
        assert rec.change_kind is ChangeKind.FIX
        assert rec.date_source is DateSource.AUTHORED
        assert rec.breaking is False

    def test_g8_anti_regression_released_at_is_actually_carried(self) -> None:
        """A parsed model demonstrably carries ``released_at``.

        The bug class this pins: a base model with ``extra="ignore"`` would accept
        this input and silently drop the field. ``SourceManifestModel`` must be
        the base and the field must survive.
        """
        assert issubclass(ReleaseRecord, SourceManifestModel)
        assert ReleaseRecord.model_config.get("extra") == "forbid"
        rec = parse_release_record(_record(released_at="2026-09-06"))
        assert "released_at" in rec.model_fields_set
        assert rec.model_dump()["released_at"] == date(2026, 9, 6)

    def test_unknown_key_is_refused_and_named(self) -> None:
        with pytest.raises(ReleaseRecordError) as excinfo:
            parse_release_record(_record(releasedAt="2026-09-06"), path="x/1.0.0/release.yaml")
        assert "x/1.0.0/release.yaml" in str(excinfo.value)
        assert "unknown key 'releasedAt'" in str(excinfo.value)

    def test_yaml_date_object_accepted_string_date_accepted_datetime_refused(self) -> None:
        expected = date(2026, 1, 2)
        assert parse_release_record(_record(released_at=date(2026, 1, 2))).released_at == expected
        assert parse_release_record(_record(released_at="2026-01-02")).released_at == expected
        with pytest.raises(ReleaseRecordError, match="YYYY-MM-DD"):
            parse_release_record(_record(released_at=datetime(2026, 1, 2, 3, 4, 5)))
        with pytest.raises(ReleaseRecordError, match="YYYY-MM-DD"):
            parse_release_record(_record(released_at="2026-01-02T03:04:05Z"))

    def test_notes_required_and_not_blank(self) -> None:
        with pytest.raises(ReleaseRecordError, match="notes"):
            parse_release_record(_record(notes="   \n"))
        data = _record()
        del data["notes"]
        with pytest.raises(ReleaseRecordError, match="notes"):
            parse_release_record(data)

    def test_top_level_must_be_mapping(self) -> None:
        with pytest.raises(ReleaseRecordError, match="mapping"):
            parse_release_record(["not", "a", "mapping"])

    def test_wrong_api_version_refused(self) -> None:
        with pytest.raises(ReleaseRecordError, match="api_version"):
            parse_release_record(_record(api_version="medialake.release/v2"))


class TestBreakingAgreesWithKind:
    def test_breaking_kind_requires_breaking_true(self) -> None:
        with pytest.raises(ReleaseRecordError, match="disagrees"):
            parse_release_record(_record(change_kind="breaking"))
        rec = parse_release_record(_record(change_kind="breaking", breaking=True))
        assert rec.breaking is True

    def test_non_breaking_kind_refuses_breaking_true(self) -> None:
        with pytest.raises(ReleaseRecordError, match="disagrees"):
            parse_release_record(_record(change_kind="feature", breaking=True))


class TestOptionalFields:
    def test_supersedes_must_be_semver(self) -> None:
        assert parse_release_record(_record(supersedes="1.4.9")).supersedes == "1.4.9"
        with pytest.raises(ReleaseRecordError, match="semantic version"):
            parse_release_record(_record(supersedes="v1.4"))

    def test_sha_shape(self) -> None:
        assert parse_release_record(_record(source_commit_sha="3777fccb0")).source_commit_sha
        with pytest.raises(ReleaseRecordError, match="hex sha"):
            parse_release_record(_record(source_commit_sha="not-a-sha"))

    def test_pin_reason_min_length(self) -> None:
        with pytest.raises(ReleaseRecordError, match="pin_reason"):
            parse_release_record(_record(pin_reason="short"))
        reason = "Stays on 1.2 until the body is re-tested."
        assert parse_release_record(_record(pin_reason=reason)).pin_reason == reason

    def test_instant_widening_is_midnight_utc(self) -> None:
        assert parse_release_record(_record()).released_at_instant() == "2026-09-06T00:00:00Z"


class TestSemver:
    def test_parse(self) -> None:
        assert parse_semver("1.2.3") == (1, 2, 3, None)
        assert parse_semver("1.2.3-rc.1")[:3] == (1, 2, 3)
        for bad in ("1.2", "01.2.3", "v1.2.3", "1.2.3.4"):
            with pytest.raises(ValueError):
                parse_semver(bad)

    def test_expected_change_kind(self) -> None:
        assert expected_change_kind("1.2.3", "2.0.0") == {ChangeKind.BREAKING}
        assert expected_change_kind("1.2.3", "1.3.0") == {ChangeKind.FEATURE}
        patch_kinds = {ChangeKind.FIX, ChangeKind.DEPENDENCY_BUMP}
        assert expected_change_kind("1.2.3", "1.2.4") == patch_kinds
        with pytest.raises(ValueError, match="does not follow"):
            expected_change_kind("1.2.3", "1.2.3")
        with pytest.raises(ValueError, match="does not follow"):
            expected_change_kind("1.3.0", "1.2.9")


def test_source_commit_sha_must_be_the_whole_value():
    """`$` alone lets a trailing newline through; a SHA is the whole string or nothing."""
    from shared_utilities.release import parse_release_record

    base = {"released_at": "2026-09-19", "change_kind": "feature", "notes": "n"}
    parse_release_record({**base, "source_commit_sha": "abcdef1"})
    with pytest.raises(ValueError):
        parse_release_record({**base, "source_commit_sha": "abcdef1\n"})
