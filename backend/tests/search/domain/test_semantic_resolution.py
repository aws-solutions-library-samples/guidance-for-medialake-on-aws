"""Who decides whether semantic retrieval runs: the profile, or the request.

The bug this covers shipped as an omission. The effective state was read from the request
body alone, so hiding the Semantic toggle meant "semantic off" by accident — and for a
provider-backed profile, whose only lane is semantic, that is not a preference but an
empty result set from a knowledge base that is working perfectly.

"""

from __future__ import annotations

import pytest
from domain.profile import (
    ChannelKind,
    RetrievalMode,
    SearchChannel,
    SearchProfile,
    resolve_semantic,
)


def _lexical() -> SearchChannel:
    return SearchChannel(channel_id="asset", projection="asset", kind=ChannelKind.LEXICAL)


def _provider() -> SearchChannel:
    return SearchChannel(
        channel_id="knowledge-base",
        projection="asset",
        kind=ChannelKind.PROVIDER,
        provider_id="sp-1",
    )


def _profile(
    *channels: SearchChannel,
    show_toggle: bool = False,
    default_on: bool = False,
    mode: RetrievalMode = RetrievalMode.CHANNELS,
) -> SearchProfile:
    return SearchProfile(
        profile_id="p",
        tenant_id="t",
        name="P",
        channels=channels or (_lexical(), _provider()),
        show_semantic_toggle=show_toggle,
        semantic_default=default_on,
        retrieval_mode=mode,
    )


class TestAHiddenToggleUsesTheProfilesAnswer:
    def test_hidden_and_default_on_runs_semantic_without_being_asked(self) -> None:
        """The regression: a hidden toggle used to mean off, whatever the profile wanted."""
        effective, overridden = resolve_semantic(
            _profile(show_toggle=False, default_on=True), requested=None
        )

        assert effective is True
        assert overridden is None

    def test_hidden_and_default_off_stays_keyword_only(self) -> None:
        effective, _ = resolve_semantic(
            _profile(show_toggle=False, default_on=False), requested=None
        )

        assert effective is False

    @pytest.mark.parametrize("asked", [True, False])
    def test_a_hidden_toggle_refuses_the_request_and_says_so(self, asked: bool) -> None:
        """Otherwise the setting is decoration: any client could switch it anyway."""
        profile = _profile(show_toggle=False, default_on=not asked)

        effective, overridden = resolve_semantic(profile, requested=asked)

        assert effective is (not asked)
        assert overridden == "profileHidesSemanticToggle"

    def test_a_request_that_agrees_with_the_profile_is_not_reported(self) -> None:
        """Nothing was overridden, so naming an override would be noise."""
        _effective, overridden = resolve_semantic(
            _profile(show_toggle=False, default_on=True), requested=True
        )

        assert overridden is None


class TestAShownToggleLetsTheRequestDecide:
    @pytest.mark.parametrize("asked", [True, False])
    def test_the_request_wins(self, asked: bool) -> None:
        profile = _profile(_lexical(), _provider(), show_toggle=True, default_on=not asked)

        effective, overridden = resolve_semantic(profile, requested=asked)

        assert effective is asked
        assert overridden is None

    def test_a_silent_request_falls_back_to_the_default(self) -> None:
        """Which is what makes `semantic_default` the switch's opening position too."""
        profile = _profile(_lexical(), _provider(), show_toggle=True, default_on=True)

        effective, overridden = resolve_semantic(profile, requested=None)

        assert effective is True
        assert overridden is None


class TestProviderBackedProfilesAreAlwaysSemantic:
    def test_semantic_runs_even_though_nothing_asked_for_it(self) -> None:
        profile = _profile(mode=RetrievalMode.PROVIDER, show_toggle=False, default_on=False)

        effective, overridden = resolve_semantic(profile, requested=None)

        # The provider IS the retrieval, so "off" would rank from nothing — an empty page
        # from a healthy knowledge base, which reads as a broken search.
        assert effective is True
        assert overridden is None

    def test_a_request_asking_for_it_off_is_refused_and_named(self) -> None:
        profile = _profile(mode=RetrievalMode.PROVIDER, show_toggle=True, default_on=True)

        effective, overridden = resolve_semantic(profile, requested=False)

        assert effective is True
        assert overridden == "providerRetrievalIsAlwaysSemantic"
