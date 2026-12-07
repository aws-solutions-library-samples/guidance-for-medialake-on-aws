"""`GET /search/capabilities` reports the scope policy and DERIVED availability.

The retired `entities.enabled/defaultLens/lensSelectable/available` keys are gone; a client
reads `scope`. Availability comes from the runnable profile's channels, so a profile cannot
advertise an entity rail it cannot run, and cannot hide one it can.
"""

from __future__ import annotations

import json

from domain.profile import ChannelKind, KeywordFieldBinding, ScopePolicy, SearchChannel, SearchScope

from tests.search.api.routes.test_content_search_route import (
    TITLE,
    _api_event,
    _profile,
    wired,  # noqa: F401 — pytest fixture
)


def _get():
    from handler import app

    return json.loads(app.resolve(_api_event("GET", "/search/capabilities"), None)["body"])["data"]


def _with_entities(store, **kw):
    store.list_profiles.return_value = [
        _profile(
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                ),
                SearchChannel(
                    channel_id="entity",
                    projection="entity",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                ),
            ),
            **kw,
        )
    ]


def test_scope_and_derived_availability(wired):  # noqa: F811
    store, _ = wired
    _with_entities(store, scope=ScopePolicy(default_scope=SearchScope.ALL, user_selectable=False))
    cap = _get()
    assert cap["scope"] == {
        "defaultScope": "all",
        "userSelectable": False,
        "available": ["all", "assets", "entities"],
    }


def test_a_profile_without_an_entity_channel_cannot_offer_entities(wired):  # noqa: F811
    cap = _get()
    assert "entities" not in cap["scope"]["available"]


def test_the_retired_entity_keys_are_gone(wired):  # noqa: F811
    store, _ = wired
    _with_entities(store)
    assert set(_get()["entities"]) == {"scopeTypes", "assetCombination", "linkDepth"}
