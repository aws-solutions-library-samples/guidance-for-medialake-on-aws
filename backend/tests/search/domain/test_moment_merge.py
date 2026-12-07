"""Moment merging — one instant is one row, and no result is lost proving it.

Every assertion here is for a failure that returns 200 with a plausible-looking list:

* three rows for one instant read as three places to look;
* an unbounded merge returns ONE asset-length "moment" that looks like a great hit;
* a sum-of-contributors score ranks finely-segmented assets above relevant ones;
* and a page boundary in the wrong place silently drops or repeats results, with a full,
  ranked, entirely convincing next page.

"""

from __future__ import annotations

import pytest
from domain.moment_merge import MOMENT_KEY, MOMENT_KINDS, merge_moments, overlay_of


def _asset(index: int, *, score: float = 9.0) -> dict:
    return {
        "document_kind": "asset",
        "asset_id": f"a{index}",
        "title": f"Asset {index}",
        "score": score,
    }


def _obs(
    segment_id: str,
    *,
    asset_id: str = "a1",
    start: int,
    end: int,
    score: float = 1.0,
    namespace: str = "audio.transcript",
    label: str = "text",
) -> dict:
    """A segment at source grain — one fact, no members declared."""
    return {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": segment_id,
        "namespace": namespace,
        "start_ms": start,
        "end_ms": end,
        "label": label,
        "score": score,
    }


def _untimed(segment_id: str, *, asset_id: str = "a1") -> dict:
    item = _obs(segment_id, asset_id=asset_id, start=0, end=0)
    return {k: v for k, v in item.items() if k not in {"start_ms", "end_ms"}}


def _chunk(
    segment_id: str,
    *,
    asset_id: str = "a1",
    start: int,
    end: int,
    score: float = 1.0,
    sources: tuple[str, ...] = (),
    namespace: str = "audio.transcript",
) -> dict:
    """A segment that declares the source facts it covers.

    The same ``document_kind`` as :func:`_obs` — a coalesced unit is not a different
    KIND of thing, it is a segment whose ``source_segment_ids`` names its members. That
    field, not the discriminator, is what G1 subsumption keys on, which is why the
    subsumption tests below still mean what they meant when these were two kinds.
    """
    return {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": segment_id,
        "namespace": namespace,
        "start_ms": start,
        "end_ms": end,
        "source_segment_ids": list(sources),
        "label": "window",
        "score": score,
    }


class TestOverlappingSegmentsBecomeOneMoment:
    """The G acceptance case: three namespaces describing 0–7 s is ONE moment."""

    def test_three_namespaces_on_one_instant_collapse_to_one_row(self):
        items = [
            _obs("s1", start=0, end=7000, namespace="audio.transcript", score=4.0),
            _obs("s2", start=1000, end=6000, namespace="audio.speaker-turns", score=2.0),
            _obs("s3", start=2000, end=5000, namespace="video.scenes", score=1.0),
        ]

        outcome = merge_moments(items)

        assert len(outcome.items) == 1
        assert outcome.moment_count == 1
        assert outcome.contributor_count == 3

    def test_the_row_names_every_contributing_namespace(self):
        """ "Why is this moment here" has to stay answerable, or the merge is a black
        box that removed two of the three reasons the row exists."""
        items = [
            _obs("s1", start=0, end=7000, namespace="audio.transcript"),
            _obs("s2", start=1000, end=6000, namespace="audio.speaker-turns"),
            _obs("s3", start=2000, end=5000, namespace="video.scenes"),
        ]

        row = merge_moments(items).items[0]

        assert row["contributing_namespaces"] == [
            "audio.speaker-turns",
            "audio.transcript",
            "video.scenes",
        ]
        assert [c["segment_id"] for c in row["contributors"]] == ["s1", "s2", "s3"]

    def test_the_merged_span_covers_every_contributor(self):
        items = [
            _obs("s1", start=2000, end=5000),
            _obs("s2", start=0, end=3000),
            _obs("s3", start=4000, end=9000),
        ]

        row = merge_moments(items).items[0]

        assert (row["start_ms"], row["end_ms"]) == (0, 9000)

    def test_a_single_contributor_row_is_untouched(self):
        """No `merged` flag, no `contributors` list: a row that stands for one document
        must be byte-identical to the unmerged one, or every client has two shapes to
        handle for no reason."""
        items = [_obs("s1", start=0, end=1000)]

        assert merge_moments(items).items == items

    def test_segments_of_different_assets_never_merge(self):
        """Identical timecodes in two different videos are two different moments; the
        overlap is a coincidence of the clock, not a shared instant."""
        items = [
            _obs("s1", asset_id="a1", start=0, end=5000),
            _obs("s2", asset_id="a2", start=0, end=5000),
        ]

        assert len(merge_moments(items).items) == 2

    def test_touching_intervals_merge_only_when_their_scores_agree(self):
        """Adjacency is gated on relevance, not refused outright.

        This USED to assert that abutting intervals never merge, and for transcript
        segments that was right: consecutive utterances abut, so joining on adjacency
        alone chains through a whole programme. It was also wrong for the case that now
        matters most — a clip encoder emits FIXED-WIDTH windows, so every clip of one
        continuous relevant passage abuts its neighbour, and refusing adjacency split a
        single 30-second moment into five rows of the same asset.

        The score test separates those two cases without needing to know which produced
        the segments: a chain extends exactly as far as the model keeps saying "still
        this". Two segments at the same score are one moment; two at very different
        scores are two. ``max_span_seconds`` remains the outer bound.
        """
        agreeing = [
            _obs("s1", start=0, end=5000, score=1.0),
            _obs("s2", start=5000, end=10000, score=1.0),
        ]

        assert len(merge_moments(agreeing).items) == 1

    def test_touching_intervals_stay_separate_when_relevance_falls_away(self):
        """The other half of the gate, and the reason adjacency is now safe to allow.

        0.2 against 1.0 is an 80% relative drop, far outside the default 5% epsilon, so
        the run ends — which is what stops a chain from walking off the end of a moment
        and swallowing everything after it.
        """
        diverging = [
            _obs("s1", start=0, end=5000, score=1.0),
            _obs("s2", start=5000, end=10000, score=0.2),
        ]

        assert len(merge_moments(diverging).items) == 2

    def test_a_zero_epsilon_restores_the_old_refusal_exactly(self):
        """The documented way to switch adjacency merging off.

        Pinned because it is the escape hatch: an operator whose corpus is hand-authored
        scene summaries wants the old behaviour, and it must be reachable without a
        deploy — and must not depend on the gap tolerance also being zeroed.
        """
        items = [
            _obs("s1", start=0, end=5000, score=1.0),
            _obs("s2", start=5000, end=10000, score=1.0),
        ]

        assert len(merge_moments(items, adjacency_score_epsilon=0.0).items) == 2

    def test_the_span_bound_still_stops_a_chain_of_agreeing_neighbours(self):
        """Identical scores all the way along, so every link passes the score gate. The
        span bound is what ends it — without that backstop this is precisely the runaway
        the strict-overlap rule used to prevent by refusing adjacency outright."""
        items = [_obs(f"s{i}", start=i * 5000, end=(i + 1) * 5000, score=1.0) for i in range(10)]

        outcome = merge_moments(items, max_span_seconds=12.0)

        assert len(outcome.items) > 1, "a 50s chain must not become one 12s-bounded moment"
        for row in outcome.items:
            span_ms = row["end_ms"] - row["start_ms"]
            assert span_ms <= 12_000, f"row spans {span_ms}ms, past the 12s bound"

    def test_a_sub_frame_seam_still_counts_as_abutting(self):
        """The gap tolerance exists because encoders do not abut to the millisecond.

        Windows land on frame boundaries, so two clips of one continuous passage can be
        separated by a few milliseconds of nothing. Without a tolerance, adjacency merging
        would work on one encoder and silently not on another — the same profile producing
        one moment or five depending on who cut the windows.
        """
        items = [
            _obs("s1", start=0, end=5000, score=0.8),
            _obs("s2", start=5040, end=10000, score=0.8),
        ]

        assert len(merge_moments(items).items) == 1, "a 40ms seam is not a real silence"

    def test_a_gap_past_the_tolerance_is_two_moments(self):
        """Two seconds of nothing is a real silence at the default 0.25s tolerance, so
        agreeing scores either side do not make it one continuous moment."""
        items = [
            _obs("s1", start=0, end=5000, score=0.8),
            _obs("s2", start=7000, end=12000, score=0.8),
        ]

        assert len(merge_moments(items).items) == 2

    def test_a_ramping_moment_merges_across_a_wider_end_to_end_spread(self):
        """Why the score test is PAIRWISE rather than against the run's best.

        Relevance inside one moment often ramps. These four steps are ~3% apart each, all
        inside the 5% epsilon, but the ends differ by ~9% — comparing every segment to the
        run's best would break this into two rows halfway through a single passage.
        """
        items = [
            _obs("s1", start=0, end=5000, score=0.60),
            _obs("s2", start=5000, end=10000, score=0.62),
            _obs("s3", start=10000, end=15000, score=0.64),
            _obs("s4", start=15000, end=20000, score=0.66),
        ]

        outcome = merge_moments(items, max_span_seconds=30.0)

        assert len(outcome.items) == 1
        assert outcome.contributor_count == 4

    def test_an_unscored_neighbour_does_not_join_on_adjacency(self):
        """A missing score is not agreement.

        Treating it as agreement would make adjacency merging unbounded for any lane that
        does not score its rows — the runaway case — and a segment with no score has said
        nothing about whether it belongs to the moment before it.
        """
        first = _obs("s1", start=0, end=5000, score=1.0)
        second = _obs("s2", start=5000, end=10000)
        del second["score"]

        assert len(merge_moments([first, second]).items) == 2


class TestAssetsAreNotMoments:
    def test_asset_rows_pass_through_untouched(self):
        """An asset has no interval. Giving it one would fabricate the in/out points
        this feature exists to deliver."""
        items = [_asset(1), _asset(2)]

        outcome = merge_moments(items)

        assert outcome.items == items
        assert outcome.moment_count == 0
        assert outcome.asset_count == 2

    def test_an_asset_never_absorbs_its_own_moments(self):
        """The asset row and a moment inside it are two answers to two questions
        ("which video", "where in it"), which is why the design rejected collapsing."""
        items = [
            {**_asset(1), "asset_id": "a1"},
            _obs("s1", asset_id="a1", start=0, end=5000),
            _obs("s2", asset_id="a1", start=1000, end=4000),
        ]

        outcome = merge_moments(items)

        assert len(outcome.items) == 2
        assert outcome.asset_count == 1
        assert outcome.moment_count == 1

    def test_a_segment_without_an_asset_stands_alone(self):
        """A missing asset id makes overlap unanswerable; merging on a `None` key would
        join unrelated assets' timelines."""
        items = [
            {**_obs("s1", start=0, end=5000), "asset_id": None},
            {**_obs("s2", start=1000, end=4000), "asset_id": None},
        ]

        assert len(merge_moments(items).items) == 2

    def test_a_segment_without_a_time_range_stands_alone(self):
        """Guessing an interval for it would invent in/out points."""
        items = [_untimed("s1"), _obs("s2", start=0, end=5000)]

        assert len(merge_moments(items).items) == 2

    def test_untimed_segments_are_not_lumped_together(self):
        """The tempting shortcut is one bucket for "everything with no interval". Two
        unrelated segments would then become one moment with no in or out point at all."""
        items = [_untimed("s1"), _untimed("s2"), _untimed("s3")]

        outcome = merge_moments(items)

        assert len(outcome.items) == 3
        assert outcome.merged_row_count == 0

    def test_a_kind_that_is_not_a_moment_never_merges_even_when_it_has_a_time_range(self):
        """The gate is the KIND, not the presence of timestamps.

        Entities join this projection later (owner decision 3) and may well carry a time
        range. Merging on "has start_ms" would silently fold an entity into a transcript
        moment the day that projection lands, and the merge is only visible as a missing
        row. ``MOMENT_KINDS`` is read from the target catalog precisely so a non-moment
        kind is never treated as one."""
        items = [
            {
                "document_kind": "entity",
                "asset_id": "a1",
                "segment_id": "e1",
                "namespace": "video.faces",
                "start_ms": 1000,
                "end_ms": 6000,
                "score": 5.0,
            },
            _obs("s1", asset_id="a1", start=0, end=7000, score=4.0),
            _obs("s2", asset_id="a1", start=2000, end=5000, score=1.0),
        ]

        outcome = merge_moments(items)

        assert len(outcome.items) == 2
        assert outcome.moment_count == 1, "the two observations are one moment"
        assert outcome.items[0]["document_kind"] == "entity"
        assert "contributors" not in outcome.items[0]


class TestTheSpanBoundStopsRunawayChains:
    """G2: overlap is transitive, so an unbounded merge eats a whole asset."""

    @staticmethod
    def _chain(count: int, *, length: int = 5000, step: int = 4000) -> list[dict]:
        # Each utterance overlaps the next by 1 s: A–B, B–C, C–D … a naive sweep
        # collapses the lot.
        return [
            _obs(f"s{i}", start=i * step, end=i * step + length, score=1.0 + i / 100)
            for i in range(count)
        ]

    def test_a_chain_does_not_collapse_into_one_asset_length_moment(self):
        items = self._chain(20)  # spans 0 → 81 s

        outcome = merge_moments(items, max_span_seconds=30.0)

        assert len(outcome.items) > 1
        assert outcome.contributor_count == 20

    def test_no_merged_moment_exceeds_the_bound(self):
        items = self._chain(20)

        rows = merge_moments(items, max_span_seconds=30.0).items

        assert all(row["end_ms"] - row["start_ms"] <= 30_000 for row in rows)

    def test_a_larger_bound_merges_more(self):
        """The threshold has to actually be the knob, not a decorative argument."""
        items = self._chain(20)

        tight = merge_moments(items, max_span_seconds=10.0)
        loose = merge_moments(items, max_span_seconds=60.0)

        assert len(loose.items) < len(tight.items)

    def test_a_non_positive_bound_disables_temporal_merging(self):
        """Not "merge everything" — the failure mode of treating 0 as unbounded is one
        row per asset, which is the collapsing the design rejected."""
        items = [
            _obs("s1", start=0, end=7000),
            _obs("s2", start=1000, end=6000),
        ]

        assert len(merge_moments(items, max_span_seconds=0).items) == 2


class TestExactSubsumptionRunsFirst:
    """G1: a chunk declares what it was built from, so no threshold is involved."""

    def test_a_chunk_absorbs_the_observations_it_declares(self):
        items = [
            _chunk("c1", start=0, end=30000, sources=("s1", "s2"), score=5.0),
            _obs("s1", start=0, end=5000, score=3.0),
            _obs("s2", start=25000, end=30000, score=2.0),
        ]

        outcome = merge_moments(items, max_span_seconds=5.0)

        # A 30 s window with a 5 s bound: TEMPORAL merging could never have done this,
        # which is the point — subsumption is a fact the chunk recorded.
        assert len(outcome.items) == 1
        assert outcome.contributor_count == 3

    def test_the_chunk_is_the_row_and_its_observations_are_contributors(self):
        items = [
            _chunk("c1", start=0, end=30000, sources=("s1",), score=5.0),
            _obs("s1", start=0, end=5000, score=3.0),
        ]

        row = merge_moments(items).items[0]

        assert row["segment_id"] == "c1"
        assert [c["segment_id"] for c in row["contributors"]] == ["c1", "s1"]

    def test_an_unmatched_source_id_is_not_invented_as_a_contributor(self):
        """The chunk lists every observation it was built from, matched or not. Counting
        the unmatched ones would inflate `contributorsOnPage` past the documents that
        actually matched."""
        items = [_chunk("c1", start=0, end=30000, sources=("s1", "s2", "s3"), score=5.0)]

        outcome = merge_moments(items)

        assert outcome.contributor_count == 1
        assert "contributors" not in outcome.items[0]

    def test_two_chunks_claiming_one_observation_do_not_double_count_it(self):
        """Two windowing policies over the same utterances both claim it. It belongs to
        the higher-scoring claimant; counting it twice would make the contributor total
        exceed the documents fetched."""
        items = [
            _chunk("c1", start=0, end=20000, sources=("s1",), score=5.0),
            _chunk("c2", start=40000, end=60000, sources=("s1",), score=9.0),
            _obs("s1", start=0, end=5000, score=1.0),
        ]

        outcome = merge_moments(items, max_span_seconds=1.0)

        assert outcome.contributor_count == 3
        winner = next(r for r in outcome.items if r["segment_id"] == "c2")
        assert [c["segment_id"] for c in winner["contributors"]] == ["c2", "s1"]

    def test_contributors_never_nest(self):
        """A flat list is what makes `contributor_count` a count of DOCUMENTS. A nested
        one would report a number no `mergeMoments: false` request could reproduce."""
        items = [
            _chunk("c-outer", start=0, end=60000, sources=("c-inner",), score=9.0),
            _chunk("c-inner", start=0, end=30000, sources=("s1",), score=5.0),
            _obs("s1", start=0, end=5000, score=1.0),
        ]

        outcome = merge_moments(items, max_span_seconds=1.0)

        assert len(outcome.items) == 1
        assert outcome.contributor_count == 3
        assert all("contributors" not in c for c in outcome.items[0]["contributors"])


class TestScoreIsTheMaxOfContributors:
    """G3. Summing rewards an asset for having been segmented more finely."""

    def test_the_moment_scores_as_its_best_contributor(self):
        items = [
            _obs("s1", start=0, end=7000, score=4.0),
            _obs("s2", start=1000, end=6000, score=2.0),
            _obs("s3", start=2000, end=5000, score=1.5),
        ]

        row = merge_moments(items).items[0]

        assert row["score"] == 4.0

    def test_every_contributor_keeps_its_own_score(self):
        items = [
            _obs("s1", start=0, end=7000, score=4.0),
            _obs("s2", start=1000, end=6000, score=2.0),
        ]

        row = merge_moments(items).items[0]

        assert [c["score"] for c in row["contributors"]] == [4.0, 2.0]

    def test_the_rendered_row_is_the_highest_scoring_contributor(self):
        """The text on the row must be the text that scored; showing the weakest
        contributor's line makes a good hit look like a bad one."""
        items = [
            _obs("s1", start=0, end=7000, score=1.0, label="unrelated chatter"),
            _obs("s2", start=1000, end=6000, score=8.0, label="quarterly dividend"),
        ]

        row = merge_moments(items).items[0]

        assert row["label"] == "quarterly dividend"

    def test_the_document_kind_is_not_rewritten(self):
        """A synthetic `moment` kind would break every renderer and every count that
        keys on the discriminator, to serve a label."""
        items = [
            _obs("s1", start=0, end=7000, score=1.0),
            _chunk("c1", start=1000, end=6000, score=8.0),
        ]

        row = merge_moments(items).items[0]

        # The representative's own kind, carried through untouched. There is no
        # `moment` value in the vocabulary and merging must not invent one.
        assert row["document_kind"] == "segment"
        assert row["document_kind"] in MOMENT_KINDS
        assert row["merged"] is True


class TestOrderAndDeterminism:
    def test_row_order_follows_the_earliest_contributor(self):
        """Under a field sort the ranking is the client's chosen order; reordering by
        merged score would silently re-sort a title-sorted page."""
        items = [
            _asset(9),
            _obs("s1", asset_id="a1", start=0, end=7000, score=1.0),
            _obs("s2", asset_id="a1", start=1000, end=6000, score=8.0),
            _asset(8),
        ]

        rows = merge_moments(items).items

        assert rows[0]["document_kind"] == "asset"
        assert rows[1]["segment_id"] == "s2"  # the merged pair, at s1's position
        assert rows[2]["document_kind"] == "asset"

    def test_the_same_input_produces_byte_identical_output(self):
        """An unstable grouping makes two identical requests look like different
        queries, and makes any bug here unreproducible."""
        items = [
            _obs("s1", start=0, end=7000, score=2.0),
            _obs("s2", start=1000, end=6000, score=2.0),
            _obs("s3", start=2000, end=5000, score=2.0),
        ]

        assert merge_moments(items).items == merge_moments(list(items)).items


class TestPaginationLosesNothingAndRepeatsNothing:
    """Under merging, paging must still be exact.

    ``documents_consumed`` is the whole contract. Emitting "the first N rows" and paging
    from the last FETCHED document skips everything in between — and the skip is
    invisible, because the next page is full and correctly ranked.
    """

    @staticmethod
    def _window(count: int) -> list[dict]:
        # Pairs that merge: (0,1) (2,3) … each pair overlaps within itself only.
        items = []
        for i in range(count):
            base = (i // 2) * 100_000
            offset = 0 if i % 2 == 0 else 1000
            items.append(_obs(f"s{i}", start=base + offset, end=base + offset + 5000))
        return items

    @staticmethod
    def _interleaved(quads: int) -> list[dict]:
        """A window whose moments CROSS, as a relevance sort actually delivers them.

        Document order is by score, not by asset or time, so two assets' moments
        interleave: documents 0 and 2 are one moment, 1 and 3 are another. Crossing —
        not merely scattered — is what breaks the tempting rule "consume up to the last
        document of the first N rows". Here that consumes document 1 while emitting only
        the row owning 0 and 2, so the moment owning 1 and 3 is not emitted on this page,
        and the next page starts at 3 with document 1 already behind it: s1 is never
        returned on ANY page, and every page still looks full and correctly ranked.

        An adjacent-pairs window cannot catch that — there the naive cut and the correct
        one coincide.
        """
        items = []
        for g in range(quads):
            base = g * 1_000_000
            left, right = f"a{2 * g}", f"a{2 * g + 1}"
            items.append(_obs(f"s{4 * g}", asset_id=left, start=base, end=base + 5000))
            items.append(_obs(f"s{4 * g + 1}", asset_id=right, start=base, end=base + 5000))
            items.append(_obs(f"s{4 * g + 2}", asset_id=left, start=base + 1000, end=base + 6000))
            items.append(_obs(f"s{4 * g + 3}", asset_id=right, start=base + 1000, end=base + 6000))
        return items

    def test_documents_consumed_is_not_the_row_count(self):
        outcome = merge_moments(self._window(20), limit=4)

        assert len(outcome.items) == 4
        assert outcome.documents_consumed == 8

    def test_the_cut_never_splits_a_moment(self):
        """Cutting mid-moment either drops a row whose documents were consumed — it is
        never shown, on any page — or shows a moment twice with different contributors."""
        outcome = merge_moments(self._window(20), limit=3)

        assert outcome.documents_consumed % 2 == 0
        assert outcome.contributor_count == outcome.documents_consumed

    def test_the_cut_waits_for_an_interleaved_moment_to_close(self):
        """Documents 1 and 2 belong to a moment that opens after, and closes before, the
        moment owning 0 and 3. Consuming them without emitting their row loses it."""
        outcome = merge_moments(self._interleaved(2), limit=1)

        assert outcome.documents_consumed == 4
        assert len(outcome.items) == 2
        assert outcome.contributor_count == 4

    @pytest.mark.parametrize("limit", [1, 2, 3, 5])
    def test_paging_an_interleaved_window_covers_every_document_exactly_once(self, limit):
        window = self._interleaved(5)

        seen = self._page_through(window, limit=limit)

        assert sorted(seen, key=lambda s: int(s[1:])) == [f"s{i}" for i in range(20)]
        assert len(seen) == len(set(seen)), "a document was returned on two pages"

    @pytest.mark.parametrize("limit", [1, 3, 4])
    def test_paging_adjacent_moments_covers_every_document_exactly_once(self, limit):
        window = self._window(20)

        seen = self._page_through(window, limit=limit)

        assert seen == [f"s{i}" for i in range(20)]

    @staticmethod
    def _page_through(window: list[dict], *, limit: int) -> list[str]:
        """Walk the whole window one page at a time, exactly as the route does."""
        seen: list[str] = []
        offset = 0
        while offset < len(window):
            outcome = merge_moments(window[offset:], limit=limit)
            assert outcome.documents_consumed > 0, "a page that consumes nothing loops forever"
            for row in outcome.items:
                contributors = row.get("contributors") or [row]
                seen.extend(c["segment_id"] for c in contributors)
            offset += outcome.documents_consumed
        return seen

    def test_an_incomplete_window_holds_its_trailing_row_back(self):
        """The last row may be missing a contributor that sits one document past the
        window. A moment on page 2 beats the same moment shown twice with different
        contributors."""
        outcome = merge_moments(self._window(4), limit=10, window_is_complete=False)

        assert len(outcome.items) == 1
        assert outcome.documents_consumed == 2

    def test_a_complete_window_emits_its_tail(self):
        """Nothing more is coming, so holding the tail back would strand it forever."""
        outcome = merge_moments(self._window(4), limit=10, window_is_complete=True)

        assert len(outcome.items) == 2
        assert outcome.documents_consumed == 4

    def test_a_page_may_exceed_the_limit_rather_than_lose_a_row(self):
        """One moment spanning the whole window cannot be cut. Over-emitting is
        cosmetic; dropping a result is not."""
        items = [_obs(f"s{i}", start=i * 100, end=i * 100 + 1000) for i in range(6)]

        outcome = merge_moments(items, max_span_seconds=30.0, limit=1)

        assert len(outcome.items) == 1
        assert outcome.contributor_count == 6

    def test_no_rows_consumes_the_whole_window(self):
        """An empty page that consumes nothing is an infinite loop in the caller."""
        assert merge_moments([], limit=10).documents_consumed == 0

    @pytest.mark.parametrize("limit", [1, 2, 3, 5, 7, 20, None])
    def test_every_limit_yields_a_cut_that_covers_a_whole_number_of_rows(self, limit):
        window = self._window(20)

        outcome = merge_moments(window, limit=limit)

        # Every consumed document belongs to an emitted row, and no emitted row reaches
        # past the cut — the two halves of "nothing lost, nothing repeated".
        assert outcome.contributor_count == outcome.documents_consumed


class TestTheOverlayIsWhatNoDocumentHolds:
    """The read path fetches page documents BY ID, and a merged row's id is its
    representative contributor's — so everything the merge synthesized has to travel with
    the row or the moment quietly becomes one ordinary segment again.
    """

    def test_a_merged_row_carries_its_span_and_its_contributors(self):
        merged = merge_moments(
            [
                _obs("s1", start=0, end=7000, score=4.0, namespace="audio.transcript"),
                _obs("s2", start=1000, end=6000, score=2.0, namespace="video.scenes"),
            ],
            max_span_seconds=30.0,
        ).items[0]

        overlay = overlay_of(merged)

        assert overlay["merged"] is True
        assert len(overlay["contributors"]) == 2
        assert overlay["contributing_namespaces"] == ["audio.transcript", "video.scenes"]
        assert (overlay["start_ms"], overlay["end_ms"]) == (0, 7000)

    def test_an_unmerged_row_has_no_overlay(self):
        """Its document IS the row, so an overlay would be a second copy of fields already
        being fetched — and `{}` on every row is payload spent on nothing."""
        alone = merge_moments([_obs("s1", start=0, end=1000)], max_span_seconds=30.0).items[0]

        assert overlay_of(alone) == {}

    def test_the_overlay_does_not_carry_the_score(self):
        """The fused score already rides on the result row, and the merge's max-of-
        contributors score is an INPUT to that fusion, not the output. Two writers for one
        field is how they drift — and the one that would win here is the pre-fusion one."""
        merged = merge_moments(
            [
                _obs("s1", start=0, end=7000, score=4.0),
                _obs("s2", start=1000, end=6000, score=2.0, namespace="video.scenes"),
            ],
            max_span_seconds=30.0,
        ).items[0]

        assert merged["score"] == 4.0
        assert "score" not in overlay_of(merged)


class TestTheOverlayCarriesAVectorLanesClipEvidence:
    """A semantic clip's interval is synthesized, so the overlay is where it belongs.

    A clip has no document of its own — the renderable document is the ASSET's — so
    "which moment matched" exists only as something retrieval computed. That is the
    definition of a synthesized field, and the overlay is the mechanism that survives the
    row cache and gets re-applied after the document is fetched back.

    The bug these pin: ``overlay_of`` used to return early unless the document was
    ``merged``. A single unmerged clip is the COMMON case, so the interval was computed on
    every semantic search, attached to the channel's document, discarded when the row was
    cached, and the row re-fetched as a bare asset. No error, no log — a semantic result
    simply could not say why it was a result.
    """

    def test_a_single_unmerged_clip_keeps_its_moment(self):
        """The case that was broken. `merged` is absent and the moment survives anyway."""
        evidence = {"score": 0.71, "startSeconds": 12.0, "endSeconds": 18.0, "clipCount": 1}

        assert overlay_of({"document_kind": "asset", MOMENT_KEY: evidence}) == {
            MOMENT_KEY: evidence
        }

    def test_an_unmerged_clip_keeps_its_INTERVAL_as_well_as_its_evidence(self):
        """Found live, on real data, after the evidence itself was already fixed.

        A semantic search returned nine rows; the three that had merged carried
        ``startMs``/``endMs`` and the other six carried ``null``. The interval was being
        copied only under ``merged`` — right for a transcript moment, whose own document
        holds its span, and wrong for a clip, whose span exists ONLY because retrieval
        computed it and whose asset document has no interval at all.

        The consequence was the full set: no seek, no highlight, and — because the client's
        guard requires a finite interval — those rows fell back to being keyed on the bare
        asset id, collapsing three distinct moments of one video into a single card.
        """
        overlay = overlay_of(
            {
                "document_kind": "asset",
                MOMENT_KEY: {"startSeconds": 22.5},
                "start_ms": 20_000,
                "end_ms": 30_000,
            }
        )

        assert (overlay["start_ms"], overlay["end_ms"]) == (20_000, 30_000)
        assert "merged" not in overlay, "an unmerged row must not claim to be merged"

    def test_a_row_with_neither_still_has_no_overlay(self):
        """The additive guarantee: a plain lexical row is untouched, so this change cannot
        put payload on the rows that never needed any."""
        assert overlay_of({"document_kind": "asset", "title": "x"}) == {}

    def test_a_merged_moment_that_also_matched_semantically_carries_both(self):
        """The two kinds of synthesis are independent, so a row can have both and neither
        may shadow the other — a merged transcript moment that a vector lane also retrieved
        needs its contributor list AND its clip evidence."""
        evidence = {"score": 0.6, "startSeconds": 1.0, "endSeconds": 2.0, "clipCount": 3}
        overlay = overlay_of(
            {
                "merged": True,
                "contributors": [{"segment_id": "s1"}],
                "contributing_namespaces": ["audio.transcript"],
                "start_ms": 1000,
                "end_ms": 2000,
                MOMENT_KEY: evidence,
            }
        )

        assert overlay["merged"] is True
        assert overlay["start_ms"] == 1000
        assert overlay[MOMENT_KEY] == evidence

    def test_a_merged_clip_moment_counts_its_own_clips_not_the_assets_total(self):
        """The card's "Merged from N segments" reads ``contributors``, so it must be per moment.

        Every clip of an asset carries the asset-wide ``clipCount`` (here 44). Two separate
        moments of that asset must each list only the clips merged into them; reading the
        asset total instead labelled a 5-second moment "Merged from 44 segments".
        """

        def clip(start: int, score: float) -> dict:
            return {
                "document_kind": "asset",
                "asset_id": "a1",
                "start_ms": start,
                "end_ms": start + 5_000,
                "score": score,
                MOMENT_KEY: {"startSeconds": start / 1000, "clipCount": 44},
            }

        outcome = merge_moments(
            [clip(0, 0.60), clip(5_000, 0.60), clip(10_000, 0.60), clip(90_000, 0.59)],
            max_span_seconds=30,
        )

        merged = [row for row in outcome.items if row.get("merged")]
        assert len(merged) == 1
        assert len(overlay_of(merged[0])["contributors"]) == 3
        single = [row for row in outcome.items if not row.get("merged")]
        assert len(single) == 1 and "contributors" not in overlay_of(single[0])
        assert outcome.contributor_count == 4

    def test_the_key_is_owned_by_the_domain(self):
        """``infra.vector_retrieval`` WRITES this key and this module decides it survives.
        Two declarations is how it came to be written and never read, so the writer imports
        the reader's constant rather than repeating the string."""
        from infra.vector_retrieval import MOMENT_KEY as WRITER_KEY

        assert WRITER_KEY is MOMENT_KEY
        assert MOMENT_KEY.startswith("_"), "computed, not stored — never a bindable field"
