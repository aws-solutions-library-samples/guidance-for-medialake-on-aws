"""Tests for the failed-message inbox's filtering, grouping and eligibility rules.

The eligibility rules are the ones that matter most. Each exists because the
alternative is worse than a refusal, and two of them prevent outcomes that would be
actively harmful rather than merely unhelpful:

- replaying a **truncated** payload looks like success and produces a silently wrong
  result downstream;
- replaying a **terminal** item undoes an operator's decision without recording it.

So these are tested from the operator's side: is the action offered, and does the
refusal say enough to act on?
"""

from __future__ import annotations

from domain.inbox import (
    MAX_BULK_ITEMS,
    collapse_into_groups,
    explain_discard_refusal,
    explain_replay_refusal,
    is_discardable,
    is_replayable,
    matches_filter,
    matches_search,
    normalize_filter,
    summarize_results,
    within_time_window,
)


def _item(**overrides):
    base = {
        "SK": "DLQEVENT#entities#processing#abc123",
        "status": "pending",
        "domain": "entities",
        "error_code": "ASSET_NOT_FOUND",
        "severity": "HIGH",
        "retryability": "terminal",
        "failure_class": "processing",
        "queue_name": "ml2-dev-entities-index-dlq",
        "dlq_kind": "redrive",
        "replay_target_url": "https://sqs.us-east-1.amazonaws.com/1/ml2-dev-entities-index",
        "original_message": '{"detail":{"assetId":"a-1"}}',
        "payload_truncated": False,
        "first_seen_at": "2026-07-01T00:00:00+00:00",
        "last_seen_at": "2026-07-02T00:00:00+00:00",
    }
    base.update(overrides)
    return base


class TestReplayEligibility:
    def test_a_healthy_pending_item_is_replayable(self):
        assert is_replayable(_item()) is True
        assert explain_replay_refusal(_item()) is None

    def test_a_lambda_failure_destination_is_not_replayable(self):
        """There is no partner queue, so replay is not hard — it is undefined.
        Attempting it would either error obscurely or send the payload somewhere
        arbitrary."""
        refusal = explain_replay_refusal(_item(dlq_kind="lambda-failure"))
        assert refusal is not None
        assert "no source queue" in refusal

    def test_an_eventsv2_delivery_failure_record_is_not_replayable(self):
        """The record names the event; it is not the event. Re-sending it would hand
        a consumer a failure record as if it were a domain event."""
        refusal = explain_replay_refusal(
            _item(dlq_kind="delivery-failure", replay_target_url="https://q/x")
        )
        assert refusal is not None
        assert "does not contain the event" in refusal

    def test_a_truncated_payload_is_not_replayable(self):
        """The most dangerous outcome this feature could have: replaying 128 KB of a
        400 KB batch would look like a successful replay and produce a silently wrong
        result downstream."""
        refusal = explain_replay_refusal(_item(payload_truncated=True))
        assert refusal is not None
        assert "truncated" in refusal

    def test_a_discarded_item_is_not_replayable(self):
        """Replaying it would undo an operator's decision without recording that it
        was undone."""
        refusal = explain_replay_refusal(_item(status="discarded"))
        assert refusal is not None
        assert "discarded" in refusal

    def test_a_resolved_item_is_not_replayable(self):
        assert is_replayable(_item(status="resolved")) is False

    def test_an_in_flight_replay_is_not_replayed_again(self):
        refusal = explain_replay_refusal(_item(status="replaying"))
        assert refusal is not None
        assert "already in flight" in refusal

    def test_a_missing_replay_target_is_not_replayable(self):
        """Its dead-letter queue carried no replay-target tag, or the queue is gone."""
        assert is_replayable(_item(replay_target_url="")) is False
        assert is_replayable(_item(replay_target_url="   ")) is False

    def test_a_missing_payload_is_not_replayable(self):
        assert is_replayable(_item(original_message="")) is False
        assert is_replayable(_item(original_message=None)) is False

    def test_every_refusal_explains_itself(self):
        """A bare False is what makes an operator retry harder and then work around
        the tool."""
        for overrides in (
            {"dlq_kind": "lambda-failure"},
            {"payload_truncated": True},
            {"status": "discarded"},
            {"status": "replaying"},
            {"replay_target_url": ""},
            {"original_message": ""},
        ):
            refusal = explain_replay_refusal(_item(**overrides))
            assert refusal and len(refusal) > 20, overrides


class TestDiscardEligibility:
    def test_a_pending_item_is_discardable(self):
        assert is_discardable(_item()) is True

    def test_discard_works_where_replay_does_not(self):
        """Its whole purpose is closing out a failure that cannot be recovered, so it
        needs neither a target queue nor an intact payload."""
        for overrides in (
            {"dlq_kind": "lambda-failure"},
            {"payload_truncated": True},
            {"replay_target_url": ""},
            {"original_message": ""},
        ):
            item = _item(**overrides)
            assert is_replayable(item) is False, overrides
            assert is_discardable(item) is True, overrides

    def test_an_in_flight_replay_can_still_be_discarded(self):
        """Otherwise a failed replay that left an item in ``replaying`` would be
        unreachable by any operator action."""
        assert is_discardable(_item(status="replaying")) is True

    def test_a_terminal_item_is_not_discardable_again(self):
        assert is_discardable(_item(status="discarded")) is False
        assert is_discardable(_item(status="resolved")) is False
        assert explain_discard_refusal(_item(status="resolved")) is not None


class TestFiltering:
    def test_recognised_keys_are_kept(self):
        assert normalize_filter({"domain": "entities", "severity": "HIGH"}) == {
            "domain": "entities",
            "severity": "HIGH",
        }

    def test_unknown_keys_are_dropped_not_rejected(self):
        """A filter is a narrowing hint from a UI that may be a version ahead. Failing
        the request would break the inbox during a rollout; ignoring the key only
        widens the result set, which is visible."""
        assert normalize_filter({"domain": "entities", "bogus": "x"}) == {"domain": "entities"}

    def test_empty_values_are_dropped(self):
        assert normalize_filter({"domain": "", "severity": None}) == {}

    def test_no_filter_matches_everything(self):
        assert matches_filter(_item(), None) is True
        assert matches_filter(_item(), {}) is True

    def test_clauses_are_anded(self):
        item = _item()
        assert matches_filter(item, {"domain": "entities", "severity": "HIGH"}) is True
        assert matches_filter(item, {"domain": "entities", "severity": "LOW"}) is False

    def test_the_camel_case_wire_key_maps_to_the_stored_attribute(self):
        assert matches_filter(_item(), {"errorCode": "ASSET_NOT_FOUND"}) is True
        assert matches_filter(_item(), {"failureClass": "processing"}) is True

    def test_a_time_window_uses_last_seen(self):
        item = _item(last_seen_at="2026-07-05T00:00:00+00:00")
        assert within_time_window(item, "2026-07-01T00:00:00+00:00") is True
        assert within_time_window(item, "2026-07-10T00:00:00+00:00") is False

    def test_no_window_is_open_ended(self):
        assert within_time_window(_item(), None) is True

    def test_the_window_falls_back_to_first_seen(self):
        item = _item(last_seen_at="")
        assert within_time_window(item, "2026-06-01T00:00:00+00:00") is True


class TestSearch:
    """The free-text search, deliberately looser than the exact filters: a search
    box is a human typing "asset" from memory, and exact-equality matching there
    returned nothing while forty-four matching failures sat in the store."""

    def test_a_substring_of_the_error_code_matches(self):
        assert matches_search(_item(), "ASSET") is True

    def test_matching_is_case_insensitive(self):
        assert matches_search(_item(), "asset_not_found") is True
        assert matches_search(_item(), "Asset") is True

    def test_the_queue_name_is_searched_too(self):
        assert matches_search(_item(), "index-dlq") is True

    def test_fields_are_ored_not_anded(self):
        """ "Error code or queue" — a term matching either is a hit."""
        assert matches_search(_item(queue_name="zzz"), "asset") is True
        assert matches_search(_item(error_code="ZZZ"), "index-dlq") is True

    def test_a_missing_term_matches_everything(self):
        assert matches_search(_item(), None) is True
        assert matches_search(_item(), "   ") is True

    def test_a_term_matching_nothing_is_a_miss(self):
        assert matches_search(_item(), "nomatch") is False

    def test_other_fields_are_not_searched(self):
        """Severity, domain and friends have their own exact filters; letting the
        free text hit them would make "high" match every HIGH-severity failure."""
        assert matches_search(_item(), "HIGH") is False


class TestGrouping:
    def test_identical_failures_collapse_into_one_row(self):
        """The whole reason the inbox leads with groups: 44 rows of ASSET_NOT_FOUND
        is one problem, and an inbox that shows 44 gets abandoned."""
        items = [_item(SK=f"DLQEVENT#entities#processing#{i}") for i in range(44)]
        groups = collapse_into_groups(items)
        assert len(groups) == 1
        assert groups[0].count == 44

    def test_different_error_codes_are_different_groups(self):
        groups = collapse_into_groups([_item(), _item(error_code="TIMEOUT")])
        assert len(groups) == 2

    def test_the_same_code_in_different_domains_is_not_one_group(self):
        """A domain is who has to fix it, so merging across domains would put the
        problem on nobody's desk."""
        groups = collapse_into_groups([_item(), _item(domain="assets")])
        assert len(groups) == 2

    def test_a_group_reports_how_many_are_actually_replayable(self):
        """Shown separately from the count so an operator sees "44 failures, 12
        replayable" before pressing anything, not from the results afterwards."""
        items = [_item(SK=f"DLQEVENT#entities#processing#{i}") for i in range(3)]
        items.append(_item(SK="DLQEVENT#entities#processing#x", payload_truncated=True))
        group = collapse_into_groups(items)[0]
        assert group.count == 4
        assert group.replayable_count == 3

    def test_a_group_takes_the_worst_severity_of_its_members(self):
        """A group is as urgent as its most urgent member."""
        items = [_item(severity="LOW"), _item(severity="CRITICAL"), _item(severity="MEDIUM")]
        assert collapse_into_groups(items)[0].severity == "CRITICAL"

    def test_an_unrecognised_severity_does_not_escalate_a_group(self):
        """A typo in one item should not make the whole group look critical."""
        items = [_item(severity="MEDIUM"), _item(severity="BANANA")]
        assert collapse_into_groups(items)[0].severity == "MEDIUM"

    def test_a_group_spans_the_full_time_range_of_its_members(self):
        items = [
            _item(first_seen_at="2026-07-05T00:00:00+00:00", last_seen_at="2026-07-05T00:00:00Z"),
            _item(first_seen_at="2026-07-01T00:00:00+00:00", last_seen_at="2026-07-09T00:00:00Z"),
        ]
        group = collapse_into_groups(items)[0]
        assert group.first_seen_at == "2026-07-01T00:00:00+00:00"
        assert group.last_seen_at == "2026-07-09T00:00:00Z"

    def test_groups_sort_worst_severity_first(self):
        """Not by count. Sorting by size would put a large batch of low-severity noise
        above a single critical failure."""
        items = [
            _item(error_code="A", severity="LOW"),
            _item(error_code="B", severity="CRITICAL"),
            _item(error_code="C", severity="MEDIUM"),
        ]
        assert [g.error_code for g in collapse_into_groups(items)] == ["B", "C", "A"]

    def test_within_one_severity_the_most_recent_comes_first(self):
        items = [
            _item(error_code="OLD", last_seen_at="2026-07-01T00:00:00Z"),
            _item(error_code="NEW", last_seen_at="2026-07-09T00:00:00Z"),
        ]
        assert [g.error_code for g in collapse_into_groups(items)] == ["NEW", "OLD"]

    def test_a_group_id_round_trips_to_its_signature(self):
        from shared_utilities.dlq_events import parse_group_id

        group = collapse_into_groups([_item()])[0]
        assert parse_group_id(group.group_id) == ("entities", "ASSET_NOT_FOUND")

    def test_no_items_is_no_groups(self):
        assert collapse_into_groups([]) == []

    def test_the_dict_projection_carries_every_field(self):
        payload = collapse_into_groups([_item()])[0].to_dict()
        assert set(payload) == {
            "group_id",
            "domain",
            "error_code",
            "count",
            "replayable_count",
            "severity",
            "first_seen_at",
            "last_seen_at",
        }


class TestSummaries:
    def test_every_outcome_is_counted(self):
        """A bulk action that reports only its successes is how an operator comes to
        believe a backlog was cleared when a third of it was not."""
        results = [
            {"outcome": "replayed"},
            {"outcome": "replayed"},
            {"outcome": "skipped"},
            {"outcome": "failed"},
            {"outcome": "discarded"},
        ]
        assert summarize_results(results) == {
            "total": 5,
            "replayed": 2,
            "discarded": 1,
            "skipped": 1,
            "failed": 1,
        }

    def test_an_empty_result_set_is_all_zeroes(self):
        assert summarize_results([]) == {
            "total": 0,
            "replayed": 0,
            "discarded": 0,
            "skipped": 0,
            "failed": 0,
        }

    def test_an_unknown_outcome_still_counts_toward_the_total(self):
        """So the parts cannot silently fail to add up to the whole."""
        summary = summarize_results([{"outcome": "teleported"}])
        assert summary["total"] == 1
        assert sum(v for k, v in summary.items() if k != "total") == 0

    def test_a_result_cannot_inflate_the_total_field(self):
        """``total`` is derived from the list length, so an outcome literally named
        "total" must not be able to increment it."""
        assert summarize_results([{"outcome": "total"}])["total"] == 1


class TestBulkCap:
    def test_the_cap_matches_the_connector_inbox(self):
        """An operator's mental model of "act on everything matching" should not
        change depending on which inbox they are looking at."""
        assert MAX_BULK_ITEMS == 500
