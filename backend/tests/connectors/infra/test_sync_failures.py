"""Failed sync objects: recorded per job so they can be listed and retried."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from moto import mock_aws

from connectors.infra import sync_failures as sf


def test_a_failure_is_one_row_per_key_under_the_job():
    table = MagicMock()
    writer = table.batch_writer.return_value.__enter__.return_value

    sf.record(
        table, "job-1", {"a/b.png": "asset lookup returned 503"}, now="2026-11-24T00:00:00+00:00"
    )

    item = writer.put_item.call_args.kwargs["Item"]
    assert item["PK"] == "JOB#job-1"
    assert item["SK"] == sf.sort_key("a/b.png")
    assert item["SK"].startswith("FAILED#")
    assert item["key"] == "a/b.png"
    assert item["reason"] == "asset lookup returned 503"
    assert item["status"] == "failed"
    assert item["failed_at"] == "2026-11-24T00:00:00+00:00"


def test_a_long_key_still_makes_a_bounded_sort_key():
    assert len(sf.sort_key("x" * 1024)) < 80
    assert sf.sort_key("a") != sf.sort_key("b")


def test_a_failed_retry_updates_the_row_and_counts_the_attempt():
    table = MagicMock()
    sf.record_retry_failure(table, "job-1", "a.png", "asset lookup returned 500", now="t")
    kw = table.update_item.call_args.kwargs
    assert kw["Key"] == {"PK": "JOB#job-1", "SK": sf.sort_key("a.png")}
    assert "attempts" in kw["UpdateExpression"]
    assert kw["ExpressionAttributeValues"][":failed"] == "failed"


def test_a_recovered_key_is_deleted():
    table = MagicMock()
    writer = table.batch_writer.return_value.__enter__.return_value
    sf.clear(table, "job-1", ["a.png", "b.png"])
    keys = [c.kwargs["Key"] for c in writer.delete_item.call_args_list]
    assert keys == [{"PK": "JOB#job-1", "SK": sf.sort_key(k)} for k in ("a.png", "b.png")]


def test_listing_is_paged_and_counts_by_status():
    table = MagicMock()
    table.query.return_value = {
        "Items": [
            {"key": "a.png", "reason": "r", "status": "failed", "attempts": 1, "failed_at": "t"},
            {"key": "b.png", "reason": "r", "status": "retrying", "attempts": 2, "failed_at": "t"},
        ],
        "LastEvaluatedKey": {"PK": "JOB#job-1", "SK": "FAILED#x"},
    }

    page = sf.list_page(table, "job-1", limit=2)

    assert [i["key"] for i in page["items"]] == ["a.png", "b.png"]
    assert page["items"][1] == {
        "key": "b.png",
        "reason": "r",
        "status": "retrying",
        "attempts": 2,
        "failedAt": "t",
    }
    assert page["next"]
    kw = table.query.call_args.kwargs
    assert kw["Limit"] == 2


def test_claiming_for_retry_takes_only_failed_rows_and_marks_them():
    table = MagicMock()
    table.query.return_value = {
        "Items": [
            {"SK": sf.sort_key("a.png"), "key": "a.png", "status": "failed"},
            {"SK": sf.sort_key("b.png"), "key": "b.png", "status": "retrying"},
        ]
    }

    claimed, more = sf.claim_for_retry(table, "job-1", limit=100, now="t")

    assert claimed == ["a.png"]
    assert more is False
    kw = table.update_item.call_args.kwargs
    assert kw["Key"]["SK"] == sf.sort_key("a.png")
    assert kw["ConditionExpression"] == "#s = :failed"


def test_claiming_named_keys_only():
    table = MagicMock()
    table.get_item.side_effect = lambda Key: (
        {
            "Item": {
                "SK": Key["SK"],
                "key": "a.png" if Key["SK"] == sf.sort_key("a.png") else "?",
                "status": "failed",
            }
        }
        if Key["SK"] == sf.sort_key("a.png")
        else {}
    )

    claimed, _more = sf.claim_for_retry(table, "job-1", keys=["a.png", "missing.png"], now="t")

    assert claimed == ["a.png"]


# --- At scale: summary, filters, background runs -----------------------------

from botocore.exceptions import ClientError  # noqa: E402


def _rows(*specs):
    return [{"SK": sf.sort_key(k), "key": k, "reason": r, "status": s} for k, r, s in specs]


def test_the_summary_counts_by_status_reason_and_top_level_prefix():
    table = MagicMock()
    table.query.side_effect = [
        {
            "Items": _rows(
                ("images/a.png", "asset lookup returned 503", "failed"),
                ("images/b.png", "asset lookup returned 503", "retrying"),
            ),
            "LastEvaluatedKey": {"PK": "JOB#j", "SK": "x"},
        },
        {
            "Items": _rows(
                ("video/c.mp4", "RuntimeError: boom", "failed"), ("top.png", "x", "failed")
            )
        },
    ]

    s = sf.summarize(table, "j")

    assert s["total"] == 4
    assert s["byStatus"] == {"failed": 3, "retrying": 1}
    assert s["byReason"][0] == {"reason": "asset lookup returned 503", "count": 2, "failed": 1}
    assert {p["prefix"]: p["count"] for p in s["byPrefix"]} == {"images/": 2, "video/": 1, "": 1}
    assert s["complete"] is True
    # Only the fields the summary needs are read.
    assert "ProjectionExpression" in table.query.call_args_list[0].kwargs


def test_a_summary_that_runs_out_of_time_says_so():
    table = MagicMock()
    table.query.return_value = {"Items": _rows(("a", "r", "failed")), "LastEvaluatedKey": {"k": 1}}
    s = sf.summarize(table, "j", budget_seconds=0)
    assert s["complete"] is False
    assert s["total"] == 1


def test_a_page_of_failed_keys_is_filtered_by_reason_and_prefix():
    table = MagicMock()
    table.query.return_value = {
        "Items": _rows(
            ("images/a.png", "asset lookup returned 503", "failed"),
            ("images/b.png", "RuntimeError: boom", "failed"),
            ("video/c.mp4", "asset lookup returned 503", "failed"),
            ("images/d.png", "asset lookup returned 503", "retrying"),
        ),
        "LastEvaluatedKey": {"PK": "JOB#j", "SK": "next"},
    }

    keys, nxt = sf.page_failed(table, "j", reason="asset lookup returned 503", prefix="images/")

    assert keys == ["images/a.png"]
    assert nxt == {"PK": "JOB#j", "SK": "next"}


def test_claiming_many_runs_in_parallel_and_skips_lost_races():
    table = MagicMock()
    lost = ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")

    def _upd(**kw):
        if kw["Key"]["SK"] == sf.sort_key("b"):
            raise lost

    table.update_item.side_effect = _upd

    claimed = sf.claim_keys(table, "j", ["a", "b", "c"], now="t")

    assert sorted(claimed) == ["a", "c"]
    assert table.update_item.call_count == 3


def test_only_one_background_run_per_sync():
    table = MagicMock()
    table.put_item.side_effect = [
        None,
        ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"),
    ]

    run = sf.start_run(table, "j", reason="r", prefix=None, by="u", now="2026-11-24T00:00:00+00:00")
    assert run["runId"]
    item = table.put_item.call_args.kwargs["Item"]
    assert item["SK"] == sf.RUN_SK and item["status"] == "running"
    assert item["reason"] == "r" and "prefix" not in item
    with pytest.raises(sf.RunInProgress):
        sf.start_run(table, "j", reason=None, prefix=None, by="u")


def test_a_run_reports_progress_and_finishes():
    table = MagicMock()
    sf.add_run_progress(table, "j", "run-1", queued=500, scanned=800)
    kw = table.update_item.call_args.kwargs
    assert kw["ExpressionAttributeValues"][":q"] == 500
    assert kw["ConditionExpression"] == "run_id = :run"
    sf.finish_run(table, "j", "run-1", status="completed")
    assert table.update_item.call_args.kwargs["ExpressionAttributeValues"][":status"] == "completed"


def _moto_job_table(status: str | None = "processing"):
    """A moto sync-job table, with the job's INFO row unless ``status`` is None."""
    import boto3

    table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName="sync-jobs",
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
    if status:
        table.put_item(Item={"PK": "JOB#job-1", "SK": "INFO", "status": status})
    return table


def _moto_rows(table):
    return sorted(i["SK"] for i in table.scan()["Items"] if i["SK"] != "INFO")


@mock_aws
@pytest.mark.parametrize("status", ["processing", "completed", "failed"])
def test_record_each_writes_every_failure_while_the_job_lives(status):
    table = _moto_job_table(status)
    assert sf.record_each(table, "job-1", {"a": "r1", "b": "r2"}, now="t") == 2
    assert _moto_rows(table) == sorted([sf.sort_key("a"), sf.sort_key("b")])
    # A failed retry of a known key counts one more attempt and is not a first failure.
    assert sf.record_each(table, "job-1", {"a": "r3"}, now="t2") == 0
    row = table.get_item(Key={"PK": "JOB#job-1", "SK": sf.sort_key("a")})["Item"]
    assert (row["attempts"], row["reason"], row["failed_at"]) == (2, "r3", "t2")


@mock_aws
@pytest.mark.parametrize("status", [None, "cancelled"])
def test_record_each_writes_no_row_once_the_job_is_gone_or_cancelled(status, monkeypatch):
    """A report in flight when a tenant erasure ends the sync leaves nothing behind."""
    # moto's DynamoDB backend is not thread-safe: two transactions run from the pool at once
    # can let one through its condition check (CI flake). DynamoDB itself is atomic, so the
    # writes are run one after another here; the condition is what is under test.
    from concurrent.futures import Executor, Future

    class _Serial(Executor):
        def __init__(self, *_args, **_kwargs):
            pass

        def submit(self, fn, /, *args, **kwargs):
            future: Future = Future()
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as error:  # noqa: BLE001 - handed to the caller
                future.set_exception(error)
            return future

    monkeypatch.setattr(sf, "_Pool", _Serial)
    table = _moto_job_table(status)
    with pytest.raises(sf.SyncJobGone):
        sf.record_each(table, "job-1", {"a": "r1", "b": "r2"}, now="t")
    assert _moto_rows(table) == []


def test_clear_each_deletes_every_row_with_its_own_delete():
    table = MagicMock()
    sf.clear_each(table, "job-1", ["a", "b"])
    table.batch_writer.assert_not_called()
    assert table.delete_item.call_count == 2
