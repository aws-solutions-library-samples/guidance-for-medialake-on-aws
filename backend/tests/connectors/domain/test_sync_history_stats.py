"""Sync History rows show the job's live counts, not the copy taken at completion."""

from connectors.domain.sync_monitor import history_stats


def test_the_jobs_counts_replace_the_completion_copy():
    """After a retry the job row has 0 errors and 300 created; the history row still
    had 300 errors. The list shows the job's."""
    stored = {"objects_processed": 300, "objects_created": 0, "errors": 300}
    job = {
        "stats": {
            "total_objects_to_process": 300,
            "total_objects_processed": 300,
            "objects_created": 300,
            "objects_updated": 0,
            "objects_skipped": 0,
            "errors": 0,
        }
    }
    assert history_stats(stored, job) == {
        "objects_processed": 300,
        "objects_total": 300,
        "objects_created": 300,
        "objects_updated": 0,
        "objects_skipped": 0,
        "errors": 0,
    }


def test_a_counts_live_objects_and_bytes_are_shown():
    job = {"stats": {"total_objects_scanned": 40, "total_bytes_scanned": 123456}}
    shown = history_stats({}, job)
    assert (shown["total_objects_scanned"], shown["total_bytes_scanned"]) == (40, 123456)


def test_a_copy_job_is_unchanged_apart_from_the_two_optional_totals():
    job = {"stats": {"total_objects_to_process": 5, "total_objects_processed": 5}}
    assert set(history_stats({}, job)) == {
        "objects_processed",
        "objects_total",
        "objects_created",
        "objects_updated",
        "objects_skipped",
        "errors",
    }
    reported = {"stats": {**job["stats"], "total_objects_scanned": 9, "total_bytes_scanned": 99}}
    shown = history_stats({}, reported)
    assert shown["objects_total"] == 5 and shown["total_bytes_scanned"] == 99


def test_the_total_falls_back_to_batchs_task_count_while_running():
    job = {
        "stats": {
            "total_objects_to_process": 0,
            "total_batch_tasks": 20000,
            "total_objects_processed": 5,
        }
    }
    assert history_stats({}, job)["objects_total"] == 20000


def test_without_a_job_row_the_stored_counts_stand():
    stored = {"objects_processed": 10, "errors": 1}
    assert history_stats(stored, None) == {"objects_processed": 10, "errors": 1}
