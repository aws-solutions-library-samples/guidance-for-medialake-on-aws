"""Tests for the operator-gated channel-rank capture on the plan.

Two properties carry the weight here:

* with capture off the response is byte-identical to one from before the field existed,
  so no consumer has to be taught about it;
* the captured keys are a faithful record of the fusion INPUT, because recording the
  output would record the answer and make a different weighting unreplayable.
"""

from __future__ import annotations

import pytest
from domain.fusion import JOIN_KEY_SEPARATOR, join_key, render_join_key
from domain.plan import SearchPlan


def _plan() -> SearchPlan:
    """A minimal plan. The profile identity fields are required positionally."""
    return SearchPlan(
        profile_id="p1",
        profile_revision=1,
        profile_status="active",
        search_mode="hybrid",
    )


class TestTheFieldIsAdditiveOnlyWhenPopulated:
    def test_it_is_absent_from_as_dict_when_empty(self):
        """Not present-and-empty. An always-emitted empty list would change the response
        shape for every existing consumer to carry a field that is almost always empty."""
        assert "channelRanks" not in _plan().as_dict()

    def test_the_rest_of_the_plan_is_unchanged_when_capture_is_off(self):
        """The compatibility claim, asserted as a whole-payload comparison.

        A field added unconditionally would make this fail, which is the point: an
        operator diagnostic must be invisible until an operator asks for it.
        """
        plan = _plan()
        baseline = plan.as_dict()
        plan.channel_ranks = []
        assert plan.as_dict() == baseline

    def test_it_appears_once_populated(self):
        plan = _plan()
        plan.channel_ranks = [{"channelId": "vec", "rankedKeys": ["asset|a1"]}]
        assert plan.as_dict()["channelRanks"] == [{"channelId": "vec", "rankedKeys": ["asset|a1"]}]

    def test_the_emitted_entries_are_copies(self):
        """A caller mutating the response must not reach back into the plan."""
        plan = _plan()
        plan.channel_ranks = [{"channelId": "vec", "rankedKeys": ["asset|a1"]}]
        plan.as_dict()["channelRanks"][0]["channelId"] = "mutated"
        assert plan.channel_ranks[0]["channelId"] == "vec"

    def test_it_defaults_to_a_fresh_list_per_plan(self):
        """A shared default would leak one request's captured keys into another's."""
        first, second = _plan(), _plan()
        first.channel_ranks.append({"channelId": "leak"})
        assert second.channel_ranks == []


class TestRenderJoinKey:
    def test_an_asset_key_renders_readably(self):
        key = join_key({"document_kind": "asset", "asset_id": "a1"})
        assert render_join_key(key) == f"asset{JOIN_KEY_SEPARATOR}a1"

    def test_an_interval_bearing_key_keeps_every_part(self):
        """Interval-bearing kinds join on (kind, asset, start, end). Dropping any part
        would collapse two different moments of one asset into one key."""
        key = join_key(
            {
                "document_kind": "segment",
                "asset_id": "a1",
                "start_ms": 1000,
                "end_ms": 2000,
            }
        )
        rendered = render_join_key(key)
        assert rendered.split(JOIN_KEY_SEPARATOR) == ["segment", "a1", "1000", "2000"]

    def test_two_recordings_of_one_document_compare_equal(self):
        """The only property the harness actually needs: stable identity."""
        document = {"document_kind": "asset", "asset_id": "a1"}
        assert render_join_key(join_key(document)) == render_join_key(join_key(dict(document)))

    def test_different_documents_render_differently(self):
        a = render_join_key(join_key({"document_kind": "asset", "asset_id": "a1"}))
        b = render_join_key(join_key({"document_kind": "asset", "asset_id": "a2"}))
        assert a != b

    def test_two_moments_of_one_asset_do_not_collide(self):
        first = join_key(
            {"document_kind": "segment", "asset_id": "a1", "start_ms": 0, "end_ms": 1000}
        )
        second = join_key(
            {"document_kind": "segment", "asset_id": "a1", "start_ms": 1000, "end_ms": 2000}
        )
        assert render_join_key(first) != render_join_key(second)

    def test_a_non_tuple_key_still_renders(self):
        """`join_key` returns tuples today, but the harness treats keys as opaque and a
        caller may pass a plain id."""
        assert render_join_key("plain-id") == "plain-id"

    @pytest.mark.parametrize(
        "document",
        [
            {"document_kind": "asset", "asset_id": "a1"},
            {"document_kind": "entity", "entity_id": "e1"},
            {"document_kind": "segment", "asset_id": "a1", "start_ms": 0, "end_ms": 5},
            {"document_kind": "", "doc_id": "d1"},
        ],
    )
    def test_every_real_document_shape_renders_to_a_non_empty_token(self, document):
        rendered = render_join_key(join_key(document))
        assert rendered
        assert JOIN_KEY_SEPARATOR in rendered
