"""Tests for the ``intent_router`` configuration block.

The router is a runtime model installed through the runtime API, so this block holds only how Search uses it: whether the query path consults
it, its latency budget, and the channel-rank diagnostic. These tests pin the shipped
posture (not consulted) and that the block parses wherever it can arrive from.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.defaults import INTENT_ROUTER_DEFAULTS, get_code_defaults
from config.models.merged_models import IntentRouterConfig, MergedConfig

_REPO_INFRA = Path(__file__).resolve().parents[3]


class TestDefaults:
    def test_the_router_is_not_consulted_by_default(self):
        """``consult_on_query`` defaults off because the router is an unevaluated ranking input."""
        assert IntentRouterConfig().consult_on_query is False

    def test_defaults_dict_and_model_agree(self):
        assert IntentRouterConfig(**INTENT_ROUTER_DEFAULTS).model_dump() == {
            "consult_on_query": False,
            "capture_channel_ranks": False,
            "budget_ms": 8000,
        }

    @pytest.mark.parametrize("retired", ["enabled", "models"])
    def test_the_deployment_keys_are_gone(self, retired):
        """The CDK router stack is gone; a stale key is refused, not ignored."""
        with pytest.raises(ValidationError):
            IntentRouterConfig(**{retired: True})

    def test_the_budget_must_be_positive(self):
        with pytest.raises(ValidationError):
            IntentRouterConfig(budget_ms=0)


class TestMergedConfigWiring:
    @staticmethod
    def _merged(**overrides) -> dict:
        """A minimally-valid MergedConfig payload. Mirrors TestShotsRequiresOnnx._merged."""
        base = get_code_defaults()
        base["deployment"]["environment"] = "dev"
        base["cognito"] = {
            "initial_user": {
                "first_name": "Test",
                "last_name": "User",
                "email": "test@example.com",
            }
        }
        base.update(overrides)
        return base

    def test_the_block_is_optional_and_defaults_to_the_shipped_posture(self):
        base = self._merged()
        base.pop("intent_router", None)
        cfg = MergedConfig(**base)
        assert cfg.intent_router.model_dump() == IntentRouterConfig().model_dump()

    def test_code_defaults_include_the_block(self):
        assert get_code_defaults()["intent_router"] == INTENT_ROUTER_DEFAULTS

    def test_the_defaults_dict_is_not_shared_between_calls(self):
        first = get_code_defaults()["intent_router"]
        first["budget_ms"] = 1
        assert get_code_defaults()["intent_router"]["budget_ms"] == 8000

    def test_a_retired_key_fails_through_merged_config_too(self):
        with pytest.raises(ValidationError):
            MergedConfig(**self._merged(intent_router={"enabled": True}))

    def test_audio_models_is_gone(self):
        """Audio models are runtime models now; the CDK block is refused."""
        with pytest.raises(ValidationError):
            MergedConfig(**self._merged(audio_models={"enabled": True}))


class TestBaseConfigJson:
    """base-config.json is the file an operator actually edits."""

    def test_the_shipped_block_parses_and_is_not_consulted(self):
        raw = json.loads((_REPO_INFRA / "base-config.json").read_text())
        assert "intent_router" in raw, (
            "base-config.json must carry the block explicitly — an operator turning the "
            "router on should find the switch already there, not have to know the key name"
        )
        cfg = IntentRouterConfig(**raw["intent_router"])
        assert cfg.consult_on_query is False, (
            "shipping consult_on_query=true would put an unevaluated ranking input on "
            "every tenant's live query path at deploy"
        )

    def test_the_shipped_block_matches_the_code_defaults(self):
        raw = json.loads((_REPO_INFRA / "base-config.json").read_text())
        assert raw["intent_router"] == INTENT_ROUTER_DEFAULTS


class TestCaptureChannelRanks:
    """The diagnostic that makes an offline evaluation assemblable at all."""

    def test_it_ships_off(self):
        assert IntentRouterConfig().capture_channel_ranks is False

    def test_it_does_not_imply_consulting_the_router(self):
        """Capture is for measuring; consulting is for serving."""
        cfg = IntentRouterConfig(capture_channel_ranks=True)
        assert cfg.consult_on_query is False
