"""Unit tests for the export worker handler: job state transitions + S3 write."""

import json
from unittest.mock import MagicMock, patch

import pytest

import audit.workers.export_activity.handler as handler_module

_EVENT = {
    "job_tenant": "tenant-1",
    "job_id": "job-1",
    "format": "csv",
    "query": {"tenant_id": "tenant-1", "severity": "warning"},
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("ACTIVITY_EXPORTS_BUCKET", "test-bucket")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")


def _doc(i: int) -> dict:
    return {"event_id": f"evt-{i}", "timestamp": "t", "detail": {}}


class TestHappyPath:
    def test_writes_the_file_and_completes_the_job(self, lambda_context):
        statuses = []
        with (
            patch.object(handler_module, "_set_status") as set_status,
            patch.object(
                handler_module.search_gateway, "fetch_page", return_value=([_doc(1), _doc(2)], None)
            ),
            patch.object(handler_module, "boto3") as boto,
        ):
            set_status.side_effect = lambda t, j, **f: statuses.append(f)
            s3 = MagicMock()
            boto.client.return_value = s3

            result = handler_module.handler(dict(_EVENT), lambda_context)

        assert result["status"] == "complete"
        assert statuses[0] == {"status": "running"}
        final = statuses[-1]
        assert final["status"] == "complete"
        assert final["row_count"] == 2
        assert final["truncated"] is False
        assert final["s3_key"] == "activity-exports/tenant-1/job-1.csv"
        put_kwargs = s3.put_object.call_args[1]
        assert put_kwargs["Bucket"] == "test-bucket"
        assert put_kwargs["Key"] == "activity-exports/tenant-1/job-1.csv"
        assert put_kwargs["ContentType"] == "text/csv"

    def test_ndjson_format(self, lambda_context):
        with (
            patch.object(handler_module, "_set_status"),
            patch.object(
                handler_module.search_gateway, "fetch_page", return_value=([_doc(1)], None)
            ),
            patch.object(handler_module, "boto3") as boto,
        ):
            s3 = MagicMock()
            boto.client.return_value = s3
            handler_module.handler({**_EVENT, "format": "ndjson"}, lambda_context)
        put_kwargs = s3.put_object.call_args[1]
        assert put_kwargs["Key"].endswith(".ndjson")
        assert json.loads(put_kwargs["Body"].decode().splitlines()[0])["event_id"] == "evt-1"


class TestFailurePath:
    def test_a_failure_flips_the_job_to_failed_with_the_reason(self, lambda_context):
        """The job record is the UI's only window into the async run: a job must
        never be left 'running' forever."""
        statuses = []
        with (
            patch.object(handler_module, "_set_status") as set_status,
            patch.object(
                handler_module.search_gateway, "fetch_page", side_effect=RuntimeError("boom")
            ),
        ):
            set_status.side_effect = lambda t, j, **f: statuses.append(f)
            result = handler_module.handler(dict(_EVENT), lambda_context)

        assert result["status"] == "failed"
        assert statuses[-1]["status"] == "failed"
        assert "boom" in statuses[-1]["error"]
