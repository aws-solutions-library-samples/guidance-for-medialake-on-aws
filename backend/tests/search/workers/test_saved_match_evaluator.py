"""The saved-match worker's evaluation: what a document event turns into.

Published events are captured at the transport and validated against their contract schemas
(``contracts/events/saved-match-*.schema.json``), so a drift from the contract fails here.
"""

from __future__ import annotations

import pytest
from infra import saved_match_state as state
from workers.saved_match import logic

from tests.search.workers.saved_match_world import (
    OTHER,
    R1,
    R2,
    T,
    by_type,
    tagged,
)

pytest_plugins = ["tests._support.document_events"]

_NOW = "2026-01-01T00:00:00+00:00"


class _NotFound(Exception):
    status_code = 404


class _Boom(Exception):
    status_code = 500


def _pairs(published):
    return {(e["detail-type"], e["detail"]["saved_match_id"]) for e in published}


class TestNetNewMatches:
    def test_a_new_match_emits_one_hit_with_the_contract_fields(self, world, published):
        sm = world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=["news"])

        result = world.run(world.event(5))

        assert (result.outcome, result.hits, result.misses) == (logic.Outcome.EVALUATED, 1, 0)
        [hit] = published
        assert (hit["source"], hit["detail-type"]) == ("media-lake.search", "SavedMatchHit")
        detail = hit["detail"]
        assert detail["event_id"] and detail["timestamp"]
        assert {k: v for k, v in detail.items() if k not in ("event_id", "timestamp")} == {
            "tenant_id": T,
            "saved_match_id": sm,
            "owner_ref": R1,
            "savedMatchVersion": 1,
            "document_kind": "asset",
            "document_id": "a1",
            "docSeq": 5,
        }
        assert world.state().matched[sm].owner_ref == R1

    def test_the_document_is_read_by_its_index_id(self, world, published):
        # The indexers write ``{tenant}:{id}``; the event names the bare id. Reading by the bare
        # id found nothing and handled every net-new asset as deleted (deploy validation, 04).
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=["news"])
        world.run(world.event(5))
        reads = [body for index, body in world.os.calls if not index.startswith("saved-matches_")]
        assert reads[0]["query"]["bool"]["must"][0]["ids"]["values"] == [f"{T}:a1"]

    def test_a_document_matching_nothing_emits_nothing_and_is_remembered(self, world, published):
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=["sport"])
        result = world.run(world.event(5))
        assert (result.hits, result.misses) == (0, 0) and published == []
        assert world.state().doc_seq == 5 and world.state().matched == {}

    def test_reprocessing_the_same_event_emits_nothing_new(self, world, published):
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=["news"])
        world.run(world.event(5))
        again = world.run(world.event(5))
        assert (again.hits, again.misses) == (0, 0)
        assert len(published) == 1

    def test_an_edit_that_changes_no_tested_field_emits_nothing(self, world, published):
        world.register(T, R1, tagged("news"))
        world.register(T, R2, by_type("video"))
        world.os.put(T, "asset", "a1", 5, tags=["news"], asset_type="video", title="Old")
        world.run(world.event(5))
        published.clear()

        world.os.put(T, "asset", "a1", 6, tags=["news"], asset_type="video", title="New")
        result = world.run(world.event(6))

        assert published == [] and (result.hits, result.misses) == (0, 0)
        assert world.state().doc_seq == 6

    def test_a_change_emits_exactly_the_new_hit(self, world, published):
        world.register(T, R1, tagged("news"))
        sm2 = world.register(T, R2, by_type("video"))
        world.os.put(T, "asset", "a1", 5, tags=["news"], asset_type="image")
        world.run(world.event(5))
        published.clear()

        world.os.put(T, "asset", "a1", 6, tags=["news"], asset_type="video")
        world.run(world.event(6))

        assert _pairs(published) == {("SavedMatchHit", sm2)}
        assert published[0]["detail"]["docSeq"] == 6

    def test_a_change_emits_exactly_the_miss(self, world, published):
        sm1 = world.register(T, R1, tagged("news"))
        world.register(T, R2, by_type("video"))
        world.os.put(T, "asset", "a1", 5, tags=["news"], asset_type="video")
        world.run(world.event(5))
        published.clear()

        world.os.put(T, "asset", "a1", 6, tags=[], asset_type="video")
        world.run(world.event(6))

        assert _pairs(published) == {("SavedMatchMiss", sm1)}
        detail = published[0]["detail"]
        assert (detail["owner_ref"], detail["docSeq"]) == (R1, 6)
        assert sm1 not in world.state().matched

    def test_a_hit_and_a_miss_in_one_evaluation_are_both_emitted(self, world, published):
        sm1 = world.register(T, R1, tagged("news"))
        sm2 = world.register(T, R2, by_type("video"))
        world.os.put(T, "asset", "a1", 1, tags=["news"], asset_type="image")
        world.run(world.event(1))
        published.clear()
        world.os.put(T, "asset", "a1", 2, tags=[], asset_type="video")
        world.run(world.event(2))
        assert _pairs(published) == {("SavedMatchHit", sm2), ("SavedMatchMiss", sm1)}

    def test_the_hit_carries_the_version_the_percolator_matched(self, world, published):
        world.register(T, R1, tagged("news"), version=3)
        world.os.put(T, "asset", "a1", 1, tags=["news"])
        world.run(world.event(1))
        assert published[0]["detail"]["savedMatchVersion"] == 3

    def test_the_miss_carries_the_saved_matchs_current_version(self, world, published):
        world.register(T, R1, tagged("news"), version=1)
        world.os.put(T, "asset", "a1", 1, tags=["news"])
        world.run(world.event(1))
        published.clear()
        world.register(T, R1, tagged("sport"), version=2)
        world.os.put(T, "asset", "a1", 2, tags=["news"])
        world.run(world.event(2))
        assert [e["detail"]["savedMatchVersion"] for e in published] == [2]

    def test_a_version_bump_that_still_matches_emits_nothing_and_updates_the_state(
        self, world, published
    ):
        sm = world.register(T, R1, tagged("news"), version=1)
        world.os.put(T, "asset", "a1", 1, tags=["news"])
        world.run(world.event(1))
        published.clear()
        world.register(T, R1, tagged("news"), version=2)
        world.run(world.event(1))
        assert published == [] and world.state().matched[sm].version == 2

    def test_a_match_lost_to_a_removed_saved_match_emits_no_miss(self, world, published):
        sm = world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 1, tags=["news"])
        world.run(world.event(1))
        published.clear()
        world.deregister(T, R1)
        world.register(T, R2, by_type("video"))
        world.os.put(T, "asset", "a1", 2, tags=["news"])
        world.run(world.event(2))
        assert published == [] and sm not in world.state().matched


class TestKindsAndTenants:
    def test_only_saved_matches_of_the_documents_kind_are_evaluated(self, world, published):
        asset_sm = world.register(T, R1, lambda d: True, target="asset")
        world.register(T, R2, lambda d: True, target="entity")
        world.os.put(T, "asset", "a1", 1)
        world.run(world.event(1))
        assert _pairs(published) == {("SavedMatchHit", asset_sm)}
        [(_, body)] = world.os.percolations()
        assert {"term": {"saved_match_target": "asset"}} in body["query"]["bool"]["filter"]

    def test_an_entity_is_evaluated_against_entity_saved_matches(self, world, published):
        world.register(T, R1, lambda d: True, target="asset")
        sm = world.register(T, R2, lambda d: d.get("name") == "Ada", target="entity")
        world.os.put(T, "entity", "e1", 3, name="Ada")
        world.run(world.event(3, kind="entity", doc_id="e1"))
        assert _pairs(published) == {("SavedMatchHit", sm)}
        assert published[0]["detail"]["document_kind"] == "entity"
        assert world.state(kind="entity", doc_id="e1").doc_seq == 3

    def test_a_kind_that_carries_no_saved_matches_is_ignored(self, world, published):
        world.register(T, R1, lambda d: True)
        result = world.run(world.event(1, kind="segment"))
        assert result.outcome is logic.Outcome.IGNORED_KIND
        assert world.os.calls == [] and published == []

    def test_a_tenant_with_no_saved_matches_costs_no_read_and_no_percolation(
        self, world, published
    ):
        world.os.put(T, "asset", "a1", 1, tags=["news"])
        result = world.run(world.event(1))
        assert result.outcome is logic.Outcome.NO_SAVED_MATCHES
        assert world.os.calls == [] and published == [] and world.state() is None

    def test_a_tenant_whose_percolator_index_is_not_built_yet_is_a_quiet_no_match(
        self, world, published, monkeypatch
    ):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        search = world.os.search

        def search_without_index(index, body):
            if index.startswith("saved-matches_"):
                raise _NotFound()
            return search(index, body)

        monkeypatch.setattr(world.os, "search", search_without_index)
        result = world.run(world.event(1))
        assert result.outcome is logic.Outcome.NO_SAVED_MATCHES
        assert published == [] and world.state() is None

    def test_any_other_percolation_error_still_raises(self, world, published, monkeypatch):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        search = world.os.search

        def failing(index, body):
            if index.startswith("saved-matches_"):
                raise _Boom()
            return search(index, body)

        monkeypatch.setattr(world.os, "search", failing)
        with pytest.raises(_Boom):
            world.run(world.event(1))

    def test_saved_matches_of_another_tenant_do_not_count(self, world, published):
        world.register(OTHER, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        assert world.run(world.event(1)).outcome is logic.Outcome.NO_SAVED_MATCHES

    def test_tenants_with_the_same_document_id_keep_separate_state(self, world, published):
        world.register(T, R1, lambda d: True)
        world.register(OTHER, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        world.os.put(OTHER, "asset", "a1", 9)
        world.run(world.event(1))
        assert world.state(OTHER) is None
        world.run(world.event(9, tenant=OTHER))
        assert (world.state(T).doc_seq, world.state(OTHER).doc_seq) == (1, 9)
        assert {e["detail"]["tenant_id"] for e in published} == {T, OTHER}

    def test_the_document_is_read_through_its_tenants_read_alias(self, world, published):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        world.run(world.event(1))
        [(index, body)] = world.os.reads()
        assert index == f"assets_{T}_read"
        filters = body["query"]["bool"]["filter"]
        assert {"term": {"tenant_id": T}} in filters
        assert {"term": {"document_kind": "asset"}} in filters

    def test_an_entity_is_read_through_the_entities_family(self, world, published):
        world.register(T, R1, lambda d: True, target="entity")
        world.os.put(T, "entity", "e1", 1)
        world.run(world.event(1, kind="entity", doc_id="e1"))
        assert world.os.reads()[0][0] == f"entities_{T}_read"


class TestOrdering:
    def test_an_older_event_is_ignored_before_any_read(self, world, published):
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 9, tags=["news"])
        world.run(world.event(9))
        published.clear()
        world.os.calls.clear()

        result = world.run(world.event(4))

        assert result.outcome is logic.Outcome.STALE_EVENT
        assert world.os.calls == [] and published == [] and world.state().doc_seq == 9

    def test_an_event_of_the_same_sequence_is_evaluated_again(self, world, published):
        """The mapping backfill announces a document under the sequence it already has."""
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=[])
        world.run(world.event(5))
        world.os.put(T, "asset", "a1", 5, tags=["news"])
        world.run(world.event(5))
        assert [e["detail-type"] for e in published] == ["SavedMatchHit"]

    def test_an_evaluation_is_recorded_under_the_sequence_of_the_document_read(
        self, world, published
    ):
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 8, tags=["news"])
        world.run(world.event(6))
        assert published[0]["detail"]["docSeq"] == 8 and world.state().doc_seq == 8
        assert world.run(world.event(7)).outcome is logic.Outcome.STALE_EVENT
        assert world.run(world.event(8)).hits == 0
        assert len(published) == 1

    def test_a_late_state_write_does_not_overwrite_a_newer_one(self, world, published, monkeypatch):
        world.register(T, R1, tagged("news"))
        world.os.put(T, "asset", "a1", 5, tags=["news"])
        original = state.put

        def racing_put(*args, **kwargs):
            original(T, "asset", "a1", state.DocumentMatchState(9, {}), _NOW)
            return original(*args, **kwargs)

        monkeypatch.setattr(state, "put", racing_put)
        world.run(world.event(5))
        assert world.state().doc_seq == 9

    def test_a_document_with_no_sequence_of_its_own_is_taken_at_the_events(self, world, published):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 1)
        del world.os.documents[(T, "asset", f"{T}:a1")]["doc_seq"]
        world.run(world.event(4))
        assert world.state().doc_seq == 4


class TestVisibility:
    def test_a_document_that_appears_within_the_attempts_is_evaluated(self, world, published):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 5)
        world.os.reads_until_visible = 2
        assert world.run(world.event(5)).outcome is logic.Outcome.EVALUATED
        assert world.sleeps == [logic.READ_WAIT_SECONDS] * 2

    def test_a_document_older_than_the_event_raises_for_a_retry_and_changes_nothing(
        self, world, published
    ):
        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 3)
        with pytest.raises(logic.DocumentNotVisible):
            world.run(world.event(5))
        assert published == [] and world.state() is None
        assert len(world.sleeps) == logic.READ_ATTEMPTS - 1

    def test_a_document_that_is_gone_is_handled_as_a_delete(self, world, published):
        sm = world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 5)
        world.run(world.event(5))
        published.clear()
        del world.os.documents[(T, "asset", f"{T}:a1")]

        result = world.run(world.event(6))

        assert result.outcome is logic.Outcome.DOCUMENT_MISSING
        assert _pairs(published) == {("SavedMatchMiss", sm)} and world.state() is None

    def test_a_missing_document_with_no_state_emits_nothing(self, world, published):
        world.register(T, R1, lambda d: True)
        assert world.run(world.event(2)).outcome is logic.Outcome.DOCUMENT_MISSING
        assert published == []


class TestDeletion:
    def _seeded(self, world):
        sm1 = world.register(T, R1, lambda d: True)
        sm2 = world.register(T, R2, lambda d: True)
        world.os.put(T, "asset", "a1", 5)
        world.run(world.event(5))
        return sm1, sm2

    def test_a_delete_emits_a_miss_per_prior_match_and_clears_the_state(self, world, published):
        sm1, sm2 = self._seeded(world)
        published.clear()

        result = world.run(world.event(6, deleted=True))

        assert (result.outcome, result.misses) == (logic.Outcome.DELETED, 2)
        assert _pairs(published) == {("SavedMatchMiss", sm1), ("SavedMatchMiss", sm2)}
        assert {e["detail"]["docSeq"] for e in published} == {6}
        assert world.state() is None

    def test_a_delete_older_than_the_stored_evaluation_is_ignored(self, world, published):
        self._seeded(world)
        published.clear()
        assert world.run(world.event(4, deleted=True)).outcome is logic.Outcome.STALE_EVENT
        assert published == [] and world.state().doc_seq == 5

    def test_a_delete_with_no_state_emits_nothing(self, world, published):
        world.register(T, R1, lambda d: True)
        assert world.run(world.event(2, deleted=True)).misses == 0 and published == []

    def test_a_delete_is_idempotent(self, world, published):
        self._seeded(world)
        world.run(world.event(6, deleted=True))
        published.clear()
        world.run(world.event(6, deleted=True))
        assert published == []

    def test_a_delete_reads_and_percolates_nothing(self, world, published):
        self._seeded(world)
        world.os.calls.clear()
        world.run(world.event(6, deleted=True))
        assert world.os.calls == []

    def test_a_delete_clears_state_after_the_last_saved_match_is_gone(self, world, published):
        self._seeded(world)
        world.deregister(T, R1)
        world.deregister(T, R2)
        published.clear()
        world.run(world.event(6, deleted=True))
        assert world.state() is None and published == []

    def test_a_recreated_document_is_evaluated_afresh(self, world, published):
        self._seeded(world)
        world.run(world.event(6, deleted=True))
        published.clear()
        world.os.put(T, "asset", "a1", 7)
        world.run(world.event(7))
        assert {e["detail-type"] for e in published} == {"SavedMatchHit"} and len(published) == 2


class TestPublishing:
    def test_a_refused_event_raises_and_leaves_the_state_so_the_retry_emits_it(
        self, world, monkeypatch
    ):
        from shared_utilities import events

        world.register(T, R1, lambda d: True)
        world.os.put(T, "asset", "a1", 5)
        monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
        monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
        monkeypatch.setattr(events, "_send", lambda items, **_: [False] * len(items))

        with pytest.raises(logic.EventNotPublished):
            world.run(world.event(5))
        assert world.state() is None

        sent = []
        monkeypatch.setattr(
            events, "_send", lambda items, **_: sent.extend(items) or [True] * len(items)
        )
        world.run(world.event(5))
        assert [i.detail_type for i in sent] == ["SavedMatchHit"]
        assert world.state().doc_seq == 5
