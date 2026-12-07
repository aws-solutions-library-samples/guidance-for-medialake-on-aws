"""Property-based tests for layer count invariant.

Layer count invariant — For any Lambda function created by
LambdaFactory (Python or Node.js), the total number of attached layers
(base layers + additional layers) shall not exceed 5. The factory's layer
guard shall raise a ValueError before the Lambda is created if the limit
would be exceeded.

**Layer count invariant**
"""

from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from constructs.compute.lambda_factory import LambdaFactory

# =============================================================================
# Constants mirroring lambda_factory.py internals
# =============================================================================

_BASE_LAYER_COUNT = 2  # Powertools + shared-utils
_MAX_LAMBDA_LAYERS = 5
_MAX_EXTRA_LAYERS = _MAX_LAMBDA_LAYERS - _BASE_LAYER_COUNT  # 3


def _make_mock_layers(n: int) -> list:
    """Create a list of n mock Lambda layer objects."""
    return [MagicMock() for _ in range(n)]


# =============================================================================
# Layer count invariant
# =============================================================================


class TestLayerCountInvariant:
    """Layer count invariant.

    For any combination of base layers + additional layers, the total
    never exceeds 5. The factory's _layer_guard() raises ValueError
    when the limit would be exceeded, and accepts valid counts silently.

    """

    @settings(max_examples=50)
    @given(n=st.integers(min_value=0, max_value=_MAX_EXTRA_LAYERS))
    def test_valid_layer_counts_accepted(self, n: int):
        """_layer_guard accepts 0 to 3 extra layers without raising."""
        layers = _make_mock_layers(n)
        # Should not raise — total = base (2) + extra (0..3) = 2..5
        LambdaFactory._layer_guard(layers)

    @settings(max_examples=50)
    @given(n=st.integers(min_value=_MAX_EXTRA_LAYERS + 1, max_value=20))
    def test_invalid_layer_counts_rejected(self, n: int):
        """_layer_guard rejects 4+ extra layers with ValueError."""
        layers = _make_mock_layers(n)
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._layer_guard(layers)

    def test_boundary_at_max_extra_layers(self):
        """Exactly 3 extra layers (the maximum) is accepted."""
        layers = _make_mock_layers(_MAX_EXTRA_LAYERS)
        LambdaFactory._layer_guard(layers)

    def test_boundary_one_over_max(self):
        """Exactly 4 extra layers (one over maximum) is rejected."""
        layers = _make_mock_layers(_MAX_EXTRA_LAYERS + 1)
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._layer_guard(layers)

    def test_empty_layers_accepted(self):
        """Empty layer list is always accepted."""
        LambdaFactory._layer_guard([])

    @settings(max_examples=50)
    @given(n=st.integers(min_value=0, max_value=20))
    def test_total_never_exceeds_max(self, n: int):
        """For any extra layer count, guard ensures total <= 5 or raises."""
        layers = _make_mock_layers(n)
        total = _BASE_LAYER_COUNT + n

        if total <= _MAX_LAMBDA_LAYERS:
            # Should pass silently
            LambdaFactory._layer_guard(layers)
        else:
            # Should reject
            with pytest.raises(ValueError):
                LambdaFactory._layer_guard(layers)
