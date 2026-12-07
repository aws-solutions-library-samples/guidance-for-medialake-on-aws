"""Property-based test for FGAC Pattern Coverage.

FGAC Pattern Coverage — For any rollover index name matching
``activity-logs-NNNNNN`` or ``audit-logs-NNNNNN``, the existing FGAC patterns
``["activity-*", "audit-*"]`` match.

"""

from __future__ import annotations

import fnmatch

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# FGAC patterns from the activity-audit category (data_plane_stack.py)
# ---------------------------------------------------------------------------

FGAC_PATTERNS = ["activity-*", "audit-*"]

# ---------------------------------------------------------------------------
# Rollover index prefixes
# ---------------------------------------------------------------------------

ACTIVITY_LOGS_PREFIX = "activity-logs-"
AUDIT_LOGS_PREFIX = "audit-logs-"

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

six_digit_suffix = st.integers(min_value=1, max_value=999999).map(lambda n: f"{n:06d}")

activity_index_names = six_digit_suffix.map(lambda s: f"{ACTIVITY_LOGS_PREFIX}{s}")
audit_index_names = six_digit_suffix.map(lambda s: f"{AUDIT_LOGS_PREFIX}{s}")
rollover_index_names = st.one_of(activity_index_names, audit_index_names)


def _matches_any_fgac_pattern(index_name: str) -> bool:
    """Return True if index_name matches at least one FGAC pattern."""
    return any(fnmatch.fnmatch(index_name, pat) for pat in FGAC_PATTERNS)


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------


class TestFgacPatternCoverage:
    """FGAC Pattern Coverage."""

    @settings(max_examples=200, deadline=None)
    @given(suffix=six_digit_suffix)
    def test_activity_logs_index_matches_fgac_pattern(self, suffix: str) -> None:
        """Any activity-logs-NNNNNN index is covered by FGAC patterns."""
        index_name = f"{ACTIVITY_LOGS_PREFIX}{suffix}"
        assert _matches_any_fgac_pattern(index_name), (
            f"FGAC patterns {FGAC_PATTERNS} do not match rollover index {index_name!r}"
        )

    @settings(max_examples=200, deadline=None)
    @given(suffix=six_digit_suffix)
    def test_audit_logs_index_matches_fgac_pattern(self, suffix: str) -> None:
        """Any audit-logs-NNNNNN index is covered by FGAC patterns."""
        index_name = f"{AUDIT_LOGS_PREFIX}{suffix}"
        assert _matches_any_fgac_pattern(index_name), (
            f"FGAC patterns {FGAC_PATTERNS} do not match rollover index {index_name!r}"
        )

    @settings(max_examples=200, deadline=None)
    @given(index_name=rollover_index_names)
    def test_any_rollover_index_matches_fgac_pattern(self, index_name: str) -> None:
        """Any rollover index (activity-logs or audit-logs) is covered."""
        assert _matches_any_fgac_pattern(index_name), (
            f"FGAC patterns {FGAC_PATTERNS} do not match rollover index {index_name!r}"
        )
