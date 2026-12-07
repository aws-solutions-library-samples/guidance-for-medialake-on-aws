"""The scope policy.

Scope says which result kinds a search covers, by default and whether the reader may change
it. It replaced ``entities.enabled`` / ``defaultLens`` / ``lensSelectable``. Availability is
DERIVED from the channels, never stored: a stored flag could only disagree with them.
"""

from __future__ import annotations

import pytest
from domain.field_binding import BindingSet
from domain.profile import (
    ChannelKind,
    EntitySettings,
    KeywordFieldBinding,
    ScopePolicy,
    SearchChannel,
    SearchProfile,
    SearchScope,
    _validate_scope,
    executable_view,
)


def _channel(projection: str) -> SearchChannel:
    return SearchChannel(
        channel_id=projection.removesuffix("-search"),
        projection=projection,
        kind=ChannelKind.LEXICAL,
        keyword_fields=(KeywordFieldBinding(field_id="title"),),
    )


def _profile(*projections: str, **kw) -> SearchProfile:
    return SearchProfile(
        profile_id="sp",
        tenant_id="t",
        name="P",
        channels=tuple(_channel(p) for p in projections),
        **kw,
    )


class TestAvailabilityIsDerivedFromChannels:
    def test_assets_and_entities(self):
        assert _profile("asset", "entity").available_scopes() == (
            "all",
            "assets",
            "entities",
        )

    def test_assets_only(self):
        assert _profile("asset", "segment").available_scopes() == ("all", "assets")

    def test_entities_only(self):
        assert _profile("entity").available_scopes() == ("all", "entities")


class TestTheGate:
    def test_all_is_always_servable(self):
        """`all` is every side the profile has, so a one-sided profile serves it."""
        assert _validate_scope(_profile("asset")) == (False, [])
        assert _validate_scope(_profile("entity")) == (False, [])

    def test_auto_no_longer_exists(self):
        with pytest.raises(ValueError):
            SearchScope("auto")

    def test_a_stored_unknown_scope_reads_as_all(self):
        assert ScopePolicy.from_dict({"defaultScope": "auto"}).default_scope is SearchScope.ALL

    @pytest.mark.parametrize("scope", [SearchScope.ENTITIES])
    def test_a_default_no_channel_serves_blocks(self, scope):
        blocked, degradations = _validate_scope(
            _profile("asset", scope=ScopePolicy(default_scope=scope))
        )
        assert blocked
        assert degradations[0].reason == "defaultScopeUnavailable"

    def test_a_servable_pinned_default_passes(self):
        p = _profile(
            "asset",
            "entity",
            scope=ScopePolicy(default_scope=SearchScope.ENTITIES, user_selectable=False),
        )
        assert _validate_scope(p) == (False, [])


class TestReaders:
    def test_round_trip(self):
        policy = ScopePolicy(default_scope=SearchScope.ALL, user_selectable=False)
        assert ScopePolicy.from_dict(policy.as_dict()) == policy

    @pytest.mark.parametrize(
        "raw", [None, {}, "x", {"defaultScope": "lens"}, {"userSelectable": "no"}]
    )
    def test_tolerant_of_anything_a_newer_writer_stored(self, raw):
        policy = ScopePolicy.from_dict(raw)
        assert policy.default_scope in set(SearchScope)
        assert isinstance(policy.user_selectable, bool)

    def test_entities_keep_only_filter_behaviour(self):
        assert set(EntitySettings().as_dict()) == {"scopeTypes", "assetCombination", "linkDepth"}

    def test_a_retired_entities_key_is_ignored_on_read(self):
        # Readers are tolerant: an old row carrying `enabled` still loads.
        assert EntitySettings.from_dict({"enabled": False, "scopeTypes": ["person"]}) == (
            EntitySettings(scope_types=("person",))
        )


class TestTheExecutableViewCarriesScope:
    def test_scope_survives(self):
        policy = ScopePolicy(default_scope=SearchScope.ASSETS, user_selectable=False)
        runnable, _ = executable_view(_profile("asset", scope=policy), BindingSet({}))
        assert runnable.scope == policy
