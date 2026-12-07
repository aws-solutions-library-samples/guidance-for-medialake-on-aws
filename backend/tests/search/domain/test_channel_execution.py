"""Channel outcomes — the failure this module exists to make impossible.

Every assertion here is for a bug that returns **200 with a plausible page**:

* a channel that could not be reached contributing an empty list, which reads at every
  layer above exactly like a channel that matched nothing;
* a channel vanishing from the plan, which reads like a profile that never declared it;
* a partial result that does not say it is partial, so the user draws conclusions from
  half their library without knowing it;
* an all-failed fan-out answering "no results" — the one claim that cannot be made when
  nothing was searched.

The distinction that carries the whole design is the pair of cases at the bottom: an OK
channel with zero rows is **not** a degradation, and an unavailable channel is, even
though both contribute zero documents.

"""

from __future__ import annotations

import pytest
from domain.channel_execution import (
    NO_CHANNEL_DECLARED,
    AllChannelsUnavailable,
    ChannelFailureReason,
    ChannelSkipReason,
    ChannelState,
    channel_degradations,
    channel_ok,
    channel_skipped,
    channel_unavailable,
    is_partial,
    require_any_searched,
    searched_channels,
)
from domain.profile import DegradationKind


def _doc(doc_id: str) -> dict:
    return {"doc_id": doc_id, "document_kind": "asset", "asset_id": doc_id}


class TestAnOutcomeCannotMisrepresentItself:
    def test_an_ok_channel_is_searched(self):
        outcome = channel_ok("assets", "asset-search-read", documents=[_doc("a1")])
        assert outcome.searched is True
        assert outcome.state is ChannelState.OK

    def test_an_ok_channel_with_no_rows_is_still_searched(self):
        """The empty CORPUS case. It is a real answer and must not be confused with a
        channel that could not be asked — the two are byte-identical in the row count
        and opposite in meaning."""
        outcome = channel_ok("assets", "asset-search-read", documents=[])
        assert outcome.searched is True
        assert outcome.documents == ()

    def test_a_skipped_channel_carries_no_rows(self):
        outcome = channel_skipped(
            "vectors",
            "segment-search-read",
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE,
        )
        assert outcome.searched is False
        assert outcome.documents == ()
        assert outcome.state is ChannelState.SKIPPED

    def test_an_unavailable_channel_carries_no_rows(self):
        outcome = channel_unavailable(
            "segments", "segment-search-read", reason=ChannelFailureReason.INDEX_MISSING
        )
        assert outcome.searched is False
        assert outcome.documents == ()
        assert outcome.state is ChannelState.UNAVAILABLE

    def test_skipped_and_unavailable_are_distinct_states(self):
        """Different owners: a skip is a profile an administrator must change, an
        unavailability is an environment an operator must fix. Collapsing them routes
        every report to the wrong person half the time."""
        assert ChannelState.SKIPPED is not ChannelState.UNAVAILABLE
        assert ChannelState.SKIPPED.value != ChannelState.UNAVAILABLE.value


class TestPositionalAlignment:
    """Scores and sort tuples are read BY POSITION against the documents.

    A ragged pair raises IndexError on page 3 of one tenant's corpus and nowhere else,
    which is the hardest possible shape of bug to reproduce.
    """

    def test_short_scores_are_padded(self):
        outcome = channel_ok(
            "assets", "asset-search-read", documents=[_doc("a1"), _doc("a2")], scores=[9.1]
        )
        assert outcome.scores == (9.1, None)

    def test_short_sort_values_are_padded(self):
        outcome = channel_ok(
            "assets",
            "asset-search-read",
            documents=[_doc("a1"), _doc("a2")],
            sort_values=[[9.1, "a1"]],
        )
        assert outcome.sort_values == ([9.1, "a1"], None)

    def test_long_scores_are_truncated(self):
        outcome = channel_ok(
            "assets", "asset-search-read", documents=[_doc("a1")], scores=[9.1, 8.0, 7.0]
        )
        assert outcome.scores == (9.1,)

    def test_absent_scores_still_align(self):
        outcome = channel_ok("assets", "asset-search-read", documents=[_doc("a1"), _doc("a2")])
        assert len(outcome.scores) == len(outcome.documents)
        assert len(outcome.sort_values) == len(outcome.documents)


class TestThePlanEntry:
    def test_an_ok_entry_reports_what_it_returned(self):
        entry = channel_ok(
            "assets", "asset-search-read", documents=[_doc("a1")], total=42
        ).as_plan_entry()
        assert entry == {
            "channelId": "assets",
            "index": "asset-search-read",
            "state": "ok",
            "searched": True,
            "reason": None,
            "detail": None,
            "documents": 1,
            "total": 42,
        }

    def test_a_failed_entry_names_its_cause(self):
        entry = channel_unavailable(
            "segments",
            "segment-search-read",
            reason=ChannelFailureReason.INDEX_MISSING,
            detail="index_not_found_exception segment-search-read",
        ).as_plan_entry()
        assert entry["searched"] is False
        assert entry["state"] == "unavailable"
        assert entry["reason"] == "indexMissing"
        assert "segment-search-read" in entry["detail"]
        assert entry["documents"] == 0

    def test_searched_is_stated_not_left_to_be_derived(self):
        """Deriving it from a string comparison in every consumer is how one consumer
        gets it backwards."""
        entry = channel_skipped("v", "i", reason="x").as_plan_entry()
        assert "searched" in entry
        assert entry["searched"] is False


class TestNothingSearchedIsAnError:
    def test_one_ok_channel_is_enough(self):
        outcomes = [
            channel_ok("assets", "asset-search-read", documents=[_doc("a1")]),
            channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
        ]
        assert require_any_searched(outcomes) == tuple(outcomes)

    def test_an_ok_channel_with_zero_rows_is_enough(self):
        """The empty library answers the question. Raising here would turn an honest
        empty result into an outage report."""
        assert require_any_searched([channel_ok("assets", "asset-search-read", documents=[])])

    def test_every_channel_unavailable_raises(self):
        with pytest.raises(AllChannelsUnavailable):
            require_any_searched(
                [
                    channel_unavailable("assets", "asset-search-read", reason="indexMissing"),
                    channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
                ]
            )

    def test_every_channel_skipped_raises(self):
        """A profile whose every lane is structurally unrunnable cannot answer either.
        Returning an empty page would report a misconfigured profile as an empty
        corpus."""
        with pytest.raises(AllChannelsUnavailable):
            require_any_searched(
                [channel_skipped("vectors", "segment-search-read", reason="semantic")]
            )

    def test_no_channels_at_all_raises(self):
        with pytest.raises(AllChannelsUnavailable) as exc:
            require_any_searched([])
        assert NO_CHANNEL_DECLARED in str(exc.value)

    def test_the_error_names_every_channel_and_cause(self):
        """ "Search is unavailable" alone leaves an operator with nothing to check."""
        with pytest.raises(AllChannelsUnavailable) as exc:
            require_any_searched(
                [
                    channel_unavailable("assets", "asset-search-read", reason="indexMissing"),
                    channel_skipped("vectors", "segment-search-read", reason="semanticOff"),
                ]
            )
        message = str(exc.value)
        assert "assets=indexMissing" in message
        assert "vectors=semanticOff" in message
        assert exc.value.reasons == ("indexMissing", "semanticOff")

    def test_the_error_carries_the_per_channel_breakdown(self):
        error = AllChannelsUnavailable(
            [channel_unavailable("assets", "asset-search-read", reason="indexMissing")]
        )
        assert error.as_dict() == {
            "channels": [
                {
                    "channelId": "assets",
                    "index": "asset-search-read",
                    "state": "unavailable",
                    "searched": False,
                    "reason": "indexMissing",
                    "detail": None,
                    "documents": 0,
                    "total": 0,
                }
            ]
        }


class TestPartialityIsAnnounced:
    def test_a_full_fan_out_is_not_partial(self):
        assert (
            is_partial(
                [
                    channel_ok("assets", "asset-search-read", documents=[_doc("a1")]),
                    channel_ok("segments", "segment-search-read", documents=[]),
                ]
            )
            is False
        )

    def test_one_missing_channel_makes_it_partial(self):
        assert (
            is_partial(
                [
                    channel_ok("assets", "asset-search-read", documents=[_doc("a1")]),
                    channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
                ]
            )
            is True
        )

    def test_a_skipped_channel_also_makes_it_partial(self):
        assert is_partial(
            [channel_ok("a", "i", documents=[]), channel_skipped("v", "i", reason="x")]
        )

    def test_searched_channels_preserves_order(self):
        outcomes = [
            channel_ok("segments", "segment-search-read", documents=[]),
            channel_unavailable("entities", "entity-search-read", reason="indexMissing"),
            channel_ok("assets", "asset-search-read", documents=[]),
        ]
        assert [o.channel_id for o in searched_channels(outcomes)] == ["segments", "assets"]


class TestDegradations:
    def test_a_full_fan_out_degrades_nothing(self):
        assert channel_degradations([channel_ok("assets", "asset-search-read", documents=[])]) == ()

    def test_an_empty_ok_channel_is_not_a_degradation(self):
        """THE distinction. Both an empty OK channel and an unavailable one contribute
        zero documents; only one of them is a fault, and reporting both would train a
        reader to ignore the report."""
        assert channel_degradations([channel_ok("assets", "asset-search-read", documents=[])]) == ()

    def test_an_unavailable_channel_degrades(self):
        (degradation,) = channel_degradations(
            [
                channel_ok("assets", "asset-search-read", documents=[_doc("a1")]),
                channel_unavailable(
                    "segments", "segment-search-read", reason=ChannelFailureReason.INDEX_MISSING
                ),
            ]
        )
        assert degradation.kind is DegradationKind.CHANNEL_UNAVAILABLE
        assert degradation.reason == "indexMissing"
        assert degradation.channel_id == "segments"
        assert degradation.feature == "channel"

    def test_it_names_the_channel_and_not_a_field(self):
        """A channel is not a field, and a report keyed by `fieldId` sends a reader
        looking for a field binding that does not exist."""
        (degradation,) = channel_degradations(
            [
                channel_ok("assets", "asset-search-read", documents=[]),
                channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
            ]
        )
        assert degradation.as_dict()["channelId"] == "segments"
        assert degradation.as_dict()["fieldId"] is None

    def test_it_is_user_visible(self):
        """The person reading the results is the one drawing conclusions from them, so
        "some of your library was not searched" has to reach THEM — an admin-only
        degradation would tell the wrong person."""
        (degradation,) = channel_degradations(
            [
                channel_ok("assets", "asset-search-read", documents=[]),
                channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
            ]
        )
        assert degradation.user_visible is True

    def test_a_stateless_reason_falls_back_to_the_state(self):
        """A channel that failed without a reason still degrades. Emitting an empty
        reason would produce a degradation that says nothing, which is worse than one
        that says only "unavailable"."""
        (degradation,) = channel_degradations([channel_unavailable("segments", "i", reason="")])
        assert degradation.reason == "unavailable"

    def test_a_default_detail_says_the_results_are_partial(self):
        (degradation,) = channel_degradations(
            [channel_unavailable("segments", "seg-read", reason="x")]
        )
        assert "partial" in degradation.detail
        assert "segments" in degradation.detail

    def test_one_degradation_per_missing_channel(self):
        degradations = channel_degradations(
            [
                channel_ok("assets", "asset-search-read", documents=[]),
                channel_unavailable("segments", "segment-search-read", reason="indexMissing"),
                channel_skipped("vectors", "segment-search-read", reason="semanticOff"),
            ]
        )
        assert [d.channel_id for d in degradations] == ["segments", "vectors"]


def test_requested_skips_are_recorded_but_not_shown_and_real_ones_are():
    """The zero state listed "semantic retrieval was not requested" for a search the reader
    ran keyword-only on purpose. Expected skips stay in the plan, hidden from the reader."""
    from domain.channel_execution import (
        ChannelSkipReason,
        channel_degradations,
        channel_skipped,
        channel_unavailable,
    )

    degradations = channel_degradations(
        (
            channel_skipped("v", "i", reason=ChannelSkipReason.SEMANTIC_NOT_REQUESTED.value),
            channel_skipped("e", "i", reason=ChannelSkipReason.TYPE_NOT_REQUESTED.value),
            channel_skipped(
                "x", "i", reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value
            ),
            channel_unavailable("y", "i", reason="indexNotFound"),
        )
    )
    visible = {d.channel_id: d.user_visible for d in degradations}
    assert visible == {"v": False, "e": False, "x": True, "y": True}
