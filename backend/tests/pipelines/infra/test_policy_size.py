"""The pipeline inline-policy size guard fails above the 9,000-character budget."""

from __future__ import annotations

import pytest
from infra.policy_size import (
    PIPELINE_INLINE_POLICY_BUDGET_CHARS,
    PolicySizeError,
    check_policy_size,
    compact_size,
)


def _document_of_size(size: int) -> dict:
    """A policy-shaped document whose compact JSON is exactly ``size`` characters."""
    empty = compact_size({"Version": "2012-10-17", "Sid": ""})
    return {"Version": "2012-10-17", "Sid": "x" * (size - empty)}


def test_the_budget_is_9000_characters():
    assert PIPELINE_INLINE_POLICY_BUDGET_CHARS == 9_000


def test_compact_size_ignores_whitespace():
    assert compact_size({"a": [1, 2]}) == len('{"a":[1,2]}')


def test_a_document_at_the_budget_passes():
    assert check_policy_size(_document_of_size(9_000)) == 9_000


def test_a_document_over_the_budget_fails_with_size_and_headroom():
    with pytest.raises(PolicySizeError) as excinfo:
        check_policy_size(_document_of_size(9_001))
    message = str(excinfo.value)
    assert "9001 characters" in message
    assert "9000-character budget" in message
    assert "headroom to the budget is -1 characters" in message


def test_another_budget_is_guarded_at_its_own_size():
    assert check_policy_size(_document_of_size(1_000), budget=1_000) == 1_000
    with pytest.raises(PolicySizeError) as excinfo:
        check_policy_size(_document_of_size(1_001), budget=1_000, name="Other")
    assert str(excinfo.value).startswith("Other is 1001 characters")
