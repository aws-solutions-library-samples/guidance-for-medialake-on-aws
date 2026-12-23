"""The sync job table rows of a sync the connector's own worker runs."""

from __future__ import annotations

from unittest.mock import MagicMock

from connectors.domain.sync_engine import parse_report
from connectors.infra import sync_failures
from connectors.infra import worker_sync_jobs as jobs


def _job(**extra):
    return {"job_id": "job-1", "connector_id": "c1", "status": "processing", **extra}


def _table():
    table = MagicMock()
    table.update_item.return_value = {"Attributes": {"job_id": "job-1", "status": "processing"}}
    # A failure row is written in a transaction with a check on the job row; none exists yet.
    table.get_item.return_value = {}
    return table


def _row_writes(table):
    """The failure rows a report wrote: the ``Update`` of each transaction, by sort key."""
    writes = {}
    for call in table.meta.client.transact_write_items.call_args_list:
        check, update = call.kwargs["TransactItems"]
        assert check["ConditionCheck"]["Key"] == {"PK": "JOB#job-1", "SK": "INFO"}
        assert "attribute_exists(PK)" in check["ConditionCheck"]["ConditionExpression"]
        assert check["ConditionCheck"]["ExpressionAttributeValues"] == {":cancelled": "cancelled"}
        writes[update["Update"]["Key"]["SK"]] = update["Update"]
    return writes


def test_a_worker_job_is_marked_worker_and_processing_from_the_start():
    table = MagicMock()
    item = jobs.create_job(
        table, job_id="job-1", connector_id="c1", tenant_id="t1", scope="folder:42"
    )
    kwargs = table.put_item.call_args.kwargs
    assert kwargs["Item"] is item
    assert kwargs["ConditionExpression"] == "attribute_not_exists(PK)"
    assert item["PK"] == "JOB#job-1"
    assert item["SK"] == "INFO"
    assert item["engine"] == "worker"
    assert item["status"] == "processing"
    assert item["scope"] == "folder:42"
    assert item["GSI1PK"] == "CONNECTOR#c1"


def test_a_whole_connector_sync_has_no_scope():
    table = MagicMock()
    item = jobs.create_job(table, job_id="job-1", connector_id="c1", tenant_id="t1", scope=None)
    assert "scope" not in item


def test_the_mode_is_kept_on_the_job_row():
    table = MagicMock()
    for mode in ("count", "copy"):
        item = jobs.create_job(
            table, job_id="job-1", connector_id="c1", tenant_id="t1", scope=None, mode=mode
        )
        assert item["mode"] == mode


def test_a_job_without_a_mode_has_none():
    table = MagicMock()
    item = jobs.create_job(table, job_id="job-1", connector_id="c1", tenant_id="t1", scope=None)
    assert "mode" not in item


def test_a_count_job_ends_completed_with_its_totals_like_any_worker_sync():
    table = _table()
    table.update_item.return_value = {
        "Attributes": {"job_id": "job-1", "status": "completed", "mode": "count"}
    }
    report = parse_report(
        {
            "status": "completed",
            "stats": {"total_objects_scanned": 1200, "total_objects_to_process": 1200},
        }
    )

    out = jobs.apply_report(table, _job(mode="count"), report)

    kwargs = table.update_item.call_args.kwargs
    assert out["status"] == "completed"
    assert kwargs["ExpressionAttributeValues"][":status"] == "completed"
    assert {1200} <= set(kwargs["ExpressionAttributeValues"].values())
    assert "completed_at = :now" in kwargs["UpdateExpression"]


def test_a_running_report_sets_its_stats_and_keeps_the_job_processing():
    table = _table()
    jobs.apply_report(
        table, _job(), parse_report({"status": "running", "stats": {"total_objects_scanned": 4}})
    )
    kwargs = table.update_item.call_args.kwargs
    assert ":status" not in kwargs["ExpressionAttributeValues"]
    assert kwargs["ExpressionAttributeNames"]["#st"] == "stats"
    assert kwargs["ConditionExpression"] == "#s = :processing"
    assert 4 in kwargs["ExpressionAttributeValues"].values()


def test_a_report_without_stats_names_no_unused_attribute():
    table = _table()
    jobs.apply_report(table, _job(), parse_report({"status": "running"}))
    names = table.update_item.call_args.kwargs["ExpressionAttributeNames"]
    assert names == {"#s": "status"}


def test_a_terminal_report_ends_the_job():
    table = _table()
    jobs.apply_report(table, _job(), parse_report({"status": "completed", "message": "done"}))
    kwargs = table.update_item.call_args.kwargs
    assert kwargs["ExpressionAttributeValues"][":status"] == "completed"
    assert "completed_at = :now" in kwargs["UpdateExpression"]
    assert kwargs["ExpressionAttributeValues"][":msg"] == "done"


def test_a_report_without_failures_on_an_ended_job_changes_nothing():
    table = _table()
    ended = _job(status="failed")
    report = parse_report({"status": "completed", "stats": {"errors": 0}, "message": "late"})
    assert jobs.apply_report(table, ended, report) is ended
    table.update_item.assert_not_called()
    table.batch_writer.assert_not_called()


def _finished_table(*, first_failure: bool = False, existed: bool = True):
    """A table for a finished job: the failure row's update answers its attempt count and
    a delete answers the row it removed."""
    table = MagicMock()
    table.update_item.return_value = {
        "Attributes": {"job_id": "job-1", "status": "completed", "stats": {"errors": 3}}
    }
    table.get_item.return_value = {} if first_failure else {"Item": {"attempts": 1}}
    table.delete_item.return_value = {"Attributes": {"key": "f/1"}} if existed else {}
    return table


def _info_updates(table):
    return [c.kwargs for c in table.update_item.call_args_list if c.kwargs["Key"]["SK"] == "INFO"]


def test_a_retry_that_succeeds_after_the_sync_ended_clears_its_row_and_counts_one_less():
    table = _finished_table()
    ended = _job(status="completed", stats={"errors": 3})
    job = jobs.apply_report(table, ended, parse_report({"status": "running", "succeeded": ["f/1"]}))
    table.delete_item.assert_called_once_with(
        Key={"PK": "JOB#job-1", "SK": sync_failures.sort_key("f/1")}, ReturnValues="ALL_OLD"
    )
    (update,) = _info_updates(table)
    assert update["ExpressionAttributeValues"][":delta"] == -1
    assert update["ExpressionAttributeValues"][":need"] == 1
    assert update["ConditionExpression"].startswith("#s <> :processing")
    assert job["status"] == "completed"


def test_a_retry_that_fails_again_leaves_the_error_count_alone():
    table = _finished_table(first_failure=False)
    ended = _job(status="completed", stats={"errors": 3})
    report = parse_report({"status": "running", "failures": [{"key": "f/1", "reason": "503"}]})
    assert jobs.apply_report(table, ended, report) is ended
    assert _info_updates(table) == []
    (row,) = _row_writes(table).values()
    assert row["ExpressionAttributeValues"][":failed"] == "failed"


def test_a_failure_with_no_row_yet_counts_one_more():
    table = _finished_table(first_failure=True)
    ended = _job(status="failed", stats={"errors": 3})
    report = parse_report({"status": "running", "failures": [{"key": "f/9", "reason": "503"}]})
    jobs.apply_report(table, ended, report)
    (update,) = _info_updates(table)
    assert update["ExpressionAttributeValues"][":delta"] == 1


def test_a_report_on_a_finished_job_never_sets_status_stats_or_message():
    table = _finished_table()
    ended = _job(status="completed", stats={"errors": 3})
    report = parse_report(
        {
            "status": "failed",
            "stats": {"total_objects_scanned": 99},
            "succeeded": ["f/1"],
            "message": "boom",
        }
    )
    jobs.apply_report(table, ended, report)
    for update in _info_updates(table):
        expression = update["UpdateExpression"]
        assert expression.startswith("SET #st.#e")
        assert "status_message" not in expression
        assert "completed_at" not in expression
        assert ":status" not in update["ExpressionAttributeValues"]
        assert 99 not in update["ExpressionAttributeValues"].values()


def test_the_error_count_never_goes_below_zero():
    from botocore.exceptions import ClientError

    table = _finished_table()
    calls = []

    def update(**kw):
        calls.append(kw)
        if len(calls) == 1 or ":need" in kw["ExpressionAttributeValues"]:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem"
            )
        return {"Attributes": {"job_id": "job-1", "status": "completed", "stats": {"errors": 0}}}

    table.update_item.side_effect = update
    ended = _job(status="completed", stats={"errors": 0})
    job = jobs.apply_report(table, ended, parse_report({"status": "running", "succeeded": ["f/1"]}))
    assert job["stats"]["errors"] == 0
    assert calls[-1]["UpdateExpression"] == "SET #st.#e = :zero"


def test_failures_are_written_one_row_at_a_time_and_counted():
    table = _table()
    jobs.apply_report(
        table,
        _job(),
        parse_report(
            {
                "status": "running",
                "failures": [
                    {"key": "f/new", "reason": "box answered 503"},
                    {"key": "f/retried", "reason": "still 503"},
                ],
            }
        ),
    )
    table.batch_writer.assert_not_called()
    rows = _row_writes(table)
    assert set(rows) == {sync_failures.sort_key("f/new"), sync_failures.sort_key("f/retried")}
    for kwargs in rows.values():
        assert "if_not_exists(attempts, :zero) + :one" in kwargs["UpdateExpression"]
        assert kwargs["ExpressionAttributeValues"][":failed"] == "failed"


def test_succeeded_keys_clear_their_failure_rows_one_at_a_time():
    table = _table()
    jobs.apply_report(table, _job(), parse_report({"status": "running", "succeeded": ["f/1"]}))
    table.batch_writer.assert_not_called()
    table.delete_item.assert_called_once_with(
        Key={"PK": "JOB#job-1", "SK": sync_failures.sort_key("f/1")}, ReturnValues="ALL_OLD"
    )


def test_a_report_on_a_cancelled_job_writes_no_failure_row():
    """The row's transaction checks the job row; once it fails nothing is written and the
    report is refused, so a tenant erasure's first pass is the last to see the partition."""
    import pytest
    from botocore.exceptions import ClientError

    table = _table()
    table.meta.client.transact_write_items.side_effect = ClientError(
        {
            "Error": {"Code": "TransactionCanceledException", "Message": "x"},
            "CancellationReasons": [{"Code": "ConditionalCheckFailed"}, {"Code": "None"}],
        },
        "TransactWriteItems",
    )
    report = parse_report({"status": "running", "failures": [{"key": "f/1", "reason": "503"}]})
    # The module is imported under its runtime name (``infra``) by ``worker_sync_jobs``.
    with pytest.raises(jobs.sync_failures.SyncJobGone):
        jobs.apply_report(table, _job(), report)
    table.update_item.assert_not_called()
