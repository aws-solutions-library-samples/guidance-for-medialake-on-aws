"""Unit + property tests for the Schema Service version module.

``semver.py`` reduced to ``Version`` and ``padded_major`` with the legacy schema
model; bump and breaking-change detection went
with it.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from schema.domain.errors import SchemaValidationError
from schema.domain.semver import (
    Version,
    padded_major,
)

# --- Strategies ---

_component = st.integers(min_value=0, max_value=99999)
_versions = st.builds(lambda a, b, c: f"{a}.{b}.{c}", _component, _component, _component)


# --- Version Tests ---


class TestVersion:
    def test_parse_str_roundtrip(self) -> None:
        assert str(Version.parse("2.6.3")) == "2.6.3"

    def test_ordering_is_numeric_not_lexical(self) -> None:
        assert Version.parse("1.2.3") < Version.parse("1.10.0")

    def test_zero_version(self) -> None:
        v = Version.parse("0.0.0")
        assert v.major == 0 and v.minor == 0 and v.patch == 0

    def test_invalid_format_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            Version.parse("v1.2.3")

    def test_two_component_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            Version.parse("1.2")

    def test_non_numeric_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            Version.parse("a.b.c")

    def test_empty_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            Version.parse("")

    @given(_versions)
    def test_parse_str_roundtrip_property(self, version: str) -> None:
        assert str(Version.parse(version)) == version

    def test_equality(self) -> None:
        assert Version.parse("1.2.3") == Version(1, 2, 3)

    def test_comparison_major_takes_priority(self) -> None:
        assert Version(2, 0, 0) > Version(1, 99, 99)

    def test_comparison_minor_takes_priority_over_patch(self) -> None:
        assert Version(1, 2, 0) > Version(1, 1, 99)


class TestPaddedMajor:
    def test_pads_major(self) -> None:
        assert padded_major(1) == "00001"

    def test_zero(self) -> None:
        assert padded_major(0) == "00000"

    def test_large_value(self) -> None:
        assert padded_major(99999) == "99999"
