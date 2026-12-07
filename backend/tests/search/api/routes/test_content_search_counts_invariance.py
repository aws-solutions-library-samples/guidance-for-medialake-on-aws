"""Counts describe the CORPUS, never the page.

Every stage after retrieval — moment merging, fusion, the diversity cap, the materialized
bound, and pagination itself — changes which ROWS a caller sees. None of them may change the
counts, because the counts come from the channels' own aggregations computed server-side over
the whole filtered set.

The failure this guards against is quiet and plausible: counts that shrink as a user pages, or
that drop when merging collapses rows, read as a corpus that is changing under them. "12,450
matching assets, 300 page-able" is honest and is how web search behaves; "12,450 on page one
and 41 on page two" is a bug that looks like a feature.

Every assertion here is an EQUALITY BETWEEN TWO RUNS rather than a hardcoded number. A pinned
number proves the stub staged what the stub staged; comparing two runs that differ in exactly
one stage proves the stage did not touch the counts.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    FacetBinding,
    FusionSettings,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
_ROUTE = "routes.content_search"

from tests.search.conftest import stub_channel_fanout  # noqa: E402 — after conftest's sys.path


def _api_event(body: dict):
    return {
        "httpMethod": "POST",
        "path": "/search",
        "resource": "/search",
        "pathParameters": None,
        "queryStringParameters": {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "POST",
            "path": "/search",
            "resourcePath": "/search",
        },
        "stageVariables": None,
    }


def _bindings(projection: str = "segment") -> BindingProjection:
    return BindingProjection(
        projection=projection,
        revision=1,
        manifest_hash="h1",
        bindings={
            TITLE: FieldBinding(
                field_id=TITLE,
                projection=projection,
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.KEYWORD: "title", Operation.SORT: "title.keyword"},
                logical_name="Title",
            ),
            TAGS: FieldBinding(
                field_id=TAGS,
                projection=projection,
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.FACET: "tags.keyword"},
                logical_name="Tags",
            ),
        },
    )


def _profile(**kw) -> SearchProfile:
    """ONE lexical channel, so every count is a fact about the pipeline.

    The fan-out stub answers every channel with the same staged aggregation, so a
    two-channel profile would double each count — a stub artifact that would sit on top of
    exactly the numbers under test here.
    """
    base = {
        "profile_id": "sp-content",
        "tenant_id": "tnt_0000000000000001",
        "name": "Content",
        "status": ProfileStatus.PUBLISHED,
        "revision": 3,
        "targets": ("segments",),
        "channels": (
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),),
            ),
        ),
        "facets": (FacetBinding(field_id=TAGS),),
    }
    base.update(kw)
    return SearchProfile(**base)


#: The corpus-wide aggregation every channel reports, whatever the page shows.
_COUNTS = {
    "byDocumentKind": {"segment": 12_450},
    "assets": 4_120,
    "matchedDocuments": 12_450,
}


def _segment(index: int, *, asset_id: str, start: int, namespace: str = "audio.transcript") -> dict:
    return {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": f"s{index}",
        "namespace": namespace,
        "start_ms": start,
        "end_ms": start + 4000,
        "score": 10.0 - index * 0.1,
        "doc_id": f"tnt_0000000000000001:{asset_id}:{namespace}:1:s{index}",
    }


_staged: list = [None]


def _result(items: list[dict]) -> dict:
    return {
        "items": items,
        "sort_values": [[10.0 - i, f"d{i}"] for i in range(len(items))],
        "next_cursor": None,
        # Deliberately NOT len(items). The whole point is that the counts describe the
        # corpus while `items` is one retrieved window of it.
        "total": _COUNTS["matchedDocuments"],
        "facets": {TAGS: {"control": "multiselect", "buckets": []}},
        "counts": dict(_COUNTS),
    }


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.side_effect = lambda _t, projection: _bindings(projection)
        _staged[0] = _result([])
        stub_channel_fanout(gateway, lambda: _staged[0], store=result_store)
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway, result_store


def _post(body: dict):
    from handler import app

    return app.resolve(_api_event(body), None)


def _counts(body: dict) -> dict:
    return json.loads(_post(body)["body"])["data"]["counts"]


def _page(body: dict) -> dict:
    return json.loads(_post(body)["body"])["data"]


#: Ten overlapping segments of one asset — the maximally destructive input for the merge
#: (ten rows collapse to one) and for the diversity cap (ten rows on one asset).
_OVERLAPPING = [_segment(i, asset_id="a1", start=i * 200) for i in range(10)]

#: Thirty segments, each on its own asset: nothing merges and nothing is capped.
_SPREAD = [_segment(i, asset_id=f"a{i}", start=1_000_000 * (i + 1)) for i in range(30)]


class TestMergingDoesNotMoveTheCounts:
    def test_the_merge_collapses_ten_rows_and_changes_no_count(self, wired):
        """Ten overlapping segments become one row. If the counts followed the rows, this
        query would report a corpus twelve thousand documents smaller than the previous
        one."""
        _staged[0] = _result(list(_OVERLAPPING))
        merged = _page({"q": "x", "pageSize": 20})

        _staged[0] = _result(list(_OVERLAPPING))
        unmerged = _page({"q": "x", "pageSize": 20, "mergeMoments": False})

        assert len(merged["items"]) < len(unmerged["items"])
        assert merged["counts"] == unmerged["counts"]

    def test_the_merge_report_and_the_counts_disagree_on_purpose(self, wired):
        """`merge.contributors` counts documents in the RETRIEVED WINDOW; `matchedDocuments`
        counts the corpus. Making them agree would mean one of them was lying."""
        _staged[0] = _result(list(_OVERLAPPING))
        data = _page({"q": "x", "pageSize": 20})

        assert data["merge"]["contributors"] == 10
        assert data["counts"]["matchedDocuments"] == 12_450


class TestTheDiversityCapDoesNotMoveTheCounts:
    def test_capping_seven_rows_changes_no_count(self, wired):
        store, _gateway, _rs = wired
        _staged[0] = _result(list(_OVERLAPPING))
        capped = _page({"q": "x", "pageSize": 20, "mergeMoments": False})

        store.list_profiles.return_value = [_profile(max_rows_per_asset=50)]
        _staged[0] = _result(list(_OVERLAPPING))
        uncapped = _page({"q": "x", "pageSize": 20, "mergeMoments": False})

        assert capped["searchPlan"]["diversity"]["rowsSuppressed"] > 0
        assert len(capped["items"]) < len(uncapped["items"])
        assert capped["counts"] == uncapped["counts"]


class TestTheFusionDepthBoundDoesNotMoveTheCounts:
    def test_a_bound_that_truncates_the_ordering_leaves_the_counts_alone(self, wired):
        """The honest pair. `resultsBoundedByFusionDepth` says the ORDERING stopped; the
        counts still report the true total, which is what makes "12,450 matches, 3
        page-able" a complete answer rather than a contradiction."""
        store, _gateway, _rs = wired
        store.list_profiles.return_value = [_profile(fusion=FusionSettings(depth=3))]
        _staged[0] = _result(list(_SPREAD))
        bounded = _page({"q": "x", "pageSize": 10})

        store.list_profiles.return_value = [_profile()]
        _staged[0] = _result(list(_SPREAD))
        unbounded = _page({"q": "x", "pageSize": 10})

        assert len(bounded["items"]) == 3
        assert "resultsBoundedByFusionDepth" in json.dumps(bounded["searchPlan"])
        assert bounded["counts"] == unbounded["counts"]

    def test_the_counts_exceed_what_is_pageable_and_that_is_the_point(self, wired):
        store, _gateway, _rs = wired
        store.list_profiles.return_value = [_profile(fusion=FusionSettings(depth=3))]
        _staged[0] = _result(list(_SPREAD))

        data = _page({"q": "x", "pageSize": 10})

        assert data["counts"]["matchedDocuments"] > len(data["items"])


class TestTheCountsAreIdenticalOnEveryPage:
    def test_paging_through_a_materialized_ordering_never_changes_a_count(self, wired):
        """Walked rather than spot-checked. Counts that shrink as a user pages read as a
        corpus changing under them, and no single page shows it."""

        _store, _gateway, result_store = wired
        _staged[0] = _result(list(_SPREAD))
        first = _page({"q": "x", "pageSize": 5})
        result_store.load.return_value = result_store.save.call_args.args[0]

        seen = [first["counts"]]
        cursor = first["pagination"]["nextCursor"]
        while cursor and len(seen) < 10:
            page = _page({"q": "x", "pageSize": 5, "cursor": cursor})
            seen.append(page["counts"])
            cursor = page["pagination"]["nextCursor"]

        assert len(seen) > 1, "the walk must cross at least one page boundary"
        assert all(counts == seen[0] for counts in seen)

    def test_a_cached_page_reports_the_counts_the_ordering_was_built_with(self, wired):
        """They are stored WITH the ordering rather than recomputed. A later page must
        describe the same result set it is showing rows from, not whatever a fresh
        aggregation would say now."""
        from shared_utilities import encode_cursor

        _store, _gateway, result_store = wired
        _staged[0] = _result(list(_SPREAD))
        first = _page({"q": "x", "pageSize": 5})
        result_store.load.return_value = result_store.save.call_args.args[0]

        # The corpus moves underneath — as a reindex would — and the cached page must not.
        _staged[0] = _result(list(_SPREAD))
        _staged[0]["counts"] = {"byDocumentKind": {"segment": 1}, "matchedDocuments": 1}

        second = _page({"q": "x", "pageSize": 5, "cursor": encode_cursor({"offset": 5})})

        assert second["counts"] == first["counts"]


class TestTheCountsDoNotDependOnThePageSize:
    @pytest.mark.parametrize("page_size", [1, 5, 20])
    def test_the_same_query_reports_the_same_counts_at_any_page_size(self, wired, page_size):
        _staged[0] = _result(list(_SPREAD))
        assert _counts({"q": "x", "pageSize": page_size}) == {
            "byDocumentKind": {"segment": 12_450},
            "assetsByChannel": {"segments": 4_120},
            "segments": 12_450,
            "matchedDocuments": 12_450,
        }


class TestBothPaginationRegimesReportTheSameCounts:
    def test_a_field_sort_and_a_relevance_sort_agree(self, wired):
        """The regimes share nothing downstream of retrieval — one fuses and materializes,
        the other merge-sorts lanes and caches nothing — so agreeing here is evidence the
        counts come from the aggregations rather than from either pipeline."""
        _staged[0] = _result(list(_SPREAD))
        by_relevance = _counts({"q": "x", "pageSize": 5})

        _staged[0] = _result(list(_SPREAD))
        by_field = _counts({"q": "x", "pageSize": 5, "sort": TITLE})

        assert by_field == by_relevance

    def test_the_plan_names_which_regime_produced_the_page(self, wired):
        """Without it a client cannot tell a bounded, cached ordering from an unbounded
        uncached one, and the two have different guarantees."""
        _staged[0] = _result(list(_SPREAD))
        assert _page({"q": "x"})["searchPlan"]["pagination"]["regime"] == "materialized"

        _staged[0] = _result(list(_SPREAD))
        assert _page({"q": "x", "sort": TITLE})["searchPlan"]["pagination"]["regime"] == "composite"


class TestThePlanReportsTheFusionSettingsThatRan:
    def test_the_settings_travel_with_the_result(self, wired):
        """A hybrid ordering is otherwise unfalsifiable: two profiles with different `rrf_k`
        return differently-ordered rows that are equally plausible, and nothing in the
        response says which numbers were in force."""
        _staged[0] = _result(list(_SPREAD))
        fusion = _page({"q": "x"})["searchPlan"]["fusion"]

        assert fusion["strategy"] == "rrf"
        assert fusion["rrfK"] == 60
        assert fusion["depth"] == 300
        assert fusion["rowsFused"] == 30

    def test_the_reported_settings_are_the_profiles_own(self, wired):
        store, _gateway, _rs = wired
        store.list_profiles.return_value = [_profile(fusion=FusionSettings(rrf_k=7, depth=11))]
        _staged[0] = _result(list(_SPREAD))

        fusion = _page({"q": "x"})["searchPlan"]["fusion"]

        assert (fusion["rrfK"], fusion["depth"]) == (7, 11)

    def test_rows_fused_accounts_for_what_diversity_removed(self, wired):
        """`rowsFused` is counted BEFORE the cap, so the two numbers together explain the
        ordering's length instead of leaving it to be inferred."""
        _staged[0] = _result(list(_OVERLAPPING))
        plan = _page({"q": "x", "pageSize": 20, "mergeMoments": False})["searchPlan"]

        assert plan["fusion"]["rowsFused"] - plan["diversity"]["rowsSuppressed"] == 3

    def test_a_field_sort_says_fusion_did_not_run(self, wired):
        """Reporting the settings would suggest they governed the page; reporting nothing
        would leave a reader unable to tell "not fused in this regime" from "the plan forgot
        to say"."""
        _staged[0] = _result(list(_SPREAD))
        fusion = _page({"q": "x", "sort": TITLE})["searchPlan"]["fusion"]

        assert fusion["applied"] is False
        assert fusion["reason"] == "fieldSortIsNotFused"


class TestAFacetBoundInTwoProjectionsMerges:
    """Found by review. `setdefault` kept whichever channel answered first.

    A profile-level facet resolves in ANY projection that binds it, and the shared
    `content.*` spine is bound in all three — so both lanes aggregate the same `fieldId`.
    Keeping the first meant reporting one lane's buckets as the facet's, which is the "page
    reported as the corpus" failure one level down from the counts.
    """

    def _merge(self, left, right):
        from routes.content_search import _merge_facet

        return _merge_facet(left, right)

    def _bucket(self, value, *, count, documents):
        return {"value": value, "count": count, "documentCount": documents}

    def test_document_counts_sum_because_documents_are_disjoint(self):
        """Each projection holds exactly one kind, so no document is in two lanes."""
        merged = self._merge(
            {"control": "multiselect", "buckets": [self._bucket("news", count=4, documents=10)]},
            {"control": "multiselect", "buckets": [self._bucket("news", count=3, documents=40)]},
        )
        assert merged["buckets"][0]["documentCount"] == 50

    def test_the_distinct_asset_count_is_the_maximum_not_the_sum(self):
        """An asset matching in both lanes would be counted twice by a sum. The maximum is a
        true lower bound on the union — `|A ∪ B| >= max(|A|, |B|)` — so it never overstates."""
        merged = self._merge(
            {"control": "multiselect", "buckets": [self._bucket("news", count=4, documents=10)]},
            {"control": "multiselect", "buckets": [self._bucket("news", count=3, documents=40)]},
        )
        assert merged["buckets"][0]["count"] == 4

    def test_a_bucket_that_spanned_lanes_says_its_asset_count_is_a_lower_bound(self):
        """A silently understated bucket count is a filter chip a user stops trusting the
        moment they click it and see more rows than the chip promised."""
        merged = self._merge(
            {"control": "multiselect", "buckets": [self._bucket("news", count=4, documents=10)]},
            {"control": "multiselect", "buckets": [self._bucket("news", count=3, documents=40)]},
        )
        assert merged["buckets"][0]["assetCountIsLowerBound"] is True

    def test_a_bucket_from_one_lane_only_carries_no_caveat(self):
        """Flagging every bucket would make the caveat noise and hide the ones it applies
        to — that value's count IS exact."""
        merged = self._merge(
            {"control": "multiselect", "buckets": [self._bucket("news", count=4, documents=10)]},
            {"control": "multiselect", "buckets": [self._bucket("sport", count=3, documents=40)]},
        )
        by_value = {b["value"]: b for b in merged["buckets"]}
        assert set(by_value) == {"news", "sport"}
        assert "assetCountIsLowerBound" not in by_value["news"]

    def test_no_bucket_is_dropped(self):
        """The defect itself: one lane's whole bucket list used to vanish."""
        merged = self._merge(
            {
                "control": "multiselect",
                "buckets": [self._bucket("a", count=1, documents=1)],
            },
            {
                "control": "multiselect",
                "buckets": [
                    self._bucket("b", count=2, documents=2),
                    self._bucket("c", count=3, documents=3),
                ],
            },
        )
        assert {b["value"] for b in merged["buckets"]} == {"a", "b", "c"}

    def test_buckets_come_back_in_a_stable_order(self):
        """Two channels must merge to one order, not to whichever arrived first, or the facet
        list reshuffles between identical requests."""
        left = {"control": "multiselect", "buckets": [self._bucket("a", count=1, documents=1)]}
        right = {"control": "multiselect", "buckets": [self._bucket("b", count=9, documents=1)]}
        assert [b["value"] for b in self._merge(left, right)["buckets"]] == ["b", "a"]
        assert [b["value"] for b in self._merge(right, left)["buckets"]] == ["b", "a"]

    def test_a_range_facet_takes_the_union_of_its_bounds(self):
        """Exact, not a bound: the union of two ranges IS min-of-mins to max-of-maxes."""
        merged = self._merge(
            {"control": "range", "min": 10, "max": 40},
            {"control": "range", "min": 5, "max": 25},
        )
        assert (merged["min"], merged["max"]) == (5, 40)

    def test_a_range_bound_missing_on_one_side_takes_the_other(self):
        """A lane with no matching documents reports no bounds, which must not erase the
        bounds the other lane found."""
        merged = self._merge(
            {"control": "range", "min": None, "max": None},
            {"control": "range", "min": 5, "max": 25},
        )
        assert (merged["min"], merged["max"]) == (5, 25)
