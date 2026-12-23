"""Property-based test for FGAC Pattern Coverage.

FGAC Pattern Coverage — for any rollover index name the activity-events stream
can mint (``activity-events-NNNNNN``), the activity-audit category's FGAC
patterns ``["activity-*", "audit-*"]`` match, so a rollover never produces an
index the audit role cannot write.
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
# Rollover index prefix (one stream: infra/constants OpenSearch.ACTIVITY_EVENTS_*)
# ---------------------------------------------------------------------------

ACTIVITY_EVENTS_PREFIX = "activity-events-"

six_digit_suffix = st.integers(min_value=1, max_value=999999).map(lambda n: f"{n:06d}")


def _matches_any_fgac_pattern(index_name: str) -> bool:
    """Return True if index_name matches at least one FGAC pattern."""
    return any(fnmatch.fnmatch(index_name, pat) for pat in FGAC_PATTERNS)


class TestFgacPatternCoverage:
    """FGAC Pattern Coverage."""

    @settings(max_examples=200, deadline=None)
    @given(suffix=six_digit_suffix)
    def test_activity_events_index_matches_fgac_pattern(self, suffix: str) -> None:
        """Any activity-events-NNNNNN rollover index is covered by FGAC patterns."""
        index_name = f"{ACTIVITY_EVENTS_PREFIX}{suffix}"
        assert _matches_any_fgac_pattern(index_name), (
            f"FGAC patterns {FGAC_PATTERNS} do not match rollover index {index_name!r}"
        )

    def test_the_aliases_are_covered_too(self) -> None:
        """The write/read aliases go through the same FGAC role."""
        for alias in ("activity-events-write", "activity-events-read"):
            assert _matches_any_fgac_pattern(alias)
