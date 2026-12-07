"""Property-based tests for EventBridge pattern validation.

Invalid patterns rejected with specific validation failure details (PIPE_008).
Valid patterns with valid fields produce no PIPE_008 errors.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.validation import (
    VALID_EVENT_PATTERN_FIELDS,
    validate_event_pattern,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Invalid top-level keys: strings that are NOT in VALID_EVENT_PATTERN_FIELDS
_valid_fields_list = sorted(VALID_EVENT_PATTERN_FIELDS)

invalid_key_strategy = st.text(min_size=1, max_size=30).filter(
    lambda k: k not in VALID_EVENT_PATTERN_FIELDS
)

# Valid top-level keys (excluding "detail" which has special handling)
valid_non_detail_key_strategy = st.sampled_from([f for f in _valid_fields_list if f != "detail"])

# Valid pattern values: arrays of strings/numbers
valid_pattern_value_strategy = st.lists(
    st.one_of(st.text(min_size=1, max_size=30), st.integers(-100, 100)),
    min_size=1,
    max_size=5,
)

# Valid detail value: dict of field → array of strings
valid_detail_value_strategy = st.dictionaries(
    st.text(min_size=1, max_size=20),
    st.lists(st.text(min_size=1, max_size=20), min_size=1, max_size=3),
    min_size=1,
    max_size=3,
)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestEventPatternValidation:
    """EventBridge Pattern Validation."""

    # ------------------------------------------------------------------
    # Any dict with invalid top-level keys → PIPE_008
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(invalid_key=invalid_key_strategy)
    def test_invalid_top_level_keys_produce_pipe_008(self, invalid_key: str):
        """

        For any dict with at least one invalid top-level key,
        validate_event_pattern() returns a PIPE_008 error.
        """
        pattern = {invalid_key: ["some-value"]}
        result = validate_event_pattern(pattern)

        pipe_008_errors = [e for e in result.errors if e.code == "PIPE_008"]
        assert len(pipe_008_errors) > 0, (
            f"Expected PIPE_008 for invalid key '{invalid_key}', "
            f"but got no PIPE_008 errors. Errors: {result.errors}"
        )

    # ------------------------------------------------------------------
    # Valid pattern with valid fields → no PIPE_008
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        key=valid_non_detail_key_strategy,
        values=valid_pattern_value_strategy,
    )
    def test_valid_pattern_with_valid_fields_no_pipe_008(self, key: str, values: list):
        """

        For any valid pattern with valid top-level fields and array values,
        validate_event_pattern() returns no PIPE_008 errors.
        """
        pattern = {key: values}
        result = validate_event_pattern(pattern)

        pipe_008_errors = [e for e in result.errors if e.code == "PIPE_008"]
        assert len(pipe_008_errors) == 0, (
            f"Unexpected PIPE_008 for valid pattern {pattern}: "
            f"errors={[e.message for e in pipe_008_errors]}"
        )

    # ------------------------------------------------------------------
    # Valid detail pattern → no PIPE_008
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(detail=valid_detail_value_strategy)
    def test_valid_detail_pattern_no_pipe_008(self, detail: dict):
        """

        For any valid detail pattern (dict of field → array of strings),
        validate_event_pattern() returns no PIPE_008 errors.
        """
        pattern = {"detail": detail}
        result = validate_event_pattern(pattern)

        pipe_008_errors = [e for e in result.errors if e.code == "PIPE_008"]
        assert len(pipe_008_errors) == 0, (
            f"Unexpected PIPE_008 for valid detail pattern {pattern}: "
            f"errors={[e.message for e in pipe_008_errors]}"
        )
