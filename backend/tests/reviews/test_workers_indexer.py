"""reviews-indexer worker tests.

Covers the dual duty per DynamoDB Streams record:
- INSERT/MODIFY → full-document projection upsert (version-guarded LWW, F6);
- decision-finalizing transition → close remaining open rows exactly once,
  idempotent on replay;
- ``{"action": "reindex"}`` rebuilds the projection AND sweeps unclosed rows;
- non-METADATA records never reach the handler logic (structural ESM filter,
  asserted here by feeding an unfiltered non-METADATA record and confirming the
  handler treats only NewImage-bearing METADATA rows).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeSerializer
from domain.models import Priority, Review, ReviewAsset, ReviewStatus, RowState

from tests.reviews.conftest import TABLE_NAME

_serializer = TypeSerializer()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _review(**kw) -> Review:
    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "Review this",
        "type_id": "general",
        "queue_id": "general",
        "priority": Priority.HIGH,
        "assignees": ["u1", "u2"],
        "due_at": "2999-01-01T00:00:00Z",
        "version": 3,
        "created_by": "creator",
        "created_at": "2026-07-21T00:00:00Z",
        "updated_at": "2026-07-21T00:00:00Z",
        "assets": [ReviewAsset(asset_id="a1")],
        "mentioned_users": ["m1"],
    }
    base.update(kw)
    return Review(**base)


def _image(review: Review, **extra) -> dict:
    """Serialize a review (+ extra attrs) into a DynamoDB stream image."""
    from infra.repositories import _to_dynamo

    item = review.model_dump(mode="json", exclude_none=True)
    item.update(extra)
    # As DynamoDB streams them: numbers are Decimals (overdue_grace_hours is a float).
    return {k: _serializer.serialize(v) for k, v in _to_dynamo(item).items()}


def _record(event_name: str, new_review: Review | None, old_status: str | None = None, **extra):
    dynamodb: dict = {"Keys": {"SK": {"S": "METADATA"}}, "SequenceNumber": f"seq-{event_name}"}
    if new_review is not None:
        dynamodb["NewImage"] = _image(new_review, **extra)
    if old_status is not None:
        dynamodb["OldImage"] = {"status": {"S": old_status}}
    return {"eventID": f"e-{event_name}", "eventName": event_name, "dynamodb": dynamodb}


@pytest.fixture
def os_client():
    """A fake OpenSearch client: no existing doc, capturing index() calls."""
    client = MagicMock()
    client.get.return_value = {"found": False}
    return client


@pytest.fixture
def patched(monkeypatch, os_client, reviews_table):
    """Patch the indexer's OS client + tenant repo factory onto moto."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("REVIEWS_INDEX", "reviews-0001")
    from infra.repositories import ReviewRepository
    from workers.reviews_indexer import handler as ix

    monkeypatch.setattr(ix, "_get_os_client", lambda: os_client)

    def _repo_for(tenant_id):
        return ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)

    monkeypatch.setattr(ix, "_repo_for", _repo_for)
    return ix


# ---------------------------------------------------------------------------
# Projection upsert
# ---------------------------------------------------------------------------


def test_insert_produces_full_doc_upsert(patched, os_client, lambda_ctx):
    review = _review()
    resp = patched.handler({"Records": [_record("INSERT", review)]}, lambda_ctx)

    assert resp == {"batchItemFailures": []}
    os_client.index.assert_called_once()
    _, kwargs = os_client.index.call_args
    doc = kwargs["body"]
    assert kwargs["id"] == "r1"
    assert doc["id"] == "r1"
    assert doc["tenant_id"] == "t1"
    assert doc["title"] == "Review this"
    # Priority split (ordinal sorts, label displays/filters) — FIX-1/B1.
    assert doc["priority_ordinal"] == "P1"
    assert doc["priority_label"] == "high"
    assert "priority" not in doc
    assert doc["requested_by"] == "creator"
    assert doc["assignees"] == ["u1", "u2"]
    assert doc["queue_id"] == "general"
    assert doc["unassigned"] is False
    assert doc["claim_user_id"] is None
    assert doc["needs_staffing"] is False
    assert "team_id" not in doc
    assert doc["mentioned_users"] == ["m1"]
    assert doc["asset_ids"] == ["a1"]
    assert doc["is_overdue"] is False
    assert doc["has_segments"] is False
    assert doc["version"] == 3


def test_modify_upserts_updated_doc(patched, os_client, lambda_ctx):
    review = _review(status=ReviewStatus.IN_PROGRESS, version=4)
    patched.handler({"Records": [_record("MODIFY", review, old_status="pending")]}, lambda_ctx)
    _, kwargs = os_client.index.call_args
    assert kwargs["body"]["status"] == "in_progress"
    assert kwargs["body"]["version"] == 4


def test_version_lww_skips_stale_upsert(patched, os_client, lambda_ctx):
    # Indexed doc already at version 5; incoming record is version 3 → skip.
    os_client.get.return_value = {"found": True, "_source": {"version": 5}}
    review = _review(version=3)
    patched.handler({"Records": [_record("MODIFY", review, old_status="pending")]}, lambda_ctx)
    os_client.index.assert_not_called()


def test_version_lww_applies_newer_upsert(patched, os_client, lambda_ctx):
    os_client.get.return_value = {"found": True, "_source": {"version": 2}}
    review = _review(version=3)
    patched.handler({"Records": [_record("MODIFY", review, old_status="pending")]}, lambda_ctx)
    os_client.index.assert_called_once()


def test_overdue_computed_from_due_at(patched, os_client, lambda_ctx):
    review = _review(due_at="2000-01-01T00:00:00Z", status=ReviewStatus.PENDING)
    patched.handler({"Records": [_record("INSERT", review)]}, lambda_ctx)
    _, kwargs = os_client.index.call_args
    assert kwargs["body"]["is_overdue"] is True


# ---------------------------------------------------------------------------
# Row closure on decision-finalizing transition
# ---------------------------------------------------------------------------


def _seed_review_with_open_rows(reviews_table, review: Review) -> None:
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, review.tenant_id, dynamodb_resource=reviews_table)
    repo.create_review(review)


def _open_rows(reviews_table, review_id, tenant_id="t1"):
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)
    return [r for r in repo.list_assignment_rows(review_id) if r.is_open]


def test_finalizing_transition_closes_rows_once(patched, reviews_table, os_client, lambda_ctx):
    review = _review(assignees=["u1", "u2"], status=ReviewStatus.PENDING, version=3)
    _seed_review_with_open_rows(reviews_table, review)
    assert len(_open_rows(reviews_table, "r1")) == 3  # two assignees + the queue row

    finalized = _review(assignees=["u1", "u2"], status=ReviewStatus.APPROVED, version=4)
    patched.handler({"Records": [_record("MODIFY", finalized, old_status="pending")]}, lambda_ctx)

    remaining = _open_rows(reviews_table, "r1")
    assert remaining == []
    # Rows persist on the base table but are superseded (GSI2 dropped).
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    all_rows = repo.list_assignment_rows("r1")
    assert all(r.row_state == RowState.SUPERSEDED for r in all_rows)


def test_finalizing_closure_idempotent_on_replay(patched, reviews_table, os_client, lambda_ctx):
    review = _review(assignees=["u1", "u2"], status=ReviewStatus.PENDING, version=3)
    _seed_review_with_open_rows(reviews_table, review)
    finalized = _review(assignees=["u1", "u2"], status=ReviewStatus.REJECTED, version=4)
    rec = _record("MODIFY", finalized, old_status="in_progress")

    patched.handler({"Records": [rec]}, lambda_ctx)
    # Replay the same record (ESM retry) — no rows re-open, no error.
    patched.handler({"Records": [rec]}, lambda_ctx)
    assert _open_rows(reviews_table, "r1") == []


def test_insert_never_closes_rows(patched, reviews_table, os_client, lambda_ctx):
    # A brand-new finalized review would be unusual, but INSERT must not sweep.
    review = _review(assignees=["u1", "u2"], status=ReviewStatus.PENDING, version=3)
    _seed_review_with_open_rows(reviews_table, review)
    patched.handler(
        {"Records": [_record("INSERT", _review(status=ReviewStatus.PENDING))]}, lambda_ctx
    )
    assert len(_open_rows(reviews_table, "r1")) == 3  # two assignees + the queue row


def test_non_finalizing_transition_leaves_rows_open(patched, reviews_table, os_client, lambda_ctx):
    review = _review(assignees=["u1", "u2"], status=ReviewStatus.PENDING, version=3)
    _seed_review_with_open_rows(reviews_table, review)
    moved = _review(assignees=["u1", "u2"], status=ReviewStatus.IN_PROGRESS, version=4)
    patched.handler({"Records": [_record("MODIFY", moved, old_status="pending")]}, lambda_ctx)
    assert len(_open_rows(reviews_table, "r1")) == 3  # two assignees + the queue row


def test_already_finalizing_modify_is_noop_sweep(patched, reviews_table, os_client, lambda_ctx):
    # OldImage already finalizing → not a transition → no closure attempt.
    review = _review(assignees=["u1", "u2"], status=ReviewStatus.PENDING, version=3)
    _seed_review_with_open_rows(reviews_table, review)
    doc = _review(assignees=["u1", "u2"], status=ReviewStatus.APPROVED, version=5)
    patched.handler({"Records": [_record("MODIFY", doc, old_status="approved")]}, lambda_ctx)
    # Rows stay open because this MODIFY is not the finalizing transition.
    assert len(_open_rows(reviews_table, "r1")) == 3  # two assignees + the queue row


# ---------------------------------------------------------------------------
# Non-METADATA / missing image handling
# ---------------------------------------------------------------------------


def test_record_without_new_image_is_skipped(patched, os_client, lambda_ctx):
    rec = {"eventID": "e1", "eventName": "MODIFY", "dynamodb": {"Keys": {"SK": {"S": "METADATA"}}}}
    resp = patched.handler({"Records": [rec]}, lambda_ctx)
    assert resp == {"batchItemFailures": []}
    os_client.index.assert_not_called()


def test_remove_event_never_deletes(patched, os_client, lambda_ctx):
    review = _review()
    rec = _record("REMOVE", None)
    rec["dynamodb"]["OldImage"] = _image(review)
    patched.handler({"Records": [rec]}, lambda_ctx)
    os_client.index.assert_not_called()
    os_client.delete.assert_not_called()


def test_partial_batch_failure_reported(patched, os_client, lambda_ctx):
    good = _record("INSERT", _review(review_id="r1"))
    bad = _record("INSERT", _review(review_id="r2"))
    bad["eventID"] = "e-bad"
    bad["dynamodb"]["SequenceNumber"] = "seq-bad"

    def _index(*a, **kw):
        if kw.get("id") == "r2":
            raise RuntimeError("boom")
        return None

    os_client.index.side_effect = _index
    resp = patched.handler({"Records": [good, bad]}, lambda_ctx)
    # A stream ESM checkpoints on the SequenceNumber, never the eventID (RV-051).
    assert resp["batchItemFailures"] == [{"itemIdentifier": "seq-bad"}]


# ---------------------------------------------------------------------------
# Reindex self-heal (F4)
# ---------------------------------------------------------------------------


def test_reindex_rebuilds_and_sweeps(patched, reviews_table, os_client, lambda_ctx):
    from infra.repositories import ReviewRepository

    # One open pending review + one finalized review with a lingering open row.
    pending = _review(review_id="r_pending", status=ReviewStatus.PENDING, assignees=["u1"])
    _seed_review_with_open_rows(reviews_table, pending)

    finalized = _review(review_id="r_done", status=ReviewStatus.PENDING, assignees=["ua", "ub"])
    _seed_review_with_open_rows(reviews_table, finalized)
    # Flip its stored status to approved WITHOUT closing rows (simulates the
    # extended-outage gap the reindex sweep repairs).
    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    from infra import keys

    repo.table.update_item(
        Key={"PK": keys.review_pk("t1", "r_done"), "SK": "METADATA"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "approved"},
    )

    result = patched.handler({"action": "reindex"}, lambda_ctx)

    assert result["reindexed"] == 2
    assert result["rows_swept"] == 3  # both assignee rows and the queue row on r_done
    assert os_client.index.call_count == 2
    # The finalized review's rows are now closed; the pending review's stay open.
    assert _open_rows(reviews_table, "r_done") == []
    assert len(_open_rows(reviews_table, "r_pending")) == 2  # its assignee and queue rows


def test_a_segmented_review_indexes_its_subjects_from_their_rows(
    patched, reviews_table, os_client, lambda_ctx
):
    """The streamed item no longer carries subjects; the indexer reads the
    SUBJECT# rows so labels and keys stay searchable."""
    from infra.repositories import ReviewRepository

    from tests.reviews._subjects import key, subject

    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    review = _review(
        assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1", label="Intro"), subject("s2")])]
    )
    repo.create_review(review)
    stored = Review.model_validate(repo._review_item(review))
    assert stored.subjects() == []
    patched.handler({"Records": [_record("INSERT", stored)]}, lambda_ctx)
    doc = os_client.index.call_args.kwargs["body"]
    assert doc["has_segments"] is True
    assert doc["subject_keys"] == [key("s1"), key("s2")]
    assert doc["segment_labels"] == ["Intro", "s2"]


def test_reindex_does_not_overwrite_a_newer_document(patched, reviews_table, os_client, lambda_ctx):
    """RV-037: a reindex racing the stream keeps the newer projection."""
    pending = _review(review_id="r1", status=ReviewStatus.PENDING, assignees=["u1"])
    _seed_review_with_open_rows(reviews_table, pending)
    os_client.get.return_value = {"found": True, "_source": {"version": 99}}

    result = patched.handler({"action": "reindex"}, lambda_ctx)

    assert result["reindexed"] == 0
    os_client.index.assert_not_called()


def test_an_unassigned_claimed_or_unstaffed_review_is_projected_as_such(
    patched, reviews_table, os_client, lambda_ctx
):
    waiting = _review(assignees=[], queue_id="identity")
    patched.handler({"Records": [_record("INSERT", waiting, needs_staffing=True)]}, lambda_ctx)
    doc = os_client.index.call_args.kwargs["body"]
    assert (doc["queue_id"], doc["unassigned"], doc["needs_staffing"]) == ("identity", True, True)

    claimed = _review(
        assignees=["m1"], claim_user_id="m1", claim_expires_at="2999-01-01T00:00:00Z", version=2
    )
    patched.handler({"Records": [_record("MODIFY", claimed, old_status="pending")]}, lambda_ctx)
    doc = os_client.index.call_args.kwargs["body"]
    assert (doc["unassigned"], doc["claim_user_id"]) == (False, "m1")
