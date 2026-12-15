"""The backfill job row: start, supersede, conditional checkpoint and transitions, and the queue."""

from __future__ import annotations

import json

import boto3
import pytest
from domain.saved_match import SavedMatchRecord, SavedMatchVersionConflict
from domain.saved_match_backfill import BackfillState
from infra import saved_match_backfill_store as jobs
from infra import saved_match_store as saved
from moto import mock_aws

_T = "tnt_0000000000000001"
_OTHER = "tnt_0000000000000002"
_REF = "collection:c1:rule:r1"
_NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv(saved.TABLE_ENV_VAR, "saved-matches-test")
        monkeypatch.setattr(saved, "_resource", None)
        monkeypatch.setattr(saved, "_client", None)
        monkeypatch.setattr(jobs, "_sqs", None)
        boto3.client("dynamodb").create_table(
            TableName="saved-matches-test",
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
        yield


def _rec(version=1, tenant=_T, ref=_REF):
    return SavedMatchRecord(tenant, ref, f"sm_{tenant}", "asset", version, "{}")


def _store():
    return jobs.DynamoBackfillStore(lambda: _NOW)


def test_start_writes_a_running_job_that_get_reads_back(table):
    job = jobs.start(_rec(version=3), _NOW)
    assert job.state == BackfillState.RUNNING and job.backfill_id.startswith("bf_")
    got = jobs.get(_T, _REF)
    assert got == job
    assert (got.saved_match_version, got.after, got.pit_id, got.hit_count, got.seq) == (
        3,
        None,
        None,
        0,
        0,
    )


def test_the_job_row_is_not_a_saved_match_row_and_not_in_the_listing(table):
    saved.put(_rec(), _NOW)
    jobs.start(_rec(), _NOW)
    assert not jobs.sk(_REF).startswith(saved.SK_PREFIX)
    assert [r.owner_ref for r in saved.list_for_tenant(_T)] == [_REF]
    assert saved.get(_T, _REF).saved_match_version == 1


def test_a_tenants_job_is_invisible_to_another_tenant(table):
    jobs.start(_rec(), _NOW)
    assert jobs.get(_OTHER, _REF) is None


def test_delete_removes_the_job_row_and_a_repeat_is_harmless(table):
    saved.put(_rec(), _NOW)
    jobs.start(_rec(), _NOW)
    assert jobs.get(_T, _REF) is not None
    jobs.delete(_T, _REF)
    assert jobs.get(_T, _REF) is None
    jobs.delete(_T, _REF)
    assert saved.get(_T, _REF) is not None


def test_delete_leaves_another_tenants_job(table):
    jobs.start(_rec(tenant=_T), _NOW)
    jobs.start(_rec(tenant=_OTHER), _NOW)
    jobs.delete(_T, _REF)
    assert jobs.get(_OTHER, _REF) is not None


def test_a_new_start_replaces_the_row_and_supersedes_the_old_job(table):
    old = jobs.start(_rec(version=1), _NOW)
    store = _store()
    moved = store.checkpoint(old, after="doc-1", pit_id="pit", hits=4)
    new = jobs.start(_rec(version=1), _NOW)
    assert new.backfill_id != old.backfill_id and jobs.get(_T, _REF).backfill_id == new.backfill_id
    # Every write of the old job now fails and leaves the new job as it was.
    assert store.checkpoint(moved, after="doc-9", pit_id=None, hits=1) is None
    assert store.transition(moved, BackfillState.COMPLETING) is None
    assert jobs.get(_T, _REF) == new


def test_a_job_of_an_older_version_cannot_replace_a_newer_one(table):
    jobs.start(_rec(version=5), _NOW)
    with pytest.raises(SavedMatchVersionConflict) as raised:
        jobs.start(_rec(version=4), _NOW)
    assert raised.value.details == {"storedVersion": 5}
    assert jobs.get(_T, _REF).saved_match_version == 5
    assert jobs.start(_rec(version=6), _NOW).saved_match_version == 6


def test_checkpoint_adds_the_hits_and_moves_the_cursor(table):
    store = _store()
    job = jobs.start(_rec(), _NOW)
    one = store.checkpoint(job, after="doc-0009", pit_id="pit-a", hits=10)
    two = store.checkpoint(one, after="doc-0019", pit_id="pit-b", hits=7)
    assert (two.after, two.pit_id, two.hit_count, two.seq) == ("doc-0019", "pit-b", 17, 2)
    assert jobs.get(_T, _REF) == two


def test_a_checkpoint_from_a_stale_copy_is_refused(table):
    store = _store()
    job = jobs.start(_rec(), _NOW)
    store.checkpoint(job, after="doc-1", pit_id=None, hits=5)
    # A duplicate worker still holding the first copy loses and counts nothing.
    assert store.checkpoint(job, after="doc-1", pit_id=None, hits=5) is None
    assert jobs.get(_T, _REF).hit_count == 5


def test_an_empty_page_keeps_the_cursor(table):
    store = _store()
    job = store.checkpoint(jobs.start(_rec(), _NOW), after="doc-1", pit_id="pit", hits=1)
    again = store.checkpoint(job, after=None, pit_id=None, hits=0)
    assert (again.after, again.pit_id, again.hit_count) == ("doc-1", "pit", 1)


def test_transitions_follow_the_state_and_keep_the_reason(table):
    store = _store()
    job = jobs.start(_rec(), _NOW)
    completing = store.transition(job, BackfillState.COMPLETING)
    assert completing.state == BackfillState.COMPLETING
    # A running-only write no longer applies.
    assert store.checkpoint(completing, after="x", pit_id=None, hits=1) is None
    done = store.transition(completing, BackfillState.COMPLETED)
    assert done.state == BackfillState.COMPLETED

    failed = store.transition(jobs.start(_rec(), _NOW), BackfillState.FAILED, reason="boom")
    assert (failed.state, failed.reason) == (BackfillState.FAILED, "boom")
    assert jobs.get(_T, _REF).reason == "boom"


def test_enqueue_sends_the_message_the_worker_reads(table, monkeypatch):
    sqs = boto3.client("sqs")
    url = sqs.create_queue(QueueName="backfill-test")["QueueUrl"]
    monkeypatch.setenv(jobs.QUEUE_ENV_VAR, url)
    job = jobs.start(_rec(), _NOW)
    jobs.enqueue(job)
    (message,) = sqs.receive_message(QueueUrl=url).get("Messages", [])
    assert json.loads(message["Body"]) == {
        "tenant_id": _T,
        "owner_ref": _REF,
        "backfill_id": job.backfill_id,
    }
