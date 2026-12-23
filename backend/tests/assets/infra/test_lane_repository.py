"""Moto-backed tests for the chunk-keyed lane.

Pins the lane model's load-bearing mechanics: a window is an append of its own chunk
(no history, no copy, flat cost with the lane's age); a replace of a past range writes
only its chunks with their history and a numbered version; a read at a version is exact
through appends and replaces; a chunk changed under a write is a conflict, never an
overwrite; identical writes write nothing.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from tests._support.read_cost import ReadCostMeter

TABLE = "test-assets-lanes"
T, A, NS = "t1", "a1", "audio.transcript"
MIN = 60_000
# an absolute origin on the minute (2026-10-23 06:14:00 UTC)
ORIGIN_MS = 1_761_200_040_000


def lane_table():
    """A moto lane table with one asset: the body of every lane test's ``repo`` fixture."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.Table(TABLE).put_item(
            Item={"PK": f"TENANT#{T}#ASSET#{A}", "SK": "META#CORE", "entity_type": "asset_core"}
        )
        from infra.lane_repository import LaneRepository

        yield LaneRepository(TABLE, dynamodb=ddb)


@pytest.fixture
def repo():
    yield from lane_table()


def _rows(start_ms: int, count: int = 15, *, step: int = 4000, text: str = "w") -> list[dict]:
    return [
        {
            "segment_id": f"s-{start_ms + k * step}",
            "start_ms": start_ms + k * step,
            "end_ms": start_ms + k * step + 3500,
            "payload": {"text": f"{text} {k}", "speaker": "S1"},
            "created_by": "w",
            "created_by_type": "workflow",
            "run_id": "run-1",
        }
        for k in range(count)
    ]


AUTHOR = {"id": "w", "type": "workflow"}


def _lane(repo, chunk_ms=MIN):
    return repo.create_lane(T, A, NS, chunk_ms=chunk_ms, origin_ns=ORIGIN_MS * 1_000_000, now="t0")


def _window(repo, k: int, **kw):
    start = ORIGIN_MS + k * MIN
    return repo.write_range(
        T,
        A,
        NS,
        _rows(start, **kw),
        start_ms=start,
        end_ms=start + MIN,
        author=AUTHOR,
        provenance={"producer": "transcribe"},
        now=f"t{k}",
    )


class TestLaneCreation:
    def test_creates_state_and_directory_once(self, repo):
        state = _lane(repo)
        assert state.chunk_ms == MIN and state.latest == 0
        again = _lane(repo)
        assert again.latest == 0  # already there: returned as is
        (entry,) = repo.list_lanes(T, A)
        assert entry["namespace"] == NS and entry["chunk_ms"] == MIN

    def test_refuses_a_lane_on_a_missing_asset(self, repo):
        from infra.lane_repository import LaneNotFound

        with pytest.raises(LaneNotFound):
            repo.create_lane(T, "nope", NS, chunk_ms=MIN, origin_ns=None, now="t0")


class TestAppends:
    def test_a_window_is_one_chunk_one_append_record_and_no_history(self, repo):
        _lane(repo)
        out = _window(repo, 0)
        assert out.kind == "append" and out.version == 1 and out.chunks == [ORIGIN_MS // MIN]
        state = repo.get_state(T, A, NS)
        assert state.latest == 1 and state.head_ms == ORIGIN_MS + MIN
        assert state.production_count == 15
        appends, _ = repo.list_versions(T, A, NS, appends=True)
        assert [a["version"] for a in appends] == [1]
        versions, _ = repo.list_versions(T, A, NS)
        assert versions == []  # appends are not edits
        chunk = repo.read_chunks(T, A, NS, [ORIGIN_MS // MIN], consistent=True)[ORIGIN_MS // MIN]
        assert chunk.rev == 1 and chunk.ver == 1 and len(chunk.rows) == 15

    def test_the_cost_of_a_window_does_not_grow_with_the_lane(self, repo):
        _lane(repo)
        for k in range(3):
            _window(repo, k)
        meter = ReadCostMeter(repo._table)
        before = meter.snapshot()
        _window(repo, 3)
        small = meter.snapshot() - before
        for k in range(4, 120):
            _window(repo, k)
        before = meter.snapshot()
        _window(repo, 120)
        large = meter.snapshot() - before
        meter.close()
        assert (small.items_read, small.items_written) == (large.items_read, large.items_written)
        assert large.items_written <= 5
        assert small.items_scanned == large.items_scanned

    def test_ten_second_windows_join_their_chunk_without_history(self, repo):
        _lane(repo)
        c = ORIGIN_MS // MIN
        for i in range(6):
            start = ORIGIN_MS + i * 10_000
            out = repo.write_range(
                T,
                A,
                NS,
                _rows(start, 3, step=3000),
                start_ms=start,
                end_ms=start + 10_000,
                author=AUTHOR,
                provenance=None,
                now="t",
            )
            assert out.kind == "append" and out.version == i + 1
        chunk = repo.read_chunks(T, A, NS, [c], consistent=True)[c]
        assert len(chunk.rows) == 18 and chunk.ver == 6 and chunk.rev == 6
        assert {r["ver"] for r in chunk.rows.values()} == set(range(1, 7))
        assert repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN, version=2).rows.__len__() == 6

    def test_a_redelivered_window_writes_nothing(self, repo):
        _lane(repo)
        _window(repo, 0)
        latest = repo.get_state(T, A, NS).latest
        out = _window(repo, 0)
        assert out.changed is False and repo.get_state(T, A, NS).latest == latest

    def test_a_processed_window_with_no_segments_moves_the_head(self, repo):
        _lane(repo)
        _window(repo, 0)
        out = _window(repo, 1, count=0)
        assert out.changed is True and out.kind == "append" and out.version == 2
        assert out.chunks == [] and out.segment_count == 0
        assert out.ranges == [(ORIGIN_MS + MIN, ORIGIN_MS + 2 * MIN)]
        state = repo.get_state(T, A, NS)
        assert state.latest == 2 and state.head_ms == ORIGIN_MS + 2 * MIN
        assert state.production_count == 15
        appends, _ = repo.list_versions(T, A, NS, appends=True)
        record = next(a for a in appends if a["version"] == 2)
        assert record["kind"] == "append" and record["segment_count"] == 0
        assert [int(v) for v in record["range"]] == [ORIGIN_MS + MIN, ORIGIN_MS + 2 * MIN]
        c = (ORIGIN_MS + MIN) // MIN
        assert not repo.read_chunks(T, A, NS, [c], consistent=True)[c].exists

    def test_a_redelivered_empty_window_writes_nothing(self, repo):
        _lane(repo)
        _window(repo, 0)
        _window(repo, 1, count=0)
        out = _window(repo, 1, count=0)
        assert out.changed is False
        state = repo.get_state(T, A, NS)
        assert state.latest == 2 and state.head_ms == ORIGIN_MS + 2 * MIN

    def test_an_empty_write_behind_the_head_writes_nothing(self, repo):
        _lane(repo)
        _window(repo, 0)
        _window(repo, 1)
        start = ORIGIN_MS + MIN + 57_000  # covered time; window 1's last row starts at 56 s
        out = repo.write_range(
            T,
            A,
            NS,
            [],
            start_ms=start,
            end_ms=start + 3_000,
            author=AUTHOR,
            provenance=None,
            now="t9",
        )
        assert out.changed is False
        state = repo.get_state(T, A, NS)
        assert state.latest == 2 and state.head_ms == ORIGIN_MS + 2 * MIN


class TestReplace:
    def test_a_past_range_rerun_writes_its_chunks_their_history_and_a_version(self, repo):
        _lane(repo)
        for k in range(3):
            _window(repo, k)
        start = ORIGIN_MS + MIN
        out = repo.write_range(
            T,
            A,
            NS,
            _rows(start, text="better"),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance={"producer": "model-2"},
            now="t9",
        )
        c = start // MIN
        assert out.kind == "replace" and out.version == 4 and out.chunks == [c]
        chunk = repo.read_chunks(T, A, NS, [c], consistent=True)[c]
        assert chunk.rev == 2 and chunk.ver == 4
        assert all(r["payload"]["text"].startswith("better") for r in chunk.rows.values())
        versions, _ = repo.list_versions(T, A, NS)
        assert [(v["version"], v["kind"], v["span"]) for v in versions] == [(4, "replace", [c])]
        assert versions[0]["bases"] == {str(c): 1}
        # the other chunks were not touched
        others = repo.read_chunks(T, A, NS, [c - 1, c + 1], consistent=True)
        assert others[c - 1].rev == 1 and others[c + 1].rev == 1

    def test_reading_at_an_earlier_version_sees_the_old_rows(self, repo):
        _lane(repo)
        for k in range(3):
            _window(repo, k)
        start = ORIGIN_MS + MIN
        repo.write_range(
            T,
            A,
            NS,
            _rows(start, text="better"),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t9",
        )
        now = repo.read_range(T, A, NS, start, start + MIN)
        assert all(r["payload"]["text"].startswith("better") for r in now.rows)
        at3 = repo.read_range(T, A, NS, start, start + MIN, version=3)
        assert all(r["payload"]["text"].startswith("w") for r in at3.rows) and len(at3.rows) == 15
        # before window 1 landed: nothing in that minute
        assert repo.read_range(T, A, NS, start, start + MIN, version=1).rows == []
        # a later window is unaffected by the replace's version
        at3_next = repo.read_range(T, A, NS, start + MIN, start + 2 * MIN, version=3)
        assert len(at3_next.rows) == 15

    def test_a_partial_range_keeps_the_rows_outside_it(self, repo):
        _lane(repo)
        _window(repo, 0)
        half = ORIGIN_MS + 30_000
        out = repo.write_range(
            T,
            A,
            NS,
            _rows(half, 2, text="fix"),
            start_ms=half,
            end_ms=ORIGIN_MS + MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        assert out.kind == "replace"
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN).rows
        first_half = [r for r in rows if r["start_ms"] < half]
        assert len(first_half) == 8 and all(
            r["payload"]["text"].startswith("w") for r in first_half
        )
        assert len([r for r in rows if r["start_ms"] >= half]) == 2

    def test_a_chunk_changed_under_the_write_is_a_conflict_not_an_overwrite(self, repo):
        from infra.lane_repository import LaneConflict

        _lane(repo)
        _window(repo, 0)
        real_read = repo.read_chunks

        def racing_read(*args, **kwargs):
            chunks = real_read(*args, **kwargs)
            repo.read_chunks = real_read
            # someone else edits the chunk between our read and our write
            repo.write_range(
                T,
                A,
                NS,
                _rows(ORIGIN_MS, 1, text="other"),
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + 4000,
                author=AUTHOR,
                provenance=None,
                now="t",
            )
            return chunks

        repo.read_chunks = racing_read
        with pytest.raises(LaneConflict) as excinfo:
            repo.write_range(
                T,
                A,
                NS,
                _rows(ORIGIN_MS, text="mine"),
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + MIN,
                author=AUTHOR,
                provenance=None,
                now="t",
            )
        assert excinfo.value.ranges == [(ORIGIN_MS, ORIGIN_MS + MIN)]
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 4000).rows
        assert rows[0]["payload"]["text"] == "other 0"

    def test_a_single_row_over_the_item_limit_is_refused(self, repo):
        """A row cannot be split across items, so one that alone passes the limit is the
        only write a chunk still refuses."""
        from infra.lane_repository import LaneTooLarge

        _lane(repo)
        big = [{**r, "payload": {"text": "x" * 400_000}} for r in _rows(ORIGIN_MS, 1)]
        with pytest.raises(LaneTooLarge, match="make the segment smaller") as refused:
            repo.write_range(
                T,
                A,
                NS,
                big,
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + MIN,
                author=AUTHOR,
                provenance=None,
                now="t",
            )
        assert "chunking" not in str(refused.value)
        assert repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN).rows == []


class TestReads:
    def test_a_range_read_reads_only_its_chunks_plus_one_for_long_rows(self, repo):
        _lane(repo)
        for k in range(10):
            _window(repo, k)
        meter = ReadCostMeter(repo._table)
        before = meter.snapshot()
        out = repo.read_range(T, A, NS, ORIGIN_MS + 5 * MIN, ORIGIN_MS + 7 * MIN)
        cost = meter.snapshot() - before
        meter.close()
        assert len(out.rows) == 30
        assert cost.items_scanned == 1 + 3  # STATE + chunks 4, 5, 6
        assert set(out.chunk_revs) == {ORIGIN_MS // MIN + k for k in (4, 5, 6)}

    def test_a_row_reaching_in_from_the_previous_chunk_is_found(self, repo):
        _lane(repo)
        long_row = {
            "segment_id": "long",
            "start_ms": ORIGIN_MS + 50_000,
            "end_ms": ORIGIN_MS + 3 * MIN,  # 2.8 minutes long
            "payload": {"text": "a long shot"},
        }
        repo.write_range(
            T,
            A,
            NS,
            [long_row],
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        assert repo.get_state(T, A, NS).max_span_ms == 3 * MIN - 50_000
        found = repo.read_range(T, A, NS, ORIGIN_MS + 2 * MIN, ORIGIN_MS + 3 * MIN).rows
        assert [r["segment_id"] for r in found] == ["long"]
        assert repo.read_range(T, A, NS, ORIGIN_MS + 3 * MIN, ORIGIN_MS + 4 * MIN).rows == []

    def test_a_whole_lane_is_one_chunk(self, repo):
        repo.create_lane(T, A, NS, chunk_ms=None, origin_ns=None, now="t0")
        out = repo.write_range(
            T,
            A,
            NS,
            _rows(0, 40, step=100_000),
            start_ms=0,
            end_ms=5_400_000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        assert out.chunks == [0]
        rows = repo.read_range(T, A, NS, 1_000_000, 2_000_000).rows
        assert len(rows) == 10

    def test_rows_carry_their_digest_for_edits(self, repo):
        from infra.lane_repository import row_digest

        _lane(repo)
        _window(repo, 0)
        (row, *_) = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 4000).rows
        assert row["digest"] == row_digest(row) and len(row["digest"]) == 16


class TestPendingVersions:
    """Held writes, assemblies, promote and reject on a lane that keeps moving."""

    def test_a_held_edit_survives_windows_and_promotes_with_none_lost(self, repo):
        _lane(repo)
        for k in range(3):
            _window(repo, k)
        start = ORIGIN_MS + MIN
        p = repo.stage_pending(
            T,
            A,
            NS,
            _rows(start, 15, text="edited"),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        assert p == 4 and repo.get_state(T, A, NS).pending_count == 1
        (held,) = repo.list_pending(T, A, NS)[0]
        assert held["version"] == 4 and held["outcome"] == "pending"
        # production is untouched, the review view shows the edit
        assert repo.read_range(T, A, NS, start, start + MIN).rows[0]["payload"]["text"] == "w 0"
        review = repo.read_range_with_pending(T, A, NS, start, start + MIN, pending=p)
        assert review.rows[0]["payload"]["text"] == "edited 0" and review.rows[0]["pending"] == 4
        # 100 windows land meanwhile
        for k in range(3, 103):
            _window(repo, k)
        out = repo.promote(T, A, NS, p, author={"id": "reviewer"}, now="t")
        # it applied after every version before it, under a fresh number
        assert out.version == 105 and out.kind == "promote"
        record = repo.get_version(T, A, NS, 4)
        assert record["outcome"] == "promoted" and record["applied_as"] == 105
        promoted = repo.get_version(T, A, NS, 105)
        assert promoted["kind"] == "promote" and promoted["pending"] == 4
        assert (
            repo.read_range(T, A, NS, start, start + MIN).rows[0]["payload"]["text"] == "edited 0"
        )
        # none of the 103 windows were lost
        assert repo.get_state(T, A, NS).production_count == 103 * 15
        assert repo.get_state(T, A, NS).pending_count == 0
        assert repo.list_pending(T, A, NS)[0] == []
        # a read at 104 sees the pre-edit rows; at 105 the edit
        assert (
            repo.read_range(T, A, NS, start, start + MIN, version=104).rows[0]["payload"]["text"]
            == "w 0"
        )

    def test_a_pending_version_keeps_its_number_when_nothing_landed_since(self, repo):
        _lane(repo)
        _window(repo, 0)
        p = repo.stage_pending(
            T,
            A,
            NS,
            _rows(ORIGIN_MS, 1, text="fix"),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 4000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        out = repo.promote(T, A, NS, p, author=AUTHOR, now="t")
        assert out.version == p == 2
        assert repo.get_version(T, A, NS, 2)["outcome"] == "production"

    def test_six_held_ten_second_windows_of_one_chunk_promote_one_by_one(self, repo):
        _lane(repo)
        ps = []
        for i in range(6):
            start = ORIGIN_MS + i * 10_000
            ps.append(
                repo.stage_pending(
                    T,
                    A,
                    NS,
                    _rows(start, 3, step=3000),
                    start_ms=start,
                    end_ms=start + 10_000,
                    author=AUTHOR,
                    provenance=None,
                    now="t",
                )
            )
        for p in ps:
            repo.promote(T, A, NS, p, author=AUTHOR, now="t")
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN).rows
        assert len(rows) == 18

    def test_a_promote_over_rows_changed_since_its_base_is_refused_naming_them(self, repo):
        from infra.lane_repository import PendingConflict

        _lane(repo)
        _window(repo, 0)
        p = repo.stage_pending(
            T,
            A,
            NS,
            _rows(ORIGIN_MS, 2, text="mine"),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 8000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        # someone else changes a row inside the patch's sub-range
        repo.write_range(
            T,
            A,
            NS,
            _rows(ORIGIN_MS, 1, text="theirs"),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 4000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        with pytest.raises(PendingConflict) as excinfo:
            repo.promote(T, A, NS, p, author=AUTHOR, now="t")
        assert excinfo.value.ranges == [(ORIGIN_MS, ORIGIN_MS + 8000)]
        # the version is still pending and can be rejected
        repo.reject(T, A, NS, p, author=AUTHOR, now="t")
        assert repo.get_version(T, A, NS, p)["outcome"] == "rejected"
        assert repo.get_state(T, A, NS).pending_count == 0

    def test_other_rows_of_the_chunk_may_change_freely(self, repo):
        _lane(repo)
        _window(repo, 0)
        p = repo.stage_pending(
            T,
            A,
            NS,
            _rows(ORIGIN_MS, 1, text="mine"),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 4000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        later = ORIGIN_MS + 40_000
        repo.write_range(
            T,
            A,
            NS,
            _rows(later, 1, text="theirs"),
            start_ms=later,
            end_ms=later + 4000,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        out = repo.promote(T, A, NS, p, author=AUTHOR, now="t")
        assert out.changed
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN).rows
        assert rows[0]["payload"]["text"] == "mine 0"
        assert [r for r in rows if r["start_ms"] == later][0]["payload"]["text"] == "theirs 0"

    def test_an_assembly_is_staged_across_calls_and_committed_once(self, repo):
        from infra.lane_repository import NotPending

        _lane(repo)
        p = repo.stage_pending(
            T,
            A,
            NS,
            _rows(ORIGIN_MS, 10),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 3 * MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
            outcome="open",
            kind="replace",
        )
        repo.stage_pending(
            T,
            A,
            NS,
            _rows(ORIGIN_MS + MIN, 10),
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 3 * MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
            pending=p,
        )
        # the staged count follows each call, so the pending list can show it
        assert repo.list_pending(T, A, NS)[0][0]["segment_count"] == 20
        out = repo.promote(T, A, NS, p, author=AUTHOR, now="t")
        assert out.version == p and out.segment_count == 20
        assert len(repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 3 * MIN).rows) == 20
        with pytest.raises(NotPending):
            repo.promote(T, A, NS, p, author=AUTHOR, now="t")


class TestSummariesAndRetention:
    def test_hour_and_day_summaries_follow_production_changes(self, repo):
        _lane(repo)
        for k in range(3):
            out = _window(repo, k)
            repo.after_production_change(T, A, NS, out.chunks)
        hours = repo.read_summaries(T, A, NS, ORIGIN_MS, ORIGIN_MS + 3 * MIN, level="hour")
        assert len(hours) == 1
        entries = hours[0]["entries"]
        assert len(entries) == 3 and all(e["rows"] == 15 for e in entries.values())
        days = repo.read_summaries(T, A, NS, ORIGIN_MS, ORIGIN_MS + 3 * MIN, level="day")
        assert len(days) == 1 and sum(e["rows"] for e in days[0]["entries"].values()) == 45
        # a replace of one minute re-summarises that chunk only
        start = ORIGIN_MS + MIN
        out = repo.write_range(
            T,
            A,
            NS,
            _rows(start, 5),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t",
        )
        repo.after_production_change(T, A, NS, out.chunks)
        entries = repo.read_summaries(T, A, NS, ORIGIN_MS, ORIGIN_MS + 3 * MIN)[0]["entries"]
        assert sorted(e["rows"] for e in entries.values()) == [5, 15, 15]
        assert entries[str(start // MIN)]["rev"] == 2

    def test_a_finite_retention_stamps_purge_at_and_reads_drop_expired_chunks(self, repo):
        _lane(repo)
        week = 7 * 86_400_000
        out = _window(repo, 0)
        repo.after_production_change(T, A, NS, out.chunks, retention_ms=week)
        c = ORIGIN_MS // MIN
        chunk = repo.read_chunks(T, A, NS, [c], consistent=True)[c]
        assert chunk.purge_at == (ORIGIN_MS + MIN + week) // 1000
        hours = repo.read_summaries(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN)
        assert hours and len(hours[0]["entries"]) == 1
        before = ORIGIN_MS + MIN + week - 1000
        assert len(repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN, now_ms=before).rows) == 15
        after = ORIGIN_MS + MIN + week
        assert repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + MIN, now_ms=after).rows == []

    def test_the_default_retention_stamps_nothing(self, repo):
        _lane(repo)
        out = _window(repo, 0)
        repo.after_production_change(T, A, NS, out.chunks)
        c = ORIGIN_MS // MIN
        assert repo.read_chunks(T, A, NS, [c], consistent=True)[c].purge_at is None


class TestPurge:
    def test_purging_an_asset_deletes_its_lanes_and_refuses_a_racing_window(self, repo):
        from infra.lane_repository import LaneNotFound

        _lane(repo)
        for k in range(3):
            _window(repo, k)
        deleted = repo.purge_lanes(T, A, now="t9")
        assert deleted >= 3 + 3  # chunks and their append records at least
        state = repo.get_state(T, A, NS)
        assert state is not None and state.purged_at == "t9"
        with pytest.raises(LaneNotFound):
            _window(repo, 3)
        with pytest.raises(LaneNotFound):
            repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 3 * MIN)


class TestSplitCommits:
    """A replace past one transaction is staged, then applied a batch at a time; a crash
    is resumed by the finisher; a conflict rolls the applied chunks back."""

    @pytest.fixture(autouse=True)
    def _small_transactions(self, monkeypatch):
        # Six chunks changed → 12 chunk items + 3 control > 14: the split path, in
        # batches of about four chunks, without writing hundreds of chunks per test.
        import infra.lane_repository as lr

        monkeypatch.setattr(lr, "_TRANSACTION_ITEMS", 14)

    def _rerun(self, repo, text="v2"):
        rows = [r for k in range(6) for r in _rows(ORIGIN_MS + k * MIN, 15, text=text)]
        return repo.write_range(
            T,
            A,
            NS,
            rows,
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 6 * MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )

    def test_a_large_rerun_applies_in_batches_and_tells_the_finisher(self, repo):
        import infra.lane_repository as lr

        told: list = []
        repo._finisher = told.append
        _lane(repo)
        for k in range(6):
            _window(repo, k)
        out = self._rerun(repo)
        assert out.changed and out.chunks == list(range(out.chunks[0], out.chunks[0] + 6))
        n = out.version
        assert told == [lr.SplitCommitRef(T, A, NS, n)]
        record = repo.get_version(T, A, NS, n)
        assert record["outcome"] == "production"
        assert sorted(record["applied"]) == out.chunks and record["committed_at"] == "t2"
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert len(rows) == 90 and all(r["payload"]["text"].startswith("v2") for r in rows)
        # the stage is cleared, the history kept, the counters moved
        assert lr._pending_rows(repo, lr.keys.lane_pk(T, A, NS), n) == []
        before = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN, version=n - 1).rows
        assert all(r["payload"]["text"].startswith("w") for r in before)
        assert repo.get_state(T, A, NS).production_count == 90

    def test_a_crash_mid_apply_is_finished_by_the_finisher(self, repo, monkeypatch):

        _lane(repo)
        for k in range(6):
            _window(repo, k)
        # the first transaction lands, then the process dies
        real = repo._ll_client.transact_write_items
        calls = {"n": 0}

        def one_then_crash(**kw):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("lambda timed out")
            return real(**kw)

        monkeypatch.setattr(repo._ll_client, "transact_write_items", one_then_crash)
        with pytest.raises(RuntimeError):
            self._rerun(repo)
        monkeypatch.setattr(repo._ll_client, "transact_write_items", real)
        n = repo.get_state(T, A, NS).latest
        record = repo.get_version(T, A, NS, n)
        assert record["outcome"] == "applying" and 0 < len(record["applied"]) < 6
        mixed = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert {r["payload"]["text"][:2] for r in mixed} == {"v2", "w "}
        # the finisher resumes from `applied`
        assert repo.finish_split_commit(T, A, NS, n, now="t3") == "production"
        record = repo.get_version(T, A, NS, n)
        assert record["outcome"] == "production" and len(record["applied"]) == 6
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert all(r["payload"]["text"].startswith("v2") for r in rows)
        assert repo.finish_split_commit(T, A, NS, n, now="t4") == "production"  # idempotent
        assert repo.finish_split_commit(T, A, NS, n + 7, now="t4") == "missing"

    def _crash_after_first_transaction(self, repo, monkeypatch) -> int:
        real = repo._ll_client.transact_write_items
        calls = {"n": 0}

        def one_then_crash(**kw):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("lambda timed out")
            return real(**kw)

        monkeypatch.setattr(repo._ll_client, "transact_write_items", one_then_crash)
        with pytest.raises(RuntimeError):
            self._rerun(repo)
        monkeypatch.setattr(repo._ll_client, "transact_write_items", real)
        return repo.get_state(T, A, NS).latest

    def _setup_six(self, repo):
        _lane(repo)
        for k in range(6):
            _window(repo, k)

    def test_an_applying_version_has_a_start_time_and_is_fresh_at_first(self, repo, monkeypatch):
        import infra.lane_repository as lr

        self._setup_six(repo)
        n = self._crash_after_first_transaction(repo, monkeypatch)
        record = repo.get_version(T, A, NS, n)
        assert isinstance(record["applying_at"], int)
        assert lr.present_version(record, repo.applying_stale_seconds)["outcome"] == "applying"

    def test_a_write_stuck_applying_reads_as_failed_with_a_reason(self, repo, monkeypatch):
        import time

        import infra.lane_repository as lr

        self._setup_six(repo)
        n = self._crash_after_first_transaction(repo, monkeypatch)
        record = repo.get_version(T, A, NS, n)
        later = time.time() + repo.applying_stale_seconds + 5
        shown = lr.present_version(record, repo.applying_stale_seconds, now_s=later)
        assert shown["outcome"] == "failed" and shown["stale"] is True
        assert shown["failed_reason"] == lr.STALE_APPLYING_REASON

    def test_the_stale_limit_is_configurable(self, repo, monkeypatch):
        import infra.lane_repository as lr

        monkeypatch.setenv("LANE_APPLYING_STALE_SECONDS", "321")
        assert lr.LaneRepository(repo._table_name).applying_stale_seconds == 321
        assert (
            lr.LaneRepository(repo._table_name, applying_stale_seconds=9).applying_stale_seconds
            == 9
        )

    def test_the_finisher_rolls_back_a_stale_write_and_ends_it_failed(self, repo, monkeypatch):
        import time

        self._setup_six(repo)
        n = self._crash_after_first_transaction(repo, monkeypatch)
        # the finisher could not finish it for longer than the limit
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 10_000)
        assert repo.finish_split_commit(T, A, NS, n, now="t9") == "failed"
        record = repo.get_version(T, A, NS, n)
        assert record["outcome"] == "failed" and record["failed_reason"]
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert len(rows) == 90 and all(r["payload"]["text"].startswith("w") for r in rows)
        assert repo.get_state(T, A, NS).production_count == 90
        # settled: asking again changes nothing
        assert repo.finish_split_commit(T, A, NS, n, now="t10") == "failed"

    def test_a_new_write_is_not_blocked_by_a_stale_applying_version(self, repo, monkeypatch):
        self._setup_six(repo)
        n = self._crash_after_first_transaction(repo, monkeypatch)
        out = self._rerun(repo, text="v3")
        assert out.version > n and out.changed
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert all(r["payload"]["text"].startswith("v3") for r in rows)
        assert repo.get_version(T, A, NS, out.version)["outcome"] == "production"

    def test_a_write_that_died_while_staging_is_not_applied_half_done(self, repo, monkeypatch):
        import time

        self._setup_six(repo)
        real = repo._write_staging
        calls = {"n": 0}

        def staging_dies(images):
            calls["n"] += 1
            if calls["n"] > 2:
                raise RuntimeError("lambda timed out")
            return real(images)

        monkeypatch.setattr(repo, "_write_staging", staging_dies)
        with pytest.raises(RuntimeError):
            self._rerun(repo)
        monkeypatch.setattr(repo, "_write_staging", real)
        n = repo.get_state(T, A, NS).latest
        assert repo.get_version(T, A, NS, n)["outcome"] == "applying"
        # not complete: it must not be applied as if it were
        assert repo.finish_split_commit(T, A, NS, n, now="t3") == "staging"
        assert repo.get_version(T, A, NS, n)["outcome"] == "applying"
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert all(r["payload"]["text"].startswith("w") for r in rows)
        # and once it is stale it ends failed
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 10_000)
        assert repo.finish_split_commit(T, A, NS, n, now="t4") == "failed"

    def test_the_finisher_is_told_before_the_version_record_exists(self, repo):
        seen: list = []
        repo._finisher = lambda ref: seen.append(repo.get_version(T, A, NS, ref.version))
        self._setup_six(repo)
        self._rerun(repo)
        assert seen == [None]

    def test_a_conflict_while_applying_rolls_the_applied_chunks_back(self, repo, monkeypatch):
        import infra.lane_repository as lr

        _lane(repo)
        for k in range(6):
            _window(repo, k)
        # a racing edit of the LAST chunk lands after the first batch is applied
        real = repo._ll_client.transact_write_items
        calls = {"n": 0}

        def race_after_first(**kw):
            calls["n"] += 1
            if calls["n"] == 2:
                start = ORIGIN_MS + 5 * MIN
                repo.write_range(
                    T,
                    A,
                    NS,
                    _rows(start, 3, text="racer"),
                    start_ms=start,
                    end_ms=start + MIN,
                    author=AUTHOR,
                    provenance=None,
                    now="t2b",
                )
            return real(**kw)

        monkeypatch.setattr(repo._ll_client, "transact_write_items", race_after_first)
        with pytest.raises(lr.LaneConflict) as exc:
            self._rerun(repo)
        assert exc.value.ranges == [(ORIGIN_MS + 5 * MIN, ORIGIN_MS + 6 * MIN)]
        n = repo.get_state(T, A, NS).latest - 1  # the racer took the version after ours
        record = repo.get_version(T, A, NS, n)
        assert record["outcome"] == "conflicted" and sorted(record["rolled_back"]) == sorted(
            record["applied"]
        )
        # production is as it was, plus the racer's chunk; nothing of ours remains
        rows = repo.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        texts = {r["payload"]["text"].split(" ")[0] for r in rows}
        assert texts == {"w", "racer"}
        assert lr._pending_rows(repo, lr.keys.lane_pk(T, A, NS), n) == []
        # the rolled-back chunks moved their rev, so a reader's stale CAS still fails
        first = repo.read_chunks(T, A, NS, [record["applied"][0]], consistent=True)
        assert next(iter(first.values())).rev == 3


class TestBlockVersionStamp:
    """Each version row records the full block version the rows were checked against."""

    def test_an_append_a_replace_and_a_promoted_pending_version_carry_it(self, repo):
        _lane(repo)
        start = ORIGIN_MS
        appended = repo.write_range(
            T,
            A,
            NS,
            _rows(start),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t0",
            block_version="1.0.0",
        )
        assert repo.get_version(T, A, NS, appended.version)["block_version"] == "1.0.0"

        replaced = repo.write_range(
            T,
            A,
            NS,
            _rows(start, text="better"),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t1",
            block_version="1.1.0",
        )
        assert repo.get_version(T, A, NS, replaced.version)["block_version"] == "1.1.0"

        pending = repo.stage_pending(
            T,
            A,
            NS,
            _rows(start, 1, text="fix"),
            start_ms=start,
            end_ms=start + 4000,
            author=AUTHOR,
            provenance=None,
            now="t2",
            block_version="1.2.0",
        )
        assert repo.get_version(T, A, NS, pending)["block_version"] == "1.2.0"
        promoted = repo.promote(T, A, NS, pending, author=AUTHOR, now="t3")
        assert repo.get_version(T, A, NS, promoted.version)["block_version"] == "1.2.0"

    def test_a_write_with_no_stamp_has_no_attribute(self, repo):
        _lane(repo)
        _window(repo, 0)
        assert "block_version" not in repo.get_version(T, A, NS, 1)
        versions, _ = repo.list_versions(T, A, NS)
        assert all("block_version" not in v for v in versions)
