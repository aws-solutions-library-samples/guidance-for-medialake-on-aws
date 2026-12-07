"""``BedrockModels.inference_id`` picks the ID a model is invoked with from a Region.

The profile prefixes a model offers depend on the model as well as the Region
(Sonnet 5.5 has no ``jp.`` profile; Opus 5.5 has no ``ca.`` one), so these pin the
cases the model cards make easy to get wrong.
"""

from __future__ import annotations

from typing import get_args

import pytest

from config.models.yaml_models import BedrockGeography, ClaudeModelName
from constants import BedrockModels as B

SONNET_5_5 = "anthropic.claude-sonnet-5-5"
SONNET_5 = "anthropic.claude-sonnet-5"
OPUS_5_5 = "anthropic.claude-opus-5-5"


@pytest.mark.parametrize(
    ("model_id", "region", "expected"),
    [
        (SONNET_5_5, "us-east-1", f"us.{SONNET_5_5}"),
        (SONNET_5_5, "us-west-2", f"us.{SONNET_5_5}"),
        (SONNET_5_5, "eu-west-1", f"eu.{SONNET_5_5}"),
        (SONNET_5_5, "ca-central-1", f"ca.{SONNET_5_5}"),
        # Sonnet 5 has no ca. profile, so Canada falls back to us.
        (SONNET_5, "ca-central-1", f"us.{SONNET_5}"),
        (SONNET_5, "ap-south-1", f"in.{SONNET_5}"),
        ("anthropic.claude-haiku-5-5", "ap-northeast-1", "jp.anthropic.claude-haiku-5-5"),
        # The one in-Region Claude ID.
        (OPUS_5_5, "eu-west-2", OPUS_5_5),
        (OPUS_5_5, "ca-central-1", f"us.{OPUS_5_5}"),
    ],
)
def test_a_bare_id_resolves_to_the_most_local_profile(model_id, region, expected):
    assert B.inference_id(model_id, region) == expected


def test_sonnet_5_5_has_no_profile_in_tokyo_unless_global_is_chosen():
    with pytest.raises(ValueError, match="bedrock_geography: global"):
        B.inference_id(SONNET_5_5, "ap-northeast-1")
    assert B.inference_id(SONNET_5_5, "ap-northeast-1", "global") == f"global.{SONNET_5_5}"


def test_an_explicit_geography_must_serve_the_region():
    assert B.inference_id(SONNET_5_5, "us-east-1", "us") == f"us.{SONNET_5_5}"
    with pytest.raises(ValueError, match="'eu' geography in us-east-1"):
        B.inference_id(SONNET_5_5, "us-east-1", "eu")


def test_marengo_has_no_global_profile():
    with pytest.raises(ValueError):
        B.inference_id(B.MARENGO_EMBED_3, "us-east-2", "global")


@pytest.mark.parametrize(
    "model_id",
    [
        "us.anthropic.x",
        "arn:aws:bedrock:eu-west-1:123456789012:inference-profile/eu.anthropic.x",
        "anthropic.claude-unknown-9",
    ],
)
def test_pins_and_unknown_ids_pass_through(model_id):
    assert B.inference_id(model_id, "eu-west-1") == model_id


def test_marengo_us_destinations_from_us_east_1():
    assert B.destination_regions(B.MARENGO_EMBED_3, "us", "us-east-1") == (
        "us-east-1",
        "us-east-2",
        "us-west-2",
    )


def test_the_config_literals_match_the_table():
    assert set(get_args(ClaudeModelName)) == set(B.CLAUDE_MODELS)
    assert set(get_args(BedrockGeography)) == set(B.GEOGRAPHIES)
    assert B.claude_model_id(B.DEFAULT_CLAUDE_MODEL) == SONNET_5_5


def test_sonnet_4_6_is_not_offered():
    assert "anthropic.claude-sonnet-4-6" not in B.CLAUDE_MODELS.values()
    assert "anthropic.claude-sonnet-4-6" not in B.PROFILES
