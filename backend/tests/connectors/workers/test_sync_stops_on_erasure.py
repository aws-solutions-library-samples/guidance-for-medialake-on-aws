"""A sync stops writing once its connector or tenant is gone (tenant erasure mid-sync).

Covers the engine (releases the intake function it created), the work-queue consumer and
the relay (drop work of a cancelled or erased sync; a deleted queue is not an error), and the
completion monitor (always gives a reservation back; never recreates a connector row).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from connectors.workers.sync.completion import handler as completion
from connectors.workers.sync.engine import handler as engine
from connectors.workers.sync.processor import handler as proc
from connectors.workers.sync.relay import handler as relay


def _err(code: str, op: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


# ------------------------------------------------------------------ engine


class TestEngineStopsWhenTheConnectorIsGone:
    def _run(self, *, wanted: bool, update_error: ClientError | None = None):
        repo = MagicMock()
        if update_error:
            repo.update_status.side_effect = [None, update_error]
        with (
            patch.object(engine, "SYNC_MANIFEST_MODE", "generated"),
            patch.object(engine, "ACCOUNT_ID", "111122223333"),
            patch.object(engine, "SyncJobRepository", return_value=repo),
            patch.object(engine, "_get_connector", return_value={"sqs_queue_url": "https://q"}),
            patch.object(engine, "_provision_intake", return_value=("m2-dev-sync-intake-j", "arn")),
            patch.object(engine, "_sync_wanted", return_value=wanted),
            patch.object(engine, "_create_generated_batch_job", return_value="batch-1") as batch,
            patch.object(engine.sync_intake, "delete") as delete,
            patch.object(engine, "s3control") as s3control,
            patch.object(engine, "lambda_client"),
        ):
            out = engine.handler(
                {"jobId": "job-1", "connectorId": "c", "tenantId": "t", "bucketName": "b"},
                MagicMock(),
            )
        return out, batch, delete, s3control

    def test_the_intake_function_is_deleted_and_no_batch_job_made(self):
        out, batch, delete, _ = self._run(wanted=False)

        assert out["status"] == "cancelled"
        batch.assert_not_called()
        delete.assert_called_once()

    def test_a_sync_erased_while_its_batch_job_was_created_cancels_it(self):
        out, _batch, delete, s3control = self._run(
            wanted=True, update_error=_err("ConditionalCheckFailedException")
        )

        assert out["status"] == "cancelled"
        delete.assert_called_once()
        assert s3control.update_job_status.call_args.kwargs["JobId"] == "batch-1"
        assert s3control.update_job_status.call_args.kwargs["RequestedJobStatus"] == "Cancelled"

    def test_the_wanted_check_reads_the_connector_and_the_job(self):
        ddb = MagicMock()
        ddb.Table.return_value.get_item.return_value = {}  # connector row gone
        with (
            patch.object(engine, "CONNECTORS_TABLE", "connectors"),
            patch.object(engine, "dynamodb", ddb),
        ):
            assert engine._sync_wanted("j", "c", "t") is False  # noqa: SLF001

    def test_a_job_row_that_is_gone_is_never_written_back_as_failed(self):
        repo = MagicMock()
        repo.update_status.side_effect = [None, None, _err("ConditionalCheckFailedException")]
        with (
            patch.object(engine, "SyncJobRepository", return_value=repo),
            patch.object(engine, "SYNC_MANIFEST_MODE", "generated"),
            patch.object(engine, "_get_connector", return_value={"sqs_queue_url": "https://q"}),
            patch.object(engine, "_provision_intake", side_effect=RuntimeError("boom")),
            patch.object(engine, "_release_connector_sync_lock"),
            patch.object(engine, "_mark_sync_history_failed"),
        ):
            out = engine.handler(
                {"jobId": "j", "connectorId": "c", "tenantId": "t", "bucketName": "b"},
                MagicMock(),
            )
        assert out["status"] == "failed"
        assert repo.update_status.call_args.kwargs["require_live"] is True


# ------------------------------------------------------------ work queue + relay


def _work_record():
    return {
        "messageId": "m",
        "body": json.dumps(
            {"syncJobId": "j", "connectorId": "c", "bucketName": "src", "key": "a.png"}
        ),
    }


class TestConsumerDropsWorkOfAGoneSync:
    @pytest.mark.parametrize("item", [None, {"status": "cancelled"}])
    def test_nothing_is_looked_up_or_relayed(self, item):
        table = MagicMock()
        table.get_item.return_value = {"Item": item} if item else {}
        with (
            patch.object(proc, "SYNC_JOB_TABLE", "jobs"),
            patch.object(proc, "_job_table", return_value=table),
            patch.object(proc, "_process_object") as process,
            patch.object(proc, "_update_job_stats") as stats,
        ):
            out = proc._consume_work_queue({"Records": [_work_record()]})  # noqa: SLF001

        assert out == {"batchItemFailures": []}  # acknowledged, not retried
        process.assert_not_called()
        stats.assert_not_called()

    def test_a_running_sync_is_processed(self):
        table = MagicMock()
        table.get_item.return_value = {"Item": {"status": "processing"}}
        with (
            patch.object(proc, "SYNC_JOB_TABLE", "jobs"),
            patch.object(proc, "_job_table", return_value=table),
            patch.object(proc, "_process_object", return_value="new") as process,
            patch.object(proc, "_update_job_stats"),
        ):
            proc._consume_work_queue({"Records": [_work_record()]})  # noqa: SLF001
        process.assert_called_once()


def _relay_record(job_id="j"):
    record = MagicMock()
    record.body = json.dumps(
        {
            "connectorId": "c",
            "jobId": job_id,
            "bucketName": "b",
            "targetQueueUrl": "https://sqs/q",
            "object": {"key": "a.mp4"},
        }
    )
    return record


class TestRelay:
    @pytest.mark.parametrize(
        "code", ["AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist"]
    )
    def test_a_torn_down_queue_is_dropped_quietly(self, code):
        with (
            patch.object(relay, "sqs") as sqs,
            patch.object(relay, "logger") as log,
            patch.object(relay, "SYNC_JOB_TABLE", ""),
        ):
            sqs.send_message.side_effect = _err(code, "SendMessage")
            out = relay.record_handler(_relay_record())

        assert out == {"status": "dropped", "reason": "queue_gone"}
        log.info.assert_called()
        log.error.assert_not_called()
        log.exception.assert_not_called()

    def test_another_send_error_still_fails_the_record(self):
        with patch.object(relay, "sqs") as sqs, patch.object(relay, "SYNC_JOB_TABLE", ""):
            sqs.send_message.side_effect = _err("AccessDenied", "SendMessage")
            with pytest.raises(ClientError):
                relay.record_handler(_relay_record())

    @pytest.mark.parametrize("item", [None, {"status": "cancelled"}])
    def test_a_message_of_a_gone_or_cancelled_sync_is_not_forwarded(self, item):
        table = MagicMock()
        table.get_item.return_value = {"Item": item} if item else {}
        with (
            patch.object(relay, "sqs") as sqs,
            patch.object(relay, "SYNC_JOB_TABLE", "jobs"),
            patch.object(relay.dynamodb_resource, "Table", return_value=table),
        ):
            out = relay.record_handler(_relay_record())
        assert out["reason"] == "sync_gone"
        sqs.send_message.assert_not_called()


# ------------------------------------------------------------------ completion


class TestCompletionAlwaysReleasesTheReservation:
    def test_a_sync_past_its_max_age_gives_its_function_back(self):
        from datetime import UTC, datetime, timedelta

        job = {
            "job_id": "j",
            "tenant_id": "t",
            "connector_id": "c",
            "status": "processing",
            "create_time": (datetime.now(UTC) - timedelta(hours=30)).isoformat(),
            "metadata": {"intake_function": "m2-dev-sync-intake-j"},
        }
        table = MagicMock()
        table.get_item.return_value = {"Item": job}
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "INTAKE_PREFIX", "m2-dev-sync-intake-"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock"),
            patch.object(completion, "_update_sync_history"),
            patch.object(completion.sync_intake, "delete", return_value=True) as delete,
        ):
            assert completion._check_job_completion({"job_id": "j"}) is True  # noqa: SLF001
        delete.assert_called_once()

    def test_a_delete_that_fails_leaves_an_expiry_so_the_sweep_retries(self):
        table = MagicMock()
        job = {"job_id": "j", "metadata": {"intake_function": "m2-dev-sync-intake-j"}}
        with (
            patch.object(completion, "INTAKE_PREFIX", "m2-dev-sync-intake-"),
            patch.object(completion.sync_intake, "delete", side_effect=_err("ServiceException")),
        ):
            completion._release_intake(table, job)  # noqa: SLF001
        sets = [
            c.kwargs
            for c in table.update_item.call_args_list
            if "intake_expires_at" in c.kwargs.get("UpdateExpression", "")
        ]
        assert sets
        assert (
            sets[0]["ExpressionAttributeValues"][":exp"]
            <= __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
        )

    def test_the_lock_release_never_recreates_a_deleted_connector(self):
        table = MagicMock()
        table.update_item.side_effect = _err("ConditionalCheckFailedException", "UpdateItem")
        with (
            patch.object(completion, "CONNECTORS_TABLE", "connectors"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "logger") as log,
        ):
            completion._release_sync_lock(  # noqa: SLF001
                {"connector_id": "c", "tenant_id": "t"}
            )
        assert table.update_item.call_args.kwargs["ConditionExpression"] == "attribute_exists(PK)"
        log.error.assert_not_called()
