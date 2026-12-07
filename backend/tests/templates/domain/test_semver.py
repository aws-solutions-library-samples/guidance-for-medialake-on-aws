"""Unit + property tests for the templates SemVer domain module.

 (range → exact resolution), 6.4 (padded SemVer
lexical-sort == semantic-sort), and the ``TEMPLATE-007`` unresolvable-range error.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

# Ensure backend/src is importable for qualified ``templates.*`` imports.
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import InvalidManifestError, UnresolvableRangeError
from templates.domain.semver import (
    Version,
    padded_semver,
    parse_range,
    resolve_range,
    satisfies,
)

_component = st.integers(min_value=0, max_value=99999)
_versions = st.builds(lambda a, b, c: f"{a}.{b}.{c}", _component, _component, _component)


class TestPaddedSemver:
    def test_pads_each_component_to_five_digits(self) -> None:
        assert padded_semver("1.2.4") == "00001.00002.00004"

    def test_invalid_version_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            padded_semver("1.2")

    @given(st.lists(_versions, min_size=2, max_size=40, unique=True))
    def test_lexical_sort_equals_semantic_sort(self, versions: list[str]) -> None:
        by_padded = sorted(versions, key=padded_semver)
        by_semantic = sorted(versions, key=Version.parse)
        assert by_padded == by_semantic


class TestVersion:
    def test_parse_str_roundtrip(self) -> None:
        assert str(Version.parse("2.6.3")) == "2.6.3"

    def test_ordering_is_numeric_not_lexical(self) -> None:
        assert Version.parse("1.2.3") < Version.parse("1.10.0")

    def test_invalid_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            Version.parse("v1.2.3")

    @given(_versions)
    def test_parse_str_roundtrip_property(self, version: str) -> None:
        assert str(Version.parse(version)) == version


class TestResolveRange:
    CANDIDATES = ["1.0.0", "1.2.0", "1.2.4", "1.5.9", "2.0.0", "2.6.3", "3.1.2"]

    def test_caret_resolves_to_highest_in_major(self) -> None:
        assert resolve_range("^1.2.0", self.CANDIDATES) == "1.5.9"

    def test_exact(self) -> None:
        assert resolve_range("1.2.4", self.CANDIDATES) == "1.2.4"

    def test_tilde_locks_minor(self) -> None:
        assert resolve_range("~1.2.0", self.CANDIDATES) == "1.2.4"

    def test_and_range_with_partial_operands(self) -> None:
        assert resolve_range(">=3 <4", self.CANDIDATES) == "3.1.2"

    def test_gte_resolves_highest(self) -> None:
        assert resolve_range(">=2.0.0", self.CANDIDATES) == "3.1.2"

    def test_wildcard_matches_highest(self) -> None:
        assert resolve_range("*", self.CANDIDATES) == "3.1.2"

    def test_unresolvable_raises_template_007(self) -> None:
        with pytest.raises(UnresolvableRangeError) as exc:
            resolve_range("^9.0.0", self.CANDIDATES)
        assert exc.value.error_code == "TEMPLATE-007"
        assert exc.value.status_code == 422

    def test_empty_candidates_raises(self) -> None:
        with pytest.raises(UnresolvableRangeError):
            resolve_range("^1.0.0", [])


class TestSatisfies:
    def test_caret(self) -> None:
        assert satisfies("^1.2.0", "1.4.0")
        assert not satisfies("^1.2.0", "2.0.0")

    def test_caret_zero_major(self) -> None:
        assert satisfies("^0.2.3", "0.2.9")
        assert not satisfies("^0.2.3", "0.3.0")

    def test_and_range(self) -> None:
        assert satisfies(">=3 <4", "3.5.0")
        assert not satisfies(">=3 <4", "4.0.0")

    def test_exact(self) -> None:
        assert satisfies("1.2.3", "1.2.3")
        assert not satisfies("1.2.3", "1.2.4")


class TestParseRange:
    def test_wildcard_is_match_all(self) -> None:
        assert parse_range("*") == []
        assert parse_range("") == []

    def test_caret_expands_to_two_comparators(self) -> None:
        comparators = parse_range("^1.2.0")
        assert len(comparators) == 2
        assert {c.op for c in comparators} == {">=", "<"}
