"""Compiling one body per channel, plus the two scopes that were modelled before they compiled.

Per channel is the only correct unit once each kind has its own index. A field is bound in
exactly one projection, so a body built from the profile's flattened field set would name
fields the target index does not have — and `combined_fields` answers that with a **400 on
the whole request**, not a skipped clause. That is why this cannot be "unfused but
working": it does not work at all.

Two things that were modelled earlier and left uncompiled land here, because both are per channel by
definition:

* a channel's `namespaces` scope;
* the profile's own `scope_filters`.

"""

from __future__ import annotations

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.plan import FilterSource
from domain.profile import (
    ChannelKind,
    KeywordFieldBinding,
    ScopeFilter,
    SearchChannel,
    SearchProfile,
)
from domain.query_builder import build_query

ASSET_TITLE = "fld-system-asset-title"
SEG_LABEL = "fld-system-segment-transcript-label"
SECTION = "fld-system-segment-transcript-sectionType"


def _binding(field_id: str, projection: str, physical: str, *, filterable: bool = False):
    ops = {Operation.KEYWORD: physical}
    if filterable:
        ops = {Operation.FILTER: physical}
    return FieldBinding(
        field_id=field_id,
        projection=projection,
        projection_revision=1,
        mapping_type="keyword" if filterable else "text",
        operation_fields=ops,
    )


def _bindings(projection: str, entries: dict) -> BindingProjection:
    return BindingProjection(projection=projection, revision=1, manifest_hash="h", bindings=entries)


def _asset_channel(**kw) -> SearchChannel:
    base = {
        "channel_id": "assets",
        "projection": "asset",
        "kind": ChannelKind.LEXICAL,
        "keyword_fields": (KeywordFieldBinding(field_id=ASSET_TITLE, boost=3.0),),
    }
    base.update(kw)
    return SearchChannel(**base)


def _segment_channel(**kw) -> SearchChannel:
    base = {
        "channel_id": "segments",
        "projection": "segment",
        "kind": ChannelKind.LEXICAL,
        "keyword_fields": (KeywordFieldBinding(field_id=SEG_LABEL, boost=2.0),),
    }
    base.update(kw)
    return SearchChannel(**base)


def _profile(*channels, **kw) -> SearchProfile:
    base = {
        "profile_id": "sp-1",
        "tenant_id": "t-1",
        "name": "Blended",
        "targets": ("assets", "segments"),
        "channels": channels,
    }
    base.update(kw)
    return SearchProfile(**base)


def _combined_fields(body: dict) -> list[str]:
    """The fields of the one `combined_fields` clause, however deeply grouped.

    Term groups compile into a nested `bool`, so the clause is not at the top level of
    `must`. Walking for it keeps these tests about WHICH FIELDS were named rather than
    about the grouping shape, which `test_query_builder.py` already covers.
    """
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if "combined_fields" in node:
                found.extend(node["combined_fields"]["fields"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(body["query"])
    return found


def _filters(body: dict) -> list[dict]:
    return body["query"]["bool"]["filter"]


class TestOnlyTheChannelsOwnFieldsAreCompiled:
    def test_the_asset_channel_names_only_asset_fields(self):
        """A body naming `label` against `asset` is a 400 on the whole request,
        because `combined_fields` rejects an unmapped field rather than skipping it."""
        profile = _profile(_asset_channel(), _segment_channel())
        built = build_query(
            tenant_id="t-1",
            parsed=parse("concert"),
            profile=profile,
            bindings=_bindings("asset", {ASSET_TITLE: _binding(ASSET_TITLE, "asset", "title")}),
            channel=profile.channel("assets"),
        )
        assert _combined_fields(built.body) == ["title^3.0"]

    def test_the_segment_channel_names_only_segment_fields(self):
        profile = _profile(_asset_channel(), _segment_channel())
        built = build_query(
            tenant_id="t-1",
            parsed=parse("concert"),
            profile=profile,
            bindings=_bindings("segment", {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}),
            channel=profile.channel("segments"),
        )
        assert _combined_fields(built.body) == ["label^2.0"]

    def test_without_a_channel_the_flattened_set_is_used(self):
        """What a single-projection caller wants, and what the clause-SHAPE tests use."""
        profile = _profile(_asset_channel())
        built = build_query(
            tenant_id="t-1",
            parsed=parse("concert"),
            profile=profile,
            bindings=_bindings("asset", {ASSET_TITLE: _binding(ASSET_TITLE, "asset", "title")}),
        )
        assert _combined_fields(built.body) == ["title^3.0"]

    def test_a_channels_unbound_field_is_named_not_silently_dropped(self):
        profile = _profile(_segment_channel())
        built = build_query(
            tenant_id="t-1",
            parsed=parse("concert"),
            profile=profile,
            bindings=_bindings("segment", {}),
            channel=profile.channel("segments"),
        )
        reasons = {d.reason for d in built.plan.degradations}
        assert "projectionBindingMissing" in reasons


class TestTheChannelNamespaceScope:
    def test_empty_namespaces_emits_no_filter(self):
        """Empty means ALL BOUND, never none. If empty meant none, every newly activated
        namespace would need every profile re-authored — the hard-coded-allowlist trap
        moved up a layer."""
        profile = _profile(_segment_channel(namespaces=()))
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("segment", {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}),
            channel=profile.channel("segments"),
        )
        assert not any("namespace" in (c.get("terms") or {}) for c in _filters(built.body))

    def test_named_namespaces_always_emit_a_terms_filter(self):
        """Always emitted, the same unconditional treatment `document_kind` gets. Skipping
        it as a no-op when it happens to cover everything currently bound is the shape
        that breaks the moment a new lane is activated."""
        profile = _profile(_segment_channel(namespaces=("audio.transcript",)))
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("segment", {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}),
            channel=profile.channel("segments"),
        )
        assert {"terms": {"namespace": ["audio.transcript"]}} in _filters(built.body)

    def test_the_namespace_values_are_sorted_so_the_body_is_stable(self):
        """An unstable clause makes two identical requests look like different queries in
        a plan diff."""
        profile = _profile(_segment_channel(namespaces=("video.shots", "audio.transcript")))
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("segment", {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}),
            channel=profile.channel("segments"),
        )
        assert {"terms": {"namespace": ["audio.transcript", "video.shots"]}} in _filters(built.body)

    def test_the_scope_is_reported_as_profile_owned_and_locked(self):
        profile = _profile(_segment_channel(namespaces=("audio.transcript",)))
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("segment", {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}),
            channel=profile.channel("segments"),
        )
        applied = next(f for f in built.plan.applied_filters if f.field_id == "namespace")
        assert applied.source is FilterSource.PROFILE
        assert applied.editable is False
        assert applied.removable is False

    def test_one_channels_scope_does_not_reach_another(self):
        """Compiling per channel is what keeps a segment lane restriction off the asset
        query, where `namespace` means something else entirely."""
        profile = _profile(_asset_channel(), _segment_channel(namespaces=("audio.transcript",)))
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("asset", {ASSET_TITLE: _binding(ASSET_TITLE, "asset", "title")}),
            channel=profile.channel("assets"),
        )
        assert not any("namespace" in (c.get("terms") or {}) for c in _filters(built.body))


class TestScopeFilters:
    def _built(self, *, bound: bool, operator: str = "equals", value: object = "song"):
        profile = _profile(
            _segment_channel(),
            scope_filters=(
                ScopeFilter(
                    filter_id="sf-song",
                    field_id=SECTION,
                    operator=operator,
                    value=value,
                ),
            ),
        )
        entries = {SEG_LABEL: _binding(SEG_LABEL, "segment", "label")}
        if bound:
            entries[SECTION] = _binding(SECTION, "segment", "sectionType", filterable=True)
        return build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=profile,
            bindings=_bindings("segment", entries),
            channel=profile.channel("segments"),
        )

    def test_a_bound_scope_filter_is_applied(self):
        """Without it a "Songs" profile could only OFFER a level facet and hope the user
        set it, which makes the profile's own definition depend on user behaviour."""
        built = self._built(bound=True)
        assert {"term": {"sectionType": "song"}} in _filters(built.body)

    def test_it_is_reported_as_profile_owned_and_not_editable(self):
        """Visible, so a narrow result set is explainable — but not adjustable."""
        built = self._built(bound=True)
        applied = next(f for f in built.plan.applied_filters if f.filter_id == "sf-song")
        assert applied.source is FilterSource.PROFILE
        assert applied.editable is False
        assert applied.removable is False

    def test_an_unbound_scope_filter_is_named_as_a_WIDENING(self):
        """The dangerous direction. Dropping it silently widens the profile to its whole
        lane, so the degradation has to say so — which is also why the publish gate
        refuses one outright rather than relying on this."""
        built = self._built(bound=False)
        degradation = next(d for d in built.plan.degradations if d.reason == "scopeFilterUnbound")
        assert degradation.user_visible is True
        assert "WIDER" in degradation.detail
        assert not any("sectionType" in (c.get("term") or {}) for c in _filters(built.body))

    def test_an_unknown_operator_is_named_rather_than_guessed(self):
        """Raising would take the whole query down for one misauthored filter; guessing a
        clause would apply a constraint the author never wrote."""
        built = self._built(bound=True, operator="soundsLike")
        assert any(d.reason == "scopeFilterOperatorUnsupported" for d in built.plan.degradations)

    @pytest.mark.parametrize(
        ("operator", "value", "expected"),
        [
            ("equals", "song", {"term": {"sectionType": "song"}}),
            ("containsAny", ["song", "chorus"], {"terms": {"sectionType": ["song", "chorus"]}}),
            ("gte", 5, {"range": {"sectionType": {"gte": 5}}}),
            ("between", [1, 9], {"range": {"sectionType": {"gte": 1, "lte": 9}}}),
        ],
    )
    def test_the_typed_clause_vocabulary_matches_facets(self, operator, value, expected):
        """The same typed clauses facets compile to — no scripts, no raw DSL."""
        built = self._built(bound=True, operator=operator, value=value)
        assert expected in _filters(built.body)

    def test_scope_filters_survive_with_no_user_facets_set(self):
        """A scope the profile declared must not depend on which facets a user happened
        to set."""
        built = self._built(bound=True)
        assert {"term": {"sectionType": "song"}} in _filters(built.body)


class TestTenantIsolationSurvivesPerChannelCompilation:
    def test_every_channel_still_carries_the_tenant_filter(self):
        profile = _profile(_asset_channel(), _segment_channel())
        for channel_id, projection, field_id, physical in (
            ("assets", "asset", ASSET_TITLE, "title"),
            ("segments", "segment", SEG_LABEL, "label"),
        ):
            built = build_query(
                tenant_id="t-9",
                parsed=parse("x"),
                profile=profile,
                bindings=_bindings(
                    projection, {field_id: _binding(field_id, projection, physical)}
                ),
                channel=profile.channel(channel_id),
            )
            assert {"term": {"tenant_id": "t-9"}} in _filters(built.body)


class TestAUserFilterALaneCannotEvaluate:
    """A user narrowing on a field one lane does not bind must EMPTY that lane, not widen it.

    Found on a test deployment: the segment projection binds none of the asset facets, so "images only"
    returned every segment of every video, and a format no asset has returned an interview.
    """

    FORMAT = "asset.format"

    def _build(self, *, bound: bool, **filters):
        from domain.profile import FacetBinding

        profile = _profile(_segment_channel(), facets=(FacetBinding(field_id=self.FORMAT),))
        entries = (
            {self.FORMAT: _binding(self.FORMAT, "segment", "format", filterable=True)}
            if bound
            else {}
        )
        return build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=profile,
            bindings=_bindings("segment", entries),
            channel=profile.channel("segments"),
            **filters,
        )

    @staticmethod
    def _filters(built) -> list:
        return built.body["query"]["bool"]["filter"]

    @pytest.mark.parametrize(
        "filters",
        [
            {"facet_selections": {FORMAT: ["mxf"]}},
            {"facet_ranges": {FORMAT: {"gte": "a"}}},
            {"facet_presence": {FORMAT: "exists"}},
        ],
        ids=["selection", "range", "presence"],
    )
    def test_an_unbound_user_filter_empties_the_lane(self, filters):
        built = self._build(bound=False, **filters)
        assert {"match_none": {}} in self._filters(built)
        assert "projectionBindingMissing" in {d.reason for d in built.plan.degradations}

    def test_a_bound_user_filter_is_applied_and_does_not_empty_the_lane(self):
        built = self._build(bound=True, facet_selections={self.FORMAT: ["mxf"]})
        assert {"term": {"format": {"value": "mxf", "case_insensitive": True}}} in self._filters(
            built
        )
        assert {"match_none": {}} not in self._filters(built)

    def test_no_selection_is_no_constraint(self):
        built = self._build(bound=False, facet_selections={self.FORMAT: []})
        assert {"match_none": {}} not in self._filters(built)


class TestTheLastWordAsAPrefix:
    """`prefixLastTerm` (the entity lane): a name is found while it is still being typed."""

    @staticmethod
    def _prefix_clauses(body: dict) -> list[dict]:
        found: list[dict] = []

        def walk(node) -> None:
            if isinstance(node, dict):
                mm = node.get("multi_match")
                if isinstance(mm, dict) and mm.get("type") == "bool_prefix":
                    found.append(mm)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(body["query"])
        return found

    def _build(self, text: str, syntax):
        from domain.profile import SyntaxPolicy

        channel = _asset_channel(syntax=SyntaxPolicy(**syntax) if syntax is not None else None)
        profile = _profile(channel)
        return build_query(
            tenant_id="t-1",
            parsed=parse(text),
            profile=profile,
            bindings=_bindings("asset", {ASSET_TITLE: _binding(ASSET_TITLE, "asset", "title")}),
            channel=profile.channel("assets"),
        )

    def test_on_it_adds_a_bool_prefix_reading_beside_the_whole_words(self):
        built = self._build("rt kess", {"prefix_last_term": True})
        [prefix] = self._prefix_clauses(built.body)
        assert prefix["query"] == "rt kess"
        assert prefix["fields"] == ["title^3.0"]
        assert prefix["boost"] < 1
        # The whole-word clause is kept, so finished words still score.
        assert _combined_fields(built.body) == ["title^3.0"]

    def test_off_by_default(self):
        assert self._prefix_clauses(self._build("rt kess", {}).body) == []
        assert self._prefix_clauses(self._build("rt kess", None).body) == []

    def test_the_policy_round_trips(self):
        from domain.profile import SyntaxPolicy

        policy = SyntaxPolicy.from_dict({"prefixLastTerm": True})
        assert policy.prefix_last_term is True
        assert SyntaxPolicy.from_dict(policy.as_dict()).prefix_last_term is True
        assert SyntaxPolicy.from_dict({}).prefix_last_term is False


class TestFileNameFragments:
    """A typed part of a file name finds the file (post-deploy QA, asset versions).

    The standard tokenizer keeps ``sample.png`` as one token, so ``qa-version-sample``
    (``qa``, ``version``, ``sample``) matched nothing in ``qa-version-sample.png``.
    """

    @staticmethod
    def _phrase_prefix_clauses(body: dict) -> list[dict]:
        found: list[dict] = []

        def walk(node) -> None:
            if isinstance(node, dict):
                mm = node.get("multi_match")
                if isinstance(mm, dict) and mm.get("type") == "phrase_prefix":
                    found.append(mm)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(body["query"])
        return found

    def _build(self, text: str):
        channel = _asset_channel()
        profile = _profile(channel)
        return build_query(
            tenant_id="t-1",
            parsed=parse(text),
            profile=profile,
            bindings=_bindings("asset", {ASSET_TITLE: _binding(ASSET_TITLE, "asset", "title")}),
            channel=profile.channel("assets"),
        )

    @pytest.mark.parametrize("fragment", ["qa-version-sample", "IMG_2041", "report.v2"])
    def test_a_fragment_is_also_read_as_a_phrase_whose_last_token_is_a_prefix(self, fragment):
        [clause] = self._phrase_prefix_clauses(self._build(fragment).body)
        assert clause["query"] == fragment
        assert clause["fields"] == ["title^3.0"]
        assert clause["boost"] < 1

    def test_the_whole_word_reading_is_kept_so_an_exact_name_ranks_first(self):
        assert _combined_fields(self._build("qa-version-sample.png").body) == ["title^3.0"]

    def test_plain_words_get_no_prefix_reading(self):
        # A plain word is not widened into every token it begins: "sample" must not
        # match "samples" on the asset lane.
        assert self._phrase_prefix_clauses(self._build("sample interview").body) == []

    def test_a_fragment_beside_plain_words_must_still_match_with_them(self):
        body = self._build("draft qa-version-sample").body
        [fragment] = self._phrase_prefix_clauses(body)
        assert fragment["query"] == "qa-version-sample"
        # Both the plain-word clause and the fragment clause are required (implicit AND).
        group = body["query"]
        assert "draft" in str(group) and "qa-version-sample" in str(group)

    @pytest.mark.parametrize(
        ("word", "fragment"),
        [
            ("qa-version-sample", True),
            ("IMG_2041", True),
            ("v1.2", True),
            ("sample", False),
            ("-draft", False),
            ("a-", False),
        ],
    )
    def test_what_reads_as_a_fragment(self, word, fragment):
        from domain.query_builder import is_filename_fragment

        assert is_filename_fragment(word) is fragment
