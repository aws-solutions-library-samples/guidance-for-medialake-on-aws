"""``domain.tams_scope`` — what one asset may play of its TAMS source."""

from __future__ import annotations

import pytest
from domain.tams_scope import (
    ScopeError,
    TimeRange,
    allowed_flow,
    asset_scope,
    clip,
    decode_page,
    encode_page,
    format_timestamp,
    order_flows,
    parse_timerange,
    parse_timestamp,
    project_flow,
    project_segments,
    scoped_page_target,
)

NS = 1_000_000_000
T0 = 1_761_200_000 * NS
HOUR = 3600 * NS


class TestTimestamps:
    def test_round_trip(self):
        assert parse_timestamp("1761200000:500000000") == T0 + NS // 2
        assert format_timestamp(T0 + NS // 2) == "1761200000:500000000"

    def test_the_part_after_the_colon_is_a_count_of_nanoseconds(self):
        """TAMS writes ``<seconds>:<nanoseconds>`` without padding. Read as a decimal
        fraction, ``10:5`` was 10.5 s and a 6.006 s boundary landed 594 ms late."""
        assert parse_timestamp("10:5") == 10 * NS + 5
        assert parse_timestamp("10:6000000") == 10 * NS + 6_000_000
        assert parse_timestamp("10:000000005") == 10 * NS + 5  # leading zeros change nothing
        assert parse_timestamp("10:0") == 10 * NS

    @pytest.mark.parametrize(
        "ns",
        [0, 1, 5, 6_000_000, 99_999_999, 100_000_000, 999_999_999, T0 + 6_006_000_000, -5, -NS - 5],
    )
    def test_every_time_survives_a_round_trip(self, ns):
        assert parse_timestamp(format_timestamp(ns)) == ns

    def test_it_agrees_with_the_shared_tams_model(self):
        from shared_utilities.tams.models import TamsTimestamp

        for text in ("1761200006:6000000", "0:1", "1761200000:999999999", "-3:250"):
            assert parse_timestamp(text) == TamsTimestamp.parse(text).total_nanoseconds

    def test_a_range_on_a_short_nanosecond_boundary_is_passed_on_unchanged(self):
        """What the player asks for is what the store is asked for: a 6.006 s segment
        boundary used to come back out 594 ms later than it went in."""
        asked = "[1761200006:6000000_1761200012:12000000)"
        assert parse_timerange(asked).tams() == asked
        assert clip(parse_timerange(asked), TimeRange(T0, T0 + HOUR)).tams() == asked

    def test_the_sign_is_the_texts(self):
        assert parse_timestamp("-0:5") == -5
        assert parse_timestamp("-2:5") == -(2 * NS + 5)

    def test_seconds_only(self):
        assert parse_timestamp("10") == 10 * NS

    def test_garbage_is_400(self):
        with pytest.raises(ScopeError) as err:
            parse_timestamp("ten")
        assert err.value.status == 400


class TestTimerange:
    @pytest.mark.parametrize("value", [None, "", "_", "[_]"])
    def test_unbounded(self, value):
        assert parse_timerange(value) == TimeRange(None, None)

    def test_half_open(self):
        assert parse_timerange("[10:0_20:0)") == TimeRange(10 * NS, 20 * NS)

    def test_inclusive_end_and_exclusive_start(self):
        assert parse_timerange("(10:0_20:0]") == TimeRange(10 * NS + 1, 20 * NS + 1)

    def test_open_ends(self):
        assert parse_timerange("[10:0_") == TimeRange(10 * NS, None)
        assert parse_timerange("_20:0)") == TimeRange(None, 20 * NS)

    def test_instant(self):
        assert parse_timerange("[10:0]") == TimeRange(10 * NS, 10 * NS + 1)

    def test_empty(self):
        assert parse_timerange("()").empty

    def test_writes_half_open(self):
        assert TimeRange(10 * NS, 20 * NS).tams() == "[10:0_20:0)"
        assert TimeRange(10 * NS, None).tams() == "[10:0_"
        assert TimeRange(None, 20 * NS).tams() == "_20:0)"
        assert TimeRange(None, None).tams() == "_"


class TestAssetScope:
    def test_a_cut_plays_its_derivation_range(self):
        asset = {
            "derivation": {"range": {"start": str(T0), "end": str(T0 + HOUR)}},
            "mediaTimeline": {"start": str(T0 - HOUR), "end": None},
        }
        assert asset_scope(asset) == TimeRange(T0, T0 + HOUR)

    def test_a_growing_source_is_open_at_the_end(self):
        assert asset_scope({"mediaTimeline": {"start": str(T0), "end": None}}) == TimeRange(
            T0, None
        )

    def test_a_complete_source_ends(self):
        asset = {"mediaTimeline": {"start": str(T0), "end": str(T0 + HOUR)}}
        assert asset_scope(asset) == TimeRange(T0, T0 + HOUR)

    def test_no_timeline_is_404(self):
        with pytest.raises(ScopeError) as err:
            asset_scope({"mediaTimeline": None})
        assert err.value.status == 404


class TestClip:
    def test_overlap_is_answered_for_the_overlap(self):
        scope = TimeRange(T0, T0 + HOUR)
        assert clip(TimeRange(T0 - HOUR, T0 + 60 * NS), scope) == TimeRange(T0, T0 + 60 * NS)

    def test_unbounded_request_is_the_scope(self):
        scope = TimeRange(T0, None)
        assert clip(TimeRange(None, None), scope) == scope

    def test_wholly_outside_is_nothing(self):
        assert clip(TimeRange(T0 + 2 * HOUR, T0 + 3 * HOUR), TimeRange(T0, T0 + HOUR)) is None

    def test_touching_the_end_is_outside(self):
        assert clip(TimeRange(T0 + HOUR, None), TimeRange(T0, T0 + HOUR)) is None


class TestFlows:
    def test_own_source_and_collected_sources_only(self):
        assert allowed_flow({"source_id": "s"}, "s", [])
        assert allowed_flow({"source_id": "v"}, "s", ["v", "a"])
        assert not allowed_flow({"source_id": "other"}, "s", ["v"])
        assert not allowed_flow({}, "s", [])

    def test_timerange_is_narrowed_to_the_asset(self):
        flow = {"id": "f", "timerange": f"[{T0 // NS - 3600}:0_"}
        projected = project_flow(flow, TimeRange(T0, T0 + HOUR))
        assert projected["timerange"] == f"[{T0 // NS}:0_{(T0 + HOUR) // NS}:0)"
        assert flow["timerange"].startswith("[")  # the input is not mutated

    def test_disjoint_timerange_is_empty(self):
        flow = {"timerange": "[1:0_2:0)"}
        assert project_flow(flow, TimeRange(T0, None))["timerange"] == "()"

    def test_no_timerange_stays_absent(self):
        assert "timerange" not in project_flow({"id": "f"}, TimeRange(T0, None))

    def test_flow_collection_keeps_allowed_members(self):
        flow = {"flow_collection": [{"id": "a", "role": "audio"}, {"id": "x"}, "junk"]}
        assert project_flow(flow, TimeRange(T0, None), ["a"])["flow_collection"] == [
            {"id": "a", "role": "audio"}
        ]


class TestSegments:
    def test_only_presigned_urls_survive(self):
        items = [
            {
                "object_id": "o",
                "timerange": "[0:0_6:0)",
                "get_urls": [
                    {"url": "s3://bucket/o", "presigned": False},
                    {"url": "https://bucket/o?X-Amz-Signature=x", "presigned": True},
                    {"url": "https://bucket/o"},
                ],
            }
        ]
        (segment,) = project_segments(items)
        assert segment["get_urls"] == [
            {"url": "https://bucket/o?X-Amz-Signature=x", "presigned": True}
        ]

    def test_not_a_list_is_502(self):
        with pytest.raises(ScopeError) as err:
            project_segments({"items": []})
        assert err.value.status == 502


class TestPages:
    def test_round_trip(self):
        target = "/flows/f/segments?timerange=%5B1%3A0_&page=abc"
        assert decode_page(encode_page(target), "f") == target

    def test_another_resource_is_refused(self):
        with pytest.raises(ScopeError) as err:
            decode_page(encode_page("/flows/other/segments?x=1"), "f")
        assert err.value.status == 400

    def test_garbage_is_refused(self):
        with pytest.raises(ScopeError):
            decode_page("%%%", "f")

    def test_returned_range_is_clipped_again(self):
        start = T0 // NS
        target = f"/flows/f/segments?limit=300&timerange=%5B{start - 7200}%3A0_&page=k"
        clipped = scoped_page_target(target, TimeRange(T0, T0 + HOUR))
        path, _, query = clipped.partition("?")
        from urllib.parse import parse_qs

        params = parse_qs(query)
        assert path == "/flows/f/segments"
        assert params["timerange"] == [f"[{start}:0_{start + 3600}:0)"]
        assert params["page"] == ["k"]
        assert params["limit"] == ["300"]

    def test_a_target_past_the_asset_is_none(self):
        start = T0 // NS
        target = f"/flows/f/segments?timerange=%5B{start + 7200}%3A0_"
        assert scoped_page_target(target, TimeRange(T0, T0 + HOUR)) is None

    def test_a_returned_target_keeps_only_paging_and_always_asks_for_presigned(self):
        target = (
            "/flows/f/segments?page=k&reverse_order=true&limit=100000&presigned=false"
            "&include_object_timerange=true&object_id=o1"
        )
        clipped = scoped_page_target(target, TimeRange(T0, None))
        from urllib.parse import parse_qs

        params = parse_qs(clipped.partition("?")[2])
        assert set(params) == {"page", "reverse_order", "limit", "presigned", "timerange"}
        assert params["limit"] == ["300"]
        assert params["presigned"] == ["true"]
        assert params["reverse_order"] == ["true"]

    def test_a_store_link_without_presigned_still_asks_for_it(self):
        clipped = scoped_page_target("/flows/f/segments?page=k&limit=50", TimeRange(T0, None))
        assert "presigned=true" in clipped and "limit=50" in clipped

    def test_target_without_range_gets_the_assets(self):
        clipped = scoped_page_target("/flows/f/segments?page=k", TimeRange(T0, None))
        assert "timerange=%5B1761200000%3A0_" in clipped


class TestOrderFlows:
    def test_the_flow_covering_the_asset_leads(self):
        start = T0 // NS
        stopped = {"id": "old", "timerange": f"[{start - 7200}:0_{start - 3600}:0)"}
        live = {
            "id": "live",
            "timerange": f"[{start - 600}:0_",
            "tags": {"flow_status": "ingesting"},
        }
        empty = {"id": "empty"}
        ordered = order_flows([empty, stopped, live], TimeRange(T0, None))
        assert [f["id"] for f in ordered] == ["live", "old", "empty"]

    def test_an_older_hour_plays_the_flow_that_recorded_it(self):
        start = T0 // NS
        stopped = {"id": "old", "timerange": f"[{start}:0_{start + 3600}:0)"}
        live = {
            "id": "live",
            "timerange": f"[{start + 7200}:0_",
            "tags": {"flow_status": "ingesting"},
        }
        ordered = order_flows([live, stopped], TimeRange(T0, T0 + HOUR))
        assert [f["id"] for f in ordered] == ["old", "live"]

    def test_ingesting_wins_a_tie_on_coverage(self):
        start = T0 // NS
        a = {"id": "a", "timerange": f"[{start}:0_{start + 7200}:0)"}
        b = {"id": "b", "timerange": f"[{start}:0_", "status": "ingesting"}
        assert [f["id"] for f in order_flows([a, b], TimeRange(T0, T0 + HOUR))] == ["b", "a"]
