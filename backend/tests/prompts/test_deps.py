"""Dependency wiring tests — the environment-derived cost-gate threshold.

``deps`` is the only place the Lambda environment reaches the domain, so it is
where a deployment variable can silently change behaviour. The cost gate is the
one with teeth: it rejects publishing an output contract whose ``pass_count``
exceeds the threshold, so a threshold that arrives as ``0`` (a typo, an empty
string, a template that failed to interpolate) would reject *every* contract.
These tests pin the fallback so a bad variable degrades to the domain default
rather than breaking publishing.

"""

from __future__ import annotations

import pytest
from api import deps
from domain.validation import DEFAULT_MAX_PASS_COUNT


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12", 12),
        ("1", 1),
        # Anything unusable falls back — never 0, which would reject everything.
        ("", DEFAULT_MAX_PASS_COUNT),
        ("0", DEFAULT_MAX_PASS_COUNT),
        ("-3", DEFAULT_MAX_PASS_COUNT),
        ("six", DEFAULT_MAX_PASS_COUNT),
        ("6.5", DEFAULT_MAX_PASS_COUNT),
    ],
)
def test_max_pass_count_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv("MAX_PROMPT_PASS_COUNT", raw)

    assert deps._max_pass_count() == expected


def test_max_pass_count_defaults_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAX_PROMPT_PASS_COUNT", raising=False)

    assert deps._max_pass_count() == DEFAULT_MAX_PASS_COUNT


def test_service_is_built_with_the_configured_threshold() -> None:
    """The gate the service applies must be the one deps resolved.

    Before this wiring existed the service always used the domain default, so a
    deployment could not tune the gate at all.
    """
    service = deps.create_service("t-test")

    assert service.max_pass_count == deps.MAX_PASS_COUNT
