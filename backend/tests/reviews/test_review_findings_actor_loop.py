"""RV-018 / RV-036: partition reads (My Reviews, a queue, Next) are bounded and keep looking.

The k-way merge serves several GSI2 partitions at once; with queues the pairs that can share
a review are a user's partition and a queue partition (a review is in both).
"""

from __future__ import annotations

import pytest
from domain.models import AssignmentType, Priority, Review, ReviewAsset, RowState

from tests.reviews.conftest import TABLE_NAME


def _repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _seed(repo, n, *, closed=(), queue=None, user="u1"):
    """n reviews assigned to ``user`` (or unassigned in ``queue``), due in order; ``closed``
    ones are decided with their assignment rows still open (indexer lag)."""
    for i in range(n):
        review_id = f"rev_{queue or 'u'}_{i:03d}"
        repo.create_review(
            Review(
                review_id=review_id,
                tenant_id="tenant-A",
                title=f"t{i}",
                type_id="general",
                priority=Priority.NORMAL,
                queue_id=queue or "general",
                assignees=[] if queue else [user],
                assets=[ReviewAsset(asset_id=f"a{i}")],
                due_at=f"2026-12-{1 + i // 24:02d}T{i % 24:02d}:00:00Z",
                version=1,
                created_by="creator",
                created_at="2026-11-01T00:00:00Z",
            )
        )
        if i in closed:
            repo.table.update_item(
                Key={"PK": f"TENANT#tenant-A#REVIEW#{review_id}", "SK": "METADATA"},
                UpdateExpression="SET #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "approved"},
            )


def test_next_review_looks_past_non_actionable_candidates(reviews_table):
    """RV-036: three decided-but-not-yet-closed rows used to end the search."""
    repo = _repo(reviews_table)
    _seed(repo, 8, closed=range(7))
    served, _ = repo.list_actor_candidates("u1", page_size=1)
    assert [r.review_id for r in served] == ["rev_u_007"]


def test_pages_cover_every_review_exactly_once(reviews_table):
    repo = _repo(reviews_table)
    _seed(repo, 40)
    _seed(repo, 15, queue="qc")
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        served, cursor = _user_and_queue(repo, "qc", page_size=10, cursor=cursor)
        seen.extend(r.review_id for r in served)
        pages += 1
        if cursor is None:
            break
        assert pages < 20
    assert len(seen) == 55 and len(set(seen)) == 55


def test_closing_rows_between_pages_skips_nothing(reviews_table):
    """The old offset cursor shifted when rows closed, skipping later reviews."""
    repo = _repo(reviews_table)
    _seed(repo, 20)
    first, cursor = repo.list_actor_candidates("u1", page_size=5)
    for review in first:  # the user decides the first page; its rows close
        repo.close_row(review.review_id, "u1", AssignmentType.USER, RowState.DONE, closed_at="x")
    second, _ = repo.list_actor_candidates("u1", page_size=5, cursor=cursor)
    assert [r.review_id for r in second] == [f"rev_u_{i:03d}" for i in range(5, 10)]


def test_partition_reads_are_bounded(reviews_table, monkeypatch):
    repo = _repo(reviews_table)
    _seed(repo, 60)
    limits = []
    real = repo.table.query

    def spy(**kwargs):
        limits.append(kwargs.get("Limit"))
        return real(**kwargs)

    monkeypatch.setattr(repo.table, "query", spy)
    repo.list_actor_candidates("u1", page_size=1)
    assert limits and all(limit is not None and limit <= 25 for limit in limits)
    assert len(limits) == 1  # one bounded page served Next Review


@pytest.mark.parametrize("bad", ["!!", "e30="])  # garbage; {} with no "after"
def test_a_bad_cursor_is_refused(reviews_table, bad):
    from domain.errors import InvalidCursorError

    with pytest.raises(InvalidCursorError):
        _repo(reviews_table).list_actor_candidates("u1", cursor=bad)


def _user_and_queue(repo, queue_id, **kw):
    """The merge over u1's partition and a queue's partition."""
    from infra import keys

    return repo.list_partitions(
        [
            keys.assignee_user_gsi2pk("tenant-A", "u1"),
            keys.queue_work_gsi2pk("tenant-A", queue_id),
        ],
        **kw,
    )


def _add_queue_row(repo, review_id, queue_id):
    """Put an assigned review's row in a second queue partition too (two rows, one sort key)."""
    repo.open_row_for(repo.get_review(review_id), queue_id, AssignmentType.QUEUE, "creator")


def test_a_review_with_two_open_rows_is_served_once(reviews_table):
    repo = _repo(reviews_table)
    _seed(repo, 3)
    for i in range(3):
        _add_queue_row(repo, f"rev_u_{i:03d}", "qc")
    seen, cursor = [], None
    while True:
        served, cursor = _user_and_queue(repo, "qc", page_size=1, cursor=cursor)
        seen.extend(r.review_id for r in served)
        if cursor is None:
            break
    assert seen == ["rev_u_000", "rev_u_001", "rev_u_002"]


def test_a_throttled_lookup_is_retried_not_skipped(reviews_table, monkeypatch):
    repo = _repo(reviews_table)
    _seed(repo, 4)
    real = repo._dynamodb_batch_get
    state = {"throttle": "rev_u_001"}

    def flaky(key_list):
        out = real(key_list)
        target = state["throttle"]
        if target:
            out["unprocessed"] = [k for k in key_list if k["PK"].endswith(target)]
            out["items"] = [i for i in out["items"] if i["review_id"] != target]
        return out

    monkeypatch.setattr(repo, "_dynamodb_batch_get", flaky)
    first, cursor = repo.list_actor_candidates("u1", page_size=4)
    assert [r.review_id for r in first] == ["rev_u_000"]  # stopped at the throttled one
    state["throttle"] = None
    rest, _ = repo.list_actor_candidates("u1", page_size=4, cursor=cursor)
    assert [r.review_id for r in rest] == ["rev_u_001", "rev_u_002", "rev_u_003"]


def test_a_twin_row_outside_the_window_is_not_served_again(reviews_table):
    """CodeRabbit run 1, finding 2: page size 5, four single-row reviews, then a review
    with both a user and a queue row; the window ends on the user row."""
    repo = _repo(reviews_table)
    _seed(repo, 6)
    _add_queue_row(repo, "rev_u_004", "qc")
    first, cursor = _user_and_queue(repo, "qc", page_size=5)
    second, _ = _user_and_queue(repo, "qc", page_size=5, cursor=cursor)
    ids = [r.review_id for r in first + second]
    assert ids == [f"rev_u_{i:03d}" for i in range(6)]
