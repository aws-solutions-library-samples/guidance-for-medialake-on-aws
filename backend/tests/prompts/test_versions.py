"""Semantic versions, ranges, sort keys and update availability."""

from __future__ import annotations

import pytest
from domain.errors import ContentValidationError
from domain.update_availability import compute_prompt_update_availability
from domain.versions import (
    SemVer,
    bump_version,
    compare_bumps,
    latest_by_major,
    max_bump,
    newest,
    parse_range,
    version_key,
)
from hypothesis import given
from hypothesis import strategies as st


class TestSemVer:
    def test_parse_and_str(self):
        assert str(SemVer.parse("2.10.1")) == "2.10.1"

    @pytest.mark.parametrize("bad", ["1.0", "v1.0.0", "1.0.0-beta", "x", ""])
    def test_invalid(self, bad):
        assert not SemVer.is_valid(bad)
        with pytest.raises(ContentValidationError):
            SemVer.parse(bad)

    def test_ordering_is_numeric_not_lexical(self):
        assert SemVer.parse("1.10.0") > SemVer.parse("1.9.0")

    def test_bumps(self):
        v = SemVer(1, 2, 3)
        assert str(v.bump("patch")) == "1.2.4"
        assert str(v.bump("minor")) == "1.3.0"
        assert str(v.bump("major")) == "2.0.0"

    def test_first_version(self):
        assert bump_version(None, "patch") == "1.0.0"
        assert bump_version("1.0.0", "minor") == "1.1.0"


class TestKeys:
    def test_zero_padded(self):
        assert version_key("2.10.1") == "000002.000010.000001"

    @given(
        st.lists(
            st.tuples(st.integers(0, 999), st.integers(0, 999), st.integers(0, 999)),
            min_size=2,
            max_size=20,
        )
    )
    def test_key_order_is_semver_order(self, triples):
        versions = [SemVer(*t) for t in triples]
        by_key = sorted(versions, key=lambda v: v.key)
        assert by_key == sorted(versions)


class TestRanges:
    @pytest.mark.parametrize("text", ["^2", "^2.1", "^2.1.0", " ^ 2 "])
    def test_caret_major(self, text):
        assert parse_range(text) == 2

    @pytest.mark.parametrize("bad", ["2", "~2", ">=2", "^x", "latest"])
    def test_invalid_range(self, bad):
        with pytest.raises(ContentValidationError, match="range"):
            parse_range(bad)

    def test_latest_by_major(self):
        assert latest_by_major(["1.0.0", "1.2.0", "2.0.1", "2.0.0", "1.1.9"]) == {
            "1": "1.2.0",
            "2": "2.0.1",
        }
        assert latest_by_major([]) == {}

    def test_newest(self):
        assert newest(["1.0.0", "2.0.0", "1.5.0"]) == "2.0.0"
        assert newest([]) is None


class TestBumps:
    def test_compare_and_max(self):
        assert compare_bumps("major", "minor") > 0
        assert compare_bumps("patch", "patch") == 0
        assert max_bump("patch", None, "minor") == "minor"
        assert max_bump() == "patch"


class TestUpdateAvailability:
    def test_range_is_current_within_its_major(self):
        a = compute_prompt_update_availability(range_="^1", latest_version="1.9.0")
        assert a.state.value == "current"

    def test_range_behind_a_newer_major_is_breaking(self):
        a = compute_prompt_update_availability(range_="^1", latest_version="2.0.0")
        assert a.state.value == "update_available"
        assert a.has_breaking_changes is True
        assert a.remedy is not None and a.remedy.suggested_version == "2.0.0"

    def test_exact_version_behind_a_patch_is_not_breaking(self):
        a = compute_prompt_update_availability(pinned_version="1.0.0", latest_version="1.0.1")
        assert a.state.value == "update_available" and a.has_breaking_changes is False

    def test_label_resolves_through_the_label_map(self):
        a = compute_prompt_update_availability(
            label="production", labels={"production": "1.0.0"}, latest_version="2.0.0"
        )
        assert a.state.value == "update_available" and a.has_breaking_changes is True

    def test_unknown_label_or_no_versions_is_current(self):
        assert (
            compute_prompt_update_availability(
                label="x", labels={}, latest_version="1.0.0"
            ).state.value
            == "current"
        )
        assert (
            compute_prompt_update_availability(range_="^1", latest_version=None).state.value
            == "current"
        )
