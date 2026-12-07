"""Query-builder tests — proof that F.0 is enforced structurally, not by habit.

The builder's only field input is the activated BindingProjection. These tests
assert the consequences: an unbound field produces NO clause (never a guessed
name), aggregations go through the same resolver as filters and sorts, and the
reserved access dimensions are never read.
"""

from __future__ import annotations

import json

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.plan import FilterSource, SearchPlan
from domain.profile import (
    MIN_KEYWORD_WEIGHT,
    ChannelKind,
    FacetBinding,
    KeywordFieldBinding,
    RankingRule,
    SearchChannel,
    SearchProfile,
    SortBinding,
)
from domain.query_builder import (
    ASSET_COUNT_AGG,
    ASSET_ID_FIELD,
    ENFORCED_ACCESS_DIMENSIONS,
    FACET_ASSET_COUNT_AGG,
    KIND_COUNT_AGG,
    SPINE_FIELD_ID,
    build_aggregations,
    build_query,
    build_sort,
)

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
STATUS = "fld-system-asset-status"
BITRATE = "fld-system-asset-bitrate"
UNBOUND = "fld-system-asset-contentDate"


def _bindings() -> BindingProjection:
    return BindingProjection(
        projection="asset",
        revision=1,
        manifest_hash="h1",
        bindings={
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
            # `tags` is text+keyword: free text on `tags`, facet on `tags.keyword`.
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
            # `status` is a BARE keyword — no `.keyword` sub-field exists.
            STATUS: FieldBinding(
                field_id=STATUS,
                projection="asset",
                projection_revision=1,
                mapping_type="keyword",
                operation_fields={
                    Operation.FACET: "status",
                    Operation.FILTER: "status",
                },
            ),
            # Sortable but NOT facetable, and numeric — Bug 1d's shape.
            BITRATE: FieldBinding(
                field_id=BITRATE,
                projection="asset",
                projection_revision=1,
                mapping_type="double",
                operation_fields={Operation.SORT: "metadata.bitrate"},
            ),
        },
    )


def _profile(**kw) -> SearchProfile:
    """A profile for query-builder tests.

    ``keyword_fields=`` is accepted as shorthand and wrapped into a single lexical
    channel, because that is where keyword fields live now. Kept as
    shorthand rather than spelled out at all 30-odd call sites so each test stays about
    the clause it is checking; channel behaviour has its own tests.
    """
    keyword_fields = kw.pop("keyword_fields", (KeywordFieldBinding(field_id=TITLE, boost=3.0),))
    base = {
        "profile_id": "sp-1",
        "tenant_id": "t-1",
        "name": "Assets",
    }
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


def _plan() -> SearchPlan:
    return SearchPlan(
        profile_id="sp-1", profile_revision=1, profile_status="published", search_mode="keyword"
    )


class TestTenantIsolationIsUnconditional:
    def test_every_query_carries_the_tenant_filter(self):
        built = build_query(
            tenant_id="t-42", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        filters = built.body["query"]["bool"]["filter"]
        assert {"term": {"tenant_id": "t-42"}} in filters

    def test_tenant_filter_is_not_user_editable(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        tenant = next(f for f in built.plan.applied_filters if f.field_id == "tenant_id")
        assert tenant.source is FilterSource.SYSTEM
        assert tenant.editable is False
        assert tenant.removable is False

    def test_empty_query_still_filters_by_tenant(self):
        built = build_query(
            tenant_id="t-1", parsed=parse(""), profile=_profile(), bindings=_bindings()
        )
        assert {"term": {"tenant_id": "t-1"}} in built.body["query"]["bool"]["filter"]

    def test_deleted_and_archived_are_excluded_by_default(self):
        built = build_query(
            tenant_id="t-1", parsed=parse(""), profile=_profile(), bindings=_bindings()
        )
        assert built.body["query"]["bool"]["must_not"] == [
            {"terms": {"status": ["deleted", "archived", "trashed", "purging"]}},
            # A merged identity is superseded by its survivor:
            # `must_not`, so entities with no lifecycle value are never hidden.
            {"terms": {"lifecycle_state": ["merged"]}},
        ]


class TestReservedAccessDimensionsAreNeverRead:
    """Plan C.5: an always-empty envelope must not read as 'authorized'."""

    def test_enforced_set_is_only_tenant_and_status(self):
        assert {"tenant_id", "status"} == ENFORCED_ACCESS_DIMENSIONS

    @pytest.mark.parametrize(
        "reserved",
        ["space_ids", "project_ids", "collection_ids", "classification", "policy_version"],
    )
    def test_reserved_dimension_appears_in_no_clause(self, reserved):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("anything"),
            profile=_profile(
                facets=(FacetBinding(field_id=TAGS),), sorts=(SortBinding(field_id=TITLE),)
            ),
            bindings=_bindings(),
        )
        assert f"access.{reserved}" not in json.dumps(built.body)
        assert reserved not in json.dumps(built.body)


class TestUnboundFieldsProduceNoClause:
    """The F.0 consequence: fail-closed is the only path."""

    def test_unbound_facet_is_omitted_and_named(self):
        plan = _plan()
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=UNBOUND),)), _bindings(), plan
        )
        assert aggs == {}
        assert [d.field_id for d in plan.degradations] == [UNBOUND]
        assert plan.degradations[0].feature == "facet"

    def test_unbound_filter_selection_is_ignored_and_named(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=UNBOUND),)),
            bindings=_bindings(),
            facet_selections={UNBOUND: ["v"]},
        )
        assert not any(
            "contentDate" in json.dumps(f) for f in built.body["query"]["bool"]["filter"]
        )
        assert any(d.field_id == UNBOUND for d in built.plan.degradations)

    def test_selection_on_a_field_the_profile_withheld_is_ignored(self):
        """A caller cannot filter on a field the profile did not expose."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),  # no facets at all
            bindings=_bindings(),
            facet_selections={TAGS: ["a"]},
        )
        assert "tags.keyword" not in json.dumps(built.body["query"]["bool"]["filter"])

    def test_no_usable_keyword_field_yields_match_none_not_match_all(self):
        """Answering a specific query with everything is worse than nothing."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(keyword_fields=(KeywordFieldBinding(field_id=UNBOUND),)),
            bindings=_bindings(),
        )
        assert built.body["query"]["bool"]["must"] == [{"match_none": {}}]
        assert any(d.reason == "noUsableKeywordField" for d in built.plan.degradations)


class TestBug1cBareKeywordFacet:
    def test_bare_keyword_field_facets_on_itself(self):
        """`status` has no `.keyword`; the old convention would have invented one."""
        plan = _plan()
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=STATUS),)), _bindings(), plan
        )
        assert aggs[STATUS]["terms"] == {"field": "status", "size": 50}
        assert plan.degradations == []

    def test_text_field_facets_on_its_keyword_subfield(self):
        plan = _plan()
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=TAGS),)), _bindings(), plan
        )
        assert aggs[TAGS]["terms"]["field"] == "tags.keyword"

    def test_filter_and_facet_may_target_different_physical_fields(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_selections={TAGS: ["news"]},
        )
        assert {
            "term": {"tags.keyword": {"value": "news", "case_insensitive": True}}
        } in built.body["query"]["bool"]["filter"]


class TestBug1dSortIsIndependentOfFacets:
    def test_sortable_not_facetable_field_sorts_correctly(self):
        """`bitrate` is sortable-only and numeric; the old path made it a no-op."""
        plan = _plan()
        sort = build_sort(
            BITRATE,
            "desc",
            profile=_profile(sorts=(SortBinding(field_id=BITRATE),)),
            bindings=_bindings(),
            plan=plan,
            has_query=False,
        )
        assert sort[0] == {
            "metadata.bitrate": {
                "order": "desc",
                # Nulls last in BOTH directions — an absent bitrate is not the smallest
                # bitrate, and a sentinel would invert with the direction.
                "missing": "_last",
                "unmapped_type": "double",
            }
        }
        assert plan.degradations == []

    def test_unmapped_type_comes_from_the_physical_mapping(self):
        plan = _plan()
        sort = build_sort(
            TITLE,
            "asc",
            profile=_profile(sorts=(SortBinding(field_id=TITLE),)),
            bindings=_bindings(),
            plan=plan,
            has_query=False,
        )
        assert sort[0]["title.keyword"]["unmapped_type"] == "keyword"

    def test_sort_not_exposed_by_profile_falls_back_and_says_so(self):
        plan = _plan()
        build_sort(
            BITRATE, "desc", profile=_profile(), bindings=_bindings(), plan=plan, has_query=False
        )
        assert any(d.reason == "sortNotExposedByProfile" for d in plan.degradations)

    def test_unbound_sort_is_named_not_silently_ignored(self):
        plan = _plan()
        build_sort(
            UNBOUND,
            "desc",
            profile=_profile(sorts=(SortBinding(field_id=UNBOUND),)),
            bindings=_bindings(),
            plan=plan,
            has_query=False,
        )
        assert any(d.field_id == UNBOUND and d.user_visible for d in plan.degradations)

    def test_every_sort_carries_a_stable_tiebreak(self):
        for key in ("relevance", "updatedAt", "createdAt"):
            sort = build_sort(
                key, "desc", profile=_profile(), bindings=_bindings(), plan=_plan(), has_query=True
            )
            assert "doc_id" in sort[-1]

    def test_the_tiebreak_is_not_asset_id(self):
        """`asset_id` is NOT unique across the documents one search returns: an
        asset and every one of its segments carry the same one. The per-kind
        projection split did not retire this — a blended search reads `asset`
        and `segment` together and fuses the rows, so the duplicates meet in
        the result set rather than in an index. Ties among them broke arbitrarily, so
        a `search_after` cursor could resume at a different point than it stopped —
        pages repeating or skipping rows, with nothing in the response to show it.
        Pinned as its own test because reverting to `asset_id` would keep
        every other sort assertion green."""
        sort = build_sort(
            "relevance",
            "desc",
            profile=_profile(),
            bindings=_bindings(),
            plan=_plan(),
            has_query=True,
        )
        assert "asset_id" not in sort[-1]


class TestKeywordCompilation:
    def test_boosts_are_applied_to_bound_physical_fields(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("alice"), profile=_profile(), bindings=_bindings()
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["title^3.0"]

    def test_phrase_terms_use_phrase_matching(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse('"live concert"'),
            profile=_profile(),
            bindings=_bindings(),
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["multi_match"]["type"] == "phrase"

    def test_comma_alternatives_become_a_should_across_groups(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("a, b"),
            profile=_profile(),
            bindings=_bindings(),
        )
        outer = built.body["query"]["bool"]["must"][0]["bool"]
        assert outer["minimum_should_match"] == 1
        assert len(outer["should"]) == 2

    def test_negated_term_becomes_must_not(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("-cat", allow_negation=True),
            profile=_profile(),
            bindings=_bindings(),
        )
        inner = built.body["query"]["bool"]["must"][0]["bool"]
        assert "must_not" in inner

    def test_empty_query_is_match_all(self):
        built = build_query(
            tenant_id="t-1", parsed=parse(""), profile=_profile(), bindings=_bindings()
        )
        assert built.body["query"]["bool"]["must"] == [{"match_all": {}}]

    def test_user_text_never_reaches_query_string(self):
        """The whole reason the grammar exists."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse('*:* OR a~ AND "b"', allow_negation=True),
            profile=_profile(),
            bindings=_bindings(),
        )
        body = json.dumps(built.body)
        assert "query_string" not in body
        assert "simple_query_string" not in body


class TestFilterSemantics:
    def test_multiple_values_in_one_field_are_or(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_selections={TAGS: ["a", "b"]},
        )
        assert {
            "bool": {
                "should": [
                    {"term": {"tags.keyword": {"value": "a", "case_insensitive": True}}},
                    {"term": {"tags.keyword": {"value": "b", "case_insensitive": True}}},
                ],
                "minimum_should_match": 1,
            }
        } in built.body["query"]["bool"]["filter"]

    def test_different_fields_are_and(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS), FacetBinding(field_id=STATUS))),
            bindings=_bindings(),
            facet_selections={TAGS: ["a"], STATUS: ["active"]},
        )
        filters = built.body["query"]["bool"]["filter"]
        assert {"term": {"tags.keyword": {"value": "a", "case_insensitive": True}}} in filters
        assert {"term": {"status": {"value": "active", "case_insensitive": True}}} in filters

    def test_range_facets_compile_to_range_clauses(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=STATUS, control="range"),)),
            bindings=_bindings(),
            facet_ranges={STATUS: {"gte": "1", "lte": "9"}},
        )
        assert {"range": {"status": {"gte": "1", "lte": "9"}}} in built.body["query"]["bool"][
            "filter"
        ]

    def test_user_filters_are_editable_and_removable(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_selections={TAGS: ["a"]},
        )
        chip = next(f for f in built.plan.applied_filters if f.field_id == TAGS)
        assert chip.editable and chip.removable
        assert chip.source is FilterSource.USER

    def test_a_json_boolean_selection_compiles_and_reads_as_true(self):
        """An API caller filtering a boolean field sends `true`, not `"true"`.

        The `terms` clause takes either, but the chip's display join raised TypeError on a
        non-string value, so a well-formed boolean filter was a 500.
        """
        flag = "fld-music-identified"
        physical = "metadata.audio.music-identification.musicIdentified"
        base = _bindings()
        bindings = BindingProjection(
            projection=base.projection,
            revision=base.revision,
            manifest_hash=base.manifest_hash,
            bindings={
                **base.bindings,
                flag: FieldBinding(
                    field_id=flag,
                    projection=base.projection,
                    projection_revision=1,
                    mapping_type="boolean",
                    operation_fields={Operation.FILTER: physical, Operation.FACET: physical},
                ),
            },
        )
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=flag),)),
            bindings=bindings,
            facet_selections={flag: [True]},
        )
        assert {"terms": {physical: [True]}} in built.body["query"]["bool"]["filter"]
        chip = next(f for f in built.plan.applied_filters if f.field_id == flag)
        assert chip.display_value == "true"


class TestRankingRules:
    def test_typed_boost_compiles_to_a_term_boost(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(
                ranking_rules=(
                    RankingRule(
                        rule_id="r1", field_id=STATUS, operator="equals", value="active", boost=1.25
                    ),
                )
            ),
            bindings=_bindings(),
        )
        assert {"term": {"status": {"value": "active", "boost": 1.25}}} in built.body["query"][
            "bool"
        ]["should"]

    def test_no_scripts_or_raw_dsl_anywhere(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(
                ranking_rules=(
                    RankingRule(rule_id="r1", field_id=STATUS, operator="equals", value="a"),
                )
            ),
            bindings=_bindings(),
        )
        body = json.dumps(built.body)
        assert "script" not in body
        assert "script_score" not in body


class TestPlanCompleteness:
    def test_plan_records_the_projection_revision(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        assert built.plan.projection == "asset"
        assert built.plan.projection_revision == 1

    def test_truncation_names_the_dropped_text(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("a b c", max_terms=1),
            profile=_profile(),
            bindings=_bindings(),
        )
        detail = " ".join(d.detail for d in built.plan.degradations)
        assert "b" in detail and "c" in detail

    def test_dropped_or_groups_are_named(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("a, b, c", max_or_groups=1),
            profile=_profile(),
            bindings=_bindings(),
        )
        assert any(d.reason == "maxOrGroupsExceeded" for d in built.plan.degradations)

    def test_plan_serializes_for_the_api(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("alice"), profile=_profile(), bindings=_bindings()
        )
        payload = built.plan.as_dict()
        assert payload["profile"]["profileId"] == "sp-1"
        assert payload["keywordPlan"]["parsedQuery"]["display"] == "alice"
        assert payload["appliedFilters"]
        assert "projection" in payload

    def test_totals_are_tracked_exactly(self):
        """`total` must be trustworthy, and is computed post-filter."""
        built = build_query(
            tenant_id="t-1", parsed=parse(""), profile=_profile(), bindings=_bindings()
        )
        assert built.body["track_total_hits"] is True


class TestPagination:
    def test_search_after_is_passed_through(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),
            bindings=_bindings(),
            search_after=["2026-01-01", "a-1"],
        )
        assert built.body["search_after"] == ["2026-01-01", "a-1"]

    def test_page_size_is_honoured(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),
            bindings=_bindings(),
            page_size=7,
        )
        assert built.body["size"] == 7


class TestWithheldFieldIsReportedNotJustIgnored:
    """A withheld filter must appear in the plan, not vanish.

    Found live: `POST /search/query` with a range of `gte: 1_000_000_000` on a bound
    duration field returned ALL SIX documents and reported `dropped: []`. Ignoring
    the clause is the correct SEMANTIC — a caller cannot filter on a field the
    profile withheld — but reporting nothing makes the response indistinguishable
    from "the filter ran and everything matched". That is precisely the silent
    "facet over nothing" outcome the route docstring claims is unreachable, and it
    is what the plan's `dropped` list exists to prevent.

    Contrast with the already-covered case one level down: an exposed-but-unbound
    field DOES record `projectionBindingMissing`. Only the withheld case was silent.
    """

    def test_a_withheld_selection_records_a_degradation(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),  # exposes no facets
            bindings=_bindings(),
            facet_selections={TAGS: ["a"]},
        )
        assert "tags.keyword" not in json.dumps(built.body["query"]["bool"]["filter"])
        withheld = [d for d in built.plan.degradations if d.field_id == TAGS]
        assert withheld, "a silently ignored selection must still be reported"
        assert withheld[0].reason == "fieldNotExposedByProfile"
        assert withheld[0].feature == "filter"
        assert withheld[0].user_visible is True

    def test_a_withheld_range_records_a_degradation(self):
        """The range branch had the same bare `continue` as the terms branch."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),
            bindings=_bindings(),
            facet_ranges={BITRATE: {"gte": 1_000_000_000}},
        )
        # The PHYSICAL name, not the logical one: BITRATE binds to `metadata.bitrate`
        # in `_bindings()`, so asserting on "bit_rate" could never fail — the string
        # appears in neither outcome, and the test passed even if the withheld range
        # compiled straight into the filter.
        assert "metadata.bitrate" not in json.dumps(built.body["query"]["bool"]["filter"])
        withheld = [d for d in built.plan.degradations if d.field_id == BITRATE]
        assert withheld, "an ignored range must be reported, not silently dropped"
        assert withheld[0].reason == "fieldNotExposedByProfile"

    def test_an_exposed_and_bound_selection_still_applies_and_is_not_degraded(self):
        """The guard must not fire on the happy path."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=STATUS),)),
            bindings=_bindings(),
            facet_selections={STATUS: ["active"]},
        )
        assert "status" in json.dumps(built.body["query"]["bool"]["filter"])
        assert not [
            d
            for d in built.plan.degradations
            if d.field_id == STATUS and d.reason == "fieldNotExposedByProfile"
        ]

    def test_withheld_is_reported_distinctly_from_exposed_but_unbound(self):
        """The two causes need different reasons: an administrator fixes a withheld
        field by editing the profile, and an unbound one by activating a revision.
        A single reason would send them to the wrong place."""
        exposed_unbound = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            # BITRATE is sort-only in the projection: exposed here, but not bound
            # for filtering.
            profile=_profile(facets=(FacetBinding(field_id=BITRATE),)),
            bindings=_bindings(),
            facet_ranges={BITRATE: {"gte": 100}},
        )
        reasons = {d.reason for d in exposed_unbound.plan.degradations if d.field_id == BITRATE}
        assert reasons == {"projectionBindingMissing"}

    def test_an_empty_selection_on_a_withheld_field_is_not_reported(self):
        """`{field: []}` expresses no constraint, so dropping it removes nothing —
        reporting it would train users to ignore the degradation list."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(),
            bindings=_bindings(),
            facet_selections={TAGS: []},
        )
        assert not [d for d in built.plan.degradations if d.field_id == TAGS]


class TestProfileTargetsBecomeAKindFilter:
    """``targets`` used to be a declaration with no reader.

    In two separate indexes it did not need one: a profile over `asset` could
    only ever return assets. In ONE index it is the only thing standing between a
    profile declaring `["assets"]` and a result page full of transcript moments —
    and it will matter again unprompted, because the moment `entity` documents land
    in the shared projection every unfiltered profile starts returning those too.
    """

    def test_the_kind_filter_is_always_emitted(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets",)),
            bindings=_bindings(),
        )
        assert {"terms": {"document_kind": ["asset"]}} in built.body["query"]["bool"]["filter"]

    def test_segments_resolve_to_the_one_segment_kind(self):
        """A lane emits ONE grain, declared by its granularity policy. There is no
        observation-vs-window distinction left in the data for a target to admit."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("segments",)),
            bindings=_bindings(),
        )
        assert {"terms": {"document_kind": ["segment"]}} in built.body["query"]["bool"]["filter"]

    def test_a_blended_profile_admits_every_declared_kind(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets", "segments", "entities")),
            bindings=_bindings(),
        )
        kinds = next(
            f["terms"]["document_kind"]
            for f in built.body["query"]["bool"]["filter"]
            if "terms" in f and "document_kind" in f["terms"]
        )
        assert kinds == ["asset", "segment", "entity"]

    def test_the_kind_order_is_stable(self):
        """An unstable clause makes two identical requests look like different
        queries in a plan diff, and defeats any request-body caching."""
        first = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("segments", "assets")),
            bindings=_bindings(),
        )
        second = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets", "segments")),
            bindings=_bindings(),
        )
        assert json.dumps(first.body) == json.dumps(second.body)

    def test_the_kind_filter_is_reported_as_a_system_filter(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets",)),
            bindings=_bindings(),
        )
        applied = next(f for f in built.plan.applied_filters if f.field_id == "document_kind")
        assert applied.source is FilterSource.SYSTEM
        assert applied.editable is False
        assert applied.removable is False

    def test_an_unknown_target_is_ignored_and_reported(self):
        """`collections` is a real future target whose namespace scope is dormant-deny
        and which nothing writes. Silently admitting it would be an empty promise;
        silently dropping it would hide a typo."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets", "collections")),
            bindings=_bindings(),
        )
        assert {"terms": {"document_kind": ["asset"]}} in built.body["query"]["bool"]["filter"]
        reasons = {d.reason for d in built.plan.degradations}
        assert "unknownProfileTarget" in reasons

    def test_a_profile_targeting_nothing_matches_nothing(self):
        """Fail CLOSED. With no recognised target the profile has declared no
        universe, and defaulting to "everything" would turn a misconfigured profile
        into a cross-kind data leak rather than an empty result page."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("nonsense",)),
            bindings=_bindings(),
        )
        assert {"match_none": {}} in built.body["query"]["bool"]["filter"]
        reasons = {d.reason for d in built.plan.degradations}
        assert "noTargetableDocumentKind" in reasons


# ---------------------------------------------------------------------------
# BM25F, the phrase spine, and counts that are not inflated
# ---------------------------------------------------------------------------


def _spine_bindings() -> BindingProjection:
    """The `asset` shape: the asset fields PLUS the `copy_to` spine.

    The real projection binds the spine, so the phrase path in production is the
    `match_phrase` one. `_bindings()` deliberately omits it, which is what keeps the
    degraded fallback covered too.
    """
    base = _bindings()
    return BindingProjection(
        projection="asset",
        revision=1,
        manifest_hash="h2",
        bindings={
            **base.bindings,
            SPINE_FIELD_ID: FieldBinding(
                field_id=SPINE_FIELD_ID,
                projection="asset",
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.KEYWORD: "search_text"},
            ),
        },
    )


class TestTermsCompileToOneCombinedFieldsClause:
    """`combined_fields` is BM25F: ONE IDF pooled across the listed fields.

    A `multi_match` scores each field against its OWN `df` and `avgdl` and then takes
    the best — so a term rare in titles and common in transcripts got two different
    IDFs, and the winning field decided the magnitude. That is the per-field
    incomparability the single index was supposed to end, one level down from the
    per-index one.
    """

    def test_terms_use_combined_fields_not_multi_match(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("alice bob"), profile=_profile(), bindings=_bindings()
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert "combined_fields" in clause
        assert "multi_match" not in json.dumps(clause)

    def test_all_words_in_a_group_share_ONE_clause(self):
        """One clause per group, not one per term. Splitting them sums per-clause
        scores, which reintroduces exactly the per-field statistics the single clause
        pools — and it multiplies the clause count by the term count, against the
        `max_clause_count` ceiling."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice bob carol"),
            profile=_profile(),
            bindings=_bindings(),
        )
        must = built.body["query"]["bool"]["must"][0]["bool"]["must"]
        assert len(must) == 1
        assert must[0]["combined_fields"]["query"] == "alice bob carol"

    def test_the_group_operator_is_carried_onto_the_clause(self):
        """Folding the words into one clause must not lose the AND/OR the grammar
        parsed — that would silently change which documents match."""
        built = build_query(
            tenant_id="t-1", parsed=parse("alice bob"), profile=_profile(), bindings=_bindings()
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["operator"] == "and"

    def test_a_negated_term_stays_its_own_clause_in_must_not(self):
        """Exclusion is per term, so a negation cannot join the folded clause."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("concert -rehearsal", allow_negation=True),
            profile=_profile(),
            bindings=_bindings(),
        )
        inner = built.body["query"]["bool"]["must"][0]["bool"]
        assert inner["must"][0]["combined_fields"]["query"] == "concert"
        assert inner["must_not"][0]["combined_fields"]["query"] == "rehearsal"

    def test_fuzziness_is_gone(self):
        """`combined_fields` has no fuzziness parameter, so the old `multi_match`
        behaviour cannot be carried over. Pinned because reintroducing it would be a
        400 from the cluster on every query, not a quiet regression."""
        built = build_query(
            tenant_id="t-1", parsed=parse("alice"), profile=_profile(), bindings=_bindings()
        )
        assert "fuzziness" not in json.dumps(built.body)


class TestPhrasesGoThroughTheSpine:
    """`combined_fields` cannot do phrases at all — the cluster rejects
    `type: phrase` with a 400. The `copy_to` spine is the answer: one real field
    with one statistics set, so a phrase scores comparably across kinds too.
    """

    def test_a_phrase_matches_the_spine_when_it_is_bound(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse('"live concert"'),
            profile=_profile(),
            bindings=_spine_bindings(),
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause == {"match_phrase": {"search_text": "live concert"}}

    def test_the_spine_is_resolved_through_the_binding_not_hardcoded(self):
        """The physical name comes from the projection (plan F.0). A hardcoded
        `search_text` would keep working right up until the projection renamed it,
        and then answer every phrase with silence."""
        renamed = BindingProjection(
            projection="asset",
            revision=2,
            manifest_hash="h3",
            bindings={
                **_bindings().bindings,
                SPINE_FIELD_ID: FieldBinding(
                    field_id=SPINE_FIELD_ID,
                    projection="asset",
                    projection_revision=2,
                    mapping_type="text",
                    operation_fields={Operation.KEYWORD: "all_text"},
                ),
            },
        )
        built = build_query(
            tenant_id="t-1", parsed=parse('"a b"'), profile=_profile(), bindings=renamed
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause == {"match_phrase": {"all_text": "a b"}}

    def test_an_unbound_spine_degrades_but_keeps_the_predicate(self):
        """Adjacency and order are the user's whole intent, so the fallback keeps them
        via a per-field phrase and reports the lost comparability. DROPPING the phrase
        would silently widen the query to a term match."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse('"live concert"'),
            profile=_profile(),
            bindings=_bindings(),  # no spine
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["multi_match"]["type"] == "phrase"
        assert any(
            d.field_id == SPINE_FIELD_ID and d.feature == "phrase" for d in built.plan.degradations
        )

    def test_terms_never_silently_fall_back_to_the_spine(self):
        """The spine is bound and searchable, but a profile that exposes no usable
        keyword field still gets `match_none`: searching a field the profile withheld
        is the ad-hoc behaviour the binding model removes."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(keyword_fields=(KeywordFieldBinding(field_id=UNBOUND),)),
            bindings=_spine_bindings(),
        )
        assert built.body["query"]["bool"]["must"] == [{"match_none": {}}]
        assert "search_text" not in json.dumps(built.body)

    def test_the_spine_is_dropped_when_weighted_beside_its_own_sources(self):
        """Listing the spine next to `title` in one `combined_fields` clause counts
        every title term TWICE — once in `title`, once in the copy. The spine loses,
        because the explicitly weighted source field is what the author asked for."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(
                keyword_fields=(
                    KeywordFieldBinding(field_id=TITLE, boost=3.0),
                    KeywordFieldBinding(field_id=SPINE_FIELD_ID, boost=1.0),
                )
            ),
            bindings=_spine_bindings(),
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["title^3.0"]
        assert any(d.reason == "spineWeightedAlongsideItsSources" for d in built.plan.degradations)

    def test_a_profile_binding_only_the_spine_is_left_alone(self):
        """The unweighted form of the same model, and legitimate: with no source field
        listed there is nothing to double-count."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(keyword_fields=(KeywordFieldBinding(field_id=SPINE_FIELD_ID),)),
            bindings=_spine_bindings(),
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["search_text"]


class TestQueryTimeKeywordGuards:
    """The publish gates (E.2/E.3) cannot reach a profile stored BEFORE them.

    Each guard therefore degrades one field rather than 400ing the whole search: a
    stored profile that the cluster would reject must not make search unusable while
    an administrator fixes it.
    """

    def test_a_non_text_field_is_dropped_and_named(self):
        """`combined_fields` requires every listed field to be analyzed text. A bare
        `keyword` in the list is a 400 from the cluster for EVERY query.

        The field has to be bound FOR KEYWORD to reach this guard at all — a
        facet-only binding never resolves and is reported as a missing binding,
        which is a different defect with a different fix.
        """
        keyword_bound_keyword_field = BindingProjection(
            projection="asset",
            revision=1,
            manifest_hash="h4",
            bindings={
                **_bindings().bindings,
                STATUS: FieldBinding(
                    field_id=STATUS,
                    projection="asset",
                    projection_revision=1,
                    mapping_type="keyword",
                    operation_fields={Operation.KEYWORD: "status", Operation.FACET: "status"},
                ),
            },
        )
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(
                keyword_fields=(
                    KeywordFieldBinding(field_id=TITLE, boost=3.0),
                    KeywordFieldBinding(field_id=STATUS),
                )
            ),
            bindings=keyword_bound_keyword_field,
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["title^3.0"]
        assert any(d.reason == "keywordFieldNotAnalyzed" for d in built.plan.degradations)

    def test_a_text_field_bound_to_its_keyword_subfield_is_dropped_too(self):
        """The same 400, arriving through a binding that looks right.

        A `text` field's `.keyword` leaf is unanalyzed, so judging only the PARENT's
        mapping type lets this shape reach the cluster — and this guard exists precisely
        for profiles the publish gate never saw. The weaker of two checks in the two
        places that check is the same as no check in the one that matters.
        """
        subfield_bound = BindingProjection(
            projection="asset",
            revision=1,
            manifest_hash="h5",
            bindings={
                **_bindings().bindings,
                STATUS: FieldBinding(
                    field_id=STATUS,
                    projection="asset",
                    projection_revision=1,
                    mapping_type="text",
                    operation_fields={Operation.KEYWORD: "status.keyword"},
                ),
            },
        )
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(
                keyword_fields=(
                    KeywordFieldBinding(field_id=TITLE, boost=3.0),
                    KeywordFieldBinding(field_id=STATUS),
                )
            ),
            bindings=subfield_bound,
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["title^3.0"]
        named = [d for d in built.plan.degradations if d.reason == "keywordFieldNotAnalyzed"]
        assert named, "the dropped field must be named, or its absence looks like relevance"
        assert named[0].field_id == STATUS
        assert "status.keyword" in named[0].detail

    def test_a_sub_one_weight_is_clamped_up_not_dropped(self):
        """The cluster rejects a `combined_fields` weight below 1.0 outright ("weight
        must be greater or equal to 1"), whatever the docs say. Clamping keeps the
        field searchable — dropping it would remove a field the author asked for
        because they picked a number the implementation cannot express.

        The clamped field carries no `^` suffix, because 1.0 IS the identity weight:
        `title` and `title^1.0` are the same clause, so the suffix is omitted.
        """
        assert MIN_KEYWORD_WEIGHT == 1.0
        built = build_query(
            tenant_id="t-1",
            parsed=parse("alice"),
            profile=_profile(keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=0.4),)),
            bindings=_bindings(),
        )
        clause = built.body["query"]["bool"]["must"][0]["bool"]["must"][0]
        assert clause["combined_fields"]["fields"] == ["title"]
        assert any(d.reason == "keywordWeightBelowMinimum" for d in built.plan.degradations)


class TestFacetCountsAreDistinctAssets:
    """A raw `doc_count` on the shared index counts an asset AND each of its moments.

    An `asset_type: video` facet reading "1,204" when a tenant has 300 videos is not a
    display bug — it is the count of ROWS, and on a blended index rows are not results.
    """

    def test_every_terms_facet_carries_an_asset_cardinality_sub_agg(self):
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=TAGS), FacetBinding(field_id=STATUS))),
            _bindings(),
            _plan(),
        )
        for field_id in (TAGS, STATUS):
            sub = aggs[field_id]["aggs"][FACET_ASSET_COUNT_AGG]
            assert sub["cardinality"]["field"] == ASSET_ID_FIELD

    def test_the_sub_agg_is_added_uniformly_rather_than_per_field(self):
        """A per-field rule would need to know which fields belong to which kind —
        knowledge the binding does not record, and a guess that goes stale the moment
        a field is bound for both."""
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=TAGS),)), _bindings(), _plan()
        )
        assert list(aggs[TAGS]["aggs"]) == [FACET_ASSET_COUNT_AGG]

    def test_a_range_facet_gets_no_asset_sub_agg(self):
        """`min`/`max` over a field are not counts, so there is nothing to deduplicate
        and a cardinality sub-agg would just cost a pass over the buckets."""
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=STATUS, control="range"),)),
            _bindings(),
            _plan(),
        )
        assert "aggs" not in aggs[STATUS]


class TestPerKindCounts:
    """Per asset AND per segment, never one blended total (the owner's decision #1).

    "47 results" over a mix answers neither "how many videos" nor "how many places to
    look inside them", and it is the number a user would quote back.
    """

    def test_the_count_aggs_are_always_present(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        assert KIND_COUNT_AGG in built.body["aggs"]
        assert ASSET_COUNT_AGG in built.body["aggs"]

    def test_counts_survive_a_profile_with_no_facets_at_all(self):
        """The counts are a platform guarantee, not a consequence of the profile
        exposing facets — otherwise the header count would vanish for the simplest
        profile there is."""
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        assert set(built.body["aggs"]) == {KIND_COUNT_AGG, ASSET_COUNT_AGG}

    def test_the_asset_count_is_distinct_across_the_whole_match_set(self):
        """Not a bucket of the kind terms agg: an asset matched ONLY through one of its
        moments still has to count as a matching asset, and `document_kind: asset`
        would miss exactly those."""
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        assert built.body["aggs"][ASSET_COUNT_AGG]["cardinality"]["field"] == ASSET_ID_FIELD

    def test_count_agg_names_cannot_collide_with_a_facet(self):
        """Facets are keyed by logical field id and every one carries a dot or a dash;
        the count names are bare camelCase. Without that, a facet would silently
        overwrite a count through `dict.update`."""
        aggs = build_aggregations(
            _profile(facets=(FacetBinding(field_id=TAGS), FacetBinding(field_id=STATUS))),
            _bindings(),
            _plan(),
        )
        assert not {KIND_COUNT_AGG, ASSET_COUNT_AGG} & set(aggs)
        for name in (KIND_COUNT_AGG, ASSET_COUNT_AGG):
            assert "." not in name and "-" not in name


class TestNoVersionFilter:
    """Versions live inside one asset (representation versions), so no asset is ever
    superseded and the builder constrains nothing by version."""

    def test_no_version_clause_is_compiled(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse("x"),
            profile=_profile(targets=("assets", "segments")),
            bindings=_bindings(),
        )
        assert "is_latest_version" not in json.dumps(built.body)
        assert not any(f.field_id == "is_latest_version" for f in built.plan.applied_filters)


class TestPresenceFilters:
    """``exists`` / ``missing`` — "find untagged assets" (plan item 12).

    The clause shape matters more than it looks. Every other clause this function returns is a
    `filter`-context entry, so `missing` is wrapped as `{"bool": {"must_not": [...]}}` rather
    than returned as a bare `must_not`: the alternative makes the caller responsible for
    knowing that one entry in the list is not like the others.
    """

    def test_exists_compiles_to_an_exists_clause(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_presence={TAGS: "exists"},
        )
        assert {"exists": {"field": "tags.keyword"}} in built.body["query"]["bool"]["filter"]

    def test_missing_compiles_to_a_negated_exists_in_filter_context(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_presence={TAGS: "missing"},
        )
        assert {"bool": {"must_not": [{"exists": {"field": "tags.keyword"}}]}} in built.body[
            "query"
        ]["bool"]["filter"]

    def test_it_resolves_through_the_same_binding_path_as_a_value_filter(self):
        """FILTER first, FACET as the fallback — the rule the other two loops already use.

        A presence filter that resolved differently would let "has a value" and "has this
        value" disagree about which physical field they mean.
        """
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=STATUS),)),
            bindings=_bindings(),
            facet_presence={STATUS: "exists"},
        )
        assert {"exists": {"field": "status"}} in built.body["query"]["bool"]["filter"]

    def test_a_field_the_profile_does_not_expose_is_dropped_loudly(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=()),
            bindings=_bindings(),
            facet_presence={TAGS: "missing"},
        )
        reasons = [d.reason for d in built.plan.degradations]
        assert "fieldNotExposedByProfile" in reasons
        assert not any("exists" in str(c) for c in built.body["query"]["bool"]["filter"])

    def test_an_unbound_field_is_dropped_loudly_with_the_other_reason(self):
        """Two causes, two fixes: edit the profile, or activate a projection revision."""
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=UNBOUND),)),
            bindings=_bindings(),
            facet_presence={UNBOUND: "exists"},
        )
        assert "projectionBindingMissing" in [d.reason for d in built.plan.degradations]

    def test_an_unsupported_mode_never_compiles_to_no_filter(self):
        """The route 400s first, so this is the domain's own fail-closed path.

        The failure it forbids is the expensive one: a mode the compiler does not understand
        must not silently become an unfiltered search that returns a plausible full page.
        """
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_presence={TAGS: "present"},
        )
        assert "unsupportedPresenceMode" in [d.reason for d in built.plan.degradations]
        assert not any("exists" in str(c) for c in built.body["query"]["bool"]["filter"])

    def test_the_chip_names_the_operator_so_it_is_removable(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_presence={TAGS: "missing"},
        )
        chip = next(f for f in built.plan.applied_filters if f.field_id == TAGS)
        assert chip.operator == "notExists"
        assert chip.editable and chip.removable
        assert chip.source is FilterSource.USER

    def test_presence_ands_with_a_value_filter_on_another_field(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS), FacetBinding(field_id=STATUS))),
            bindings=_bindings(),
            facet_selections={STATUS: ["active"]},
            facet_presence={TAGS: "missing"},
        )
        filters = built.body["query"]["bool"]["filter"]
        assert {"term": {"status": {"value": "active", "case_insensitive": True}}} in filters
        assert {"bool": {"must_not": [{"exists": {"field": "tags.keyword"}}]}} in filters


class TestNarrowingIsSeparableFromSystemClauses:
    """The reader's narrowing rides on `BuiltQuery.narrowing`, apart from system filters.

    This is what lets a vector or provider lane be held to the same facets the lexical
    lane obeys — without re-applying the tenant, lifecycle and KIND clauses it already
    owns. Seen live: `#person:ujiri` narrowed the keyword lane to nothing while the vector
    lanes returned 17 unrelated shows, because only the lexical body carried the filter.
    """

    def test_a_facet_selection_is_in_narrowing_and_in_the_body(self):
        built = build_query(
            tenant_id="t-1",
            parsed=parse(""),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_selections={TAGS: ["a"]},
        )
        assert built.narrowing, "the selection must be recorded as narrowing"
        for clause in built.narrowing:
            assert clause in built.body["query"]["bool"]["filter"]

    def test_system_clauses_are_never_narrowing(self):
        built = build_query(
            tenant_id="t-42",
            parsed=parse("x"),
            profile=_profile(facets=(FacetBinding(field_id=TAGS),)),
            bindings=_bindings(),
            facet_selections={TAGS: ["a"]},
        )
        as_json = json.dumps(built.narrowing)
        # A vector lane re-applying these would double-constrain (harmless) — but the KIND
        # clause would EMPTY a segment lane, which is why none of them may travel.
        assert "tenant_id" not in as_json
        assert "document_kind" not in as_json
        assert "is_latest_version" not in as_json

    def test_no_selection_means_empty_narrowing(self):
        built = build_query(
            tenant_id="t-1", parsed=parse("x"), profile=_profile(), bindings=_bindings()
        )
        assert built.narrowing == []


class TestEntityNarrowingOnTheSegmentProjection:
    """Search plan BE-1, pinned as CURRENT behaviour so its later fix shows up as a change.

    `asset.entities` is bound on the asset projection only. A segment projection that does not
    bind it cannot evaluate an entity selection, and an unevaluable POSITIVE narrowing compiles
    to `match_none` by design — so an entity-constrained search returns no moments. A later change
    denormalises direct entity links onto segment documents; when it lands this test is
    expected to be replaced by one asserting a `terms` clause on the segment projection.
    """

    def test_an_entity_selection_contributes_nothing_on_a_segment_lane(self):
        segment_bindings = BindingProjection(
            projection="segment",
            revision=1,
            manifest_hash="seg",
            bindings={
                TITLE: FieldBinding(
                    field_id=TITLE,
                    projection="segment",
                    projection_revision=1,
                    mapping_type="text",
                    operation_fields={Operation.KEYWORD: "asset_title"},
                ),
            },
        )
        built = build_query(
            tenant_id="t-1",
            parsed=parse("interview"),
            profile=_profile(
                targets=("segments",),
                facets=(FacetBinding(field_id="asset.entities"),),
            ),
            bindings=segment_bindings,
            facet_selections={"asset.entities": ["entity-dana"]},
        )
        assert {"match_none": {}} in built.narrowing
        reasons = {d.reason for d in built.plan.degradations if d.field_id == "asset.entities"}
        assert reasons == {"projectionBindingMissing"}


class TestFacetValuesIgnoreCase:
    """A typed `@format:MP4` must match a corpus that holds `mp4`."""

    def test_string_values_on_a_keyword_field_match_without_case(self):
        from search.domain.query_builder import _values_clause

        assert _values_clause("format", ["MP4"], "keyword") == {
            "term": {"format": {"value": "MP4", "case_insensitive": True}}
        }

    def test_a_text_field_folds_case_too(self):
        from search.domain.query_builder import _values_clause

        clause = _values_clause("tags.keyword", ["News", "Live"], "text")
        assert clause["bool"]["minimum_should_match"] == 1
        assert [t["term"]["tags.keyword"]["value"] for t in clause["bool"]["should"]] == [
            "News",
            "Live",
        ]

    @pytest.mark.parametrize(
        ("values", "mapping_type"),
        [
            ([3, 4], "long"),
            ([True], "boolean"),
            (["2024"], "keyword"),
            (["mp4"], "date"),
            (["mp4"], None),
        ],
    )
    def test_values_without_case_or_fields_without_case_stay_exact(self, values, mapping_type):
        from search.domain.query_builder import _values_clause

        assert _values_clause("f", values, mapping_type) == {"terms": {"f": values}}
