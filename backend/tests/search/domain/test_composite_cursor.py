"""The composite cursor — deep paging under a field sort across several channels.

Every test here is about one of three properties, because those are the three ways a k-way
merge silently corrupts a result set:

1. **Nothing repeats and nothing is skipped**, which requires each lane to resume after the
   last row TAKEN from it rather than the last row it returned.
2. **Missing values sort last in both directions**, so a row that lacks the sort field is
   ordered after every row that has one instead of being dropped or floated to page one.
3. **`hasMore` is honest**, because an empty page reads as the end of the results.

"""

from __future__ import annotations

import pytest
from domain.composite_cursor import (
    ChannelStream,
    CompositeCursor,
    compare_sort_tuples,
    merge_sorted_channels,
    sort_tuple_key,
)


def _stream(channel_id: str, values: list, *, resume_from=None, exhausted: bool = True):
    """A channel whose rows carry one sort value each, already in order."""
    return ChannelStream(
        channel_id=channel_id,
        documents=tuple({"doc_id": f"{channel_id}-{i}", "v": v} for i, v in enumerate(values)),
        # Every real sort clause ends in a globally unique `doc_id` tiebreak, so tuples are
        # unique and the order is total. Modelled here rather than simplified away, because
        # the tiebreak is exactly what makes resumption unambiguous.
        sort_values=tuple([v, f"{channel_id}-{i}"] for i, v in enumerate(values)),
        resume_from=resume_from,
        exhausted=exhausted,
    )


class TestValuesOrderWithMissingLast:
    def test_descending_puts_the_largest_first(self):
        assert compare_sort_tuples([9], [3], descending=True) < 0

    def test_ascending_puts_the_smallest_first(self):
        assert compare_sort_tuples([3], [9], descending=False) < 0

    @pytest.mark.parametrize("descending", [True, False])
    def test_missing_sorts_last_in_either_direction(self, descending):
        """The point of the whole rule. "Last" is a third rank OUTSIDE the value order, not
        "smallest" — a sentinel would invert with the direction and put every row lacking
        the field on page one of an ascending sort."""
        assert compare_sort_tuples([None], [3], descending=descending) > 0
        assert compare_sort_tuples([3], [None], descending=descending) < 0

    @pytest.mark.parametrize(
        ("descending", "sentinel"),
        [(True, -(2**63)), (False, 2**63 - 1)],
    )
    def test_opensearchs_own_missing_sentinel_also_orders_last(self, descending, sentinel):
        """`missing: "_last"` usually comes back as the extreme value for the direction rather
        than as null, and that sentinel already orders last under a plain comparison. Handling
        only null would work until the first numeric sort; handling only the sentinel would
        work until the first unmapped keyword one. Both arrive, so both are covered."""
        assert compare_sort_tuples([sentinel], [3], descending=descending) > 0

    def test_two_missing_values_tie_and_fall_through_to_the_tiebreak(self):
        """Otherwise every row without the sort field would order arbitrarily against every
        other, and a cursor could resume in the middle of that arbitrary run."""
        assert compare_sort_tuples([None, "a"], [None, "b"], descending=False) < 0
        assert compare_sort_tuples([None, "b"], [None, "a"], descending=False) > 0

    def test_the_first_element_decides_before_the_tiebreak_is_read(self):
        assert compare_sort_tuples([9, "z"], [3, "a"], descending=True) < 0

    def test_identical_tuples_compare_equal(self):
        assert compare_sort_tuples([5, "x"], [5, "x"], descending=True) == 0

    def test_mixed_types_order_deterministically_rather_than_raising(self):
        """Unreachable through the query path — two channels sorting one field cannot
        disagree on its type — but a TypeError raised from inside pagination surfaces as a
        500 on page four of one tenant's corpus and nowhere else."""
        first = compare_sort_tuples(["a"], [1], descending=True)
        second = compare_sort_tuples([1], ["a"], descending=True)
        assert first == -second != 0

    def test_the_sort_key_helper_orders_a_whole_list(self):
        tuples = [[3, "b"], [None, "z"], [9, "a"]]
        assert sorted(tuples, key=sort_tuple_key(descending=True)) == [
            [9, "a"],
            [3, "b"],
            [None, "z"],
        ]


class TestTheMergeInterleavesLanes:
    def test_rows_come_back_in_merged_order(self):
        page = merge_sorted_channels(
            [_stream("assets", [9, 5, 1]), _stream("segments", [8, 4, 2])],
            page_size=6,
        )
        assert [r["v"] for r in page.rows] == [9, 8, 5, 4, 2, 1]

    def test_each_row_names_the_lane_that_produced_it(self):
        page = merge_sorted_channels(
            [_stream("assets", [9]), _stream("segments", [8])],
            page_size=2,
        )
        assert [r["matchedBy"] for r in page.rows] == [["assets"], ["segments"]]

    def test_an_ascending_merge_takes_the_smallest_first(self):
        page = merge_sorted_channels(
            [_stream("assets", [1, 5]), _stream("segments", [2, 4])],
            page_size=4,
            descending=False,
        )
        assert [r["v"] for r in page.rows] == [1, 2, 4, 5]

    def test_a_lane_whose_rows_all_lack_the_field_comes_after_every_lane_that_has_it(self):
        """The asset-row case: `startMs` on an asset is not a missing value to
        be guessed — an asset has no time axis. Those rows are ORDERED LAST, never dropped;
        dropping them would make the RESULT SET depend on the sort, so switching from
        relevance to `startMs` would read as "the assets stopped matching"."""
        page = merge_sorted_channels(
            [_stream("assets", [None, None]), _stream("segments", [8, 4])],
            page_size=4,
        )
        assert [r["matchedBy"][0] for r in page.rows] == [
            "segments",
            "segments",
            "assets",
            "assets",
        ]

    def test_a_page_smaller_than_the_available_rows_stops_at_the_page_size(self):
        page = merge_sorted_channels(
            [_stream("assets", [9, 5]), _stream("segments", [8, 4])],
            page_size=3,
        )
        assert [r["v"] for r in page.rows] == [9, 8, 5]

    def test_page_size_below_one_raises(self):
        with pytest.raises(ValueError, match="page_size"):
            merge_sorted_channels([_stream("assets", [1])], page_size=0)

    def test_no_streams_is_an_empty_page_not_an_error(self):
        page = merge_sorted_channels([], page_size=10)
        assert page.rows == ()
        assert page.has_more is False


class TestEachLaneResumesWhereThePageLeftIt:
    def test_a_lane_resumes_after_the_last_row_TAKEN_not_the_last_returned(self):
        """THE property. The asset lane returned two rows and contributed one, so it must
        resume at its second. Resuming after its last RETURNED row would skip that row
        silently — and the next page comes back full and plausibly ordered."""
        page = merge_sorted_channels(
            [_stream("assets", [9, 1]), _stream("segments", [8, 7])],
            page_size=3,
        )
        assert [r["v"] for r in page.rows] == [9, 8, 7]
        assert page.positions["assets"] == [9, "assets-0"]
        assert page.positions["segments"] == [7, "segments-1"]

    def test_a_lane_that_contributed_nothing_keeps_its_incoming_position(self):
        """Dropping it would restart that lane from the top on the next page and repeat
        every row it had already shown."""
        page = merge_sorted_channels(
            [
                _stream("assets", [1], resume_from=[40, "assets-7"]),
                _stream("segments", [9, 8, 7]),
            ],
            page_size=3,
        )
        assert "assets" not in [r["matchedBy"][0] for r in page.rows]
        assert page.positions["assets"] == [40, "assets-7"]

    def test_a_lane_that_contributed_nothing_and_had_no_position_stays_at_the_start(self):
        page = merge_sorted_channels(
            [_stream("assets", []), _stream("segments", [9])],
            page_size=1,
        )
        assert page.positions["assets"] is None
        assert page.empty_channels == ("assets",)

    def test_walking_every_page_repeats_nothing_and_skips_nothing(self):
        """Paging is walked rather than spot-checked: a repeat or a skip is invisible on any
        single page, which is exactly why this class exists."""
        assets = [100, 90, 30, 20]
        segments = [95, 85, 80, 25, 10]
        seen: list[int] = []
        cursor = CompositeCursor()

        for _ in range(10):
            # Each lane hands back only the rows past its own cursor, which is what a real
            # `search_after` does.
            streams = []
            for channel_id, values in (("assets", assets), ("segments", segments)):
                after = cursor.after_for(channel_id)
                start = 0
                if after is not None:
                    start = (
                        next(i for i, v in enumerate(values) if [v, f"{channel_id}-{i}"] == after)
                        + 1
                    )
                stream = _stream(channel_id, values)
                streams.append(
                    ChannelStream(
                        channel_id=channel_id,
                        documents=stream.documents[start:],
                        sort_values=stream.sort_values[start:],
                        resume_from=after,
                        exhausted=True,
                    )
                )
            page = merge_sorted_channels(streams, page_size=3)
            seen.extend(r["v"] for r in page.rows)
            if not page.has_more:
                break
            cursor = CompositeCursor(positions=page.positions)

        assert seen == sorted(assets + segments, reverse=True)
        assert len(seen) == len(set(seen)) == 9


class TestHasMoreIsHonest:
    def test_leftover_rows_in_hand_mean_more(self):
        page = merge_sorted_channels([_stream("assets", [9, 5])], page_size=1)
        assert page.has_more is True

    def test_a_lane_that_returned_fewer_rows_than_it_asked_for_has_ended(self):
        """Short means ended. Claiming more would produce an empty page next, which reads as
        "no more matches" for a completely different reason than the true one."""
        page = merge_sorted_channels([_stream("assets", [9, 5], exhausted=True)], page_size=5)
        assert page.has_more is False

    def test_a_full_lane_fully_consumed_means_more_might_exist(self):
        """A lane that filled its request may have one more row that was never fetched, and
        the only way to find out is to ask."""
        page = merge_sorted_channels([_stream("assets", [9, 5], exhausted=False)], page_size=2)
        assert page.has_more is True

    def test_an_empty_lane_does_not_claim_more(self):
        page = merge_sorted_channels([_stream("assets", [], exhausted=False)], page_size=5)
        assert page.has_more is False


class TestTheWireForm:
    def test_positions_round_trip(self):
        cursor = CompositeCursor(positions={"assets": [9, "a-1"], "segments": [8, "s-2"]})
        assert CompositeCursor.from_dict(cursor.as_dict()).positions == cursor.positions

    def test_a_none_position_is_not_written(self):
        """A lane at the start has no position, and writing `null` would make a reader decide
        whether that means "the top" or "the end"."""
        cursor = CompositeCursor(positions={"assets": None, "segments": [8, "s-2"]})
        assert cursor.as_dict() == {"channels": {"segments": [8, "s-2"]}}

    def test_channels_are_keyed_by_id_not_by_position(self):
        """A positional list would silently re-point every position the moment a profile's
        channel order changed — an edit that looks unrelated to pagination and whose effect
        is one lane resuming at another lane's offset."""
        assert set(CompositeCursor(positions={"segments": [1]}).as_dict()["channels"]) == {
            "segments"
        }

    def test_after_for_an_unknown_channel_starts_at_the_top(self):
        """A channel added to the profile mid-paging has no position, and the honest answer
        for a lane nobody has read yet is its first row."""
        assert CompositeCursor(positions={"assets": [1]}).after_for("segments") is None

    @pytest.mark.parametrize("raw", [None, "", 7, [], {"channels": "nope"}, {}])
    def test_a_malformed_cursor_reads_as_the_beginning(self, raw):
        """Never a 500. A hand-edited or truncated cursor is a client mistake whose honest
        answer is page one, and it cannot be a security boundary either way — a cursor
        carries only positions and the tenant is re-derived from the request every call."""
        assert CompositeCursor.from_dict(raw).is_empty
