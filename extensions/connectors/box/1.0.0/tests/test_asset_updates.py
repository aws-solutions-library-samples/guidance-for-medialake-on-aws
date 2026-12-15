"""Asset updates: at once from a webhook, through the report function, and when they give up."""

from __future__ import annotations

from datetime import timedelta

import pytest
from facts import ERROR_FIELD, GIVE_UP_AFTER
from report_handler import DELAYS, ReportRun, delay_for
from state import Rows

from tests import world
from tests.test_facts import KEY, copied
from tests.test_hooks_platform_entrypoints import hint, own_webhook
from tests.world import NOW, PK, watch

REPORT_URL = "https://sqs.test/report"


@pytest.fixture(autouse=True)
def _fresh_hooks():
    import hooks

    hooks.forget_seen()


def iso(moment):
    return moment.isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------ Q1: a webhook reports at once


def known_asset(make_worker, table, box):
    box.add_folder("10", "Marketing")
    box.add_file("100", "a.mov", "10")
    watch(table, "10")
    own_webhook(table)
    worker = make_worker()
    worker.rows.update_file(
        "100",
        {
            "status": "copied",
            "copied_version_id": "v1",
            "key": KEY,
            "name": "a.mov",
            "source_ref": "10",
            "ancestors": ["10"],
            "parent_id": "10",
            "folder_path": "Marketing",
            "asset_id": "asset-1",
            "seq": 0,
        },
    )
    return worker


def test_a_rename_met_by_a_webhook_reaches_the_asset_in_the_same_run(
    make_worker, table, box, platform
):
    import hooks

    worker = known_asset(make_worker, table, box)
    box.rename("100", "b.mov")
    answer = hooks.handle_batch(worker, {"Records": [hint()]})
    assert answer == {"batchItemFailures": []}
    assert [(a, b["name"]) for a, b in platform.facts] == [("asset-1", "b.mov")]
    assert worker.rows.get("FACTS#100") is None


def test_a_trash_met_by_a_webhook_is_reported_removed_at_once(make_worker, table, box, platform):
    import hooks

    worker = known_asset(make_worker, table, box)
    box.trash("100")
    hooks.handle_batch(worker, {"Records": [hint()]})
    assert platform.facts[0][1]["removedAtSource"] is True
    assert worker.rows.get("FACTS#100") is None


def test_a_failed_send_keeps_the_marker_for_the_check(make_worker, table, box, platform):
    import hooks

    worker = known_asset(make_worker, table, box)

    def down(asset_id, body):
        raise RuntimeError("api down")

    platform.put_source_facts = down
    box.rename("100", "b.mov")
    answer = hooks.handle_batch(worker, {"Records": [hint()]})
    assert answer == {"batchItemFailures": []}
    assert worker.rows.get("FACTS#100") is not None


def test_a_file_without_a_known_asset_is_left_to_the_marker(make_worker, table, box, platform):
    import hooks

    worker = known_asset(make_worker, table, box)
    worker.rows.update_file("100", {}, removes=("asset_id",))
    platform.assets[KEY] = "asset-1"  # findable, but the hook run does not look
    box.rename("100", "b.mov")
    hooks.handle_batch(worker, {"Records": [hint()]})
    assert platform.facts == []
    assert worker.rows.get("FACTS#100") is not None


# ----------------------------------------------------------------- Q2: the report function


def make_report(table, box, platform, sent):
    from config import load_settings

    return ReportRun(
        rows=Rows(table, PK),
        platform=platform,
        settings=load_settings(world.CONFIG),
        client=box,
        send=lambda message, delay: sent.append((message, delay)),
        now=lambda: NOW,
    )


@pytest.fixture
def sent():
    return []


def test_the_delays_are_the_agreed_ladder():
    assert DELAYS == (15, 30, 60, 120, 300, 600, 900)
    assert [delay_for(n) for n in range(9)] == [15, 30, 60, 120, 300, 600, 900, 900, 900]


def test_the_report_function_reports_when_the_asset_is_there(
    make_worker, table, box, platform, sent
):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 0}) == "done"
    assert platform.facts[0][0] == "asset-1"
    assert worker.rows.get("FACTS#100") is None and sent == []
    assert worker.rows.file("100")["asset_id"] == "asset-1"


def test_the_report_function_sends_itself_the_next_delayed_message(
    make_worker, table, box, platform, sent
):
    copied(make_worker, table, box)
    run = make_report(table, box, platform, sent)
    delays = []
    for attempt in range(9):
        assert run.run({"fileId": "100", "attempt": attempt}) == "requeued"
        message, delay = sent[-1]
        assert message == {"fileId": "100", "attempt": attempt + 1}
        delays.append(delay)
    assert delays == [30, 60, 120, 300, 600, 900, 900, 900, 900]


def test_the_report_function_gives_up_after_two_days_and_records_why(
    make_worker, table, box, platform, sent
):
    worker = copied(make_worker, table, box)
    worker.rows.update("FACTS#100", sets={"since": iso(NOW - GIVE_UP_AFTER - timedelta(minutes=1))})
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 5}) == "given_up"
    assert sent == []
    assert worker.rows.get("FACTS#100") is None
    error = worker.rows.file("100")[ERROR_FIELD]
    assert error["code"] == "ASSET_NOT_FOUND" and error["at"] == iso(NOW)


def test_a_message_for_a_file_with_no_marker_does_nothing(make_worker, table, box, platform, sent):
    worker = copied(make_worker, table, box)
    worker.rows.delete("FACTS#100")
    platform.assets[KEY] = "asset-1"
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 0}) == "done"
    assert platform.facts == [] and sent == []


def test_the_report_function_stops_while_the_connector_is_being_deleted(
    make_worker, table, box, platform, sent
):
    worker = copied(make_worker, table, box)
    worker.rows.update_stream({"closing_until": iso(NOW + timedelta(minutes=10))})
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 0}) == "skipped"
    assert sent == [] and platform.facts == []


def test_a_failing_platform_is_a_later_try_not_a_crash(make_worker, table, box, platform, sent):
    copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"

    def down(asset_id, body):
        raise RuntimeError("api down")

    platform.put_source_facts = down
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 0}) == "requeued"


def test_a_failing_platform_is_recorded_as_a_failed_update_at_give_up(
    make_worker, table, box, platform, sent
):
    worker = copied(make_worker, table, box)
    platform.assets[KEY] = "asset-1"
    platform.put_source_facts = lambda a, b: (_ for _ in ()).throw(RuntimeError("down"))
    worker.rows.update("FACTS#100", sets={"since": iso(NOW - GIVE_UP_AFTER)})
    run = make_report(table, box, platform, sent)
    assert run.run({"fileId": "100", "attempt": 2}) == "given_up"
    assert worker.rows.file("100")[ERROR_FIELD]["code"] == "ASSET_UPDATE_FAILED"


def test_a_copy_that_lands_asks_for_a_report_after_fifteen_seconds(make_run_with_report):
    run, rows, message, reports = make_run_with_report
    assert run.run(message) == "done"
    assert reports == [({"fileId": "100", "attempt": 0}, 15)]
    assert rows.get("FACTS#100") is not None


def test_a_report_that_cannot_be_queued_does_not_fail_the_copy(make_run_with_report):
    run, rows, message, reports = make_run_with_report

    def broken(message, delay):
        raise RuntimeError("queue down")

    run.send_report = broken
    assert run.run(message) == "done"
    assert rows.get("FACTS#100") is not None


@pytest.fixture
def make_run_with_report(table, box, platform):
    import boto3
    from config import load_settings
    from copy_handler import CopyRun

    from tests.test_copy_function import queue_file

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=world.BUCKET)
    rows, message = queue_file(table, box)
    reports = []
    run = CopyRun(
        rows=rows,
        platform=platform,
        settings=load_settings(world.CONFIG),
        client=box,
        s3=s3,
        bucket=world.BUCKET,
        send=lambda m, d: None,
        connector_id=world.CONNECTOR_ID,
        remaining=lambda: 1800.0,
        now=lambda: NOW,
        send_report=lambda m, d: reports.append((m, d)),
    )
    return run, rows, message, reports


# --------------------------------------------------------------- Q3: give-up is recorded


def test_the_tick_records_a_give_up_on_the_file_row(make_worker, table, box, platform):
    from facts import report_pending

    worker = copied(make_worker, table, box)
    worker.rows.update("FACTS#100", sets={"since": iso(NOW - timedelta(days=3))})
    counts = report_pending(worker.ctx(worker.settings()), worker.platform)
    assert counts["dropped"] == 1
    error = worker.rows.file("100")[ERROR_FIELD]
    assert error["code"] == "ASSET_NOT_FOUND" and error["at"] == iso(NOW)


def test_stats_counts_given_up_updates(make_worker, table, box, platform):
    worker = copied(make_worker, table, box)
    worker.rows.update_file("100", {ERROR_FIELD: {"code": "ASSET_NOT_FOUND", "at": iso(NOW)}})
    files = worker.dispatch({"action": "stats"})["files"]
    assert files["assetUpdateFailed"] == 1


def test_the_retry_action_queues_given_up_updates_again(make_worker, table, box, platform, sqs):
    worker = copied(make_worker, table, box)
    worker.rows.delete("FACTS#100")
    worker.rows.update_file("100", {ERROR_FIELD: {"code": "ASSET_NOT_FOUND", "at": iso(NOW)}})
    worker.rows.update_file("101", {"status": "copied", "copied_version_id": "v1"})
    answer = worker.dispatch({"action": "asset_update_retry"})
    assert answer == {"requeued": 1, "more": False}
    assert ERROR_FIELD not in worker.rows.file("100")
    marker = worker.rows.get("FACTS#100")
    assert marker["since"] == iso(NOW)
    assert [(m["url"], m["body"], m["delay"]) for m in sqs.sent] == [
        (REPORT_URL, {"fileId": "100", "attempt": 0}, 0)
    ]
    assert worker.rows.get("FACTS#101") is None


def test_the_retry_action_is_bounded_and_says_when_more_remain(make_worker, table, box, platform):
    import facts

    worker = copied(make_worker, table, box)
    for n in range(3):
        worker.rows.update_file(
            str(200 + n),
            {"status": "copied", "copied_version_id": "v1", ERROR_FIELD: {"code": "X"}},
        )
    result = facts.retry_given_up(worker.ctx(worker.settings()), None, limit=2)
    assert result == {"requeued": 2, "more": True}


def test_a_later_good_report_clears_the_error(make_worker, table, box, platform):
    from facts import report_pending

    worker = copied(make_worker, table, box)
    worker.rows.update_file("100", {ERROR_FIELD: {"code": "ASSET_NOT_FOUND", "at": iso(NOW)}})
    platform.assets[KEY] = "asset-1"
    report_pending(worker.ctx(worker.settings()), worker.platform)
    assert ERROR_FIELD not in worker.rows.file("100")


def test_the_retry_action_is_refused_while_the_connector_is_closing(make_worker, table, box):
    from errors import WorkerError

    worker = copied(make_worker, table, box)
    worker.rows.update_stream({"closing_until": iso(NOW + timedelta(minutes=10))})
    with pytest.raises(WorkerError) as err:
        worker.dispatch({"action": "asset_update_retry"})
    assert err.value.code == "CONNECTOR_CLOSING"
