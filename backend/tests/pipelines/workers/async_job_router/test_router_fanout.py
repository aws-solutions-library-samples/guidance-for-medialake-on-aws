"""The router's fan-out path: a connector upload completing resumes every waiter.

``media-lake.connectors`` ObjectIngestCompleted / ObjectIngestAborted correlate on the
ASSET, and any number of runs can be paused on one asset by wait-for-ingest. Each
registers ``job_id = "{asset_id}#{suffix}"``; the router queries that prefix and
resumes all of them, with the waiter's own pass-through output plus ``ingest``.
"""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch

import pytest

from .test_router_handler import _make_pending_job, _make_sqs_record

TENANT = "t-abc123"
ASSET = "ast_1"
SOURCE = "media-lake.connectors"


def _event(detail_type: str = "ObjectIngestCompleted", status: str = "completed") -> dict:
    return {
        "source": SOURCE,
        "detail-type": detail_type,
        "detail": {
            "asset_id": ASSET,
            "tenant_id": TENANT,
            "ingest_status": status,
            "upload_id": "up-1",
            "size": 1234,
        },
    }


def _waiter(suffix: str, token: str) -> dict:
    row = _make_pending_job(
        tenant_id=TENANT,
        event_source=SOURCE,
        job_id=f"{ASSET}#{suffix}",
        task_token=token,
        output_prefix=f"executions/{TENANT}/p/{suffix}/nodes/n_wait_ingest/",
    )
    row["metadata"] = json.dumps({"asset_id": ASSET})
    return row


class TestFanout:
    @pytest.fixture(autouse=True)
    def _mocks(self):
        self.table = MagicMock()
        self.dynamodb = MagicMock()
        self.dynamodb.Table.return_value = self.table
        self.s3 = MagicMock()
        self.sfn = MagicMock()
        self.sfn.exceptions.TaskTimedOut = type("TaskTimedOut", (Exception,), {})
        self.sfn.exceptions.TaskDoesNotExist = type("TaskDoesNotExist", (Exception,), {})
        mod = "pipelines.workers.async_job_router.handler"
        with (
            patch(f"{mod}._dynamodb", self.dynamodb),
            patch(f"{mod}._s3_client", self.s3),
            patch(f"{mod}._sfn_client", self.sfn),
            patch(f"{mod}._PENDING_JOBS_TABLE", "pending"),
            patch(f"{mod}._DATA_BUCKET", "test-data-bucket"),
            patch(f"{mod}.time.sleep"),
        ):
            from pipelines.workers.async_job_router.handler import _process_record

            self.process = _process_record
            yield

    def _waiter_output(self, data: dict) -> None:
        body = json.dumps({"data": data, "source_instance_id": "n_wait_ingest"}).encode()
        self.s3.get_object.side_effect = lambda **_: {"Body": io.BytesIO(body)}

    def _written_outputs(self) -> list[dict]:
        out = []
        for call in self.s3.put_object.call_args_list:
            if call.kwargs["Key"].endswith("output.json"):
                out.append(json.loads(call.kwargs["Body"]))
        return out

    def test_completed_resumes_every_waiter(self):
        self.table.query.return_value = {"Items": [_waiter("e1", "tok-1"), _waiter("e2", "tok-2")]}
        self._waiter_output({"technical": {"duration": 10}, "asset_id": ASSET})

        self.process(_make_sqs_record(_event()))

        tokens = [c.kwargs["taskToken"] for c in self.sfn.send_task_success.call_args_list]
        assert tokens == ["tok-1", "tok-2"]
        self.sfn.send_task_failure.assert_not_called()
        kwargs = self.table.query.call_args.kwargs
        assert kwargs["ConsistentRead"] is True
        assert self.table.delete_item.call_count == 2
        self.table.get_item.assert_not_called()  # no single-job lookup, no buffer

    def test_output_is_the_waiters_pass_through_plus_ingest(self):
        self.table.query.return_value = {"Items": [_waiter("e1", "tok-1")]}
        self._waiter_output({"technical": {"duration": 10}, "ingest": {"status": "waiting"}})

        self.process(_make_sqs_record(_event()))

        (envelope,) = self._written_outputs()
        data = envelope["data"]
        assert data["technical"] == {"duration": 10}
        assert data["ingest"]["status"] == "completed"
        assert data["ingest"]["upload_id"] == "up-1"
        assert data["asset_id"] == ASSET
        # Not a job-handle payload: a downstream mediaconvert-submit must take its
        # submit leg, not mistake this for its own completion.
        assert "job_handle" not in data and "terminal_status" not in data

    def test_unreadable_waiter_output_still_names_the_asset(self):
        self.table.query.return_value = {"Items": [_waiter("e1", "tok-1")]}
        self.s3.get_object.side_effect = RuntimeError("NoSuchKey")

        self.process(_make_sqs_record(_event()))

        (envelope,) = self._written_outputs()
        assert envelope["data"]["asset_id"] == ASSET
        self.sfn.send_task_success.assert_called_once()

    def test_aborted_fails_every_waiter(self):
        self.table.query.return_value = {"Items": [_waiter("e1", "tok-1"), _waiter("e2", "tok-2")]}

        self.process(_make_sqs_record(_event("ObjectIngestAborted", "aborted")))

        assert self.sfn.send_task_failure.call_count == 2
        self.sfn.send_task_success.assert_not_called()

    def test_no_waiters_is_a_no_op(self):
        self.table.query.return_value = {"Items": []}

        self.process(_make_sqs_record(_event()))

        self.sfn.send_task_success.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_query_pages_to_the_end(self):
        self.table.query.side_effect = [
            {"Items": [_waiter("e1", "tok-1")], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [_waiter("e2", "tok-2")]},
        ]
        self._waiter_output({})

        self.process(_make_sqs_record(_event()))

        assert self.sfn.send_task_success.call_count == 2
        assert self.table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "x",
            "SK": "y",
        }

    def test_already_resumed_waiter_is_tolerated(self):
        """The node resumed itself (asset already available): the token is spent."""
        self.table.query.return_value = {"Items": [_waiter("e1", "tok-1"), _waiter("e2", "tok-2")]}
        self._waiter_output({})
        self.sfn.send_task_success.side_effect = [self.sfn.exceptions.TaskTimedOut(), None]

        self.process(_make_sqs_record(_event()))

        assert self.sfn.send_task_success.call_count == 2
        assert self.table.delete_item.call_count == 2
