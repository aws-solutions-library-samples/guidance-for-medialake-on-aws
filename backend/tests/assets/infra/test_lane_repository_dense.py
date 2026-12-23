"""Moto-backed tests for dense lane chunks: continuation items, staging, part-failed writes.

The logic depends on the limits, not on their size, so every test here runs against limits a
hundred times smaller (``_small_limits``: item, chunk-cap and transaction budgets lowered
together, in their real ratios) with rows a hundred times smaller. Two tests keep the real
sizes because they prove facts about DynamoDB's real limits: the reproduction of the failed
face lane and the largest chunk replacing inside one real transaction (``REAL_SIZE``).
"""

from __future__ import annotations

import pytest
from domain import lane_time

from tests.assets.infra.test_lane_repository import (
    AUTHOR,
    MIN,
    NS,
    ORIGIN_MS,
    A,
    T,
    _lane,
    _rows,
    _window,
    lane_table,
)


@pytest.fixture
def repo():
    yield from lane_table()


#: The tests that run at DynamoDB's real sizes.
REAL_SIZE = frozenset(
    {
        "test_a_chunk_as_dense_as_the_failed_face_lane_reads_back_whole",
        "test_the_largest_chunk_replaces_inside_one_transaction",
    }
)
#: The factor the limits and the rows shrink by.
SHRINK = 100


#: What a stored item may weigh beyond the packing limit: the ``parts`` count the base item
#: names after its rows are packed.
_ITEM_SLACK = 64
_TYPES = frozenset({"S", "N", "B", "SS", "NS", "BS", "M", "L", "NULL", "BOOL"})


@pytest.fixture(autouse=True)
def _small_limits(request, monkeypatch):
    """The item limit and the transaction budget, lowered together in their real ratio (the
    four-item chunk cap is a count and keeps its value). The lane repository reads both from
    ``domain.lane_time`` at call time.

    moto refuses an item only past DynamoDB's real 400 KB, so under the small limits the
    table refuses, like DynamoDB would, any put whose item passes the lowered one: a write
    path that stores a whole chunk in one item fails here as it fails in an account."""
    if request.node.originalname in REAL_SIZE:
        return
    monkeypatch.setattr(lane_time, "CHUNK_BYTES_LIMIT", lane_time.CHUNK_BYTES_LIMIT // SHRINK)
    monkeypatch.setattr(lane_time, "TRANSACTION_BYTES", lane_time.TRANSACTION_BYTES // SHRINK)
    if "repo" in request.fixturenames:
        lanes = request.getfixturevalue("repo")
        for client in (lanes._table.meta.client, lanes._ll_client):
            client.meta.events.register("provide-client-params.dynamodb.*", _refuse_oversized_items)


def _refuse_oversized_items(params, model, **_kwargs):
    """A ``provide-client-params`` hook: refuse a put of an item over the lowered limit."""
    from boto3.dynamodb.types import TypeDeserializer
    from infra.lane_repository import _item_bytes

    def plain(item: dict) -> dict:
        # a resource Table passes Python values, the low-level client AttributeValues
        deserializer = TypeDeserializer()

        def value(v):
            marshalled = isinstance(v, dict) and len(v) == 1 and next(iter(v)) in _TYPES
            return deserializer.deserialize(v) if marshalled else v

        return {k: value(v) for k, v in item.items()}

    name = model.name
    params = params or {}
    items: list[dict] = []
    if name == "PutItem":
        items = [params["Item"]]
    elif name == "TransactWriteItems":
        items = [t["Put"]["Item"] for t in params["TransactItems"] if "Put" in t]
    elif name == "BatchWriteItem":
        items = [
            r["PutRequest"]["Item"]
            for requests in params["RequestItems"].values()
            for r in requests
            if "PutRequest" in r
        ]
    for item in items:
        size = _item_bytes(plain(item))
        assert size <= lane_time.CHUNK_BYTES_LIMIT + _ITEM_SLACK, (
            f"{item.get('SK')} is {size} bytes, over the {lane_time.CHUNK_BYTES_LIMIT}-byte item limit"
        )


def _small() -> bool:
    return lane_time.CHUNK_BYTES_LIMIT < 100_000


def _dense_count() -> int:
    """Face-shaped rows in a crowded five-minute window: 120 at real size, 12 when small."""
    return 12 if _small() else 120


FIVE_MIN = 300_000
#: A five-minute window that lands on one chunk of the absolute grid.
DENSE_START = (ORIGIN_MS // FIVE_MIN + 1) * FIVE_MIN


def _dense_face_rows(start_ms: int, count: int | None = None, *, tag: str = "a") -> list[dict]:
    """Rows shaped like the face writer's on an open block: a label plus extra keys
    (presence intervals, a vote table) that make a crowded five-minute chunk ~385 KB, or a
    hundredth of that under the small limits (fewer rows, smaller extra keys)."""
    small = _small()
    count = _dense_count() if count is None else count
    intervals, votes, notes = (3, 4, 25) if small else (34, 44, 250)
    step = FIVE_MIN // count
    return [
        {
            "segment_id": f"face-{tag}-{k}",
            "start_ms": start_ms + k * step,
            "end_ms": start_ms + k * step + step - 1,
            "payload": {
                "label": f"Person {k}",
                "confidence": 0.9,
                "presenceIntervals": [
                    {
                        "startMs": start_ms + k * step + i * 10,
                        "endMs": start_ms + k * step + i * 10 + 5,
                    }
                    for i in range(intervals)
                ],
                "celebrityVote": {f"candidate-{j}": round(j / 97, 4) for j in range(votes)},
                "notes": f"{tag}" * notes,
            },
            "created_by": "w",
            "created_by_type": "workflow",
            "run_id": "run-1",
        }
        for k in range(count)
    ]


def _few() -> int:
    """A handful of face rows: well inside one item at either scale."""
    return 1 if _small() else 10


def _write_dense(repo, rows, *, start=DENSE_START, now="t"):
    return repo.write_range(
        T,
        A,
        NS,
        rows,
        start_ms=start,
        end_ms=start + FIVE_MIN,
        author=AUTHOR,
        provenance=None,
        now=now,
    )


def _items(repo, prefix: str) -> list[dict]:
    from boto3.dynamodb.conditions import Key
    from infra import keys

    out = []

    kwargs: dict = {"KeyConditionExpression": Key("PK").eq(keys.lane_pk(T, A, NS))}
    while True:
        resp = repo._table.query(**kwargs)
        out.extend(i for i in resp["Items"] if str(i["SK"]).startswith(prefix))
        if not resp.get("LastEvaluatedKey"):
            return out
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


class TestDenseChunks:
    """A crowded chunk is written whole: its rows go to continuation items, none dropped.

    The shipped people and face lanes set no chunking (a block carries none), so a file-backed
    lane takes ``auto``: five minutes on a title up to 3 h 20 min. Density is the writer's job."""

    def test_the_shipped_lanes_chunk_a_title_at_five_minutes(self):
        from domain.lane_time import resolve_chunk_ms

        assert resolve_chunk_ms(None, has_media_timeline=False, duration_ms=90 * 60_000) == FIVE_MIN

    def test_a_chunk_as_dense_as_the_failed_face_lane_reads_back_whole(self, repo):
        from domain.lane_time import CHUNK_BYTES_LIMIT
        from infra.lane_repository import _item_bytes

        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START)
        stored = {r["segment_id"]: {**r, "ver": 1} for r in rows}
        # as large as the failed write: over the chunk limit, still under DynamoDB's own cap
        assert CHUNK_BYTES_LIMIT < _item_bytes({"rows": stored}) < 400 * 1024
        _write_dense(repo, rows)
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}
        by_id = {r["segment_id"]: r for r in read}
        for r in rows:
            assert by_id[r["segment_id"]]["payload"] == r["payload"]
        items = _items(repo, "C#")
        assert len(items) > 1
        assert all(_item_bytes(i) <= CHUNK_BYTES_LIMIT for i in items)
        assert repo.get_state(T, A, NS).production_count == len(rows)

    def test_a_dense_chunk_replaced_by_a_smaller_one_leaves_no_stale_part(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START)
        _write_dense(repo, rows)
        keep = _dense_face_rows(DENSE_START, _few(), tag="b")
        _write_dense(repo, keep, now="t2")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in keep}
        assert len(_items(repo, "C#")) == 1

    def test_history_and_a_read_at_the_old_version_keep_every_row_of_a_dense_chunk(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START)
        first = _write_dense(repo, rows)
        _write_dense(repo, _dense_face_rows(DENSE_START, _few(), tag="b"), now="t2")
        old = repo.read_range(
            T, A, NS, DENSE_START, DENSE_START + FIVE_MIN, version=first.version
        ).rows
        assert {r["segment_id"] for r in old} == {r["segment_id"] for r in rows}

    def test_a_revert_restores_a_dense_chunk(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START)
        _write_dense(repo, rows)
        second = _write_dense(repo, _dense_face_rows(DENSE_START, _few(), tag="b"), now="t2")
        repo.revert(T, A, NS, second.version, author=AUTHOR, now="t3")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}

    def test_promoting_a_dense_pending_version_writes_every_row(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _dense_face_rows(DENSE_START, _few(), tag="b"))
        rows = _dense_face_rows(DENSE_START)
        p = repo.stage_pending(
            T,
            A,
            NS,
            rows,
            start_ms=DENSE_START,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )
        repo.promote(T, A, NS, p, author={"id": "reviewer"}, now="t3")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}

    def test_erasure_reaches_the_rows_held_in_continuation_items(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START)
        for r in rows:
            r["payload"]["personId"] = "person-1"
        _write_dense(repo, rows)
        out = repo.redact_field(
            T, A, NS, field="personId", value="person-1", erasure_id="e1", now="t2"
        )
        assert out["rows_redacted"] == len(rows)
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert all("personId" not in r["payload"] for r in read)


def _rows_filling(repo, items: int) -> list[dict]:
    """The most face-shaped rows of one five-minute window whose chunk needs ``items``
    stored items, found by packing them the way the writer does."""
    from infra import keys
    from infra.lane_repository import LaneTooLarge

    pk = keys.lane_pk(T, A, NS)

    def needs(count: int) -> int:
        rows = _dense_face_rows(DENSE_START, count)
        stored = {r["segment_id"]: repo._row(r, ver=1) for r in rows}
        try:
            images = repo._chunk_images(pk, 0, stored, rev=1, ver=1, created_ver=1, purge_at=None)
        except LaneTooLarge:
            return items + 1
        return len(images)

    count = _dense_count()
    stride = max(1, count // 3)
    while needs(count + stride) <= items:
        count += stride
    while needs(count + 1) <= items:
        count += 1
    assert needs(count) == items
    return _dense_face_rows(DENSE_START, count)


class _TransactionSpy:
    """Wraps the low-level client to record what each TransactWriteItems carried."""

    def __init__(self, client):
        self._client = client
        self.calls: list[list[dict]] = []
        self.exceptions = client.exceptions

    def transact_write_items(self, **kwargs):
        self.calls.append(kwargs["TransactItems"])
        return self._client.transact_write_items(**kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _wire_bytes(transaction: list[dict]) -> int:
    import json as _json

    return len(_json.dumps(transaction, separators=(",", ":")))


class TestContinuationItemsAreNeverOrphanedOrHalfRead:
    def test_a_chunk_that_shrinks_from_three_items_to_one_leaves_no_part_behind(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _rows_filling(repo, 3), start=DENSE_START)
        assert len(_items(repo, "C#")) == 3
        keep = _dense_face_rows(DENSE_START, _few(), tag="b")
        _write_dense(repo, keep, start=DENSE_START, now="t2")
        assert [str(i["SK"]) for i in _items(repo, "C#")] == [
            str(i["SK"]) for i in _items(repo, "C#") if "#P" not in str(i["SK"])[2:]
        ]
        assert len(_items(repo, "C#")) == 1
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in keep}

    def test_listing_a_lane_counts_a_dense_chunk_once(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _rows_filling(repo, 3)
        result = _write_dense(repo, rows, start=DENSE_START)
        repo.after_production_change(T, A, NS, result.chunks)
        (lane,) = repo.list_lane_states(T, A)
        assert int(lane["production_count"]) == len(rows)
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert len(read) == len({r["segment_id"] for r in read}) == len(rows)
        assert {int(r["chunk"]) for r in read} == set(result.chunks)
        (summary,) = repo.read_summaries(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN)
        assert sum(int(e["rows"]) for e in summary["entries"].values()) == len(rows)

    def test_a_part_whose_base_is_gone_is_never_read_as_a_chunk(self, repo):
        from infra import keys

        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _rows_filling(repo, 2), start=DENSE_START)
        (c,) = {int(i["chunk"]) for i in _items(repo, "C#")}
        # retention's TTL removed the base before the part
        repo._table.delete_item(Key={"PK": keys.lane_pk(T, A, NS), "SK": keys.sk_chunk(c)})
        chunk = repo.read_chunks(T, A, NS, [c], consistent=True)[c]
        assert not chunk.exists and chunk.rows == {}
        assert repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows == []

    def test_a_chunk_missing_a_part_is_never_half_read(self, repo):
        from infra import keys
        from infra.lane_repository import LaneChunkIncomplete

        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _rows_filling(repo, 2), start=DENSE_START)
        (c,) = {int(i["chunk"]) for i in _items(repo, "C#")}
        pk = keys.lane_pk(T, A, NS)
        repo._table.delete_item(Key={"PK": pk, "SK": keys.sk_chunk_part(c, 1)})
        with pytest.raises(LaneChunkIncomplete):
            repo.read_chunks(T, A, NS, [c], consistent=True)
        # past its retention the base is an expiring chunk: read as gone, not as a half
        repo._table.update_item(
            Key={"PK": pk, "SK": keys.sk_chunk(c)},
            UpdateExpression="SET purge_at = :p",
            ExpressionAttributeValues={":p": 1},
        )
        chunk = repo.read_chunks(T, A, NS, [c], consistent=True)[c]
        assert not chunk.exists and chunk.rows == {}

    def test_the_largest_chunk_replaces_inside_one_transaction(self, repo):
        from domain.lane_time import CHUNK_ITEMS_LIMIT

        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _rows_filling(repo, CHUNK_ITEMS_LIMIT), start=DENSE_START)
        spy = _TransactionSpy(repo._ll_client)
        repo._client = spy
        rewrite = [
            {**r, "payload": {**r["payload"], "label": r["payload"]["label"] + " (fixed)"}}
            for r in _rows_filling(repo, CHUNK_ITEMS_LIMIT)
        ]
        _write_dense(repo, rewrite, start=DENSE_START, now="t2")
        (transaction,) = spy.calls
        # base and parts of the new chunk, of its history image, and STATE, V#, LANE#
        assert len(transaction) == 2 * CHUNK_ITEMS_LIMIT + 3 <= 100
        assert _wire_bytes(transaction) < 4 * 1024 * 1024
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert all(r["payload"]["label"].endswith("(fixed)") for r in read)
        assert len(read) == len(rewrite)

    def test_a_chunk_past_the_item_cap_is_refused_and_nothing_is_written(self, repo):
        from domain.lane_time import CHUNK_ITEMS_LIMIT
        from infra.lane_repository import LaneTooLarge

        _lane(repo, chunk_ms=FIVE_MIN)
        before = _write_dense(
            repo, _dense_face_rows(DENSE_START, _few(), tag="b"), start=DENSE_START
        )
        too_many = _rows_filling(repo, CHUNK_ITEMS_LIMIT) + _dense_face_rows(
            DENSE_START, _dense_count(), tag="c"
        )
        with pytest.raises(LaneTooLarge, match="fewer or smaller segments"):
            _write_dense(repo, too_many, start=DENSE_START, now="t2")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {f"face-b-{k}" for k in range(_few())}
        assert repo.get_state(T, A, NS).latest == before.version
        assert len(_items(repo, "C#")) == 1

    def test_an_append_into_a_shared_chunk_continues_it_instead_of_overflowing(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _rows_filling(repo, 2)
        half = len(rows) // 2
        first, second = rows[:half], rows[half:]
        cut = int(second[0]["start_ms"])
        repo.write_range(
            T,
            A,
            NS,
            first,
            start_ms=DENSE_START,
            end_ms=cut,
            author=AUTHOR,
            provenance=None,
            now="t1",
        )
        repo.write_range(
            T,
            A,
            NS,
            second,
            start_ms=cut,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}
        assert len(_items(repo, "C#")) == 2

    def test_erasure_in_a_continuation_item_touches_its_base(self, repo):
        """The search projection reacts to the base item only, so a redaction that lands
        in a part must also write the base, or search keeps the erased value."""
        from infra import keys

        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _rows_filling(repo, 2)
        rows[-1]["payload"]["personId"] = "person-9"
        _write_dense(repo, rows, start=DENSE_START)
        out = repo.redact_field(
            T, A, NS, field="personId", value="person-9", erasure_id="e9", now="t2"
        )
        assert out["rows_redacted"] == 1
        (c,) = {int(i["chunk"]) for i in _items(repo, "C#")}
        base = repo._table.get_item(Key={"PK": keys.lane_pk(T, A, NS), "SK": keys.sk_chunk(c)})[
            "Item"
        ]
        assert base.get("erasure_id") == "e9"

    def test_purging_the_lanes_removes_every_continuation_item(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _rows_filling(repo, 3)
        _write_dense(repo, rows, start=DENSE_START)
        _write_dense(
            repo, _dense_face_rows(DENSE_START, _few(), tag="b"), start=DENSE_START, now="t2"
        )
        assert _items(repo, "H#") and len(_items(repo, "H#")) == 3
        repo.purge_lanes(T, A, now="t3")
        assert _items(repo, "C#") == [] and _items(repo, "H#") == []


class _FailingClient:
    """The low-level client, failing the ``fail_on``-th TransactWriteItems (1-based) the
    way a throttle or a dead request would: nothing of that call is written."""

    def __init__(self, client, fail_on: int):
        self._client = client
        self.exceptions = client.exceptions
        self.calls = 0
        self.fail_on = fail_on

    def transact_write_items(self, **kwargs):
        from botocore.exceptions import ClientError

        self.calls += 1
        if self.calls == self.fail_on:
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                "TransactWriteItems",
            )
        return self._client.transact_write_items(**kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _count_and_rows(repo, start: int, end: int) -> tuple[int, int]:
    state = repo.get_state(T, A, NS)
    return state.production_count, len(repo.read_range(T, A, NS, start, end).rows)


class TestAPartFailedWriteKeepsTheLaneTrue:
    """A write that stores some chunks and then fails: the count is the rows stored, and
    nothing claims the range the write did not finish."""

    def _three_minutes(self, repo, text="w", now="t"):
        rows = [r for k in range(3) for r in _rows(ORIGIN_MS + k * MIN, text=text)]
        return repo.write_range(
            T,
            A,
            NS,
            rows,
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 3 * MIN,
            author=AUTHOR,
            provenance=None,
            now=now,
        )

    def test_an_append_that_fails_on_its_third_chunk_counts_the_two_it_stored(self, repo):
        _lane(repo)
        repo._client = _FailingClient(repo._ll_client, fail_on=3)
        with pytest.raises(Exception, match="ProvisionedThroughput"):
            self._three_minutes(repo)
        assert _count_and_rows(repo, ORIGIN_MS, ORIGIN_MS + 3 * MIN) == (30, 30)
        # no append record claims the range and the head does not cover it
        assert _items(repo, "VA#") == []
        assert repo.get_state(T, A, NS).head_ms < ORIGIN_MS + MIN

    def test_a_full_rewrite_after_a_part_failed_write_ends_with_count_equal_to_rows(self, repo):
        _lane(repo)
        repo._client = _FailingClient(repo._ll_client, fail_on=3)
        with pytest.raises(Exception, match="ProvisionedThroughput"):
            self._three_minutes(repo)
        repo._client = None
        self._three_minutes(repo, text="again", now="t2")
        assert _count_and_rows(repo, ORIGIN_MS, ORIGIN_MS + 3 * MIN) == (45, 45)
        assert repo.get_state(T, A, NS).head_ms == ORIGIN_MS + 3 * MIN

    def test_a_split_commit_that_dies_between_batches_counts_what_it_applied(self, repo):
        _lane(repo)
        chunks = 30  # 30 replaced chunks with history: past one (small) transaction
        for k in range(chunks):
            _window(repo, k, count=2)
        rows = [r for k in range(chunks) for r in _rows(ORIGIN_MS + k * MIN, 3, text="new")]
        repo._client = _FailingClient(repo._ll_client, fail_on=2)
        with pytest.raises(Exception, match="ProvisionedThroughput"):
            repo.write_range(
                T,
                A,
                NS,
                rows,
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + chunks * MIN,
                author=AUTHOR,
                provenance=None,
                now="t2",
            )
        count, read = _count_and_rows(repo, ORIGIN_MS, ORIGIN_MS + chunks * MIN)
        assert count == read and 2 * chunks < read < 3 * chunks
        repo._client = None
        (applying,) = [v for v in repo.list_versions(T, A, NS)[0] if v.get("outcome") == "applying"]
        repo.finish_split_commit(T, A, NS, int(applying["version"]), now="t3")
        assert _count_and_rows(repo, ORIGIN_MS, ORIGIN_MS + chunks * MIN) == (
            3 * chunks,
            3 * chunks,
        )

    def test_a_split_commit_rolled_back_on_a_conflict_puts_the_count_back(self, repo):
        from infra.lane_repository import LaneConflict

        _lane(repo)
        chunks = 30
        for k in range(chunks):
            _window(repo, k, count=2)
        rows = [r for k in range(chunks) for r in _rows(ORIGIN_MS + k * MIN, 3, text="new")]
        real = repo._ll_client

        class _Moves(_FailingClient):
            """Lets the first batch apply, then a window lands in the last chunk."""

            def transact_write_items(self, **kwargs):
                self.calls += 1
                out = self._client.transact_write_items(**kwargs)
                if self.calls == 1:
                    repo._client = real
                    _window(repo, chunks - 1, count=4, text="late")
                    repo._client = self
                return out

        repo._client = _Moves(real, fail_on=0)
        with pytest.raises(LaneConflict):
            repo.write_range(
                T,
                A,
                NS,
                rows,
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + chunks * MIN,
                author=AUTHOR,
                provenance=None,
                now="t2",
            )
        repo._client = real
        count, read = _count_and_rows(repo, ORIGIN_MS, ORIGIN_MS + chunks * MIN)
        assert count == read

    def test_a_held_write_that_fails_part_way_leaves_no_pending_version(self, repo):
        _lane(repo)
        _window(repo, 0)
        repo._client = _FailingClient(repo._ll_client, fail_on=1)
        with pytest.raises(Exception, match="ProvisionedThroughput"):
            repo.stage_pending(
                T,
                A,
                NS,
                _rows(ORIGIN_MS, 15, text="held"),
                start_ms=ORIGIN_MS,
                end_ms=ORIGIN_MS + MIN,
                author=AUTHOR,
                provenance=None,
                now="t2",
            )
        repo._client = None
        assert repo.get_state(T, A, NS).pending_count == 0
        assert repo.list_pending(T, A, NS)[0] == []


def _dense_minutes(chunks: int, *, tag: str, count: int | None = None) -> list[dict]:
    """``chunks`` consecutive five-minute windows of face-shaped rows, each past one item."""
    return [
        {**r, "segment_id": f"{r['segment_id']}-{k}"}
        for k in range(chunks)
        for r in _dense_face_rows(DENSE_START + k * FIVE_MIN, count, tag=tag)
    ]


def _write_dense_span(repo, rows, chunks: int, now: str = "t"):
    return repo.write_range(
        T,
        A,
        NS,
        rows,
        start_ms=DENSE_START,
        end_ms=DENSE_START + chunks * FIVE_MIN,
        author=AUTHOR,
        provenance=None,
        now=now,
    )


def _staging(repo) -> list[str]:
    return [str(i["SK"]) for i in _items(repo, "P#")]


class _FailsSecondBatch(_FailingClient):
    """Fails the second split-commit batch: the transaction that appends to ``applied``."""

    def transact_write_items(self, **kwargs):
        if any(
            "list_append(applied" in str((i.get("Update") or {}).get("UpdateExpression"))
            for i in kwargs["TransactItems"]
        ):
            self.calls += 1
            if self.calls == 2:
                from botocore.exceptions import ClientError

                raise ClientError(
                    {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                    "TransactWriteItems",
                )
        return self._client.transact_write_items(**kwargs)


class TestDenseStaging:
    """Staged rows (split commits, held writes, assemblies) continue in parts like chunks."""

    CHUNKS = 6  # six dense chunks plus their history pass one transaction's bytes

    def test_a_split_commit_of_dense_chunks_applies_every_row(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense_span(repo, _dense_minutes(self.CHUNKS, tag="a"), self.CHUNKS)
        rewrite = _dense_minutes(self.CHUNKS, tag="b")
        _write_dense_span(repo, rewrite, self.CHUNKS, now="t2")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + self.CHUNKS * FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rewrite}
        assert repo.get_state(T, A, NS).production_count == len(rewrite)
        assert _staging(repo) == []

    def test_a_dense_split_commit_that_dies_between_batches_resumes_whole(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense_span(repo, _dense_minutes(self.CHUNKS, tag="a"), self.CHUNKS)
        rewrite = _dense_minutes(self.CHUNKS, tag="b")
        repo._client = _FailsSecondBatch(repo._ll_client, fail_on=0)
        with pytest.raises(Exception, match="ProvisionedThroughput"):
            _write_dense_span(repo, rewrite, self.CHUNKS, now="t2")
        repo._client = None
        staged = _staging(repo)
        assert any("#P" in sk[2:] for sk in staged), staged
        (applying,) = [v for v in repo.list_versions(T, A, NS)[0] if v["outcome"] == "applying"]
        repo.finish_split_commit(T, A, NS, int(applying["version"]), now="t3")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + self.CHUNKS * FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rewrite}
        assert repo.get_state(T, A, NS).production_count == len(rewrite)
        assert _staging(repo) == []

    def test_a_dense_split_commit_rolled_back_on_a_conflict_clears_its_staging(self, repo):
        from infra.lane_repository import LaneConflict

        _lane(repo, chunk_ms=FIVE_MIN)
        before = _dense_minutes(self.CHUNKS, tag="a")
        _write_dense_span(repo, before, self.CHUNKS)
        real = repo._ll_client
        last = DENSE_START + (self.CHUNKS - 1) * FIVE_MIN

        class _Moves(_FailingClient):
            def transact_write_items(self, **kwargs):
                out = self._client.transact_write_items(**kwargs)
                if (
                    any(
                        "list_append(applied"
                        in str((i.get("Update") or {}).get("UpdateExpression"))
                        for i in kwargs["TransactItems"]
                    )
                    and not self.calls
                ):
                    self.calls = 1
                    repo._client = real
                    late = [
                        {**r, "segment_id": "late", "start_ms": last + 5, "end_ms": last + 9}
                        for r in _rows(last, 1)
                    ]
                    repo.write_range(
                        T,
                        A,
                        NS,
                        late,
                        start_ms=last,
                        end_ms=last + 10,
                        author=AUTHOR,
                        provenance=None,
                        now="late",
                    )
                    repo._client = self
                return out

        repo._client = _Moves(real, fail_on=0)
        with pytest.raises(LaneConflict):
            _write_dense_span(repo, _dense_minutes(self.CHUNKS, tag="b"), self.CHUNKS, now="t2")
        repo._client = None
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + self.CHUNKS * FIVE_MIN).rows
        assert repo.get_state(T, A, NS).production_count == len(read)
        assert _staging(repo) == []

    def test_a_dense_held_write_stages_in_parts_and_promotes_every_row(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        _write_dense(repo, _dense_face_rows(DENSE_START, _few(), tag="z"), start=DENSE_START)
        rows = _dense_face_rows(DENSE_START, tag="h")
        p = repo.stage_pending(
            T,
            A,
            NS,
            rows,
            start_ms=DENSE_START,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )
        assert len(_staging(repo)) == 2
        review = repo.read_range_with_pending(
            T, A, NS, DENSE_START, DENSE_START + FIVE_MIN, pending=p
        ).rows
        assert {r["segment_id"] for r in review} == {r["segment_id"] for r in rows}
        repo.promote(T, A, NS, p, author={"id": "reviewer"}, now="t3")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}
        assert _staging(repo) == []

    def test_rejecting_a_dense_held_write_deletes_every_staging_item(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        p = repo.stage_pending(
            T,
            A,
            NS,
            _dense_face_rows(DENSE_START, tag="h"),
            start_ms=DENSE_START,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )
        repo.reject(T, A, NS, p, author=AUTHOR, now="t3")
        assert _staging(repo) == []

    def test_an_assembly_that_grows_a_chunk_past_one_item_continues_its_staging(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        rows = _dense_face_rows(DENSE_START, tag="s")
        half = len(rows) // 2
        cut = int(rows[half]["start_ms"])
        p = repo.stage_pending(
            T,
            A,
            NS,
            rows[:half],
            start_ms=DENSE_START,
            end_ms=cut,
            author=AUTHOR,
            provenance=None,
            now="t1",
            outcome="open",
        )
        assert len(_staging(repo)) == 1
        repo.stage_pending(
            T,
            A,
            NS,
            rows[half:],
            start_ms=cut,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
            outcome="open",
            pending=p,
        )
        assert len(_staging(repo)) == 2
        # every staging item carries the assembly's expiry, and a hold clears all of them
        assert all("purge_at" in i for i in _items(repo, "P#"))
        repo.hold_pending(T, A, NS, p, now="t3")
        assert not any("purge_at" in i for i in _items(repo, "P#"))
        repo.promote(T, A, NS, p, author={"id": "reviewer"}, now="t4")
        read = repo.read_range(T, A, NS, DENSE_START, DENSE_START + FIVE_MIN).rows
        assert {r["segment_id"] for r in read} == {r["segment_id"] for r in rows}

    def test_staging_past_the_item_cap_is_refused_before_a_version_is_taken(self, repo):
        from domain.lane_time import CHUNK_ITEMS_LIMIT
        from infra.lane_repository import LaneTooLarge

        _lane(repo, chunk_ms=FIVE_MIN)
        too_many = _rows_filling(repo, CHUNK_ITEMS_LIMIT) + _dense_face_rows(
            DENSE_START, _dense_count(), tag="c"
        )
        with pytest.raises(LaneTooLarge, match="fewer or smaller segments"):
            repo.stage_pending(
                T,
                A,
                NS,
                too_many,
                start_ms=DENSE_START,
                end_ms=DENSE_START + FIVE_MIN,
                author=AUTHOR,
                provenance=None,
                now="t2",
            )
        assert repo.get_state(T, A, NS).latest == 0 and _staging(repo) == []

    def test_purging_the_lanes_removes_every_staging_item(self, repo):
        _lane(repo, chunk_ms=FIVE_MIN)
        repo.stage_pending(
            T,
            A,
            NS,
            _dense_face_rows(DENSE_START, tag="h"),
            start_ms=DENSE_START,
            end_ms=DENSE_START + FIVE_MIN,
            author=AUTHOR,
            provenance=None,
            now="t2",
        )
        assert len(_staging(repo)) == 2
        repo.purge_lanes(T, A, now="t3")
        assert _staging(repo) == []
