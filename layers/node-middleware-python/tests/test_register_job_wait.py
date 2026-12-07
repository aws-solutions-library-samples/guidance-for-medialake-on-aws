"""``register_job_wait`` — the wait registration for a ``node_handler`` task-token node.

Same ``pending_jobs`` record and completion-buffer check as ``@async_wait_handler``, reached
from a node that submitted the job itself and holds the iteration's token on its
``NodeContext``. This is what lets a per-item async job fan out under ``map-items``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from node_middleware import register_job_wait

from .conftest import DATA_BUCKET, EXECUTION_ID, INSTANCE_ID, PIPELINE_ID, TENANT_ID

EXECUTION_PREFIX = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"


@dataclass
class FakeNodeCtx:
    task_token: str = "AQC3-token"
    tenant_id: str = TENANT_ID
    pipeline_id: str = PIPELINE_ID
    execution_id: str = EXECUTION_ID
    instance_id: str = INSTANCE_ID
    correlation_id: str = "corr-1"
    data_bucket: str = DATA_BUCKET
    execution_prefix: str = EXECUTION_PREFIX
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)


def _s3_without_buffer() -> MagicMock:
    s3 = MagicMock()
    s3.exceptions = MagicMock()
    s3.exceptions.NoSuchKey = type("NoSuchKey", (Exception,), {})

    def get_object(**_kwargs):
        raise s3.exceptions.NoSuchKey("NoSuchKey")

    s3.get_object.side_effect = get_object
    return s3


class TestRegistration:
    def test_writes_the_pending_job_record_keyed_on_the_job(self) -> None:
        ddb = MagicMock()
        out = register_job_wait(
            FakeNodeCtx(config={"timeout_seconds": 3600}),
            event_source="media-lake.models",
            job_id="job-77",
            metadata={"window_index": 4},
            dynamodb_client=ddb,
            s3_client=_s3_without_buffer(),
        )
        assert out == {"status": "waiting", "job_id": "job-77", "event_source": "media-lake.models"}
        ddb.put_item.assert_called_once()
        item = ddb.put_item.call_args.kwargs["Item"]
        assert item["PK"]["S"] == f"TENANT#{TENANT_ID}"
        assert item["SK"]["S"] == "JOB#media-lake.models#job-77"
        assert item["task_token"]["S"] == "AQC3-token"
        assert json.loads(item["metadata"]["S"]) == {"window_index": 4}

    def test_an_explicit_timeout_beats_the_config_one(self) -> None:
        ddb = MagicMock()
        register_job_wait(
            FakeNodeCtx(config={"timeout_seconds": 3600}),
            event_source="media-lake.models",
            job_id="job-1",
            timeout_seconds=60,
            dynamodb_client=ddb,
            s3_client=_s3_without_buffer(),
        )
        item = ddb.put_item.call_args.kwargs["Item"]
        timeout_at = int(item["timeout_at"]["N"])
        assert 0 <= timeout_at - int(time.time()) <= 60

    def test_a_missing_task_token_is_refused_loudly(self) -> None:
        """A record nothing can resume is worse than a failed iteration."""
        with pytest.raises(RuntimeError, match="task_token"):
            register_job_wait(
                FakeNodeCtx(task_token=""),
                event_source="media-lake.models",
                job_id="job-1",
                dynamodb_client=MagicMock(),
                s3_client=_s3_without_buffer(),
            )

    def test_a_missing_job_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="job_id"):
            register_job_wait(
                FakeNodeCtx(),
                event_source="media-lake.models",
                job_id="",
                dynamodb_client=MagicMock(),
                s3_client=_s3_without_buffer(),
            )


class TestBufferedCompletion:
    def test_a_completion_that_arrived_first_resumes_immediately(self) -> None:
        """The race the buffer exists for: the event beat the registration."""
        s3 = MagicMock()
        s3.exceptions = MagicMock()
        s3.exceptions.NoSuchKey = type("NoSuchKey", (Exception,), {})
        buffered = {"detail": {"job_id": "job-9", "status": "completed"}}
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(buffered).encode()))
        }
        sfn = MagicMock()
        with patch("node_middleware.async_wait._process_buffered_completion") as process:
            register_job_wait(
                FakeNodeCtx(),
                event_source="media-lake.models",
                job_id="job-9",
                dynamodb_client=MagicMock(),
                s3_client=s3,
                sfn_client=sfn,
            )
        process.assert_called_once()
        kwargs = process.call_args.kwargs
        assert kwargs["task_token"] == "AQC3-token"
        assert kwargs["job_id"] == "job-9"
        assert kwargs["output_prefix"] == f"{EXECUTION_PREFIX}nodes/{INSTANCE_ID}/"
