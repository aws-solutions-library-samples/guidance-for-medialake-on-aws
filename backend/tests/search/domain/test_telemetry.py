"""Query → impression → click documents.

The telemetry acceptance is exactly two sentences: a query issued in the UI produces one impression
record listing the returned row ids and their positions, and a click produces a record joinable
to it. So the assertions that matter are the join axis, the positions, and the two things a
client must never be able to decide for itself — its tenant and its clock.

The rest guards a property peculiar to this stream: **the write is fire-and-forget**, so a
malformed document is invisible at runtime. Nothing downstream will notice a dropped field, which
is why the normalization is pinned here rather than left to be discovered when someone tries to
grade the data.

"""

from __future__ import annotations

import pytest
from domain.telemetry import (
    KIND_CLICK,
    KIND_IMPRESSION,
    MAX_QUERY_CHARS,
    MAX_ROWS,
    build_event,
)


def _impression(**over):
    body = {
        "impressionId": "imp-1",
        "query": "sunset concert",
        "rows": [
            {"docId": "a1", "position": 0, "documentKind": "asset"},
            {"docId": "s1", "position": 1, "documentKind": "segment"},
        ],
        "matchedDocuments": 42,
        **over,
    }
    return build_event(kind=KIND_IMPRESSION, tenant_id="t-1", user_id="u-1", body=body)


def _click(**over):
    body = {"impressionId": "imp-1", "docId": "a1", "position": 0, **over}
    return build_event(kind=KIND_CLICK, tenant_id="t-1", user_id="u-1", body=body)


class TestPhase0Acceptance:
    def test_an_impression_lists_the_returned_rows_and_their_positions(self):
        doc = _impression()
        assert doc["kind"] == KIND_IMPRESSION
        assert doc["rows"] == [
            {"doc_id": "a1", "position": 0, "document_kind": "asset"},
            {"doc_id": "s1", "position": 1, "document_kind": "segment"},
        ]
        assert doc["row_count"] == 2

    def test_a_click_is_joinable_to_its_impression(self):
        impression = _impression()
        click = _click()
        assert click["impression_id"] == impression["impression_id"]
        assert click["kind"] == KIND_CLICK
        assert click["position"] == 0

    def test_every_event_carries_a_unique_id(self):
        assert _impression()["event_id"] != _impression()["event_id"]


class TestTheClientCannotDecideTheseFields:
    def test_tenant_comes_from_the_context_not_the_body(self):
        """A client naming its own tenant on a fire-and-forget write could put judgement data in
        another tenant's stream with nothing anywhere to surface it."""
        doc = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-real",
            user_id="u-1",
            body={"impressionId": "imp-1", "tenant_id": "t-attacker", "tenantId": "t-attacker"},
        )
        assert doc["tenant_id"] == "t-real"

    def test_user_comes_from_the_context(self):
        doc = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id="u-real",
            body={"impressionId": "imp-1", "user_id": "u-spoof"},
        )
        assert doc["user_id"] == "u-real"

    def test_an_anonymous_context_simply_omits_the_user(self):
        doc = build_event(
            kind=KIND_IMPRESSION, tenant_id="t-1", user_id=None, body={"impressionId": "imp-1"}
        )
        assert "user_id" not in doc

    def test_timestamps_are_server_stamped(self):
        """A client clock is not a timeline you can order events on."""
        doc = _impression(occurred_at="1999-01-01T00:00:00Z")
        assert doc["occurred_at"].startswith("20")
        assert doc["ingested_at"].startswith("20")


class TestABodyThatCannotDescribeAnEventIsDropped:
    """`None` rather than an exception: the caller answers 202 either way, because a client
    cannot fix a telemetry rejection and a 400 would train it to retry a write that is on no
    critical path."""

    def test_an_unknown_kind(self):
        assert build_event(kind="hover", tenant_id="t-1", user_id="u", body={}) is None

    def test_a_missing_kind(self):
        assert build_event(kind="", tenant_id="t-1", user_id="u", body={}) is None

    @pytest.mark.parametrize("kind", [KIND_IMPRESSION, KIND_CLICK])
    def test_a_missing_impression_id_on_either_kind(self, kind):
        # Without the join axis an impression matches no clicks and a click matches nothing.
        assert build_event(kind=kind, tenant_id="t-1", user_id="u", body={}) is None

    def test_a_click_with_no_doc_id(self):
        assert _click(docId=None) is None

    def test_a_click_with_no_position(self):
        """Position bias means an unpositioned click is worse than no click: it would be counted
        in a CTR that no longer knows where it happened."""
        assert _click(position=None) is None

    def test_a_click_at_position_zero_is_kept(self):
        # Guard against a falsiness bug: position 0 is the top result, the most important one.
        assert _click(position=0)["position"] == 0

    def test_a_boolean_is_not_a_position(self):
        # `bool` is an `int` in Python, so `True` would otherwise record as position 1.
        assert _click(position=True) is None


class TestZeroResultsAreRecorded:
    def test_an_impression_with_no_rows_is_kept_and_says_so(self):
        """The single most useful signal in this stream — a search that found nothing."""
        doc = _impression(rows=[])
        assert doc["rows"] == []
        assert doc["row_count"] == 0

    def test_missing_rows_entirely_is_still_an_impression(self):
        doc = _impression(rows=None)
        assert doc["row_count"] == 0


class TestRowNormalization:
    def test_a_row_without_a_doc_id_or_position_is_dropped(self):
        doc = _impression(
            rows=[
                {"docId": "a1", "position": 0},
                {"position": 1},
                {"docId": "a3"},
                {"docId": "a4", "position": 3},
            ]
        )
        assert [r["doc_id"] for r in doc["rows"]] == ["a1", "a4"]

    def test_row_count_reports_what_survived_not_what_was_sent(self):
        """An analysis reading `row_count` must never be counting rows that are not there."""
        doc = _impression(rows=[{"docId": "a1", "position": 0}, {"nonsense": True}])
        assert doc["row_count"] == 1

    def test_snake_case_row_keys_are_accepted_too(self):
        doc = _impression(rows=[{"doc_id": "a1", "position": 0, "document_kind": "asset"}])
        assert doc["rows"] == [{"doc_id": "a1", "position": 0, "document_kind": "asset"}]

    def test_rows_are_capped(self):
        many = [{"docId": f"a{i}", "position": i} for i in range(MAX_ROWS + 50)]
        assert _impression(rows=many)["row_count"] == MAX_ROWS

    def test_a_non_list_rows_value_does_not_raise(self):
        assert _impression(rows="nope")["row_count"] == 0


class TestQueryText:
    def test_is_recorded(self):
        assert _impression()["query"] == "sunset concert"

    def test_is_truncated_to_the_keyword_limit(self):
        """Beyond `ignore_above` the value indexes as text but vanishes from the keyword
        sub-field, so it would be readable and un-aggregatable with nothing saying so."""
        doc = _impression(query="x" * (MAX_QUERY_CHARS + 100))
        assert len(doc["query"]) == MAX_QUERY_CHARS

    def test_an_empty_query_is_omitted_rather_than_stored_blank(self):
        assert "query" not in _impression(query="   ")


class TestTheStageSummary:
    PLAN = {
        "profile": {"profileId": "sp-content", "revision": 3},
        "searchMode": "keyword",
        "semantic": {"requested": True, "applied": False},
        "sort": {"field": "relevance", "order": "desc"},
        "pagination": {"regime": "materialized"},
        "channels": [
            {"channelId": "assets", "status": "ok"},
            {"channelId": "moments", "status": "skipped"},
            {"channelId": "vectors", "status": "failed"},
        ],
        "fusion": {"strategy": "rrf"},
        "rerank": {"applied": False},
        # The wire shape `DiversityOutcome.as_plan_entry` emits. This fixture used to say
        # `suppressed`, mirroring the reader's typo, so the test passed while every real
        # impression recorded nothing.
        "diversity": {"maxRowsPerAsset": 3, "rowsSuppressed": 7, "assetsCapped": []},
        "degradations": [
            {"kind": "fieldNotProvisioned"},
            {"kind": "fieldNotProvisioned"},
            {"kind": "targetUnavailable"},
        ],
        "filters": {"values": {"fld-tags": ["live"]}, "ranges": {"fld-duration": {"gte": "5"}}},
    }

    def test_flattens_the_axes_phase_0_names(self):
        doc = _impression(searchPlan=self.PLAN)
        assert doc["profile_id"] == "sp-content"
        assert doc["profile_revision"] == 3
        assert doc["search_mode"] == "keyword"
        assert doc["fusion_strategy"] == "rrf"
        assert doc["rerank_applied"] is False
        assert doc["diversity_suppressed"] == 7
        assert doc["pagination_regime"] == "materialized"

    def test_records_semantic_requested_versus_applied(self):
        """The only evidence that a semantic search came back keyword-only."""
        doc = _impression(searchPlan=self.PLAN)
        assert doc["semantic_requested"] is True
        assert doc["semantic_applied"] is False

    def test_records_channel_IDS_not_counts(self):
        """ "Two channels ran" cannot tell you WHICH lane stopped contributing, which is the
        question a relevance regression actually poses."""
        doc = _impression(searchPlan=self.PLAN)
        assert doc["channels_dispatched"] == ["assets"]
        assert doc["channels_skipped"] == ["moments", "vectors"]

    def test_de_duplicates_and_sorts_degradation_kinds(self):
        # The same kind on four facets is one fact about the search; a stable order keeps two
        # identical searches comparable.
        doc = _impression(searchPlan=self.PLAN)
        assert doc["degradation_kinds"] == ["fieldNotProvisioned", "targetUnavailable"]

    def test_records_which_fields_were_filtered_on(self):
        doc = _impression(searchPlan=self.PLAN)
        assert doc["filter_field_ids"] == ["fld-duration", "fld-tags"]

    def test_a_click_carries_the_same_summary_so_it_stands_alone(self):
        doc = _click(searchPlan=self.PLAN)
        assert doc["profile_id"] == "sp-content"
        assert doc["fusion_strategy"] == "rrf"

    def test_an_absent_plan_is_not_an_error(self):
        doc = _impression(searchPlan=None)
        assert "fusion_strategy" not in doc
        assert doc["kind"] == KIND_IMPRESSION

    def test_a_non_mapping_plan_is_ignored_rather_than_raising(self):
        assert _impression(searchPlan="nonsense")["kind"] == KIND_IMPRESSION

    def test_reads_the_suppression_count_the_cap_actually_emits(self):
        """Pinned to the producer, not to a hand-written fixture: the reader and its fixture
        once agreed on a key (`suppressed`) the cap never wrote, so the test passed while
        every recorded impression said the cap removed nothing."""
        from domain.diversity import apply_diversity_cap

        rows = [{"asset_id": "a1", "doc_id": f"s{i}"} for i in range(5)]
        entry = apply_diversity_cap(rows, max_rows_per_asset=2).as_plan_entry(max_rows_per_asset=2)
        doc = _impression(searchPlan={"diversity": {**entry, "applied": True}})
        assert doc["diversity_suppressed"] == 3

    def test_a_stage_that_did_not_run_is_absent_rather_than_zero(self):
        """Recording `0` suppressions for a diversity pass that never ran would be a measurement
        of something that did not happen."""
        doc = _impression(searchPlan={"searchMode": "keyword"})
        assert "diversity_suppressed" not in doc
        assert "rerank_applied" not in doc


class TestReformulationChain:
    """The one telemetry metric that needs more than a single search's record.

    "Search effectiveness — lower reformulation is better" compares CONSECUTIVE queries by one
    person, which the server cannot reconstruct: timestamps cannot tell two users searching at
    once from one user rephrasing. So the chain arrives from the client, and what is pinned here
    is that it arrives intact and that a caller which does not send it is unaffected.
    """

    def test_the_chain_fields_reach_the_document(self):
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id="u-1",
            body=_impression(
                searchSessionId="sess-1",
                querySequence=2,
                previousQuery="sunset",
            ),
        )
        assert event["search_session_id"] == "sess-1"
        assert event["query_sequence"] == 2
        assert event["previous_query"] == "sunset"

    def test_sequence_zero_is_recorded(self):
        """The FIRST search in a chain is the baseline every reformulation is measured against.

        Treating its sequence as falsy would leave every chain looking like it began at its
        second query, which understates reformulation by exactly one per chain.
        """
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id=None,
            body=_impression(searchSessionId="sess-1", querySequence=0),
        )
        assert event["query_sequence"] == 0

    def test_a_click_carries_the_chain_too(self):
        """A click is what makes a chain SUCCESSFUL, so it has to be locatable in one."""
        event = build_event(
            kind=KIND_CLICK,
            tenant_id="t-1",
            user_id="u-1",
            body=_click(searchSessionId="sess-1", querySequence=1, previousQuery="sunset"),
        )
        assert event["search_session_id"] == "sess-1"
        assert event["query_sequence"] == 1
        assert event["previous_query"] == "sunset"

    def test_a_caller_that_sends_no_chain_is_unaffected(self):
        """The write is fire-and-forget, so a mandatory field here would silently drop events.

        The interface agent calls this route too, and it does not have a browser tab.
        """
        event = build_event(
            kind=KIND_IMPRESSION, tenant_id="t-1", user_id="u-1", body=_impression()
        )
        assert "search_session_id" not in event
        assert "query_sequence" not in event
        assert "previous_query" not in event

    def test_snake_case_is_accepted_for_each_field(self):
        """Same tolerance the rest of this module already extends to `doc_id` / `document_kind`."""
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id=None,
            body=_impression(
                search_session_id="sess-2", query_sequence=3, previous_query="concert"
            ),
        )
        assert event["search_session_id"] == "sess-2"
        assert event["query_sequence"] == 3
        assert event["previous_query"] == "concert"

    @pytest.mark.parametrize("bad", [-1, True, "2", 1.5, None])
    def test_an_unusable_sequence_is_dropped_rather_than_coerced(self, bad):
        """A negative sorts before the real first query; a bool records `True` as sequence 1.

        Both are plausible wrong numbers, which is worse than an absent field on a stream nobody
        watches at runtime.
        """
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id=None,
            body=_impression(searchSessionId="sess-1", querySequence=bad),
        )
        assert "query_sequence" not in event

    def test_a_long_previous_query_is_truncated_like_the_query_itself(self):
        """Same `ignore_above` on the keyword sub-field, so the same ceiling applies.

        Past it the value would be readable as `text` and silently missing from aggregations —
        worse than truncated, because nothing would say so.
        """
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id=None,
            body=_impression(previousQuery="x" * (MAX_QUERY_CHARS + 50)),
        )
        assert len(event["previous_query"]) == MAX_QUERY_CHARS

    def test_a_blank_previous_query_is_absent_not_empty(self):
        """The first search in a chain follows nothing, and `""` would claim it followed a blank
        search — a distinction a reformulation analysis turns on."""
        event = build_event(
            kind=KIND_IMPRESSION,
            tenant_id="t-1",
            user_id=None,
            body=_impression(searchSessionId="sess-1", querySequence=0, previousQuery="   "),
        )
        assert "previous_query" not in event


class TestScopeFields:
    """What the page searched and how the reader got there."""

    def test_are_recorded_on_an_impression(self):
        event = _impression(
            scope="assets",
            scopeSource="profile",
            transitionOrigin="edit",
            railRowsRemoved=2,
        )
        assert event["scope"] == "assets"
        assert event["scope_source"] == "profile"
        assert event["transition_origin"] == "edit"
        assert event["rail_rows_removed"] == 2

    def test_values_outside_the_closed_vocabulary_are_dropped(self):
        # Each is a keyword field; an open string would grow its cardinality without bound.
        event = _impression(scope="everything", scopeSource="x", transitionOrigin="teleport")
        for field in ("scope", "scope_source", "transition_origin"):
            assert field not in event

    def test_a_negative_or_boolean_removal_count_is_dropped(self):
        assert "rail_rows_removed" not in _impression(railRowsRemoved=-1)
        assert "rail_rows_removed" not in _impression(railRowsRemoved=True)

    def test_absent_fields_are_simply_absent(self):
        event = _impression()
        for field in ("scope", "scope_source", "transition_origin", "rail_rows_removed"):
            assert field not in event


class TestRoutingFields:
    """Routing modes are comparable from impressions alone."""

    def test_routing_is_flattened_from_the_plan(self):
        doc = _impression(
            searchPlan={
                "fusion": {
                    "strategy": "rrf",
                    "routingMode": "multiply",
                    "weightSource": "router×profile",
                    "channelWeights": {"asset": 1.5, "segment": 0.5, "bad": True},
                    "routerOutcome": {"outcome": "cached", "latencyMs": 4},
                }
            }
        )
        assert doc["routing_mode"] == "multiply"
        assert doc["weight_source"] == "router×profile"
        assert doc["channel_weights"] == {"asset": 1.5, "segment": 0.5}
        assert doc["router_outcome"] == "cached"
        assert doc["router_latency_ms"] == 4
        assert "router_skip_reason" not in doc

    def test_a_skip_records_its_reason(self):
        doc = _impression(
            searchPlan={
                "fusion": {"routerOutcome": {"outcome": "skipped", "reason": "singleChannel"}}
            }
        )
        assert (doc["router_outcome"], doc["router_skip_reason"]) == ("skipped", "singleChannel")
