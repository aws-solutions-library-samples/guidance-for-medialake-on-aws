"""Search Profile tests — the degradation contract and the selection contract.

Two invariants carry most of the weight:

* **Fail-closed per FIELD, not per profile**. A missing optional
  binding drops one feature and names it; only a missing REQUIRED binding blocks.
* **Unauthorized profiles are ABSENT**, never disabled — a disabled
  entry discloses which profiles exist.
"""

from __future__ import annotations

from domain.field_binding import BindingProjection, BindingSet, FieldBinding, Operation
from domain.profile import (
    KEYWORD_QUERY_MAPPING_TYPE,
    MAX_CLAUSE_BUDGET,
    MAX_CLIPS_PER_ASSET_CEILING,
    MAX_MOMENT_SPAN_CEILING_SECONDS,
    ChannelKind,
    Degradation,
    DegradationKind,
    FacetBinding,
    InlineCommand,
    KeywordFieldBinding,
    ProfileStatus,
    RankingRule,
    SearchChannel,
    SearchMode,
    SearchProfile,
    SortBinding,
    SyntaxPolicy,
    executable_view,
    resolve_profile,
    selectable_profiles,
    validate_profile,
)

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
MISSING = "fld-system-asset-contentDate"
#: A segment field that is genuinely `keyword`-mapped in the real projection, and is the
#: plan's own example of what E2 has to reject.
SPEAKER = "fld-system-segment-speaker"


def _bindings(**extra) -> BindingProjection:
    bindings = {
        TITLE: FieldBinding(
            field_id=TITLE,
            projection="asset",
            projection_revision=1,
            mapping_type="text",
            operation_fields={
                Operation.KEYWORD: "title",
                Operation.FACET: "title.keyword",
                Operation.SORT: "title.keyword",
                Operation.FILTER: "title.keyword",
            },
        ),
        TAGS: FieldBinding(
            field_id=TAGS,
            projection="asset",
            projection_revision=1,
            mapping_type="text",
            operation_fields={
                Operation.KEYWORD: "tags",
                Operation.FACET: "tags.keyword",
                Operation.FILTER: "tags.keyword",
            },
        ),
    }
    bindings.update(extra)
    # A BindingSet over the asset projection. `validate_profile` takes the SET now, because
    # a channel's keyword fields resolve in its own projection — a bare BindingProjection
    # cannot answer that for a profile with more than one channel.
    return BindingSet(
        {
            "asset": BindingProjection(
                projection="asset", revision=1, manifest_hash="h1", bindings=bindings
            )
        }
    )


def _profile(**kw) -> SearchProfile:
    """A profile for validation tests.

    ``keyword_fields=`` is shorthand, wrapped into one lexical channel — that is where
    keyword fields live now. Pass ``channels=`` directly to test channel
    behaviour itself.
    """
    keyword_fields = kw.pop("keyword_fields", (KeywordFieldBinding(field_id=TITLE, boost=3.0),))
    base = {"profile_id": "sp-test", "tenant_id": "t-1", "name": "Test"}
    if "channels" not in kw:
        base["channels"] = (
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=tuple(keyword_fields),
            ),
        )
    base.update(kw)
    return SearchProfile(**base)


def _channels_for(mode: SearchMode) -> tuple:
    """The channel set whose DERIVED mode is ``mode``.

    Modes are no longer set — they follow from the channels a profile declares.
    Tests that used to pass ``search_mode=`` now declare the channels that
    produce it, which is a strictly stronger statement: it exercises the derivation
    instead of asserting against a value the profile was simply told.
    """
    lexical = SearchChannel(
        channel_id="assets",
        projection="asset",
        kind=ChannelKind.LEXICAL,
        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
    )
    vector = SearchChannel(
        channel_id="vectors:clip",
        projection="asset",
        kind=ChannelKind.VECTOR,
        index_id="idx-clip-1",
    )
    if mode is SearchMode.KEYWORD:
        return (lexical,)
    if mode is SearchMode.HYBRID:
        return (lexical, vector)
    return (vector,)


class TestTheModeIsDerivedFromTheChannels:
    """A stored setting beside the channels would let two things decide one
    fact, and a disagreement would be invisible — the profile claiming `hybrid` while
    retrieving lexically only, or `keyword` while a vector channel quietly ran."""

    def test_lexical_only_is_keyword(self):
        assert _profile(channels=_channels_for(SearchMode.KEYWORD)).search_mode is (
            SearchMode.KEYWORD
        )

    def test_lexical_plus_vector_is_hybrid(self):
        assert _profile(channels=_channels_for(SearchMode.HYBRID)).search_mode is (
            SearchMode.HYBRID
        )

    def test_vector_only_is_embedding(self):
        assert _profile(channels=_channels_for(SearchMode.EMBEDDING)).search_mode is (
            SearchMode.EMBEDDING
        )

    def test_no_channels_reads_as_keyword(self):
        """It retrieves nothing, and of the three values that is the one whose absent
        half nobody is waiting on."""
        assert _profile(channels=()).search_mode is SearchMode.KEYWORD

    def test_the_mode_cannot_be_set(self):
        """Asserting the absence, because a writable field is what would let the two
        authorities drift apart."""
        import dataclasses

        names = {f.name for f in dataclasses.fields(SearchProfile)}
        assert "search_mode" not in names
        assert "keyword_fields" not in names


class TestValidationOutcomes:
    def test_fully_bound_profile_publishes(self):
        status, degradations = validate_profile(_profile(), bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED
        assert degradations == ()

    def test_missing_optional_binding_degrades_and_names_the_field(self):
        profile = _profile(facets=(FacetBinding(field_id=MISSING),))
        status, degradations = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED_DEGRADED
        assert [d.field_id for d in degradations] == [MISSING]
        assert degradations[0].reason == "projectionBindingMissing"
        assert degradations[0].feature == "facet"

    def test_missing_required_binding_blocks(self):
        profile = _profile(facets=(FacetBinding(field_id=MISSING, required=True),))
        status, _ = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.BLOCKED

    def test_no_usable_keyword_field_blocks_rather_than_degrades(self):
        """Every text query returning nothing would look like an empty index."""
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=MISSING),))
        status, degradations = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.BLOCKED
        assert any(d.reason == "noUsableKeywordField" for d in degradations)

    def test_partial_keyword_coverage_only_degrades(self):
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=MISSING),
            )
        )
        status, _ = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED_DEGRADED

    def test_keyword_mode_publishes_clean(self):
        status, degradations = validate_profile(
            _profile(channels=_channels_for(SearchMode.KEYWORD)), bindings=_bindings()
        )
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.kind is DegradationKind.STRATEGY_UNAVAILABLE]

    def test_hybrid_publishes_degraded_and_names_the_missing_half(self):
        """Its keyword half genuinely runs, so blocking it would be wrong — but a
        hybrid profile quietly returning keyword-only is invisible failure."""
        status, degradations = validate_profile(
            _profile(channels=_channels_for(SearchMode.HYBRID)), bindings=_bindings()
        )
        assert status is ProfileStatus.PUBLISHED_DEGRADED
        missing = [d for d in degradations if d.reason == "semanticHalfUnavailable"]
        assert missing and missing[0].user_visible

    def test_embedding_blocks_because_no_subset_of_it_runs(self):
        status, degradations = validate_profile(
            _profile(channels=_channels_for(SearchMode.EMBEDDING)), bindings=_bindings()
        )
        assert status is ProfileStatus.BLOCKED
        assert any(d.reason == "embeddingRetrievalUnavailable" for d in degradations)

    def test_toggle_without_a_semantic_mode_is_named_but_does_not_block(self):
        status, degradations = validate_profile(
            _profile(channels=_channels_for(SearchMode.KEYWORD), show_semantic_toggle=True),
            bindings=_bindings(),
        )
        assert status is ProfileStatus.PUBLISHED_DEGRADED
        assert any(d.reason == "semanticToggleWithoutSemanticMode" for d in degradations)

    def test_keyword_profile_never_offers_the_toggle(self):
        profile = _profile(channels=_channels_for(SearchMode.KEYWORD), show_semantic_toggle=True)
        assert profile.offers_semantic_toggle is False
        trimmed, _ = executable_view(profile, _bindings())
        assert trimmed.show_semantic_toggle is False

    def test_hybrid_profile_offers_the_toggle_when_it_asks_for_it(self):
        assert (
            _profile(channels=_channels_for(SearchMode.HYBRID), show_semantic_toggle=True)
        ).offers_semantic_toggle is True
        assert (
            _profile(channels=_channels_for(SearchMode.HYBRID), show_semantic_toggle=False)
        ).offers_semantic_toggle is False

    def test_every_degradation_names_a_reason(self):
        profile = _profile(
            facets=(FacetBinding(field_id=MISSING),),
            sorts=(SortBinding(field_id=MISSING),),
        )
        _, degradations = validate_profile(profile, bindings=_bindings())
        assert degradations
        for d in degradations:
            assert d.reason
            assert d.as_dict()["reason"]


class TestCapabilityCeiling:
    """A profile narrows Schema; it may never elevate."""

    def test_binding_a_field_schema_did_not_declare_is_rejected(self):
        """An undeclared capability is an elevation attempt, and is named as such.

        Here the profile's ONLY keyword field is undeclared, so the outcome is
        BLOCKED rather than degraded — a profile that can apply query text to no
        field at all would answer every search with nothing.
        """
        caps = {TITLE: {"keyword_eligible": "none", "facet_eligible": False}}
        status, degradations = validate_profile(_profile(), bindings=_bindings(), capabilities=caps)
        assert status is ProfileStatus.BLOCKED
        assert degradations[0].reason == "capabilityNotDeclared"

    def test_undeclared_optional_capability_only_degrades(self):
        """With a usable keyword field, an undeclared facet degrades, not blocks."""
        caps = {
            TITLE: {"keyword_eligible": "fullText", "facet_eligible": True},
            TAGS: {"keyword_eligible": "fullText", "facet_eligible": False},
        }
        profile = _profile(facets=(FacetBinding(field_id=TAGS),))
        status, degradations = validate_profile(profile, bindings=_bindings(), capabilities=caps)
        assert status is ProfileStatus.PUBLISHED_DEGRADED
        assert degradations[0].reason == "capabilityNotDeclared"
        assert degradations[0].field_id == TAGS

    def test_declared_capability_passes(self):
        caps = {TITLE: {"keyword_eligible": "fullText", "facet_eligible": True}}
        status, _ = validate_profile(_profile(), bindings=_bindings(), capabilities=caps)
        assert status is ProfileStatus.PUBLISHED

    def test_facet_needs_facet_eligible_not_just_a_binding(self):
        caps = {
            TITLE: {"keyword_eligible": "fullText", "facet_eligible": False},
        }
        profile = _profile(facets=(FacetBinding(field_id=TITLE),))
        _, degradations = validate_profile(profile, bindings=_bindings(), capabilities=caps)
        assert any(d.feature == "facet" for d in degradations)


class TestExecutableView:
    """The runtime half: a degraded profile runs with the valid subset."""

    def test_unavailable_optional_bindings_are_dropped(self):
        profile = _profile(
            facets=(FacetBinding(field_id=TITLE), FacetBinding(field_id=MISSING)),
        )
        trimmed, degradations = executable_view(profile, _bindings())
        assert [f.field_id for f in trimmed.facets] == [TITLE]
        assert trimmed.status is ProfileStatus.PUBLISHED_DEGRADED
        assert degradations

    def test_command_losing_every_field_is_reported_and_removed(self):
        profile = _profile(
            inline_commands=(InlineCommand(command_id="c1", label="C1", field_ids=(MISSING,)),)
        )
        trimmed, degradations = executable_view(profile, _bindings())
        assert trimmed.inline_commands == ()
        assert any(d.kind is DegradationKind.COMMAND_UNAVAILABLE for d in degradations)

    def test_command_keeps_its_available_fields(self):
        profile = _profile(
            inline_commands=(
                InlineCommand(command_id="c1", label="C1", field_ids=(TITLE, MISSING)),
            )
        )
        trimmed, _ = executable_view(profile, _bindings())
        assert trimmed.inline_commands[0].field_ids == (TITLE,)

    def test_blocked_profile_is_returned_untrimmed(self):
        profile = _profile(channels=_channels_for(SearchMode.EMBEDDING))
        trimmed, degradations = executable_view(profile, _bindings())
        assert trimmed is profile
        assert degradations

    def test_ranking_rule_on_an_unbound_field_is_dropped(self):
        profile = _profile(
            ranking_rules=(
                RankingRule(rule_id="r1", field_id=MISSING, operator="equals", value="x"),
            )
        )
        trimmed, _ = executable_view(profile, _bindings())
        assert trimmed.ranking_rules == ()


class TestSelectionIsAbsence:
    """an unauthorized profile must be ABSENT, not disabled."""

    def _published(self, pid, permission=None, selectable=True):
        return SearchProfile(
            profile_id=pid,
            tenant_id="t-1",
            name=pid,
            status=ProfileStatus.PUBLISHED,
            selection_permission=permission,
            allow_user_selection=selectable,
        )

    def test_unauthorized_profile_is_omitted_entirely(self):
        profiles = [
            self._published("sp-open"),
            self._published("sp-locked", permission="search.profile.rights"),
        ]
        visible = selectable_profiles(profiles, has_permission=lambda p: False)
        assert [p.profile_id for p in visible] == ["sp-open"]

    def test_authorized_profile_is_present(self):
        profiles = [self._published("sp-locked", permission="search.profile.rights")]
        visible = selectable_profiles(profiles, has_permission=lambda p: True)
        assert len(visible) == 1

    def test_non_executable_profiles_are_never_selectable(self):
        blocked = SearchProfile(
            profile_id="sp-b", tenant_id="t-1", name="B", status=ProfileStatus.BLOCKED
        )
        draft = SearchProfile(
            profile_id="sp-d", tenant_id="t-1", name="D", status=ProfileStatus.DRAFT
        )
        visible = selectable_profiles([blocked, draft], has_permission=lambda p: True)
        assert visible == []

    def test_degraded_profiles_remain_selectable(self):
        degraded = SearchProfile(
            profile_id="sp-g",
            tenant_id="t-1",
            name="G",
            status=ProfileStatus.PUBLISHED_DEGRADED,
        )
        assert len(selectable_profiles([degraded], has_permission=lambda p: True)) == 1

    def test_opted_out_profile_is_not_selectable(self):
        profile = self._published("sp-x", selectable=False)
        assert selectable_profiles([profile], has_permission=lambda p: True) == []


class TestProfileResolution:
    """Plan A.5 #5: the 5-step chain, with substitution made visible."""

    def _p(self, pid):
        return SearchProfile(
            profile_id=pid, tenant_id="t-1", name=pid, status=ProfileStatus.PUBLISHED
        )

    def test_explicit_request_wins(self):
        available = [self._p("a"), self._p("b")]
        chosen, degradations = resolve_profile(
            requested_id="b",
            last_used_id="a",
            user_default_id="a",
            tenant_default_id="a",
            available=available,
        )
        assert chosen.profile_id == "b"
        assert degradations == ()

    def test_falls_through_in_order(self):
        available = [self._p("tenant-default")]
        chosen, _ = resolve_profile(
            requested_id=None,
            last_used_id=None,
            user_default_id=None,
            tenant_default_id="tenant-default",
            available=available,
        )
        assert chosen.profile_id == "tenant-default"

    def test_substitution_is_announced(self):
        """A profile changing underneath the user must never be silent."""
        available = [self._p("fallback")]
        chosen, degradations = resolve_profile(
            requested_id="gone",
            last_used_id=None,
            user_default_id=None,
            tenant_default_id="fallback",
            available=available,
        )
        assert chosen.profile_id == "fallback"
        assert degradations[0].kind is DegradationKind.PROFILE_SUBSTITUTED
        assert degradations[0].user_visible is True

    def test_nothing_resolvable_returns_none_for_a_503(self):
        """No profile ⇒ no bindings ⇒ 503, never a title-only fallback."""
        chosen, degradations = resolve_profile(
            requested_id="x",
            last_used_id=None,
            user_default_id=None,
            tenant_default_id=None,
            available=[],
        )
        assert chosen is None
        assert degradations == ()


class TestGenericInlineCommands:
    """Plan C.4a: zero domain-specific command code."""

    def test_a_command_is_just_field_ids(self):
        command = InlineCommand(command_id="rights", label="Rights", field_ids=("fld-t-territory",))
        payload = command.as_dict()
        assert payload["kind"] == "searchFilter"
        assert payload["fieldIds"] == ["fld-t-territory"]

    def test_nothing_in_the_module_mentions_rights_or_compliance(self):
        """Rights must be an ordinary namespace, never structural."""
        import inspect

        import domain.profile as profile_module

        source = inspect.getsource(profile_module)
        # Only the C.4a explanatory comment may mention it.
        code_lines = [
            line
            for line in source.splitlines()
            if not line.strip().startswith("#") and '"""' not in line
        ]
        body = "\n".join(code_lines).lower()
        assert "rights." not in body
        assert "compliance." not in body


class TestSyntaxDefaultsAreFailClosed:
    def test_negation_and_parens_are_off_by_default(self):
        syntax = SyntaxPolicy()
        assert syntax.allow_negation is False
        assert syntax.allow_parentheses is False

    def test_comma_is_or_in_every_profile(self):
        assert SyntaxPolicy().comma_operator == "or"

    def test_limits_have_concrete_defaults(self):
        syntax = SyntaxPolicy()
        assert syntax.max_terms == 20
        assert syntax.max_or_groups == 8

    def test_serializes_to_camel_case(self):
        payload = SyntaxPolicy().as_dict()
        assert "implicitOperator" in payload
        assert "maxOrGroups" in payload


class TestBoundFieldIds:
    def test_collects_every_referenced_field(self):
        profile = _profile(
            facets=(FacetBinding(field_id=TAGS),),
            sorts=(SortBinding(field_id=TITLE),),
            suggest_field_ids=(TAGS,),
            inline_commands=(InlineCommand(command_id="c", label="C", field_ids=(MISSING,)),),
        )
        assert profile.bound_field_ids() == {TITLE, TAGS, MISSING}


class TestDegradationSerialization:
    def test_carries_field_feature_and_visibility(self):
        payload = Degradation(
            kind=DegradationKind.FIELD_NOT_PROVISIONED,
            reason="projectionBindingMissing",
            field_id="fld-x",
            feature="facet",
            user_visible=True,
        ).as_dict()
        assert payload == {
            "kind": "fieldNotProvisioned",
            "fieldId": "fld-x",
            # Always emitted, even for a field-shaped degradation, so both producers of
            # degradations put the SAME key set on the wire — a client that reads
            # `channelId` should not have to know which producer sent the row.
            "channelId": None,
            "feature": "facet",
            "reason": "projectionBindingMissing",
            "detail": "",
            "userVisible": True,
        }

    def test_a_channel_degradation_names_the_channel_not_a_field(self):
        """A channel is not a field. Reusing `fieldId` for a channel id would send a
        reader looking for a field binding that does not exist."""
        payload = Degradation(
            kind=DegradationKind.CHANNEL_UNAVAILABLE,
            reason="indexMissing",
            channel_id="segments",
            feature="channel",
            user_visible=True,
        ).as_dict()
        assert payload["channelId"] == "segments"
        assert payload["fieldId"] is None
        assert payload["kind"] == "channelUnavailable"


class TestKeywordWeightFloor:
    """A keyword weight below 1.0 must not reach the query.

    BM25F rejects it outright. Verified against the live cluster (OpenSearch 3.3.0):

        {"combined_fields": {"query": "revenue", "fields": ["label^0.5", "notes"]}}
        -> 400  "weight must be greater or equal to 1"

    That is a hard failure of the WHOLE request, not a per-field degradation — every
    query against such a profile 400s, so the search box is simply dead. Blocking at
    publish is therefore the honest outcome, matching `noUsableKeywordField`: both are
    conditions where the profile cannot serve a text query at all.

    The OpenSearch documentation claims weights "between 0.0 and 1.0 decrease the
    field's relevance". It is wrong; the implementation rejects them. Elastic's
    `>= 1.0` rule is the accurate one, so the floor is pinned here rather than
    re-derived from docs.

    Harmless under today's `multi_match`, which tolerates fractional boosts — which is
    exactly why it needs pinning BEFORE the query shape changes underneath it.
    """

    def test_a_fractional_weight_blocks_the_profile(self):
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=0.5),))
        status, degradations = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.BLOCKED
        weight = [d for d in degradations if d.reason == "keywordWeightBelowMinimum"]
        assert weight, "a rejected weight must be named, never silently clamped"
        assert weight[0].field_id == TITLE
        assert weight[0].feature == "keyword"
        assert weight[0].user_visible is True

    def test_the_detail_states_the_floor_so_the_fix_is_obvious(self):
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=0.25),))
        _, degradations = validate_profile(profile, bindings=_bindings())
        detail = next(d.detail for d in degradations if d.reason == "keywordWeightBelowMinimum")
        assert "0.25" in detail and "1.0" in detail

    def test_zero_is_rejected(self):
        """`0` reads as "ignore this field" but means "fail every query"."""
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=0.0),))
        status, _ = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.BLOCKED

    def test_exactly_one_is_allowed(self):
        """The floor is inclusive — 1.0 is the default and must stay publishable."""
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),))
        status, degradations = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.reason == "keywordWeightBelowMinimum"]

    def test_weights_above_one_are_allowed(self):
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),))
        status, _ = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED

    def test_an_unbound_field_with_a_bad_weight_reports_both_causes(self):
        """Reporting only one would send the author to fix half the problem."""
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=MISSING, boost=0.5),
            )
        )
        _, degradations = validate_profile(profile, bindings=_bindings())
        reasons = {d.reason for d in degradations if d.field_id == MISSING}
        assert reasons == {"projectionBindingMissing", "keywordWeightBelowMinimum"}


class TestKeywordFieldMustBeAnalyzed:
    """Plan E2. ``combined_fields`` refuses an unanalyzed field outright.

    Not "that clause is skipped" — a 400 on the ENTIRE request, so one wrongly-bound
    field takes every search the profile serves offline. It stayed reachable this long
    because ``multi_match`` tolerated it and quietly matched only exact whole-value
    hits: a `speaker` field that appeared to work, and returned nothing for `"jane"`
    against `"Jane Doe"`.

    Blocked rather than degraded, for the same reason as the weight floor: a profile
    that cannot serve any query at all must not be selectable. The query builder
    applies the same rule one layer down, so a profile stored BEFORE this gate loses
    one field instead of the whole search.
    """

    def test_a_keyword_mapped_field_blocks_the_profile(self):
        bindings = _bindings(
            **{
                SPEAKER: FieldBinding(
                    field_id=SPEAKER,
                    projection="asset",
                    projection_revision=1,
                    mapping_type="keyword",
                    operation_fields={Operation.KEYWORD: "speaker", Operation.FACET: "speaker"},
                )
            }
        )
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=SPEAKER),
            )
        )

        status, degradations = validate_profile(profile, bindings=bindings)

        assert status is ProfileStatus.BLOCKED
        named = [d for d in degradations if d.reason == "keywordFieldNotAnalyzed"]
        assert named, "the field that would 400 every query must be named"
        assert named[0].field_id == SPEAKER
        assert named[0].feature == "keyword"
        assert named[0].user_visible is True

    def test_the_detail_names_the_physical_field_and_its_mapping(self):
        """The author binds a LOGICAL field, so `speaker is not text` is not actionable
        on its own — the fix is in the projection, and the message has to point there."""
        bindings = _bindings(
            **{
                SPEAKER: FieldBinding(
                    field_id=SPEAKER,
                    projection="asset",
                    projection_revision=1,
                    mapping_type="keyword",
                    operation_fields={Operation.KEYWORD: "speaker"},
                )
            }
        )
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=SPEAKER),))

        _, degradations = validate_profile(profile, bindings=bindings)

        detail = next(d.detail for d in degradations if d.reason == "keywordFieldNotAnalyzed")
        assert "'speaker'" in detail
        assert "'keyword'" in detail
        assert KEYWORD_QUERY_MAPPING_TYPE in detail

    def test_a_text_field_bound_to_its_keyword_subfield_also_blocks(self):
        """The mapping type reads as correct here, and the binding is still wrong: a
        `text` field's `.keyword` leaf is unanalyzed, and fails in exactly the same way.
        Checking only the parent's type would let this shape through the gate."""
        bindings = _bindings(
            **{
                SPEAKER: FieldBinding(
                    field_id=SPEAKER,
                    projection="asset",
                    projection_revision=1,
                    mapping_type="text",
                    operation_fields={Operation.KEYWORD: "speaker.keyword"},
                )
            }
        )
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=SPEAKER),))

        status, degradations = validate_profile(profile, bindings=bindings)

        assert status is ProfileStatus.BLOCKED
        assert any(d.reason == "keywordFieldNotAnalyzed" for d in degradations)

    def test_an_unbound_field_is_reported_only_as_unbound(self):
        """An unbound field has no mapping type to judge. Saying "not analyzed" as well
        would send the author looking at the projection's analyzers for a field that is
        not in the projection at all."""
        profile = _profile(keyword_fields=(KeywordFieldBinding(field_id=MISSING),))

        _, degradations = validate_profile(profile, bindings=_bindings())

        reasons = {d.reason for d in degradations if d.field_id == MISSING}
        assert "projectionBindingMissing" in reasons
        assert "keywordFieldNotAnalyzed" not in reasons

    def test_analyzed_text_fields_still_publish(self):
        """The gate must not reject the shape every real profile uses."""
        status, degradations = validate_profile(
            _profile(
                keyword_fields=(
                    KeywordFieldBinding(field_id=TITLE, boost=3.0),
                    KeywordFieldBinding(field_id=TAGS),
                )
            ),
            bindings=_bindings(),
        )
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.reason == "keywordFieldNotAnalyzed"]


class TestKeywordClauseBudget:
    """Plan E3. ``fields x maxTerms`` must fit inside the cluster's clause count.

    Past ``indices.query.bool.max_clause_count`` the cluster 400s — at QUERY time, for
    the user, with nothing in the error naming the profile that caused it. Both numbers
    belong to the profile, so the product is knowable at publish, which is the only
    place the author can act on it.

    The bound is deliberately CONSERVATIVE: one ``combined_fields`` clause covers a
    whole group's terms, so the real count is lower than the product. A profile wrongly
    rejected here is fixed by lowering ``maxTerms``; a 400 that slips through is not
    fixable by the person who hits it.
    """

    def test_a_profile_past_the_budget_blocks(self):
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=TAGS),
            ),
            syntax=SyntaxPolicy(max_terms=MAX_CLAUSE_BUDGET),
        )

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.BLOCKED
        named = [d for d in degradations if d.reason == "clauseBudgetExceeded"]
        assert named, "a profile that 400s every multi-term query must be named"
        assert named[0].feature == "keyword"
        assert named[0].user_visible is True

    def test_the_detail_states_both_numbers_and_the_ceiling(self):
        """`too many clauses` is not actionable. The author has two dials — the field
        count and `maxTerms` — and the message has to show both against the limit."""
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=TAGS),
            ),
            syntax=SyntaxPolicy(max_terms=MAX_CLAUSE_BUDGET),
        )

        _, degradations = validate_profile(profile, bindings=_bindings())

        detail = next(d.detail for d in degradations if d.reason == "clauseBudgetExceeded")
        assert "2 keyword fields" in detail
        assert str(MAX_CLAUSE_BUDGET) in detail
        assert str(2 * MAX_CLAUSE_BUDGET) in detail
        assert "maxTerms" in detail

    def test_exactly_the_budget_publishes(self):
        """The ceiling is what the cluster ACCEPTS, so it is inclusive. Off by one here
        rejects a profile that would have run correctly."""
        profile = _profile(
            keyword_fields=(KeywordFieldBinding(field_id=TITLE),),
            syntax=SyntaxPolicy(max_terms=MAX_CLAUSE_BUDGET),
        )

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.reason == "clauseBudgetExceeded"]

    def test_the_default_syntax_is_far_inside_the_budget(self):
        """At the default 20 terms the bound still permits 51 weighted fields, which no
        real profile comes near. A gate that fired on ordinary profiles would be turned
        off rather than fixed."""
        profile = _profile(
            # 51 x 20 = 1020, one field short of the bound.
            keyword_fields=tuple(KeywordFieldBinding(field_id=TITLE) for _ in range(51))
        )

        status, _ = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.PUBLISHED

    def test_the_budget_breach_is_not_pinned_to_one_field(self):
        """No single field is at fault, and attributing it to one would both mislead the
        author and count that field as unusable — which reports `noUsableKeywordField`
        alongside, hiding the real cause behind a second, wrong one."""
        profile = _profile(
            keyword_fields=(
                KeywordFieldBinding(field_id=TITLE),
                KeywordFieldBinding(field_id=TAGS),
            ),
            syntax=SyntaxPolicy(max_terms=MAX_CLAUSE_BUDGET),
        )

        _, degradations = validate_profile(profile, bindings=_bindings())

        breach = next(d for d in degradations if d.reason == "clauseBudgetExceeded")
        assert breach.field_id is None
        assert not [d for d in degradations if d.reason == "noUsableKeywordField"]

    def test_a_profile_with_no_keyword_fields_is_not_a_budget_breach(self):
        """`0 x maxTerms` is zero clauses. Such a profile is already blocked for having
        no usable keyword field, and adding a budget complaint would describe it as too
        LARGE."""
        profile = _profile(keyword_fields=())

        _, degradations = validate_profile(profile, bindings=_bindings())

        assert not [d for d in degradations if d.reason == "clauseBudgetExceeded"]


class TestMomentSpanIsValidatedAtPublish:
    """The merge span must be checkable BEFORE a query runs (plan G2).

    Both failures are silent at query time and look like relevance problems:

    * a span of ``0`` leaves merging switched on while nothing can ever merge, so the
      operator sees the duplicate rows the feature was meant to remove and concludes the
      merge is broken;
    * an hour-long span merges an asset's entire timeline into one row — which is the
      asset-collapsing the design rejected, arriving under a different name.

    Blocking at publish is what makes the span an operator control rather than a trap,
    and it is why the route refuses to let a REQUEST raise the span: only a published
    value has been through here.
    """

    def test_a_zero_span_blocks_while_merging_is_on(self):
        profile = _profile(merge_moments=True, max_moment_span_seconds=0.0)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.BLOCKED
        span = [d for d in degradations if d.reason == "momentSpanNotPositive"]
        assert span, "a span that can never merge must be named, not silently defaulted"
        assert span[0].feature == "merge"
        assert span[0].user_visible is True

    def test_a_negative_span_blocks(self):
        profile = _profile(merge_moments=True, max_moment_span_seconds=-5.0)
        status, degradations = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.BLOCKED
        assert any(d.reason == "momentSpanNotPositive" for d in degradations)

    def test_a_span_past_the_ceiling_blocks(self):
        """Past the ceiling, "these segments describe one instant" stops being true."""
        profile = _profile(merge_moments=True, max_moment_span_seconds=3600.0)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.BLOCKED
        over = [d for d in degradations if d.reason == "momentSpanExceedsCeiling"]
        assert over and over[0].feature == "merge"

    def test_the_detail_states_the_ceiling_so_the_fix_is_obvious(self):
        profile = _profile(merge_moments=True, max_moment_span_seconds=3600.0)
        _, degradations = validate_profile(profile, bindings=_bindings())
        detail = next(d.detail for d in degradations if d.reason == "momentSpanExceedsCeiling")
        assert "3600" in detail and str(int(MAX_MOMENT_SPAN_CEILING_SECONDS)) in detail

    def test_the_ceiling_itself_is_publishable(self):
        """An inclusive bound: the documented maximum must not be a blocked value."""
        profile = _profile(
            merge_moments=True, max_moment_span_seconds=MAX_MOMENT_SPAN_CEILING_SECONDS
        )
        status, _ = validate_profile(profile, bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED

    def test_the_default_span_is_publishable(self):
        status, degradations = validate_profile(_profile(), bindings=_bindings())
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.feature == "merge"]

    def test_an_unused_span_is_not_a_defect(self):
        """With merging off the threshold governs nothing, and blocking a profile over a
        value it never reads would make the merge impossible to switch off."""
        profile = _profile(merge_moments=False, max_moment_span_seconds=0.0)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.feature == "merge"]

    def test_the_clip_cap_is_validated_even_with_merging_off(self):
        """Regression. The cap is NOT a merge setting.

        ``max_clips_per_asset`` reaches the query path through ``expand_to_moments``, which
        is gated on ``semantic_granularity`` — a different field from ``merge_moments``. The
        two checks used to sit behind ``_validate_moment_merge``'s early exit, so this
        profile published cleanly and then had every vector channel retrieve its whole
        result and slice it to nothing.
        """
        profile = _profile(merge_moments=False, max_clips_per_asset=0)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.BLOCKED
        assert [d for d in degradations if d.reason == "maxClipsPerAssetNotPositive"]

    def test_the_clip_ceiling_is_validated_even_with_merging_off(self):
        """The other half of the same gate, for the same reason."""
        profile = _profile(merge_moments=False, max_clips_per_asset=MAX_CLIPS_PER_ASSET_CEILING + 1)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.BLOCKED
        assert [d for d in degradations if d.reason == "maxClipsPerAssetExceedsCeiling"]

    def test_a_valid_clip_cap_still_publishes_with_merging_off(self):
        """The relocation must not make merging-off profiles unpublishable in general."""
        profile = _profile(merge_moments=False, max_clips_per_asset=3)

        status, degradations = validate_profile(profile, bindings=_bindings())

        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.feature == "merge"]

    def test_the_executable_view_carries_the_merge_policy(self):
        """The route reads the span off the RUNNABLE profile. Dropping it in the rebuild
        would silently fall back to the default and ignore the operator's setting."""
        profile = _profile(merge_moments=True, max_moment_span_seconds=12.5)

        runnable, _degradations = executable_view(profile, _bindings())

        assert runnable.merge_moments is True
        assert runnable.max_moment_span_seconds == 12.5

    def test_merging_off_survives_the_executable_view(self):
        runnable, _ = executable_view(_profile(merge_moments=False), _bindings())
        assert runnable.merge_moments is False
