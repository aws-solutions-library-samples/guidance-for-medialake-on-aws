"""Unit tests and property tests for CF template version comparison.

**Version Comparison Correctness**
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

from domain.version_checker import _parse_semver, compare_stack_version

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HAS_HYPOTHESIS = True
except ImportError:
    HAS_HYPOTHESIS = False


# ==================================================================
# Unit Tests
# ==================================================================


class TestCompareStackVersion:
    """Version comparison logic."""

    def test_current_when_deployed_equals_current(self):
        assert (
            compare_stack_version("1.0.0", current="1.0.0", minimum_supported="1.0.0") == "current"
        )

    def test_current_when_deployed_newer_than_current(self):
        assert (
            compare_stack_version("2.0.0", current="1.0.0", minimum_supported="1.0.0") == "current"
        )

    def test_outdated_when_deployed_older_than_current(self):
        assert (
            compare_stack_version("1.0.0", current="1.1.0", minimum_supported="1.0.0") == "outdated"
        )

    def test_outdated_minor_version(self):
        assert (
            compare_stack_version("1.2.0", current="1.3.0", minimum_supported="1.0.0") == "outdated"
        )

    def test_outdated_patch_version(self):
        assert (
            compare_stack_version("1.0.1", current="1.0.2", minimum_supported="1.0.0") == "outdated"
        )

    def test_unsupported_when_below_minimum(self):
        assert (
            compare_stack_version("0.9.0", current="1.1.0", minimum_supported="1.0.0")
            == "unsupported"
        )

    def test_unsupported_exact_boundary(self):
        assert (
            compare_stack_version("0.9.9", current="1.1.0", minimum_supported="1.0.0")
            == "unsupported"
        )

    def test_outdated_at_minimum_boundary(self):
        # deployed == minimum but < current → outdated
        assert (
            compare_stack_version("1.0.0", current="1.1.0", minimum_supported="1.0.0") == "outdated"
        )

    def test_current_with_defaults(self):
        # Uses module-level defaults (both 1.1.0)
        assert compare_stack_version("1.1.0") == "current"

    def test_a_1_0_0_stack_is_unsupported_with_defaults(self):
        # 1.0.0 trust roles cannot read the redrive Lambda's configuration.
        assert compare_stack_version("1.0.0") == "unsupported"

    def test_current_when_deployed_exceeds_all(self):
        assert (
            compare_stack_version("99.0.0", current="1.0.0", minimum_supported="1.0.0") == "current"
        )


class TestParseSemver:
    """Test the semver parsing helper."""

    def test_standard_version(self):
        assert _parse_semver("1.2.3") == (1, 2, 3)

    def test_two_part_version(self):
        assert _parse_semver("1.2") == (1, 2, 0)

    def test_single_part_version(self):
        assert _parse_semver("1") == (1, 0, 0)

    def test_zero_version(self):
        assert _parse_semver("0.0.0") == (0, 0, 0)

    def test_large_numbers(self):
        assert _parse_semver("100.200.300") == (100, 200, 300)


# ==================================================================
# Property Tests
# ==================================================================


@pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
class TestVersionComparisonProperties:
    """Version Comparison Correctness


    For any version triple (deployed, current, minimum_supported),
    the comparison result is deterministic and correct:
    - current when deployed >= current
    - outdated when minimum <= deployed < current
    - unsupported when deployed < minimum
    """

    @settings(max_examples=200)
    @given(
        major=st.integers(min_value=0, max_value=50),
        minor=st.integers(min_value=0, max_value=50),
        patch=st.integers(min_value=0, max_value=50),
        cur_major=st.integers(min_value=0, max_value=50),
        cur_minor=st.integers(min_value=0, max_value=50),
        cur_patch=st.integers(min_value=0, max_value=50),
        min_major=st.integers(min_value=0, max_value=50),
        min_minor=st.integers(min_value=0, max_value=50),
        min_patch=st.integers(min_value=0, max_value=50),
    )
    def test_version_comparison_correctness(
        self,
        major,
        minor,
        patch,
        cur_major,
        cur_minor,
        cur_patch,
        min_major,
        min_minor,
        min_patch,
    ):
        deployed = f"{major}.{minor}.{patch}"
        current = f"{cur_major}.{cur_minor}.{cur_patch}"
        minimum = f"{min_major}.{min_minor}.{min_patch}"

        result = compare_stack_version(deployed, current=current, minimum_supported=minimum)

        deployed_t = (major, minor, patch)
        current_t = (cur_major, cur_minor, cur_patch)
        minimum_t = (min_major, min_minor, min_patch)

        if deployed_t < minimum_t:
            assert result == "unsupported", (
                f"deployed={deployed} < minimum={minimum} should be unsupported, got {result}"
            )
        elif deployed_t < current_t:
            assert result == "outdated", (
                f"minimum={minimum} <= deployed={deployed} < current={current} should be outdated, got {result}"
            )
        else:
            assert result == "current", (
                f"deployed={deployed} >= current={current} should be current, got {result}"
            )

    @settings(max_examples=100)
    @given(
        major=st.integers(min_value=0, max_value=50),
        minor=st.integers(min_value=0, max_value=50),
        patch=st.integers(min_value=0, max_value=50),
    )
    def test_same_version_always_current(self, major, minor, patch):
        """When deployed == current, result is always 'current' (assuming min <= current)."""
        version = f"{major}.{minor}.{patch}"
        result = compare_stack_version(version, current=version, minimum_supported="0.0.0")
        assert result == "current"
