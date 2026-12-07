"""A channel's own keyword grammar.

The entity lane matches by NAME while the reader's words are about the media, so it needs
implicit OR where the asset lane keeps the profile's implicit AND. The override is optional
and must survive every surface a profile passes through — the stored row, the published
projection and the executable view — or the entity lane silently reverts to AND.
"""

from __future__ import annotations

from domain.field_binding import BindingSet
from domain.profile import (
    ChannelKind,
    KeywordFieldBinding,
    SearchChannel,
    SearchProfile,
    SyntaxPolicy,
    executable_view,
)

OR = SyntaxPolicy(implicit_operator="or")


def _profile(**kw) -> SearchProfile:
    return SearchProfile(
        profile_id="sp",
        tenant_id="t",
        name="P",
        channels=(
            SearchChannel(
                channel_id="asset",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id="title", boost=1.0),),
            ),
            SearchChannel(
                channel_id="entity",
                projection="entity",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id="name", boost=1.0),),
                syntax=OR,
            ),
        ),
        **kw,
    )


class TestSyntaxFor:
    def test_an_override_wins_for_its_channel(self):
        p = _profile()
        assert p.syntax_for(p.channel("entity")).implicit_operator == "or"

    def test_other_channels_use_the_profiles(self):
        p = _profile()
        assert p.syntax_for(p.channel("asset")) is p.syntax
        assert p.syntax_for(None) is p.syntax


class TestFromDict:
    def test_round_trips(self):
        policy = SyntaxPolicy(implicit_operator="or", max_terms=12, allow_negation=True)
        assert SyntaxPolicy.from_dict(policy.as_dict()) == policy

    def test_absent_keys_take_the_defaults(self):
        assert SyntaxPolicy.from_dict({}) == SyntaxPolicy()
        assert SyntaxPolicy.from_dict(None) == SyntaxPolicy()

    def test_comma_is_always_or(self):
        # A user-language invariant: no stored value may redefine what a comma means.
        assert SyntaxPolicy.from_dict({"commaOperator": "and"}).comma_operator == "or"


class TestTheOverrideSurvivesTheExecutableView:
    def test_executable_view_keeps_the_channel_syntax(self):
        runnable, _ = executable_view(_profile(), BindingSet({}))
        assert runnable.channel("entity").syntax == OR


class TestTheClauseBudgetUsesTheEffectiveGrammar:
    def test_an_override_with_more_terms_cannot_slip_past_the_budget(self):
        from domain.profile import MAX_CLAUSE_BUDGET, _validate_keyword_capacity

        fields = tuple(KeywordFieldBinding(field_id=f"f{i}", boost=1.0) for i in range(30))
        greedy = SyntaxPolicy(max_terms=MAX_CLAUSE_BUDGET)
        p = SearchProfile(
            profile_id="sp",
            tenant_id="t",
            name="P",
            channels=(
                SearchChannel(
                    channel_id="entity",
                    projection="entity",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=fields,
                    syntax=greedy,
                ),
            ),
        )
        blocked, degradations = _validate_keyword_capacity(p, BindingSet({}))
        assert blocked
        assert any(d.reason == "clauseBudgetExceeded" for d in degradations)
