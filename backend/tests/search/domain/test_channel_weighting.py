"""Channel weight resolution — the seam a per-request router plugs into.

What these tests are really pinning is that an unusable per-request weight set degrades
to a correct hybrid search rather than to an error or to an ordering nobody asked for.
"""

from __future__ import annotations

import pytest
from domain.channel_weighting import (
    MIN_ROUTABLE_CHANNELS,
    SKIPPED_NO_USABLE_WEIGHTS,
    SKIPPED_SINGLE_CHANNEL,
    WEIGHT_SOURCE_EVEN,
    WEIGHT_SOURCE_PROFILE,
    WEIGHT_SOURCE_ROUTER,
    is_routable,
    resolve_channel_weights,
)

_CHANNELS = ("keyword:prose", "keyword:identifier", "vectors:visual")


class TestRoutability:
    def test_one_channel_is_not_routable(self):
        # RRF over one list IS that list, so a multiplier cancels out of the comparison.
        assert is_routable(["only"]) is False

    def test_two_channels_are_routable(self):
        assert is_routable(["a", "b"]) is True
        assert MIN_ROUTABLE_CHANNELS == 2

    def test_a_repeated_id_is_not_two_channels(self):
        assert is_routable(["a", "a"]) is False


class TestFallbacks:
    def test_no_router_weights_uses_the_profile(self):
        out = resolve_channel_weights(channel_ids=_CHANNELS, profile_weights={"keyword:prose": 2.0})
        assert out.source == WEIGHT_SOURCE_PROFILE
        assert out.weights == {
            "keyword:prose": 2.0,
            "keyword:identifier": 1.0,
            "vectors:visual": 1.0,
        }
        assert out.degradations == ()

    def test_no_weights_anywhere_is_even(self):
        out = resolve_channel_weights(channel_ids=_CHANNELS)
        assert out.source == WEIGHT_SOURCE_EVEN
        assert set(out.weights.values()) == {1.0}

    def test_the_weight_map_is_complete_not_sparse(self):
        """`rrf` treats an absent key as 1.0, so a sparse map is ambiguous in the plan.

        A reader comparing two requests cannot tell "unweighted" from "not considered"
        unless every fusing channel appears.
        """
        out = resolve_channel_weights(channel_ids=_CHANNELS, profile_weights={})
        assert set(out.weights) == set(_CHANNELS)

    def test_a_single_channel_profile_never_consults_the_router(self):
        out = resolve_channel_weights(
            channel_ids=["only"], router_weights={"only": 5.0}, profile_weights={}
        )
        assert out.source == WEIGHT_SOURCE_EVEN
        assert out.skipped_reason == SKIPPED_SINGLE_CHANNEL
        assert out.weights == {"only": 1.0}


class TestRouterWeights:
    def test_router_weights_are_applied_and_rescaled_to_mean_one(self):
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 0.75, "b": 0.25})
        assert out.source == WEIGHT_SOURCE_ROUTER
        # Centred on 1.0, so ordering is preserved and the scale is comparable to the
        # 1.0 an unweighted channel gets.
        assert out.weights == {"a": 1.5, "b": 0.5}
        assert sum(out.weights.values()) == pytest.approx(len(out.weights))

    def test_rescaling_keeps_an_unweighted_channel_neutral(self):
        """The reason rescaling exists at all.

        Taken literally, a router answering {0.7, 0.3} beside a channel it said nothing
        about would leave that channel on 1.0 — out-weighing BOTH channels the router
        actually ranked, which inverts the router's intent.
        """
        out = resolve_channel_weights(
            channel_ids=("a", "b", "c"), router_weights={"a": 0.7, "b": 0.3}
        )
        assert out.weights["a"] > out.weights["c"] > out.weights["b"]

    def test_rrf_is_invariant_to_the_scale_so_only_ratios_matter(self):
        tenths = resolve_channel_weights(
            channel_ids=("a", "b"), router_weights={"a": 0.6, "b": 0.4}
        )
        percents = resolve_channel_weights(
            channel_ids=("a", "b"), router_weights={"a": 60, "b": 40}
        )
        assert tenths.weights == percents.weights

    def test_an_unweighted_channel_falls_back_to_its_profile_weight(self):
        out = resolve_channel_weights(
            channel_ids=("a", "b", "c"),
            profile_weights={"c": 3.0},
            router_weights={"a": 1.0, "b": 1.0},
        )
        assert out.weights["c"] == 3.0

    def test_zero_is_honoured_as_explicit_suppression(self):
        # The floor was deliberately dropped: in rank space a small weight contributes a
        # real bounded amount, and a zero is the source saying "not this channel".
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 1.0, "b": 0.0})
        assert out.source == WEIGHT_SOURCE_ROUTER
        assert out.weights["b"] == 0.0

    def test_a_tiny_weight_is_not_dropped(self):
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 1.0, "b": 0.01})
        assert out.source == WEIGHT_SOURCE_ROUTER
        assert out.weights["b"] > 0.0


class TestRefusals:
    def test_an_unknown_channel_is_dropped_with_a_degradation(self):
        out = resolve_channel_weights(
            channel_ids=("a", "b"), router_weights={"a": 2.0, "b": 1.0, "ghost": 9.0}
        )
        assert out.source == WEIGHT_SOURCE_ROUTER
        assert "ghost" not in out.weights
        assert out.unknown_channels == ("ghost",)
        reasons = [d.reason for d in out.degradations]
        assert reasons == ["channelWeightUnknownChannel"]
        assert out.degradations[0].channel_id == "ghost"
        assert out.degradations[0].feature == "fusion"

    @pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf"), "2.0", None, True, False])
    def test_a_non_usable_weight_is_dropped_with_a_degradation(self, bad):
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 1.0, "b": bad})
        assert [d.reason for d in out.degradations] == ["channelWeightNotUsable"]
        # Dropped, so it takes the profile default rather than a nonsense multiplier.
        assert out.weights["b"] == 1.0

    def test_bool_is_refused_rather_than_read_as_one(self):
        """`True` is an `int` in Python, so it would otherwise read as the weight 1.0 —
        a plausible value the source never said."""
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 1.0, "b": True})
        assert [d.reason for d in out.degradations] == ["channelWeightNotUsable"]

    def test_all_weights_unusable_degrades_to_the_profile(self):
        out = resolve_channel_weights(
            channel_ids=("a", "b"),
            profile_weights={"a": 4.0},
            router_weights={"ghost": 1.0},
        )
        assert out.source == WEIGHT_SOURCE_PROFILE
        assert out.skipped_reason == SKIPPED_NO_USABLE_WEIGHTS
        assert out.weights == {"a": 4.0, "b": 1.0}

    def test_all_zero_degrades_rather_than_flattening_the_weighted_channels(self):
        """ "Suppress everything I weighted" is not a ranking.

        Honouring it literally would zero the weighted channels while any unweighted one
        kept 1.0 — an ordering the source did not ask for.
        """
        out = resolve_channel_weights(
            channel_ids=("a", "b"),
            profile_weights={"a": 4.0},
            router_weights={"a": 0.0, "b": 0.0},
        )
        assert out.source == WEIGHT_SOURCE_PROFILE
        assert out.skipped_reason == SKIPPED_NO_USABLE_WEIGHTS
        assert out.weights == {"a": 4.0, "b": 1.0}

    def test_all_zero_with_no_profile_weights_degrades_to_even(self):
        # Same skip, different fallback: there is no stored tuning to fall back TO.
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 0.0, "b": 0.0})
        assert out.source == WEIGHT_SOURCE_EVEN
        assert out.skipped_reason == SKIPPED_NO_USABLE_WEIGHTS
        assert out.weights == {"a": 1.0, "b": 1.0}


class TestPlanEntry:
    def test_it_reports_what_was_used_and_where_it_came_from(self):
        out = resolve_channel_weights(channel_ids=("a", "b"), router_weights={"a": 1.5, "b": 0.5})
        entry = out.as_plan_entry()
        assert entry["weightSource"] == WEIGHT_SOURCE_ROUTER
        assert entry["channelWeights"] == out.weights
        assert "weightSkippedReason" not in entry
        assert "weightUnknownChannels" not in entry

    def test_it_reports_a_skip_and_the_unknown_channels_when_there_are_any(self):
        out = resolve_channel_weights(channel_ids=("a",), router_weights={"a": 1.0, "ghost": 2.0})
        entry = out.as_plan_entry()
        assert entry["weightSkippedReason"] == SKIPPED_SINGLE_CHANNEL

        out2 = resolve_channel_weights(
            channel_ids=("a", "b"), router_weights={"a": 1.0, "ghost": 2.0}
        )
        assert out2.as_plan_entry()["weightUnknownChannels"] == ["ghost"]

    def test_the_entry_overrides_the_profiles_stored_weights(self):
        """Two profiles whose stored weights match can still fuse differently."""
        from domain.profile import FusionSettings

        stored = FusionSettings(channel_weights={"a": 9.0}).as_dict()
        out = resolve_channel_weights(
            channel_ids=("a", "b"),
            profile_weights={"a": 9.0},
            router_weights={"a": 1.0, "b": 1.0},
        )
        merged = {**stored, **out.as_plan_entry()}
        assert merged["channelWeights"] == {"a": 1.0, "b": 1.0}
        assert merged["weightSource"] == WEIGHT_SOURCE_ROUTER
