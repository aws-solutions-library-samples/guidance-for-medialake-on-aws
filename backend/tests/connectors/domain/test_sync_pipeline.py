"""Sync pipeline view: every stage of a running sync, and whether the backlog drains
inside the queues' 14-day retention."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from connectors.domain import sync_pipeline as sp

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def _job(**stats):
    return {
        "job_id": "job-1",
        "connector_id": "conn-1",
        "status": "processing",
        "create_time": "2026-11-23T11:50:00+00:00",
        "stats": {
            "total_objects_to_process": 1000,
            "total_objects_processed": 400,
            "errors": 2,
            **stats,
        },
        "metadata": {
            "batch_job_id": "b-1",
            "batch_status": "Active",
            "manifest_mode": "generated",
            "intake_function": "m2-dev-sync-intake-abc",
        },
    }


def _queues(work_visible=300, work_inflight=50, oldest=120, dlq=0, ingest_visible=10):
    return {
        "work": {
            "visible": work_visible,
            "inFlight": work_inflight,
            "delayed": 0,
            "oldestAgeSeconds": oldest,
        },
        "workDlq": {"visible": dlq, "inFlight": 0, "delayed": 0, "oldestAgeSeconds": 0},
        "ingestion": {
            "visible": ingest_visible,
            "inFlight": 5,
            "delayed": 0,
            "oldestAgeSeconds": 30,
        },
    }


def test_the_view_names_every_stage():
    view = sp.build_pipeline_view(
        _job(),
        queues=_queues(),
        consumer={
            "maxConcurrency": 100,
            "batchSize": 10,
            "batchingWindowSeconds": 1,
            "reservedConcurrency": None,
            "lookupConcurrency": 8,
            "enabled": True,
        },
        intake={"name": "m2-dev-sync-intake-abc", "reservedConcurrency": 300, "exists": True},
        recent_rate_per_second=5.0,
        now=NOW,
    )
    assert [s["id"] for s in view["stages"]] == [
        "batch",
        "intake",
        "workQueue",
        "consumer",
        "ingestion",
    ]
    assert view["progress"] == {"total": 1000, "processed": 400, "errors": 2, "remaining": 600}
    work = next(s for s in view["stages"] if s["id"] == "workQueue")
    assert work["backlog"] == 350
    assert view["drain"]["etaSeconds"] == 120  # 600 remaining at 5/s
    assert view["drain"]["withinRetention"] is True
    assert view["live"] is True


def test_a_backlog_that_would_outlive_retention_is_flagged():
    view = sp.build_pipeline_view(
        _job(total_objects_to_process=100_000_000, total_objects_processed=0),
        queues=_queues(work_visible=100_000_000, oldest=3 * 86400),
        consumer={
            "maxConcurrency": 2,
            "batchSize": 10,
            "batchingWindowSeconds": 1,
            "reservedConcurrency": None,
            "lookupConcurrency": 8,
            "enabled": True,
        },
        intake=None,
        recent_rate_per_second=20.0,
        now=NOW,
    )
    drain = view["drain"]
    assert drain["withinRetention"] is False
    # Oldest message is 3 days old: 11 days are left before SQS deletes it.
    assert drain["retentionLeftSeconds"] == 11 * 86400
    assert drain["requiredRatePerSecond"] == pytest.approx(100_000_000 / (11 * 86400), rel=1e-6)


def test_a_finished_sync_is_not_live():
    job = _job()
    job["status"] = "completed"
    view = sp.build_pipeline_view(
        job, queues=None, consumer=None, intake=None, recent_rate_per_second=None, now=NOW
    )
    assert view["live"] is False
    assert view["drain"]["etaSeconds"] is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"maxConcurrency": 1}, "maxConcurrency"),
        ({"maxConcurrency": 1001}, "maxConcurrency"),
        ({"batchSize": 50, "batchingWindowSeconds": 0}, "batching window"),
        ({"batchSize": 0}, "batchSize"),
        ({"reservedConcurrency": 50, "maxConcurrency": 100}, "reservedConcurrency"),
        ({"lookupConcurrency": 65}, "lookupConcurrency"),
        ({"unknown": 1}, "unknown"),
    ],
)
def test_invalid_consumer_changes_are_refused(change, message):
    current = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
    }
    with pytest.raises(sp.InvalidConsumerSettings, match=message):
        sp.validate_consumer_change(current, change)


def test_a_valid_change_returns_the_merged_settings():
    current = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
    }
    merged = sp.validate_consumer_change(
        current, {"maxConcurrency": 250, "batchSize": 20, "batchingWindowSeconds": 2}
    )
    assert merged == {
        "maxConcurrency": 250,
        "batchSize": 20,
        "batchingWindowSeconds": 2,
        "reservedConcurrency": None,
        "lookupConcurrency": 8,
    }


def test_clearing_a_reservation_is_allowed():
    current = {
        "maxConcurrency": 100,
        "batchSize": 10,
        "batchingWindowSeconds": 1,
        "reservedConcurrency": 100,
        "lookupConcurrency": 8,
    }
    assert (
        sp.validate_consumer_change(current, {"reservedConcurrency": None})["reservedConcurrency"]
        is None
    )


def test_while_batch_runs_the_total_is_batchs_task_count():
    """In generated mode the job row's total is written only when Batch completes;
    until then Batch's own task count (persisted by the monitor) is the total."""
    job = _job(total_objects_to_process=0, total_objects_processed=4330, total_batch_tasks=20000)
    view = sp.build_pipeline_view(
        job, queues=_queues(), consumer=None, intake=None, recent_rate_per_second=None, now=NOW
    )
    assert view["progress"]["total"] == 20000
    assert view["progress"]["remaining"] == 15670


def test_without_a_known_total_or_rate_there_is_no_retention_verdict():
    job = _job(total_objects_to_process=0, total_objects_processed=100)
    view = sp.build_pipeline_view(
        job, queues=_queues(), consumer=None, intake=None, recent_rate_per_second=0.0, now=NOW
    )
    assert view["drain"]["withinRetention"] is None


def test_the_rate_falls_back_to_the_average_since_the_sync_started():
    """CloudWatch's queue metrics lag minutes behind; processed / elapsed does not."""
    job = _job(total_objects_processed=600)  # 600 in 10 minutes
    view = sp.build_pipeline_view(
        job, queues=_queues(), consumer=None, intake=None, recent_rate_per_second=0.0, now=NOW
    )
    assert view["drain"]["ratePerSecond"] == 1.0
    assert view["drain"]["etaSeconds"] == 400
