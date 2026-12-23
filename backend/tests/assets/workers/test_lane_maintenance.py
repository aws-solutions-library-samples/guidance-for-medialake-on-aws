"""The lane maintenance worker and its queue helper (live-source-read-efficiency 6.3).

The finisher resumes a split commit a request left ``applying`` and, having done so, owes
the summaries and the ``written`` event; one already at ``production`` is left alone and
nothing is emitted. The sweep deletes what a straggling writer put back into a purged
lane. The helper schedules both with the tenant stamp and the right delay, and schedules
nothing when no queue is configured.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-lanes"
T, A, NS = "t1", "a1", "audio.transcript"
MIN = 60_000
ORIGIN_MS = 1_761_200_040_000
AUTHOR = {"id": "run-7", "type": "workflow"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    monkeypatch.delenv("LANE_MAINTENANCE_QUEUE_URL", raising=False)


@pytest.fixture
def table():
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
            Item={
                "PK": f"TENANT#{T}#ASSET#{A}",
                "SK": "META#CORE",
                "entity_type": "asset_core",
                "asset_id": A,
                "tenant_id": T,
            }
        )
        yield ddb


def _rows(start_ms: int, count: int = 15, *, text: str = "w") -> list[dict]:
    return [
        {
            "segment_id": f"s-{start_ms + k * 4000}",
            "start_ms": start_ms + k * 4000,
            "end_ms": start_ms + k * 4000 + 3500,
            "payload": {"text": f"{text} {k}"},
        }
        for k in range(count)
    ]


def _message(body: dict, message_id: str = "m-1") -> dict:
    return {"Records": [{"messageId": message_id, "body": json.dumps(body)}]}


@pytest.fixture
def worker(table, monkeypatch):
    """The handler module with its repositories on the moto table and small transactions
    (six chunks changed → the split path)."""
    import infra.lane_repository as lr
    from workers.lane_maintenance import handler as mod

    monkeypatch.setattr(lr, "_TRANSACTION_ITEMS", 14)
    mod._lanes = lr.LaneRepository(TABLE, dynamodb=table)
    mod._repository._table = table.Table(TABLE)
    repo = mod._lanes
    repo.create_lane(T, A, NS, chunk_ms=MIN, origin_ns=ORIGIN_MS * 1_000_000, now="t0")
    for k in range(6):
        start = ORIGIN_MS + k * MIN
        repo.write_range(
            T,
            A,
            NS,
            _rows(start),
            start_ms=start,
            end_ms=start + MIN,
            author=AUTHOR,
            provenance=None,
            now="t1",
        )
    return mod


def _crash_rerun(mod, monkeypatch) -> int:
    """A large re-run whose request dies after the first transaction; answers its version."""
    repo = mod._lanes
    real = repo._ll_client.transact_write_items
    calls = {"n": 0}

    def one_then_crash(**kw):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("lambda timed out")
        return real(**kw)

    monkeypatch.setattr(repo._ll_client, "transact_write_items", one_then_crash)
    rows = [r for k in range(6) for r in _rows(ORIGIN_MS + k * MIN, text="v2")]
    with pytest.raises(RuntimeError):
        repo.write_range(
            T,
            A,
            NS,
            rows,
            start_ms=ORIGIN_MS,
            end_ms=ORIGIN_MS + 6 * MIN,
            author=AUTHOR,
            provenance={"producerLabel": "re-run"},
            now="t2",
        )
    monkeypatch.setattr(repo._ll_client, "transact_write_items", real)
    return repo.get_state(T, A, NS).latest


class TestFinisher:
    def test_resumes_a_crashed_split_commit_and_emits_what_the_request_owed(
        self, worker, monkeypatch, lambda_context
    ):
        n = _crash_rerun(worker, monkeypatch)
        assert worker._lanes.get_version(T, A, NS, n)["outcome"] == "applying"
        with patch.object(worker, "publish_event") as publish:
            out = worker.handler(
                _message(
                    {
                        "type": "finish_split_commit",
                        "tenantId": T,
                        "assetId": A,
                        "namespace": NS,
                        "version": n,
                    }
                ),
                lambda_context,
            )
        assert out["batchItemFailures"] == []
        record = worker._lanes.get_version(T, A, NS, n)
        assert record["outcome"] == "production" and len(record["applied"]) == 6
        rows = worker._lanes.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert all(r["payload"]["text"].startswith("v2") for r in rows)
        # the summaries the request would have refreshed
        hours = worker._lanes.read_summaries(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN, level="hour")
        assert hours and sum(e["rows"] for e in hours[0]["entries"].values()) == 90
        # and the written event, with the run as the author and the range relative
        from dataclasses import asdict

        event = publish.call_args.args[0]
        assert event.detail_type == "AssetMetadataUpdated"
        detail = asdict(event)
        assert detail["meta_version"] == n and detail["alias"] == "production"
        assert detail["created_by_run_id"] == "run-7" and "created_by" not in detail
        assert detail["ranges"] == [{"from_ms": 0, "to_ms": 6 * MIN}]
        assert detail["segment_count"] == 90

    def test_a_finished_version_is_left_alone(self, worker, monkeypatch, lambda_context):
        repo = worker._lanes
        rows = [r for k in range(6) for r in _rows(ORIGIN_MS + k * MIN, text="v2")]
        out = repo.write_range(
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
        assert repo.get_version(T, A, NS, out.version)["outcome"] == "production"
        with patch.object(worker, "publish_event") as publish:
            worker.handler(
                _message(
                    {
                        "type": "finish_split_commit",
                        "tenantId": T,
                        "assetId": A,
                        "namespace": NS,
                        "version": out.version,
                    }
                ),
                lambda_context,
            )
        publish.assert_not_called()

    def test_an_unknown_lane_or_version_is_not_retried(self, worker, lambda_context):
        out = worker.handler(
            _message(
                {
                    "type": "finish_split_commit",
                    "tenantId": T,
                    "assetId": A,
                    "namespace": "no.such.lane",
                    "version": 3,
                }
            ),
            lambda_context,
        )
        assert out["batchItemFailures"] == []

    def test_a_failing_message_is_reported_for_redelivery(self, worker, lambda_context):
        out = worker.handler(
            _message({"type": "finish_split_commit", "tenantId": T}, message_id="m-9"),
            lambda_context,
        )
        assert out["batchItemFailures"] == [{"itemIdentifier": "m-9"}]

    def _finish_message(self, n):
        return _message(
            {
                "type": "finish_split_commit",
                "tenantId": T,
                "assetId": A,
                "namespace": NS,
                "version": n,
            }
        )

    def test_a_stale_stuck_write_is_rolled_back_and_ends_failed(
        self, worker, monkeypatch, lambda_context
    ):
        import time

        n = _crash_rerun(worker, monkeypatch)
        # the write is older than the limit
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + worker._lanes.applying_stale_seconds + 5)
        with patch.object(worker, "publish_event") as publish:
            out = worker.handler(self._finish_message(n), lambda_context)
        assert out["batchItemFailures"] == []
        record = worker._lanes.get_version(T, A, NS, n)
        assert record["outcome"] == "failed" and record["failed_reason"]
        publish.assert_not_called()
        rows = worker._lanes.read_range(T, A, NS, ORIGIN_MS, ORIGIN_MS + 6 * MIN).rows
        assert all(r["payload"]["text"].startswith("w") for r in rows)

    def test_a_resume_that_breaks_is_looked_at_again_later(
        self, worker, monkeypatch, lambda_context
    ):
        n = _crash_rerun(worker, monkeypatch)
        sent: list = []
        monkeypatch.setattr(
            worker, "enqueue_split_finish", lambda ref, **kw: sent.append((ref, kw)) or True
        )

        def boom(*a, **k):
            raise RuntimeError("throttled")

        monkeypatch.setattr(worker._lanes, "finish_split_commit", boom)
        out = worker.handler(self._finish_message(n), lambda_context)
        assert out["batchItemFailures"] == []
        assert len(sent) == 1 and sent[0][0].version == n and sent[0][1]["delay_seconds"] > 0
        assert worker._lanes.get_version(T, A, NS, n)["outcome"] == "applying"

    def test_without_a_queue_an_unfinished_write_is_redelivered(
        self, worker, monkeypatch, lambda_context
    ):
        n = _crash_rerun(worker, monkeypatch)
        monkeypatch.setattr(worker._lanes, "finish_split_commit", lambda *a, **k: "staging")
        out = worker.handler(self._finish_message(n), lambda_context)
        assert out["batchItemFailures"] == [{"itemIdentifier": "m-1"}]


class TestSweep:
    def test_deletes_what_a_straggler_wrote_into_a_purged_lane(self, worker, lambda_context):
        import infra.keys as keys

        repo = worker._lanes
        repo.purge_lanes(T, A, now="t3")
        pk = keys.lane_pk(T, A, NS)
        # a chunk put back after the first pass (a writer that read STATE before the mark)
        repo._table.put_item(
            Item={"PK": pk, "SK": keys.sk_chunk(29353334), "entity_type": "lane_chunk", "rows": {}}
        )
        out = worker.handler(
            _message(
                {"type": "sweep_purged_lanes", "tenantId": T, "assetId": A, "namespaces": [NS]}
            ),
            lambda_context,
        )
        assert out["batchItemFailures"] == []
        left = repo._table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq(pk))[
            "Items"
        ]
        assert [i["SK"] for i in left] == [keys.sk_lane_state()]  # only the tombstone


class TestQueueHelper:
    def test_schedules_both_messages_with_the_tenant_stamp_and_delay(self, monkeypatch):
        from infra import lane_maintenance as lm
        from infra.lane_repository import SplitCommitRef

        monkeypatch.setenv("LANE_MAINTENANCE_QUEUE_URL", "https://sqs/q")
        sent: list[dict] = []
        monkeypatch.setattr(
            lm,
            "send_message",
            lambda url, body, **kw: sent.append({"url": url, "body": body, **kw}),
        )
        assert lm.enqueue_split_finish(SplitCommitRef(T, A, NS, 12))
        assert lm.enqueue_purge_sweep(T, A, [NS, "video.shots"])
        assert not lm.enqueue_purge_sweep(T, A, [])
        assert sent[0]["url"] == "https://sqs/q"
        assert sent[0]["body"]["type"] == "finish_split_commit" and sent[0]["body"]["version"] == 12
        assert sent[0]["tenant_id"] == T and sent[0]["delay_seconds"] == 60
        assert sent[1]["body"]["namespaces"] == [NS, "video.shots"]
        assert sent[1]["tenant_id"] == T and sent[1]["delay_seconds"] == 900

    def test_sends_nothing_without_a_queue(self, monkeypatch):
        from infra import lane_maintenance as lm
        from infra.lane_repository import SplitCommitRef

        monkeypatch.setattr(lm, "send_message", lambda *a, **kw: pytest.fail("sent"))
        assert not lm.enqueue_split_finish(SplitCommitRef(T, A, NS, 1))
        assert not lm.enqueue_purge_sweep(T, A, [NS])
