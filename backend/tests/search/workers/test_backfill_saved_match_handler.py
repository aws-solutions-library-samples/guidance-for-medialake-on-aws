"""The backfill handler: message handling, the real job table and the give-up rule."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from domain.saved_match import SavedMatchRecord, canonical_rule, saved_match_id
from domain.saved_match_backfill import BackfillPage, BackfillState, SavedMatchHit
from infra import saved_match_backfill_store as jobs
from infra import saved_match_state as match_state
from infra import saved_match_store as saved
from moto import mock_aws
from workers.backfill_saved_match import handler as worker
from workers.backfill_saved_match.logic import Outcome, PublishFailed

_T = "tnt_0000000000000001"
_REF = "collection:c1:rule:r1"
_RULE = {
    "schemaVersion": 1,
    "target": "asset",
    "match": {"field": "asset_type", "op": "in", "value": ["video"]},
}
_NOW = "2026-01-01T00:00:00+00:00"


class ScriptedScan:
    def __init__(self, documents):
        self.documents = sorted(documents)
        self.queries = []
        self.fail_on_call = None
        self.calls = 0

    def page(self, tenant_id, target, query, *, after, pit_id, size):
        self.calls += 1
        if self.fail_on_call == self.calls:
            raise OSError("cluster unavailable")
        self.queries.append(query)
        ids = [d for d in self.documents if after is None or d > after][:size]
        return BackfillPage(
            [(d, 10) for d in ids], ids[-1] if ids else after, "pit", len(ids) < size
        )

    def close(self, pit_id):
        pass


@pytest.fixture
def env(monkeypatch):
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
        monkeypatch.setenv(match_state.TABLE_ENV_VAR, "saved-match-state-test")
        monkeypatch.setattr(match_state, "_resource", None)
        boto3.client("dynamodb").create_table(
            TableName="saved-match-state-test",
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
        sqs = boto3.client("sqs")
        url = sqs.create_queue(QueueName="backfill-test")["QueueUrl"]
        monkeypatch.setenv(jobs.QUEUE_ENV_VAR, url)
        published: list = []

        def fake_publish(events):
            published.extend(events)
            return ["id"] * len(events)

        scan = ScriptedScan([f"doc-{i:03d}" for i in range(7)])
        with (
            patch.object(worker, "publish_events", fake_publish),
            patch.object(worker, "OpenSearchContentScan", lambda: scan),
            patch.object(worker, "PAGES_PER_SLICE", 2),
            patch.object(worker, "PAGE_SIZE", 3),
        ):
            yield SimpleNamespace(sqs=sqs, url=url, published=published, scan=scan)


def _register(version=1):
    record = SavedMatchRecord(
        _T, _REF, saved_match_id(_T, _REF), "asset", version, canonical_rule(_RULE)
    )
    saved.put(record, _NOW)
    return record


def _message(job):
    return {"tenant_id": _T, "owner_ref": _REF, "backfill_id": job.backfill_id}


def _queued(env):
    return env.sqs.receive_message(QueueUrl=env.url, MaxNumberOfMessages=10).get("Messages", [])


def test_a_backfill_runs_across_messages_against_the_real_job_row(env):
    job = jobs.start(_register(), _NOW)
    assert worker.process_message(_message(job), receive_count=1) is Outcome.CONTINUED
    (queued,) = _queued(env)
    assert json.loads(queued["Body"]) == _message(job)
    assert jobs.get(_T, _REF).hit_count == 6

    outcome = worker.process_message(json.loads(queued["Body"]), receive_count=1)
    assert outcome is Outcome.COMPLETED
    final = jobs.get(_T, _REF)
    assert (final.state, final.hit_count, final.after) == (BackfillState.COMPLETED, 7, "doc-006")
    hits = [e for e in env.published if isinstance(e, SavedMatchHit)]
    assert [h.document_id for h in hits] == [f"doc-{i:03d}" for i in range(7)]
    (done,) = [e for e in env.published if not isinstance(e, SavedMatchHit)]
    assert (done.hitCount, done.savedMatchVersion, done.backfillId) == (7, 1, job.backfill_id)
    # Every hit is in the match worker's per-document state, under the saved match's id.
    sm_id = saved_match_id(_T, _REF)
    for i in range(7):
        stored = match_state.get(_T, "asset", f"doc-{i:03d}")
        assert stored.doc_seq == 10 and stored.matched[sm_id].owner_ref == _REF


def test_the_stored_rule_is_compiled_into_the_scan_query(env):
    job = jobs.start(_register(), _NOW)
    worker.process_message(_message(job), receive_count=1)
    assert "asset_type" in json.dumps(env.scan.queries[0])


def test_a_retry_resumes_from_the_checkpoint_after_a_scan_error(env):
    job = jobs.start(_register(), _NOW)
    env.scan.fail_on_call = 2
    with pytest.raises(OSError):
        worker.process_message(_message(job), receive_count=1)
    row = jobs.get(_T, _REF)
    assert (row.state, row.after, row.hit_count) == (BackfillState.RUNNING, "doc-002", 3)

    env.scan.fail_on_call = None
    assert worker.process_message(_message(job), receive_count=2) is Outcome.COMPLETED
    assert jobs.get(_T, _REF).hit_count == 7


def test_after_the_last_attempt_the_job_is_failed_with_the_error_and_nothing_is_raised(env):
    job = jobs.start(_register(), _NOW)
    env.scan.fail_on_call = 1
    outcome = worker.process_message(_message(job), receive_count=worker.MAX_ATTEMPTS)
    assert outcome is Outcome.FAILED
    row = jobs.get(_T, _REF)
    assert row.state == BackfillState.FAILED and "cluster unavailable" in row.reason
    assert env.published == []


def test_giving_up_leaves_a_newer_job_alone(env):
    job = jobs.start(_register(), _NOW)
    newer = jobs.start(_register(), _NOW)
    env.scan.fail_on_call = 1
    # The message of the old job finds the row replaced before it gets to scan.
    assert worker.process_message(_message(job), receive_count=worker.MAX_ATTEMPTS) is (
        Outcome.SUPERSEDED
    )
    assert jobs.get(_T, _REF) == newer


def test_a_publish_failure_before_the_last_attempt_is_retried(env):
    job = jobs.start(_register(), _NOW)
    with patch.object(worker, "publish_events", lambda events: [None] * len(events)):
        with pytest.raises(PublishFailed):
            worker.process_message(_message(job), receive_count=2)
    assert jobs.get(_T, _REF).hit_count == 0


def test_a_rule_that_no_longer_validates_fails_the_job_without_a_retry(env):
    record = SavedMatchRecord(
        _T,
        _REF,
        saved_match_id(_T, _REF),
        "asset",
        1,
        canonical_rule({**_RULE, "match": {"field": "nope", "op": "exists"}}),
    )
    saved.put(record, _NOW)
    job = jobs.start(record, _NOW)
    assert worker.process_message(_message(job), receive_count=1) is Outcome.FAILED
    assert jobs.get(_T, _REF).state == BackfillState.FAILED
    assert env.scan.calls == 0


def test_a_malformed_message_is_dropped(env):
    assert worker.process_message({"tenant_id": _T}, receive_count=1) is None
