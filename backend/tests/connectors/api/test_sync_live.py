"""The sync live view service: one job's pipeline, its logs, and the consumer
settings an operator may change while a sync runs."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_API = Path(__file__).resolve().parents[3] / "src" / "connectors" / "api"
if str(_API) not in sys.path:
    sys.path.insert(0, str(_API))

import sync_live  # noqa: E402


def _job(status="processing", **meta):
    return {
        "job_id": "11111111-2222-3333-4444-555555555555",
        "connector_id": "conn-1",
        "tenant_id": "t1",
        "status": status,
        "create_time": "2026-11-23T11:50:00+00:00",
        "stats": {"total_objects_to_process": 100, "total_objects_processed": 40},
        "metadata": {
            "manifest_mode": "generated",
            "intake_function": "m2-dev-sync-intake-x",
            **meta,
        },
    }


def _gateway():
    gw = MagicMock()
    gw.work_queue_url = "https://sqs/work"
    gw.work_dlq_url = "https://sqs/work-dlq"
    gw.queue_state.return_value = {
        "visible": 50,
        "inFlight": 10,
        "delayed": 0,
        "oldestAgeSeconds": 60,
    }
    gw.consumer_settings.return_value = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
        "enabled": True,
    }
    gw.intake_state.return_value = {
        "name": "m2-dev-sync-intake-x",
        "reservedConcurrency": 300,
        "exists": True,
    }
    gw.recent_rate_per_second.return_value = 2.0
    return gw


def test_a_running_sync_reads_every_stage():
    gw = _gateway()

    view = sync_live.pipeline_view(_job(), {"sqs_queue_url": "https://sqs/ingest"}, gw)

    assert view["live"] is True
    queried = [c.args[0] for c in gw.queue_state.call_args_list]
    assert queried == ["https://sqs/work", "https://sqs/work-dlq", "https://sqs/ingest"]
    gw.intake_state.assert_called_once_with("m2-dev-sync-intake-x")
    assert view["drain"]["etaSeconds"] == 30


def test_a_finished_sync_makes_no_aws_calls():
    gw = _gateway()

    view = sync_live.pipeline_view(_job(status="completed"), {}, gw)

    assert view["live"] is False
    gw.queue_state.assert_not_called()
    gw.consumer_settings.assert_not_called()


def test_logs_only_while_the_sync_runs():
    gw = _gateway()
    gw.recent_logs.return_value = [{"timestamp": 1, "source": "intake", "message": "x"}]

    assert sync_live.job_logs(_job(), gw, since_ms=0)["lines"] == [
        {"timestamp": 1, "source": "intake", "message": "x"}
    ]
    finished = sync_live.job_logs(_job(status="completed"), gw, since_ms=0)
    assert finished == {"available": False, "lines": []}


def test_logs_start_no_earlier_than_the_sync():
    gw = _gateway()
    gw.recent_logs.return_value = []
    sync_live.job_logs(_job(), gw, since_ms=0)
    since = gw.recent_logs.call_args.kwargs["since_ms"]
    assert since == 1795434600000  # 2026-11-23T11:50:00Z


def test_a_consumer_change_is_validated_then_applied():
    gw = _gateway()

    out = sync_live.update_consumer(gw, {"maxConcurrency": 250})

    before = gw.apply_consumer_settings.call_args.args[0]
    after = gw.apply_consumer_settings.call_args.args[1]
    assert before["maxConcurrency"] == 100
    assert after["maxConcurrency"] == 250
    assert "enabled" not in after
    assert out["maxConcurrency"] == 250


def test_an_invalid_change_is_refused_without_touching_aws():
    gw = _gateway()
    with pytest.raises(sync_live.InvalidConsumerSettings):
        sync_live.update_consumer(gw, {"maxConcurrency": 5000})
    gw.apply_consumer_settings.assert_not_called()


class TestFailures:
    def test_listing_pages_with_an_opaque_cursor(self):
        table = MagicMock()
        table.query.return_value = {
            "Items": [
                {"key": "a.png", "reason": "r", "status": "failed", "attempts": 1, "failed_at": "t"}
            ],
            "LastEvaluatedKey": {
                "PK": "JOB#11111111-2222-3333-4444-555555555555",
                "SK": "FAILED#abc",
            },
        }
        page = sync_live.list_failures(table, _job(), cursor=None, limit=1)
        assert page["items"][0]["key"] == "a.png"
        again = sync_live.list_failures(table, _job(), cursor=page["nextCursor"], limit=1)
        assert table.query.call_args.kwargs["ExclusiveStartKey"] == {
            "PK": "JOB#11111111-2222-3333-4444-555555555555",
            "SK": "FAILED#abc",
        }
        assert again["items"]

    def test_a_cursor_for_another_job_is_refused(self):
        import base64
        import json

        bad = base64.urlsafe_b64encode(
            json.dumps({"PK": "JOB#other", "SK": "FAILED#x"}).encode()
        ).decode()
        with pytest.raises(ValueError):
            sync_live.list_failures(MagicMock(), _job(), cursor=bad, limit=10)

    def test_retry_queues_the_claimed_keys_with_the_retry_flag(self):
        import json

        table, sqs = MagicMock(), MagicMock()
        table.query.return_value = {
            "Items": [
                {"SK": f"FAILED#{i}", "key": f"k{i}.png", "status": "failed"} for i in range(12)
            ]
        }
        job = _job(status="completed")
        job["bucket_name"] = "src-bkt"
        connector = {"sqs_queue_url": "https://sqs/ingest", "bucket_name": "src-bkt"}

        out = sync_live.retry_failures(
            table, sqs, "https://sqs/work", job, connector, keys=None, limit=100
        )

        assert out == {"queued": 12, "more": False}
        sent = [
            json.loads(e["MessageBody"])
            for c in sqs.send_message_batch.call_args_list
            for e in c.kwargs["Entries"]
        ]
        assert len(sent) == 12 and sqs.send_message_batch.call_count == 2  # 10 per batch
        assert {
            e["MessageAttributes"]["tenant_id"]["StringValue"]
            for c in sqs.send_message_batch.call_args_list
            for e in c.kwargs["Entries"]
        } == {"t1"}
        assert sent[0] == {
            "connectorId": "conn-1",
            "tenantId": "t1",
            "syncJobId": "11111111-2222-3333-4444-555555555555",
            "bucketName": "src-bkt",
            "targetQueueUrl": "https://sqs/ingest",
            "key": "k0.png",
            "retry": True,
        }

    def test_a_send_that_fails_puts_the_key_back_to_failed(self):
        table, sqs = MagicMock(), MagicMock()
        table.query.return_value = {
            "Items": [{"SK": "FAILED#0", "key": "a.png", "status": "failed"}]
        }
        sqs.send_message_batch.return_value = {"Failed": [{"Id": "0", "Message": "throttled"}]}
        job = _job(status="completed")
        job["bucket_name"] = "src-bkt"

        out = sync_live.retry_failures(
            table, sqs, "https://sqs/work", job, {"sqs_queue_url": "q"}, keys=None, limit=10
        )

        assert out["queued"] == 0
        assert (
            table.update_item.call_args.kwargs["ExpressionAttributeValues"][":failed"] == "failed"
        )

    def test_retry_is_refused_while_batch_is_still_queueing(self):
        """Its intake would queue the same keys again from the generated list."""
        with pytest.raises(sync_live.RetryNotAllowed):
            sync_live.retry_failures(
                MagicMock(), MagicMock(), "u", _job(batch_status="Active"), {}, keys=None, limit=10
            )

    def test_too_many_named_keys_are_refused(self):
        job = _job(status="completed")
        with pytest.raises(ValueError):
            sync_live.retry_failures(
                MagicMock(), MagicMock(), "u", job, {}, keys=["k"] * 1001, limit=1000
            )


class TestJobRowsForHistory:
    def test_the_job_rows_are_read_in_one_batch(self):
        from sync_job_gateway import SyncJobGateway

        resource = MagicMock()
        resource.batch_get_item.return_value = {
            "Responses": {"jobs": [{"job_id": "a", "stats": {}}, {"job_id": "b", "stats": {}}]}
        }
        gw = SyncJobGateway(table_name="jobs", dynamodb_resource=resource)

        rows = gw.get_jobs(["a", "b"])

        assert set(rows) == {"a", "b"}
        keys = resource.batch_get_item.call_args.kwargs["RequestItems"]["jobs"]["Keys"]
        assert keys == [{"PK": "JOB#a", "SK": "INFO"}, {"PK": "JOB#b", "SK": "INFO"}]

    def test_a_read_error_returns_nothing_rather_than_failing_the_list(self):
        from sync_job_gateway import SyncJobGateway

        resource = MagicMock()
        resource.batch_get_item.side_effect = RuntimeError("throttled")
        assert SyncJobGateway(table_name="jobs", dynamodb_resource=resource).get_jobs(["a"]) == {}


class TestBackgroundRetry:
    def _job(self):
        job = _job(status="completed")
        job["bucket_name"] = "src-bkt"
        return job

    def test_a_filtered_retry_starts_a_background_run(self):
        import json

        table, lam = MagicMock(), MagicMock()
        out = sync_live.start_background_retry(
            table,
            lam,
            "arn:fn",
            self._job(),
            {"sqs_queue_url": "https://sqs/ingest"},
            reason="asset lookup returned 503",
            prefix="images/",
            by="u1",
        )
        assert out["runId"]
        payload = json.loads(lam.invoke.call_args.kwargs["Payload"])
        assert lam.invoke.call_args.kwargs["InvocationType"] == "Event"
        assert payload["reason"] == "asset lookup returned 503"
        assert payload["prefix"] == "images/"
        assert payload["bucketName"] == "src-bkt"
        assert payload["targetQueueUrl"] == "https://sqs/ingest"
        assert payload["runId"] == out["runId"]

    def test_a_second_run_is_refused_while_one_runs(self):
        from botocore.exceptions import ClientError

        table = MagicMock()
        table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
        )
        with pytest.raises(sync_live.RetryNotAllowed, match="already running"):
            sync_live.start_background_retry(
                table, MagicMock(), "arn", self._job(), {}, reason=None, prefix=None, by="u"
            )

    def test_refused_while_batch_is_queueing(self):
        with pytest.raises(sync_live.RetryNotAllowed):
            sync_live.start_background_retry(
                MagicMock(),
                MagicMock(),
                "arn",
                _job(batch_status="Active"),
                {},
                reason=None,
                prefix=None,
                by="u",
            )

    def test_a_run_that_cannot_start_is_marked_failed(self):
        table, lam = MagicMock(), MagicMock()
        lam.invoke.side_effect = RuntimeError("AccessDenied")
        with pytest.raises(RuntimeError):
            sync_live.start_background_retry(
                table, lam, "arn", self._job(), {}, reason=None, prefix=None, by="u"
            )
        assert (
            table.update_item.call_args.kwargs["ExpressionAttributeValues"][":status"] == "failed"
        )

    def test_the_summary_includes_the_current_run(self):
        table = MagicMock()
        table.query.return_value = {"Items": [{"key": "a.png", "reason": "r", "status": "failed"}]}
        table.get_item.return_value = {
            "Item": {"run_id": "r1", "status": "running", "queued": 5, "scanned": 9}
        }
        s = sync_live.failure_summary(table, self._job())
        assert s["total"] == 1
        assert s["run"]["status"] == "running" and s["run"]["queued"] == 5
