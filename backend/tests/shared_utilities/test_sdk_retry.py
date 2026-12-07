"""shared_utilities.sdk_retry: the retry policy runtime-created compute carries."""

from __future__ import annotations

import pytest

from shared_utilities.sdk_retry import (
    sdk_retry_env,
    with_background_sdk_retry_env,
    with_sdk_retry_env,
)


@pytest.mark.parametrize(
    ("timeout", "attempts"),
    [(None, "4"), (3, "4"), (60, "4"), (61, "8"), (900, "8")],
)
def test_attempts_follow_the_timeout(timeout, attempts):
    assert sdk_retry_env(timeout) == {"AWS_RETRY_MODE": "standard", "AWS_MAX_ATTEMPTS": attempts}


def test_the_policy_wins_and_other_keys_are_kept():
    env = {"A": "1", "AWS_MAX_ATTEMPTS": "1", "AWS_RETRY_MODE": "legacy"}
    assert with_sdk_retry_env(env, 900) == {
        "A": "1",
        "AWS_MAX_ATTEMPTS": "8",
        "AWS_RETRY_MODE": "standard",
    }
    assert env["AWS_MAX_ATTEMPTS"] == "1", "the caller's mapping is not mutated"


def test_containers_get_the_background_budget():
    assert with_background_sdk_retry_env({})["AWS_MAX_ATTEMPTS"] == "8"
