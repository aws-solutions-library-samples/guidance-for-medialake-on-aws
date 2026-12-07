"""Range-satisfaction test matrix for preset node-version binding.

Exact pins and SemVer ranges (``^2.0.0``, ``>=2.3.0 <3.0.0``) are both
honored; unparseable expressions never match (conservative).

Covers: applicability filtering
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.version_ranges import next_patch_version, parse_semver, range_satisfies


class TestExactPin:
    def test_exact_match(self):
        assert range_satisfies("2.0.0", "2.0.0") is True

    def test_exact_mismatch_patch(self):
        assert range_satisfies("2.0.0", "2.0.1") is False

    def test_exact_mismatch_major(self):
        assert range_satisfies("2.0.0", "3.0.0") is False


class TestCaretRange:
    @pytest.mark.parametrize(
        ("range_expr", "version", "expected"),
        [
            ("^2.0.0", "2.0.0", True),
            ("^2.0.0", "2.5.3", True),
            ("^2.0.0", "2.999.999", True),
            ("^2.0.0", "3.0.0", False),
            ("^2.0.0", "1.9.9", False),
            ("^2.3.0", "2.2.9", False),
            ("^2.3.0", "2.3.0", True),
            ("^2.3.0", "2.4.0", True),
            # ^0.y.z pins the minor (npm semantics)
            ("^0.2.0", "0.2.5", True),
            ("^0.2.0", "0.3.0", False),
            # ^0.0.z pins the patch
            ("^0.0.3", "0.0.3", True),
            ("^0.0.3", "0.0.4", False),
        ],
    )
    def test_caret_matrix(self, range_expr, version, expected):
        assert range_satisfies(range_expr, version) is expected


class TestComparatorSets:
    @pytest.mark.parametrize(
        ("range_expr", "version", "expected"),
        [
            (">=2.3.0 <3.0.0", "2.3.0", True),
            (">=2.3.0 <3.0.0", "2.9.9", True),
            (">=2.3.0 <3.0.0", "3.0.0", False),
            (">=2.3.0 <3.0.0", "2.2.9", False),
            (">1.0.0", "1.0.1", True),
            (">1.0.0", "1.0.0", False),
            ("<=2.0.0", "2.0.0", True),
            ("<=2.0.0", "2.0.1", False),
            ("=1.2.3", "1.2.3", True),
        ],
    )
    def test_comparator_matrix(self, range_expr, version, expected):
        assert range_satisfies(range_expr, version) is expected


class TestWildcardAndInvalid:
    def test_star_matches_everything(self):
        assert range_satisfies("*", "1.2.3") is True

    def test_empty_range_matches(self):
        assert range_satisfies("", "1.2.3") is True

    def test_invalid_version_never_matches(self):
        assert range_satisfies("*", "not-a-version") is False
        assert range_satisfies("^1.0.0", "1.0") is False

    def test_invalid_range_never_matches(self):
        assert range_satisfies("~1.0.0", "1.0.0") is False  # tilde unsupported
        assert range_satisfies("garbage", "1.0.0") is False
        assert range_satisfies("^garbage", "1.0.0") is False


class TestHelpers:
    def test_parse_semver(self):
        assert parse_semver("1.2.3") == (1, 2, 3)
        assert parse_semver("1.2") is None
        assert parse_semver("v1.2.3") is None

    def test_next_patch_version(self):
        assert next_patch_version("1.0.0") == "1.0.1"
        assert next_patch_version("bad") == "1.0.0"
