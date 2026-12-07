"""Property-based and unit tests for LambdaFactory domain_layer parameter.

Tests cover:
- Domain layer injection preserves position invariant
- Layer guard boundary enforcement
- Unit tests for domain_layer=None, domain_layer provided, and layer guard limits

"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from constructs.compute.lambda_factory import _BASE_LAYER_COUNT, _MAX_LAMBDA_LAYERS, LambdaFactory

# ---------------------------------------------------------------------------
# Helpers — simulate the domain_layer injection logic extracted from factory
# ---------------------------------------------------------------------------


def _build_extras(
    domain_layer: object | None,
    layers_extra: list | None,
) -> list:
    """Replicate the injection logic used in every LambdaFactory Python method."""
    extras = list(layers_extra or [])
    if domain_layer is not None:
        extras.insert(0, domain_layer)
    return extras


# Strategies
_sentinel = object()  # stand-in for a real ILayerVersion

# 0-3 extra layers (within the valid range)
_valid_extras = st.lists(st.just(_sentinel), min_size=0, max_size=3)

# A non-None domain layer (just a sentinel object)
_domain_layer = st.just(_sentinel)


# ---------------------------------------------------------------------------
# Domain Layer Injection Preserves Position Invariant
# ---------------------------------------------------------------------------


class TestDomainLayerInjectionProperty:
    """Domain layer injection preserves position invariant.

    For any non-None domain_layer and any layers_extra (0-3 items),
    domain layer appears at index 0 of extras; for domain_layer=None,
    extras equals input layers_extra.

    """

    @settings(max_examples=200)
    @given(layers_extra=_valid_extras)
    def test_domain_layer_at_index_zero(self, layers_extra: list) -> None:
        """When domain_layer is provided, it appears at index 0."""
        domain_layer = _sentinel
        extras = _build_extras(domain_layer, layers_extra)
        assert extras[0] is domain_layer
        assert extras[1:] == layers_extra

    @settings(max_examples=200)
    @given(layers_extra=_valid_extras)
    def test_none_domain_layer_preserves_extras(self, layers_extra: list) -> None:
        """When domain_layer is None, extras equals input layers_extra."""
        extras = _build_extras(None, layers_extra)
        assert extras == layers_extra

    @settings(max_examples=200)
    @given(layers_extra=_valid_extras)
    def test_original_list_not_mutated(self, layers_extra: list) -> None:
        """The original layers_extra list is never mutated."""
        original = list(layers_extra)
        _build_extras(_sentinel, layers_extra)
        assert layers_extra == original


# ---------------------------------------------------------------------------
# Layer Guard Boundary Enforcement
# ---------------------------------------------------------------------------


class TestLayerGuardBoundaryProperty:
    """Layer guard boundary enforcement.

    For extras length 0-3, _layer_guard() succeeds; for length 4+,
    raises ValueError.

    """

    @settings(max_examples=200)
    @given(
        n=st.integers(
            min_value=0,
            max_value=_MAX_LAMBDA_LAYERS - _BASE_LAYER_COUNT,
        )
    )
    def test_valid_extras_pass(self, n: int) -> None:
        """Extras of length 0 to MAX-BASE succeed without error."""
        extras = [_sentinel] * n
        LambdaFactory._layer_guard(extras)  # should not raise

    @settings(max_examples=200)
    @given(
        n=st.integers(
            min_value=_MAX_LAMBDA_LAYERS - _BASE_LAYER_COUNT + 1,
            max_value=10,
        )
    )
    def test_excess_extras_raise(self, n: int) -> None:
        """Extras of length > MAX-BASE raise ValueError."""
        extras = [_sentinel] * n
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._layer_guard(extras)


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


class TestDomainLayerNonePreservesExisting:
    """Unit tests: domain_layer=None preserves existing behavior."""

    def test_none_with_empty_extras(self) -> None:
        extras = _build_extras(None, None)
        assert extras == []

    def test_none_with_some_extras(self) -> None:
        layer_a, layer_b = object(), object()
        extras = _build_extras(None, [layer_a, layer_b])
        assert extras == [layer_a, layer_b]


class TestDomainLayerProvidedInsertsAtZero:
    """Unit tests: domain_layer provided inserts at position 0."""

    def test_inserts_before_empty_extras(self) -> None:
        dl = object()
        extras = _build_extras(dl, None)
        assert extras == [dl]

    def test_inserts_before_existing_extras(self) -> None:
        dl = object()
        extra_a = object()
        extras = _build_extras(dl, [extra_a])
        assert extras[0] is dl
        assert extras[1] is extra_a
        assert len(extras) == 2


class TestLayerGuardRaisesOnExcess:
    """Unit tests: layer guard raises ValueError when total exceeds 5."""

    def test_three_extras_ok(self) -> None:
        """3 extras + 2 base = 5 total — at the limit."""
        LambdaFactory._layer_guard([_sentinel] * 3)

    def test_four_extras_raises(self) -> None:
        """4 extras + 2 base = 6 total — exceeds limit."""
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._layer_guard([_sentinel] * 4)

    def test_domain_layer_plus_extras_counted(self) -> None:
        """domain_layer + 3 layers_extra = 4 extras total — exceeds limit."""
        dl = object()
        extras = _build_extras(dl, [object(), object(), object()])
        assert len(extras) == 4
        with pytest.raises(ValueError, match="Too many extra layers"):
            LambdaFactory._layer_guard(extras)

    def test_domain_layer_plus_two_extras_ok(self) -> None:
        """domain_layer + 2 layers_extra = 3 extras total — at the limit."""
        dl = object()
        extras = _build_extras(dl, [object(), object()])
        assert len(extras) == 3
        LambdaFactory._layer_guard(extras)  # should not raise
