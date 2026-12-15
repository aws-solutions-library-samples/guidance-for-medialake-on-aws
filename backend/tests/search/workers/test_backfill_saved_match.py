"""The backfill worker's slice logic, with fakes for the table, the scan and the bus."""

from __future__ import annotations

from dataclasses import replace

import pytest
from domain.saved_match import SavedMatchRecord
from domain.saved_match_backfill import (
    BackfillJob,
    BackfillPage,
    BackfillState,
    SavedMatchBackfillCompleted,
    SavedMatchHit,
)
from workers.backfill_saved_match.logic import (
    InvalidRule,
    Outcome,
    PublishFailed,
    run_slice,
)

_T = "tnt_0000000000000001"
_REF = "collection:c1:rule:r1"
_SM = "sm_1"


def _job(**kwargs) -> BackfillJob:
    base = {
        "tenant_id": _T,
        "owner_ref": _REF,
        "saved_match_id": _SM,
        "target": "asset",
        "saved_match_version": 3,
        "backfill_id": "bf_a",
    }
    return BackfillJob(**{**base, **kwargs})


class FakeStore:
    """The job row with the same conditional-write rules as the DynamoDB store."""

    def __init__(self, job: BackfillJob | None = None) -> None:
        self.row = job
        self.on_get = None

    def get(self, tenant_id, owner_ref):
        if self.on_get is not None:
            self.on_get()
        return self.row

    def _owns(self, job, state):
        row = self.row
        return (
            row is not None
            and row.backfill_id == job.backfill_id
            and row.state == state
            and row.seq == job.seq
        )

    def checkpoint(self, job, *, after, pit_id, hits):
        if not self._owns(job, BackfillState.RUNNING):
            return None
        self.row = replace(
            job,
            after=after if after is not None else job.after,
            pit_id=pit_id or job.pit_id,
            hit_count=job.hit_count + hits,
            seq=job.seq + 1,
        )
        return self.row

    def transition(self, job, to_state, *, reason=""):
        if not self._owns(job, job.state):
            return None
        self.row = replace(job, state=to_state, reason=reason, seq=job.seq + 1)
        return self.row


class FakeScan:
    """A content index of documents sorted by id; matching is by a set of ids."""

    def __init__(self, documents: dict[str, int]) -> None:
        self.documents = dict(sorted(documents.items()))
        self.calls: list[tuple[str | None, str | None, int]] = []
        self.closed: list[str | None] = []
        self.before_page = None

    def page(self, tenant_id, target, query, *, after, pit_id, size):
        if self.before_page is not None:
            self.before_page(len(self.calls))
        self.calls.append((after, pit_id, size))
        ids = [doc_id for doc_id in self.documents if after is None or doc_id > after]
        chosen = ids[:size]
        return BackfillPage(
            documents=[(doc_id, self.documents[doc_id]) for doc_id in chosen],
            after=chosen[-1] if chosen else after,
            pit_id="pit-1",
            last=len(chosen) < size,
        )

    def close(self, pit_id):
        self.closed.append(pit_id)


class FakePorts:
    def __init__(self, documents: dict[str, int], job: BackfillJob | None = None, version=3):
        self.store = FakeStore(job if job is not None else _job())
        self.scan = FakeScan(documents)
        self.record: SavedMatchRecord | None = SavedMatchRecord(
            _T, _REF, _SM, "asset", version, "{}"
        )
        self.published: list = []
        self.enqueued: list[BackfillJob] = []
        self.fail_publish_at: int | None = None
        self.recorded: list[tuple[str, int]] = []
        self.record_error: Exception | None = None
        #: What the job row held when each page was recorded (to show the order of effects).
        self.after_when_recorded: list[str | None] = []
        self.rule_error: str | None = None

    def saved_match(self, tenant_id, owner_ref):
        return self.record

    def compile(self, record):
        if self.rule_error:
            raise InvalidRule(self.rule_error)
        return {"term": {"asset_type": "video"}}

    def publish(self, events):
        batch = len(self.published)
        if self.fail_publish_at is not None and batch >= self.fail_publish_at:
            raise PublishFailed("rejected")
        self.published.extend(events)

    def record_matches(self, job, documents):
        if self.record_error is not None:
            raise self.record_error
        self.recorded.extend(documents)
        self.after_when_recorded.append(self.store.row.after)

    def enqueue(self, job):
        self.enqueued.append(job)

    def hits(self):
        return [e for e in self.published if isinstance(e, SavedMatchHit)]

    def completions(self):
        return [e for e in self.published if isinstance(e, SavedMatchBackfillCompleted)]


def _docs(n: int) -> dict[str, int]:
    return {f"doc-{i:04d}": 100 + i for i in range(n)}


def _run(ports, **kwargs):
    return run_slice(ports, _T, _REF, "bf_a", **kwargs)


def test_it_pages_with_search_after_and_completes_with_the_count():
    ports = FakePorts(_docs(25))
    result = _run(ports, page_size=10)

    assert result.outcome is Outcome.COMPLETED
    assert [call[0] for call in ports.scan.calls] == [None, "doc-0009", "doc-0019"]
    assert [call[2] for call in ports.scan.calls] == [10, 10, 10]
    assert len(ports.hits()) == 25
    assert [h.document_id for h in ports.hits()] == sorted(_docs(25))
    (done,) = ports.completions()
    assert (done.backfillId, done.savedMatchVersion, done.hitCount) == ("bf_a", 3, 25)
    assert ports.store.row.state == BackfillState.COMPLETED
    assert ports.store.row.hit_count == 25
    assert ports.scan.closed == ["pit-1"]
    # Completion is published after every hit.
    assert ports.published[-1] is done


def test_a_hit_carries_the_fields_of_the_contract():
    ports = FakePorts({"ast_1": 41})
    _run(ports)
    (hit,) = ports.hits()
    assert (
        hit.tenant_id,
        hit.saved_match_id,
        hit.owner_ref,
        hit.savedMatchVersion,
        hit.document_kind,
        hit.document_id,
        hit.docSeq,
        hit.backfillId,
    ) == (_T, _SM, _REF, 3, "asset", "ast_1", 41, "bf_a")
    assert (hit.source, hit.detail_type) == ("media-lake.search", "SavedMatchHit")


def test_an_empty_result_completes_with_zero_hits():
    ports = FakePorts({})
    result = _run(ports)
    assert result.outcome is Outcome.COMPLETED
    assert ports.hits() == []
    assert [c.hitCount for c in ports.completions()] == [0]


def test_a_page_that_is_exactly_full_still_ends_on_the_empty_page():
    ports = FakePorts(_docs(10))
    assert _run(ports, page_size=10).outcome is Outcome.COMPLETED
    assert len(ports.scan.calls) == 2
    assert ports.completions()[0].hitCount == 10


def test_a_slice_that_runs_out_of_pages_queues_the_next_one_and_the_next_finishes():
    ports = FakePorts(_docs(25))
    first = _run(ports, page_size=10, max_pages=2)
    assert first.outcome is Outcome.CONTINUED
    assert len(ports.enqueued) == 1 and ports.completions() == []
    assert ports.store.row.after == "doc-0019" and ports.store.row.hit_count == 20

    second = _run(ports, page_size=10, max_pages=2)
    assert second.outcome is Outcome.COMPLETED
    assert [h.document_id for h in ports.hits()] == sorted(_docs(25))  # no gap, no repeat
    assert ports.completions()[0].hitCount == 25
    # The second slice continued in the view the first one left in the row.
    assert ports.scan.calls[2][1] == "pit-1"


def test_a_slice_stops_when_the_time_is_up():
    ports = FakePorts(_docs(25))
    result = _run(ports, page_size=10, time_left=lambda: False)
    assert result.outcome is Outcome.CONTINUED
    assert len(ports.scan.calls) == 1 and len(ports.enqueued) == 1


def test_a_kill_between_publish_and_checkpoint_resumes_without_a_gap_or_a_double_count():
    ports = FakePorts(_docs(25))
    ports.fail_publish_at = 10  # the second page is rejected: the worker dies there
    with pytest.raises(PublishFailed):
        _run(ports, page_size=10)
    assert ports.store.row.after == "doc-0009" and ports.store.row.hit_count == 10

    ports.fail_publish_at = None
    # The message comes back; a page published before the kill may be published again.
    result = _run(ports, page_size=10)
    assert result.outcome is Outcome.COMPLETED
    assert {h.document_id for h in ports.hits()} == set(_docs(25))
    assert ports.completions()[0].hitCount == 25
    assert ports.store.row.hit_count == 25


def test_a_kill_after_publish_before_checkpoint_replays_the_page_and_counts_it_once():
    ports = FakePorts(_docs(20))
    original = ports.store.checkpoint
    state = {"calls": 0}

    def checkpoint_then_die(job, **kwargs):
        state["calls"] += 1
        if state["calls"] == 2:
            raise RuntimeError("killed")
        return original(job, **kwargs)

    ports.store.checkpoint = checkpoint_then_die
    with pytest.raises(RuntimeError):
        _run(ports, page_size=10)
    assert len(ports.hits()) == 20  # page two was published but not checkpointed
    ports.store.checkpoint = original

    assert _run(ports, page_size=10).outcome is Outcome.COMPLETED
    assert len(ports.hits()) == 30  # page two published twice, at least once is the contract
    assert ports.completions()[0].hitCount == 20


def test_a_resume_after_a_kill_during_completing_publishes_the_completion_again():
    ports = FakePorts(_docs(5))
    original = ports.publish
    calls = {"n": 0}

    def die_on_completion(events):
        if any(isinstance(e, SavedMatchBackfillCompleted) for e in events):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PublishFailed("down")
        original(events)

    ports.publish = die_on_completion
    with pytest.raises(PublishFailed):
        _run(ports)
    assert ports.store.row.state == BackfillState.COMPLETING

    assert _run(ports).outcome is Outcome.COMPLETED
    assert [c.hitCount for c in ports.completions()] == [5]
    assert ports.store.row.state == BackfillState.COMPLETED
    assert len(ports.scan.calls) == 1  # it did not read the index again


def test_a_job_that_is_already_finished_does_nothing():
    for state in (BackfillState.COMPLETED, BackfillState.FAILED, BackfillState.CANCELLED):
        ports = FakePorts(_docs(5), job=_job(state=state))
        assert _run(ports).outcome is Outcome.FINISHED
        assert ports.published == [] and ports.scan.calls == []


def test_a_message_for_a_replaced_job_emits_nothing():
    ports = FakePorts(_docs(5), job=_job(backfill_id="bf_new"))
    assert _run(ports).outcome is Outcome.SUPERSEDED
    assert ports.published == [] and ports.scan.calls == []
    ports.store.row = None
    assert _run(ports).outcome is Outcome.SUPERSEDED


def test_a_newer_job_between_pages_stops_the_old_one_and_it_never_completes():
    ports = FakePorts(_docs(25))
    original = ports.store.checkpoint

    def checkpoint_then_replace(job, **kwargs):
        moved = original(job, **kwargs)
        ports.store.row = _job(backfill_id="bf_new", saved_match_version=4)
        return moved

    ports.store.checkpoint = checkpoint_then_replace
    result = _run(ports, page_size=10)
    assert result.outcome is Outcome.SUPERSEDED
    assert len(ports.hits()) == 10  # only the page read before the newer job
    assert len(ports.scan.calls) == 1  # the second page was never read
    assert ports.completions() == []
    assert ports.store.row.backfill_id == "bf_new"  # the old worker did not touch it


def test_a_newer_job_during_a_page_makes_the_checkpoint_fail_and_the_job_stops():
    ports = FakePorts(_docs(25))

    def replace_row(call_index):
        ports.store.row = _job(backfill_id="bf_new", saved_match_version=4)

    ports.scan.before_page = replace_row
    assert _run(ports, page_size=10).outcome is Outcome.SUPERSEDED
    assert ports.completions() == []
    assert ports.store.row.hit_count == 0 and ports.store.row.after is None


def test_a_newer_job_before_the_completion_stops_it():
    ports = FakePorts(_docs(5))
    original = ports.store.transition

    def transition_then_replace(job, to_state, *, reason=""):
        moved = original(job, to_state, reason=reason)
        if to_state == BackfillState.COMPLETING:
            ports.store.row = _job(backfill_id="bf_new", saved_match_version=4)
        return moved

    ports.store.transition = transition_then_replace
    assert _run(ports).outcome is Outcome.SUPERSEDED
    assert ports.completions() == []


def test_a_deleted_saved_match_cancels_the_job():
    ports = FakePorts(_docs(5))
    ports.record = None
    result = _run(ports)
    assert result.outcome is Outcome.CANCELLED
    assert ports.store.row.state == BackfillState.CANCELLED
    assert ports.published == [] and ports.scan.calls == []


def test_a_saved_match_at_another_version_cancels_the_job():
    ports = FakePorts(_docs(5), version=4)
    assert _run(ports).outcome is Outcome.CANCELLED
    assert "version 4" in ports.store.row.reason
    assert ports.published == []


def test_a_rule_that_no_longer_compiles_fails_the_job_with_the_reason():
    ports = FakePorts(_docs(5))
    ports.rule_error = "unknown field nope"
    result = _run(ports)
    assert result.outcome is Outcome.FAILED
    assert ports.store.row.state == BackfillState.FAILED
    assert "unknown field nope" in ports.store.row.reason
    assert ports.published == []


def test_an_error_from_the_scan_leaves_the_checkpoint_where_it_was():
    ports = FakePorts(_docs(25))
    original = ports.scan.page

    def flaky(*args, **kwargs):
        if len(ports.scan.calls) == 1:
            raise OSError("cluster unavailable")
        return original(*args, **kwargs)

    ports.scan.page = flaky
    with pytest.raises(OSError):
        _run(ports, page_size=10)
    assert ports.store.row.after == "doc-0009" and ports.store.row.state == BackfillState.RUNNING
    ports.scan.page = original
    assert _run(ports, page_size=10).outcome is Outcome.COMPLETED
    assert ports.completions()[0].hitCount == 25


def test_the_documents_are_the_targets_kind():
    ports = FakePorts({"ent_1": 7}, job=_job(target="entity"))
    ports.record = SavedMatchRecord(_T, _REF, _SM, "entity", 3, "{}")
    _run(ports)
    assert ports.hits()[0].document_kind == "entity"


def test_each_hit_is_recorded_in_the_match_state_before_the_checkpoint_moves():
    ports = FakePorts(_docs(25))
    _run(ports, page_size=10)
    assert ports.recorded == [(h.document_id, h.docSeq) for h in ports.hits()]
    # The row's checkpoint was still the previous page's when a page was recorded.
    assert ports.after_when_recorded == [None, "doc-0009", "doc-0019"]


def test_a_failed_recording_fails_the_slice_and_leaves_the_checkpoint_where_it_was():
    ports = FakePorts(_docs(25))
    ports.record_error = RuntimeError("state table unavailable")
    with pytest.raises(RuntimeError):
        _run(ports, page_size=10)
    assert ports.store.row.after is None and ports.store.row.hit_count == 0
    assert ports.completions() == []


def test_an_empty_page_records_nothing():
    ports = FakePorts({})
    _run(ports)
    assert ports.recorded == []
