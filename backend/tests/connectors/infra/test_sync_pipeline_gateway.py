"""AWS reads and writes behind the sync live view."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from connectors.infra.sync_pipeline_gateway import SyncPipelineGateway

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def _gw(log_groups=None, **over):
    clients = {
        "sqs": MagicMock(),
        "cloudwatch": MagicMock(),
        "lambda_": MagicMock(),
        "logs": MagicMock(),
    }
    clients.update(over)
    gw = SyncPipelineGateway(
        work_queue_url="https://sqs.us-east-1.amazonaws.com/1/m2-dev-sync-work",
        work_dlq_url="https://sqs.us-east-1.amazonaws.com/1/m2-dev-sync-work-dlq",
        consumer_function="m2-dev-connector-sync-processor",
        consumer_mapping_uuid="uuid-1",
        log_groups=log_groups
        or {
            "intake": "/aws/lambda/intake",
            "consumer": "/aws/lambda/proc",
            "engine": "/aws/lambda/engine",
        },
        **clients,
    )
    return gw, clients


def test_queue_depths_and_the_oldest_message_age():
    gw, c = _gw()
    c["sqs"].get_queue_attributes.return_value = {
        "Attributes": {
            "ApproximateNumberOfMessages": "300",
            "ApproximateNumberOfMessagesNotVisible": "50",
            "ApproximateNumberOfMessagesDelayed": "2",
        }
    }
    c["cloudwatch"].get_metric_statistics.return_value = {
        "Datapoints": [{"Maximum": 90.0, "Timestamp": NOW}, {"Maximum": 120.0, "Timestamp": NOW}]
    }

    q = gw.queue_state("https://sqs.us-east-1.amazonaws.com/1/m2-dev-sync-work", now=NOW)

    assert q == {"visible": 300, "inFlight": 50, "delayed": 2, "oldestAgeSeconds": 120}
    dims = c["cloudwatch"].get_metric_statistics.call_args.kwargs["Dimensions"]
    assert dims == [{"Name": "QueueName", "Value": "m2-dev-sync-work"}]


def test_an_unreadable_queue_is_reported_missing_not_raised():
    gw, c = _gw()
    c["sqs"].get_queue_attributes.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied"}}, "GetQueueAttributes"
    )
    assert gw.queue_state("https://sqs/x", now=NOW) is None


def test_consumer_settings_read_from_the_event_source_and_function():
    gw, c = _gw()
    c["lambda_"].get_event_source_mapping.return_value = {
        "BatchSize": 10,
        "MaximumBatchingWindowInSeconds": 1,
        "ScalingConfig": {"MaximumConcurrency": 100},
        "State": "Enabled",
    }
    c["lambda_"].get_function_concurrency.return_value = {}
    c["lambda_"].get_function_configuration.return_value = {
        "Environment": {"Variables": {"SYNC_CHUNK_CONCURRENCY": "8", "OTHER": "x"}}
    }

    assert gw.consumer_settings() == {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
        "enabled": True,
    }


def test_updating_the_consumer_changes_only_what_changed_and_keeps_other_env():
    gw, c = _gw()
    c["lambda_"].get_function_configuration.return_value = {
        "Environment": {"Variables": {"SYNC_CHUNK_CONCURRENCY": "8", "OTHER": "x"}}
    }
    before = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
    }
    after = {
        "maxConcurrency": 250,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": 250,
        "lookupConcurrency": 16,
    }

    gw.apply_consumer_settings(before, after)

    esm = c["lambda_"].update_event_source_mapping.call_args.kwargs
    assert esm == {"UUID": "uuid-1", "ScalingConfig": {"MaximumConcurrency": 250}}
    c["lambda_"].put_function_concurrency.assert_called_once_with(
        FunctionName="m2-dev-connector-sync-processor", ReservedConcurrentExecutions=250
    )
    env = c["lambda_"].update_function_configuration.call_args.kwargs["Environment"]["Variables"]
    assert env == {"SYNC_CHUNK_CONCURRENCY": "16", "OTHER": "x"}


def test_clearing_the_reservation_deletes_it():
    gw, c = _gw()
    before = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": 100,
        "lookupConcurrency": 8,
    }
    gw.apply_consumer_settings(before, {**before, "reservedConcurrency": None})
    c["lambda_"].delete_function_concurrency.assert_called_once_with(
        FunctionName="m2-dev-connector-sync-processor"
    )
    c["lambda_"].update_event_source_mapping.assert_not_called()


def test_the_intake_function_state():
    gw, c = _gw()
    c["lambda_"].get_function_concurrency.return_value = {"ReservedConcurrentExecutions": 300}
    assert gw.intake_state("m2-dev-sync-intake-abc") == {
        "name": "m2-dev-sync-intake-abc",
        "reservedConcurrency": 300,
        "exists": True,
    }
    c["lambda_"].get_function_concurrency.side_effect = ClientError(
        {"Error": {"Code": "ResourceNotFoundException"}}, "x"
    )
    assert gw.intake_state("m2-dev-sync-intake-abc")["exists"] is False


def test_the_recent_processing_rate_comes_from_deleted_work_messages():
    gw, c = _gw()
    c["cloudwatch"].get_metric_statistics.return_value = {
        "Datapoints": [{"Sum": 600.0}, {"Sum": 900.0}, {"Sum": 0.0}, {"Sum": 300.0}, {"Sum": 0.0}]
    }
    assert gw.recent_rate_per_second(now=NOW) == pytest.approx(1800 / 300)


def test_recent_logs_are_this_jobs_lines_newest_last():
    gw, c = _gw()
    c["logs"].filter_log_events.side_effect = lambda **kw: {
        "events": [
            {
                "timestamp": 2000 if "intake" in kw["logGroupName"] else 1000,
                "message": f"{kw['logGroupName']} job-1 line",
                "logStreamName": "s",
            },
        ]
    }

    lines = gw.recent_logs("job-1", since_ms=0, limit=50)

    assert {line["source"] for line in lines} == {"intake", "consumer", "engine"}
    assert all("job-1" in line["message"] for line in lines)
    assert lines == sorted(lines, key=lambda line: line["timestamp"])
    pattern = c["logs"].filter_log_events.call_args.kwargs["filterPattern"]
    assert pattern == '"job-1"'


def test_a_job_id_that_could_widen_the_log_filter_is_refused():
    gw, _c = _gw()
    with pytest.raises(ValueError):
        gw.recent_logs('job" ?ERROR', since_ms=0)


def test_a_structured_log_line_is_shown_as_its_message_and_counts():
    from connectors.infra.sync_pipeline_gateway import compact_log_message

    raw = (
        '{"level":"INFO","location":"x:1","message":"Sync work batch","timestamp":"t",'
        '"service":"s","function_arn":"arn","job_id":"j","objects":10,"new":9,"error":1,'
        '"modified":0,"skipped":0,"xray_trace_id":"1-x"}'
    )
    assert compact_log_message(raw) == "INFO Sync work batch objects=10 new=9 error=1"
    assert compact_log_message("START RequestId: abc") == "START RequestId: abc"


def test_recent_logs_are_the_newest_lines_not_the_first_page():
    """filter_log_events returns the OLDEST matching events first; a busy sync's
    first page is minutes old. The gateway follows the pages and keeps the newest."""
    gw, c = _gw(log_groups={"consumer": "/aws/lambda/proc"})
    pages = {
        None: {
            "events": [{"timestamp": t, "message": "job-1 old"} for t in (1, 2)],
            "nextToken": "p2",
        },
        "p2": {"events": [{"timestamp": t, "message": "job-1 new"} for t in (3, 4)]},
    }
    c["logs"].filter_log_events.side_effect = lambda **kw: pages[kw.get("nextToken")]

    lines = gw.recent_logs("job-1", since_ms=0, limit=2)

    assert [line["timestamp"] for line in lines] == [3, 4]
