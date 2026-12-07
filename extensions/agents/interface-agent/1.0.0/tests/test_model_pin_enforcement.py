"""The runtime refuses a model outside the run's pinned profile ((a) stand-in).

ISPEC defers the IAM ceiling that would stop the runtime role invoking an
unregistered model; until it lands, the runtime itself refuses any model id that
is not the pinned profile's provider model or one of its fallbacks.
"""

from __future__ import annotations

import pytest
from model_pin import ModelNotPinned, allowed_model_ids, enforce_pinned_model

_MODEL = {
    "modelProfileId": "mp-1",
    "providerModelId": "us.anthropic.claude-sonnet-5-5",
    "fallbackProviderModelIds": ["us.anthropic.claude-sonnet-4-6"],
}


def test_refuses_model_outside_pinned_profile_and_fallbacks():
    assert (
        enforce_pinned_model(_MODEL, "us.anthropic.claude-sonnet-5-5")
        == "us.anthropic.claude-sonnet-5-5"
    )
    assert (
        enforce_pinned_model(_MODEL, "us.anthropic.claude-sonnet-4-6")
        == "us.anthropic.claude-sonnet-4-6"
    )
    for other in ("anthropic.claude-opus-9", "", "us.anthropic.claude-sonnet-5-5 "):
        with pytest.raises(ModelNotPinned):
            enforce_pinned_model(_MODEL, other)
    assert allowed_model_ids(_MODEL) == [
        "us.anthropic.claude-sonnet-5-5",
        "us.anthropic.claude-sonnet-4-6",
    ]


def test_a_context_without_a_model_refuses_everything():
    with pytest.raises(ModelNotPinned):
        enforce_pinned_model({}, "us.anthropic.claude-sonnet-5-5")
