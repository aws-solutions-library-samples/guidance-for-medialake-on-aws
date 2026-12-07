"""Property-based tests for Batch Size Validation.

Batch Size Validation — for any batch request with more than
100 items, Pydantic validation SHALL reject the request. For any batch
request with 1 to 100 items, validation SHALL succeed.

"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from shared_utilities.batch_models import BatchRequest

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Generate a list of IDs with length between 1 and 100 (valid range)
valid_batch_ids = st.lists(
    st.text(
        min_size=1,
        max_size=36,
        alphabet=st.characters(
            categories=("L", "N"),
            min_codepoint=ord("a"),
            max_codepoint=ord("z"),
        ),
    ),
    min_size=1,
    max_size=100,
)

# Generate a list of IDs with length > 100 (invalid range)
oversized_batch_ids = st.lists(
    st.text(
        min_size=1,
        max_size=36,
        alphabet=st.characters(
            categories=("L", "N"),
            min_codepoint=ord("a"),
            max_codepoint=ord("z"),
        ),
    ),
    min_size=101,
    max_size=200,
)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestBatchSizeValidation:
    """Batch Size Validation."""

    @settings(max_examples=200, deadline=None)
    @given(ids=oversized_batch_ids)
    def test_rejects_batch_over_100_items(self, ids: list[str]):
        """

        Generate batch requests with >100 items; verify Pydantic
        validation rejects them.
        """
        with pytest.raises(ValidationError):
            BatchRequest(ids=ids)

    @settings(max_examples=200, deadline=None)
    @given(ids=valid_batch_ids)
    def test_accepts_batch_1_to_100_items(self, ids: list[str]):
        """

        Generate batch requests with 1–100 items; verify validation
        succeeds.
        """
        request = BatchRequest(ids=ids)
        assert len(request.ids) == len(ids)
        assert 1 <= len(request.ids) <= 100

    def test_rejects_empty_batch(self):
        """

        An empty batch (0 items) should be rejected.
        """
        with pytest.raises(ValidationError):
            BatchRequest(ids=[])

    def test_accepts_exactly_100_items(self):
        """

        Exactly 100 items should be accepted (boundary).
        """
        ids = [f"id-{i}" for i in range(100)]
        request = BatchRequest(ids=ids)
        assert len(request.ids) == 100

    def test_rejects_exactly_101_items(self):
        """

        Exactly 101 items should be rejected (boundary).
        """
        ids = [f"id-{i}" for i in range(101)]
        with pytest.raises(ValidationError):
            BatchRequest(ids=ids)
