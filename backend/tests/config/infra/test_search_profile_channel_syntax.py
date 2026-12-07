"""The config repository stores and reads back a channel's grammar override.

The authoring side is the first of four boundaries the override crosses; dropping it here
would publish a profile whose entity lane reverts to implicit AND with nothing to say so.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The config Lambdas import their siblings FLAT, as the sibling repository tests do.
for _p in (
    str(Path(__file__).resolve().parents[3] / "src"),
    str(Path(__file__).resolve().parents[3] / "src" / "config"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from domain.search_profile import (  # noqa: E402
    ChannelKind,
    KeywordFieldBinding,
    SearchChannel,
    SearchProfile,
    SyntaxPolicy,
)
from infra.search_profile_repository import item_to_profile, profile_to_item  # noqa: E402


def _profile(entity_syntax):
    return SearchProfile(
        profile_id="sp",
        tenant_id="t",
        name="P",
        syntax=SyntaxPolicy(max_terms=15),
        channels=(
            SearchChannel(
                channel_id="asset",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id="title"),),
            ),
            SearchChannel(
                channel_id="entity",
                projection="entity",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id="name"),),
                syntax=entity_syntax,
            ),
        ),
    )


def test_a_channel_override_round_trips():
    stored = item_to_profile(profile_to_item(_profile(SyntaxPolicy(implicit_operator="or"))))
    # By VALUE: under the full config run `domain.search_profile` can be loaded twice through
    # different path entries, so two equal policies need not share a class object.
    assert (
        stored.channel("entity").syntax.as_dict() == SyntaxPolicy(implicit_operator="or").as_dict()
    )
    assert stored.channel("asset").syntax is None
    # And the profile's own grammar is unaffected.
    assert stored.syntax.max_terms == 15


def test_no_override_is_not_written():
    item = profile_to_item(_profile(None))
    assert all("syntax" not in c for c in item["channels"])


def test_the_scope_policy_round_trips():
    from domain.search_profile import ScopePolicy, SearchScope  # noqa: PLC0415

    profile = _profile(None)
    profile = type(profile)(
        **{
            **profile.__dict__,
            "scope": ScopePolicy(default_scope=SearchScope.ALL, user_selectable=False),
        }
    )
    assert item_to_profile(profile_to_item(profile)).scope.as_dict() == {
        "defaultScope": "all",
        "userSelectable": False,
    }


def test_a_facet_label_round_trips():
    """The label is optional: a facet without one stores no key, so rows written before
    labels existed read back exactly as they were."""
    from dataclasses import replace

    from domain.search_profile import FacetBinding

    profile = replace(
        _profile(None),
        facets=(FacetBinding(field_id="festival", label="Festival"), FacetBinding(field_id="year")),
    )
    item = profile_to_item(profile)
    assert item["facets"][1] == {"field_id": "year", "control": "multiselect", "required": False}
    stored = item_to_profile(item)
    assert [(f.field_id, f.label) for f in stored.facets] == [
        ("festival", "Festival"),
        ("year", None),
    ]
