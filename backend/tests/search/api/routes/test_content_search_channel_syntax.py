"""Each channel compiles the query under its own grammar.

The entity lane carries an implicit-OR override; the asset lane keeps the profile's implicit
AND. Both see the same raw `q` — the client no longer comma-joins words to fake OR, which
split quoted phrases and overran `maxOrGroups`.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel, SyntaxPolicy

from tests.search.api.routes.test_content_search_route import (
    TITLE,
    _post,
    _profile,
    wired,  # noqa: F401 — pytest fixture
)


def _with_entity_override(store, syntax=SyntaxPolicy(implicit_operator="or")):
    store.list_profiles.return_value = [
        _profile(
            targets=("assets", "entities"),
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
                    syntax=syntax,
                ),
            ),
        )
    ]


def _bodies(gateway) -> dict[str, dict]:
    requests = gateway.execute_channels.call_args.args[0]
    return {r.channel_id: r.body for r in requests if r.dispatchable}


def _operators(body: dict) -> list[str]:
    """Every `combined_fields.operator` in a compiled body."""
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            cf = node.get("combined_fields")
            if isinstance(cf, dict):
                found.append(cf.get("operator"))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(body)
    return found


class TestPerChannelGrammar:
    def test_the_entity_channel_ors_while_the_asset_channel_ands(self, wired):  # noqa: F811
        store, gateway = wired
        _with_entity_override(store)
        assert _post({"q": "ellery interview"})["statusCode"] == 200
        bodies = _bodies(gateway)
        assert _operators(bodies["entity"]) == ["or"]
        assert _operators(bodies["assets"]) == ["and"]

    def test_a_quoted_phrase_stays_one_phrase_on_the_entity_channel(self, wired):  # noqa: F811
        store, gateway = wired
        _with_entity_override(store)
        _post({"q": '"Dana Rivers"'})
        text = json.dumps(_bodies(gateway)["entity"])
        assert "Dana Rivers" in text
        assert "Dana, Rivers" not in text

    def test_the_plan_reports_the_profiles_reading(self, wired):  # noqa: F811
        store, _gateway = wired
        _with_entity_override(store)
        body = json.loads(_post({"q": "ellery interview"})["body"])
        plan = body["data"]["searchPlan"]
        # The plan is built from a channel under the PROFILE's grammar, not the override.
        assert json.dumps(plan).count('"operator": "and"') >= 1


class TestTheOverrideKeysTheOrdering:
    def test_the_cache_key_carries_channel_overrides(self, wired):  # noqa: F811
        store, _gateway = wired
        _with_entity_override(store)
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post({"q": "x"})
        overrides = key.call_args.kwargs["syntax"]["channelOverrides"]
        assert overrides == {"entity": SyntaxPolicy(implicit_operator="or").as_dict()}

    def test_a_profile_without_overrides_lists_none(self, wired):  # noqa: F811
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post({"q": "x"})
        assert key.call_args.kwargs["syntax"]["channelOverrides"] == {}
