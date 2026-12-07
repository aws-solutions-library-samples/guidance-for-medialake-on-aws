"""Unit tests for :func:`node_middleware.correlation.resolve_correlation_id`.

Covers the three correlation-id precedence rules; the hypothesis-based
property suite lives in ``test_correlation_properties.py``.
"""

from __future__ import annotations

import pytest
from node_middleware import CORRELATION_HEADER, resolve_correlation_id


def test_existing_correlation_id_is_preserved() -> None:
    payload = {"correlation_id": "trace-abc-123"}
    assert resolve_correlation_id(payload) == "trace-abc-123"


def test_nested_context_correlation_id_is_honoured() -> None:
    payload = {"context": {"correlation_id": "nested-456"}}
    assert resolve_correlation_id(payload) == "nested-456"


def test_top_level_wins_over_nested() -> None:
    payload = {
        "correlation_id": "top-level",
        "context": {"correlation_id": "nested"},
    }
    assert resolve_correlation_id(payload) == "top-level"


@pytest.mark.parametrize("payload", [None, {}, {"correlation_id": ""}, {"correlation_id": None}])
def test_absent_or_empty_correlation_id_generates_uuid(payload) -> None:
    result = resolve_correlation_id(payload)
    assert isinstance(result, str)
    assert len(result) == 32  # UUID hex form


def test_correlation_header_constant() -> None:
    assert CORRELATION_HEADER == "X-Correlation-Id"
