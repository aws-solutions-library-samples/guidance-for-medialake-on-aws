"""The backfill and the match worker share one per-document match state.

A hit the backfill emits is recorded in the state the match worker keeps, so the worker later
repeats nothing and says when the match is lost. The state table runs on moto; the backfill
runs its real slice logic against fakes for the job row and the scan.
"""

from __future__ import annotations

import pytest
from infra import saved_match_state as state
from workers.backfill_saved_match.logic import run_slice
from workers.saved_match import logic

from tests.search.workers.saved_match_world import R1, R2, T, by_type, tagged
from tests.search.workers.test_backfill_saved_match import FakePorts, _job

pytest_plugins = ["tests._support.document_events"]

_NOW = "2026-01-01T00:00:00+00:00"


class StatefulPorts(FakePorts):
    """The slice's ports with the real match-state writes."""

    def __init__(self, documents, saved_match_id, owner_ref, version=1):
        super().__init__(
            documents,
            job=_job(
                saved_match_id=saved_match_id, owner_ref=owner_ref, saved_match_version=version
            ),
            version=version,
        )

    def record_matches(self, job, documents):
        from workers.backfill_saved_match import handler

        handler._Ports.record_matches(self, job, documents)


def _backfill(world, owner, documents, version=1):
    saved_match_id = f"sm_{owner}_{T}"
    ports = StatefulPorts(documents, saved_match_id, owner, version)
    result = run_slice(ports, T, owner, "bf_a")
    return ports, result


def test_a_backfilled_hit_is_recorded_so_the_document_event_repeats_nothing(world, published):
    sm = world.register(T, R1, tagged("news"))
    world.os.put(T, "asset", "a1", 5, tags=["news"])

    _backfill(world, R1, {"a1": 5})
    assert world.state().matched[sm].owner_ref == R1 and world.state().doc_seq == 5

    result = world.run(world.event(5))
    assert (result.hits, result.misses) == (0, 0)
    assert [e for e in published if e["detail-type"] == "SavedMatchHit"] == []


def test_a_document_that_stops_matching_after_the_backfill_gets_a_miss(world, published):
    sm = world.register(T, R1, tagged("news"))
    world.os.put(T, "asset", "a1", 5, tags=["news"])
    _backfill(world, R1, {"a1": 5})

    world.os.put(T, "asset", "a1", 6, tags=["sport"])
    result = world.run(world.event(6))

    assert (result.hits, result.misses) == (0, 1)
    [miss] = published
    assert miss["detail-type"] == "SavedMatchMiss"
    assert (miss["detail"]["saved_match_id"], miss["detail"]["docSeq"]) == (sm, 6)
    assert world.state().matched == {}


def test_the_backfill_keeps_the_other_matches_the_worker_recorded(world, published):
    sm1 = world.register(T, R1, tagged("news"))
    world.os.put(T, "asset", "a1", 5, tags=["news"], asset_type="video")
    world.run(world.event(5))
    sm2 = world.register(T, R2, by_type("video"))

    _backfill(world, R2, {"a1": 5})

    assert set(world.state().matched) == {sm1, sm2}


def test_a_newer_evaluation_is_not_overwritten_by_an_older_backfill_read(world, published):
    world.register(T, R1, tagged("news"))
    sm2 = world.register(T, R2, tagged("sport"))
    world.os.put(T, "asset", "a1", 9, tags=["news"])
    world.run(world.event(9))

    # The backfill read the document at docSeq 5, before the worker evaluated docSeq 9.
    _backfill(world, R2, {"a1": 5})

    assert world.state().doc_seq == 9
    assert sm2 not in world.state().matched


def test_an_older_event_is_still_ignored_after_a_backfill(world, published):
    world.register(T, R1, tagged("news"))
    world.os.put(T, "asset", "a1", 8, tags=["news"])
    _backfill(world, R1, {"a1": 8})

    assert world.run(world.event(7)).outcome is logic.Outcome.STALE_EVENT


def test_the_same_sequence_is_evaluated_again_after_a_backfill(world, published):
    sm = world.register(T, R1, tagged("news"))
    world.os.put(T, "asset", "a1", 8, tags=["news"])
    _backfill(world, R1, {"a1": 8})

    assert world.run(world.event(8)).outcome is logic.Outcome.EVALUATED
    assert sm in world.state().matched


def test_a_backfill_creates_the_row_for_a_document_the_worker_never_saw(world):
    sm = world.register(T, R1, tagged("news"))
    assert world.state(doc_id="new") is None
    _backfill(world, R1, {"new": 3})
    stored = world.state(doc_id="new")
    assert stored.doc_seq == 3 and set(stored.matched) == {sm}


def test_a_repeated_page_leaves_the_state_unchanged(world):
    sm = world.register(T, R1, tagged("news"))
    _backfill(world, R1, {"a1": 5})
    _backfill(world, R1, {"a1": 5})
    assert world.state().matched[sm].version == 1 and world.state().doc_seq == 5


def test_the_state_write_never_moves_doc_seq_backwards(world):
    entry = state.MatchedSavedMatch(R1, 1)
    assert state.record_match(T, "asset", "a1", "sm_x", entry, 7, _NOW) is True
    assert state.record_match(T, "asset", "a1", "sm_y", entry, 4, _NOW) is False
    stored = world.state()
    assert stored.doc_seq == 7 and set(stored.matched) == {"sm_x"}


@pytest.mark.parametrize("kind", ["asset", "entity"])
def test_the_state_is_per_kind(world, kind):
    state.record_match(T, kind, "d1", "sm_x", state.MatchedSavedMatch(R1, 1), 2, _NOW)
    other = "entity" if kind == "asset" else "asset"
    assert state.get(T, other, "d1") is None


def test_one_builder_makes_the_hit_for_both_workers(published):
    from domain import saved_match_backfill, saved_match_events

    from shared_utilities.events import publish_events

    worker_hit = saved_match_events.hit(
        tenant_id=T,
        saved_match_id="sm_1",
        owner_ref=R1,
        version=2,
        document_kind="asset",
        document_id="a1",
        doc_seq=5,
    )
    [backfill_hit] = saved_match_backfill.hit_events(
        _job(saved_match_id="sm_1", owner_ref=R1, saved_match_version=2), [("a1", 5)]
    )
    assert type(backfill_hit) is type(worker_hit) is saved_match_events.SavedMatchHit
    publish_events([worker_hit, backfill_hit])
    plain, from_backfill = (e["detail"] for e in published)
    assert "backfillId" not in plain
    assert from_backfill["backfillId"] == "bf_a"
    assert {k: v for k, v in from_backfill.items() if k != "backfillId"}.keys() == plain.keys()
