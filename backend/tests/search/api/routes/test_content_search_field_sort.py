"""The field-sort regime at the route — composite cursor, no cache, no bound.

Under `sort: relevance` the order is FUSED, so nothing can resume it and the ordering is
materialized. Under a field sort the value means the same thing in every
projection, so each channel sorts natively and the route merges already-sorted lanes. This
file asserts the seam: which regime ran, what it refused, and what it declined to do.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
    SortBinding,
)

TITLE = "fld-system-asset-title"
#: Bound for sorting in the SEGMENT projection only — the asymmetry the regime turns on.
START_MS = "fld-system-segment-start"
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


def _title(projection: str) -> FieldBinding:
    return FieldBinding(
        field_id=TITLE,
        projection=projection,
        projection_revision=1,
        mapping_type="text",
        operation_fields={Operation.KEYWORD: "title", Operation.SORT: "title.keyword"},
        logical_name="Title",
    )


def _start_ms() -> FieldBinding:
    return FieldBinding(
        field_id=START_MS,
        projection="segment",
        projection_revision=1,
        mapping_type="long",
        operation_fields={Operation.SORT: "start_ms", Operation.FILTER: "start_ms"},
        logical_name="Start",
    )


def _bindings(projection: str) -> BindingProjection:
    """`title` is bound everywhere; `start_ms` ONLY in the segment projection.

    That asymmetry is the whole point of the file: an asset has no time axis, so sorting by
    `startMs` must order asset rows last rather than dropping them.
    """
    bindings = {TITLE: _title(projection)}
    if projection == "segment":
        bindings[START_MS] = _start_ms()
    return BindingProjection(
        projection=projection, revision=1, manifest_hash="h1", bindings=bindings
    )


def _channel(channel_id: str, projection: str) -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection=projection,
        kind=ChannelKind.LEXICAL,
        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),),
    )


def _profile(**kw) -> SearchProfile:
    base = {
        "profile_id": "sp-content",
        "tenant_id": "tnt_0000000000000001",
        "name": "Content",
        "status": ProfileStatus.PUBLISHED,
        "revision": 3,
        "targets": ("assets", "segments"),
        "channels": (
            _channel("assets", "asset"),
            _channel("segments", "segment"),
        ),
        "sorts": (SortBinding(field_id=TITLE), SortBinding(field_id=START_MS)),
    }
    base.update(kw)
    return SearchProfile(**base)


def _row(channel: str, index: int, value, kind: str = "segment") -> dict:
    return {
        "document_kind": kind,
        "asset_id": f"a{index}",
        "segment_id": f"{channel}-{index}",
        "doc_id": f"tnt_0000000000000001:{channel}:{index}",
        "value": value,
    }


#: Per-channel staged results, read through on every call so a test can stage after wiring.
_staged: dict[str, dict] = {}


def _stage(channel_id: str, values: list, *, kind: str = "segment") -> None:
    _staged[channel_id] = {
        "items": [_row(channel_id, i, v, kind) for i, v in enumerate(values)],
        "sort_values": [
            [v, f"tnt_0000000000000001:{channel_id}:{i}"] for i, v in enumerate(values)
        ],
        "total": len(values),
        "facets": {},
        "counts": {"byDocumentKind": {kind: len(values)}, "matchedDocuments": len(values)},
    }


@pytest.fixture
def wired():
    """Patch the stores and the gateway, answering EACH channel with its own staged rows.

    Per channel, unlike the relevance-regime fixture: the merge is the thing under test, and
    a stub that handed both lanes the same rows would make every interleaving trivially
    correct and hide a lane that was never read.
    """
    _staged.clear()
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.side_effect = lambda _t, projection: _bindings(projection)
        stub_channel_fanout(gateway, lambda: {"items": [], "counts": {}}, store=result_store)

        from domain.channel_execution import channel_ok, channel_skipped

        def _execute(requests, **_kw):
            outcomes = []
            for request in requests:
                if not request.dispatchable:
                    outcomes.append(
                        channel_skipped(
                            request.channel_id,
                            request.index,
                            reason=request.skip_reason,
                            detail=request.skip_detail,
                        )
                    )
                    continue
                staged = _staged.get(request.channel_id) or {"items": [], "sort_values": []}
                outcomes.append(
                    channel_ok(
                        request.channel_id,
                        request.index,
                        documents=staged.get("items") or [],
                        sort_values=staged.get("sort_values") or [],
                        total=staged.get("total") or 0,
                    )
                )
            return tuple(outcomes)

        gateway.execute_channels.side_effect = _execute
        gateway.result_of.side_effect = lambda outcome, **_kw: (
            _staged.get(outcome.channel_id) or {"items": [], "counts": {}}
        )
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway, result_store


def _post(body: dict):
    from handler import app

    return app.resolve(_api_event(body), None)


def _data(resp) -> dict:
    return json.loads(resp["body"])["data"]


def _bodies(gateway) -> dict:
    return {r.channel_id: r.body for r in gateway.execute_channels.call_args.args[0] if r.body}


class TestTheRegimeIsChosenByTheSort:
    def test_a_field_sort_never_touches_the_result_set_cache(self, wired):
        """No cache and no bound: a field sort is genuinely comparable across indexes, so
        each lane resumes from its own tuple and deep paging is available. Materializing
        would impose a ceiling the sort does not need."""
        _store, _gateway, result_store = wired
        _stage("assets", [5])
        _stage("segments", [9])

        _post({"q": "x", "sort": TITLE})

        assert result_store.save.call_count == 0
        assert result_store.load.call_count == 0

    def test_relevance_still_materializes(self, wired):
        """The other half of the same statement — otherwise this file could pass against a
        route that had simply stopped caching."""
        _store, _gateway, result_store = wired
        _stage("assets", [5])
        _stage("segments", [9])

        # `pageSize: 1` so a next page exists: the store is written only when one can be
        # asked for, since the pagination path is its only reader.
        _post({"q": "x", "pageSize": 1})

        assert result_store.save.call_count == 1

    def test_a_field_sort_reports_no_fusion_depth_bound(self, wired):
        _stage("segments", [9, 8, 7])
        plan = _data(_post({"q": "x", "sort": TITLE, "pageSize": 3}))["searchPlan"]
        assert "resultsBoundedByFusionDepth" not in json.dumps(plan)


class TestEveryChannelSortsByTheSameKey:
    def test_a_channel_that_does_not_bind_the_field_still_sorts_by_it(self, wired):
        """The correctness crux. Two lanes sorted by DIFFERENT keys cannot be merged, and the
        merged order looks perfectly ordered while being meaningless — each lane is
        internally sorted, so nothing downstream can detect it. `unmapped_type` makes the
        clause a no-op on the index that lacks the field instead of a 400."""
        _store, gateway, _rs = wired
        _stage("assets", [None])
        _stage("segments", [9])

        _post({"q": "x", "sort": START_MS})

        bodies = _bodies(gateway)
        assert bodies["assets"]["sort"][0] == {
            "start_ms": {"order": "desc", "missing": "_last", "unmapped_type": "long"}
        }
        assert bodies["segments"]["sort"][0] == bodies["assets"]["sort"][0]

    def test_the_absence_is_named_in_the_plan(self, wired):
        """ "Every row in this lane sorted last" and "this lane returned nothing" look
        identical in a page and have opposite remedies."""
        _stage("assets", [None])
        _stage("segments", [9])

        plan = _data(_post({"q": "x", "sort": START_MS}))["searchPlan"]

        absent = [d for d in plan["degradations"] if d["reason"] == "sortFieldAbsentOnChannel"]
        assert absent
        assert absent[0]["userVisible"] is True
        assert absent[0]["fieldId"] == START_MS

    def test_rows_without_the_field_are_ordered_last_not_dropped(self, wired):
        """Excluding them would make the RESULT SET depend on the sort, so
        switching from relevance to `startMs` would read as "the assets stopped matching"."""
        _stage("assets", [None, None], kind="asset")
        _stage("segments", [9, 4])

        items = _data(_post({"q": "x", "sort": START_MS, "pageSize": 10}))["items"]

        assert len(items) == 4
        assert [i["documentKind"] for i in items] == ["segment", "segment", "asset", "asset"]

    def test_nulls_stay_last_when_the_sort_is_ascending(self, wired):
        """ "Last" is a rank outside the value order, not "smallest"."""
        _stage("assets", [None, None], kind="asset")
        _stage("segments", [4, 9])

        items = _data(_post({"q": "x", "sort": START_MS, "order": "asc", "pageSize": 10}))["items"]

        assert [i["documentKind"] for i in items] == ["segment", "segment", "asset", "asset"]


class TestAnUnbindableSortIsRefused:
    def test_a_sort_no_channel_binds_is_a_400(self, wired):
        """Never a silent downgrade to relevance. A caller who asked for an order and got a
        different one has no way to tell — the rows come back in a plausible order that is
        simply not the requested one."""
        store, _gateway, _rs = wired
        unbound = "fld-system-asset-nowhere"
        store.list_profiles.return_value = [
            _profile(sorts=(SortBinding(field_id=TITLE), SortBinding(field_id=unbound)))
        ]
        _stage("segments", [9])

        resp = _post({"q": "x", "sort": unbound})

        assert resp["statusCode"] == 400
        body = json.loads(resp["body"])
        assert body["error"]["details"][0]["message"] == "sortFieldNotBound"

    def test_a_sort_the_profile_does_not_expose_still_degrades(self, wired):
        """A DIFFERENT fault with a different owner: the profile deliberately does not offer
        this sort, which is a closed door rather than a broken one, and the existing
        behaviour already names it."""
        _stage("segments", [9])

        data = _data(_post({"q": "x", "sort": "fld-not-offered"}))

        reasons = {d["reason"] for d in data["searchPlan"]["degradations"]}
        assert "sortNotExposedByProfile" in reasons

    def test_an_intrinsic_sort_needs_no_binding(self, wired):
        """`updatedAt` exists on every projection independent of bindings, so requiring one
        would refuse a sort that works."""
        _stage("segments", [9])
        assert _post({"q": "x", "sort": "updatedAt"})["statusCode"] == 200


class TestTheCursorIsPerChannel:
    def test_the_next_cursor_carries_one_position_per_contributing_lane(self, wired):
        from shared_utilities import decode_cursor

        _stage("assets", [5, 1])
        _stage("segments", [9, 8])

        data = _data(_post({"q": "x", "sort": TITLE, "pageSize": 3}))

        assert data["pagination"]["hasMore"] is True
        channels = decode_cursor(data["pagination"]["nextCursor"])["channels"]
        # Three rows taken: 9, 8 from segments and 5 from assets. The asset lane resumes
        # after the row TAKEN from it, not after the last row it returned.
        assert channels["segments"] == [8, "tnt_0000000000000001:segments:1"]
        assert channels["assets"] == [5, "tnt_0000000000000001:assets:0"]

    def test_each_lane_is_dispatched_with_its_own_search_after(self, wired):
        from shared_utilities import encode_cursor

        _store, gateway, _rs = wired
        _stage("assets", [5])
        _stage("segments", [9])
        cursor = encode_cursor(
            {
                "channels": {
                    "assets": [40, "tnt_0000000000000001:assets:7"],
                    "segments": [30, "tnt_0000000000000001:segments:2"],
                }
            }
        )

        _post({"q": "x", "sort": TITLE, "cursor": cursor})

        bodies = _bodies(gateway)
        assert bodies["assets"]["search_after"] == [40, "tnt_0000000000000001:assets:7"]
        assert bodies["segments"]["search_after"] == [30, "tnt_0000000000000001:segments:2"]

    def test_page_one_dispatches_no_search_after(self, wired):
        _store, gateway, _rs = wired
        _stage("segments", [9])

        _post({"q": "x", "sort": TITLE})

        assert all("search_after" not in body for body in _bodies(gateway).values())

    def test_a_relevance_cursor_does_not_resume_a_field_sort(self, wired):
        """The two regimes read different keys out of the same envelope, so an offset cursor
        carries nothing a field sort can use. Restarting is the honest answer — resuming at
        "offset 20" of a merge that has no offsets would be a position that means nothing."""
        from shared_utilities import encode_cursor

        _store, gateway, _rs = wired
        _stage("segments", [9])

        _post({"q": "x", "sort": TITLE, "cursor": encode_cursor({"offset": 20})})

        assert all("search_after" not in body for body in _bodies(gateway).values())

    def test_no_cursor_is_emitted_once_every_lane_has_ended(self, wired):
        _stage("assets", [5])
        _stage("segments", [9])

        data = _data(_post({"q": "x", "sort": TITLE, "pageSize": 10}))

        assert data["pagination"]["hasMore"] is False
        assert data["pagination"]["nextCursor"] is None

    def test_each_lane_asks_for_exactly_one_page(self, wired):
        """The composite cursor resumes each lane where the PAGE left it, so there is nothing
        for a deeper fetch to do — unlike the relevance regime, which merges and fuses a
        whole window before cutting a page out of it."""
        _store, gateway, _rs = wired
        _stage("segments", [9])

        _post({"q": "x", "sort": TITLE, "pageSize": 7})

        assert {body["size"] for body in _bodies(gateway).values()} == {7}


class TestTheStagesThatCannotRunAreNamed:
    def test_moment_merging_is_declined_and_says_why(self, wired):
        """Merging overlapping intervals needs one moment's segments to arrive near each
        other, which only a relevance order gives. Sorted by a field they are spread across
        the whole result set, so merging a page would collapse whichever contributors
        happened to land together and miss the rest — making the same data produce different
        rows depending on the page size."""
        _stage("segments", [9, 8])

        data = _data(_post({"q": "x", "sort": TITLE}))

        assert data["merge"]["applied"] is False
        reasons = {d["reason"] for d in data["searchPlan"]["degradations"]}
        assert "momentMergeRequiresRelevanceSort" in reasons

    def test_the_diversity_cap_is_reported_as_not_applied(self, wired):
        """A prefix cap over a total ordering. Applied to a page the counter resets at every
        boundary and page 2 shows exactly what page 1 suppressed; there is no materialized
        ordering here by design, so it cannot run."""
        _stage("segments", [9, 8])

        diversity = _data(_post({"q": "x", "sort": TITLE}))["searchPlan"]["diversity"]

        assert diversity["applied"] is False
        assert diversity["reason"] == "requiresMaterializedOrdering"
        assert diversity["maxRowsPerAsset"] == 3

    def test_a_request_cannot_ask_for_merging_and_get_it_silently(self, wired):
        _stage("segments", [9])
        data = _data(_post({"q": "x", "sort": TITLE, "mergeMoments": True}))
        assert data["merge"]["applied"] is False


class TestTheResponseShapeMatchesTheOtherRegime:
    def test_counts_come_from_the_channels_aggregations(self, wired):
        """Counts are computed server-side over the whole filtered set, so they are identical
        whichever regime paged the rows."""
        _stage("assets", [5], kind="asset")
        _stage("segments", [9, 8])

        counts = _data(_post({"q": "x", "sort": TITLE}))["counts"]

        assert counts["byDocumentKind"] == {"asset": 1, "segment": 2}
        assert counts["matchedDocuments"] == 3

    def test_the_page_size_is_echoed(self, wired):
        _stage("segments", [9])
        assert _data(_post({"q": "x", "sort": TITLE, "pageSize": 4}))["pagination"]["pageSize"] == 4

    def test_no_blended_total(self, wired):
        _stage("segments", [9])
        assert "total" not in _data(_post({"q": "x", "sort": TITLE}))["pagination"]

    def test_every_row_names_the_lane_it_came_from(self, wired):
        _stage("assets", [5], kind="asset")
        _stage("segments", [9])

        items = _data(_post({"q": "x", "sort": TITLE, "pageSize": 10}))["items"]

        assert [i["matchedBy"] for i in items] == [["segments"], ["assets"]]

    def test_the_plan_reports_every_channel(self, wired):
        _stage("assets", [5])
        _stage("segments", [9])

        plan = _data(_post({"q": "x", "sort": TITLE}))["searchPlan"]

        assert [c["channelId"] for c in plan["channels"]] == ["assets", "segments"]
        assert plan["partial"] is False
