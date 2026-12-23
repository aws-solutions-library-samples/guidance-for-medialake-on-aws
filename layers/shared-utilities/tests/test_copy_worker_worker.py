"""The control worker: hints, report function, tick, check_setup, cleanup, stats, sync."""

from __future__ import annotations

import json
from typing import Any

import pytest
from copy_worker_world import (
    CONNECTOR_ID,
    LANDING,
    PK,
    SOURCE,
    SignInLost,
    make_aws,
    make_world,
)
from moto import mock_aws
from shared_utilities.copy_worker import hints, listing, report_run
from shared_utilities.copy_worker.errors import WorkerError
from shared_utilities.copy_worker.hints import Hint
from shared_utilities.copy_worker.report_run import ReportRun
from shared_utilities.copy_worker.state import COPIED, REMOVED, file_id_of
from shared_utilities.copy_worker.store import AccessCheck
from shared_utilities.copy_worker.worker import Worker, answer


class FakeLambda:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def invoke(self, **kw: Any) -> None:
        self.calls.append(json.loads(kw["Payload"]))


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, int]] = []

    def send_message(self, *, QueueUrl, MessageBody, MessageAttributes, DelaySeconds=0):  # noqa: N803
        assert MessageAttributes["tenant_id"]["StringValue"] == "t-1"  # every message is stamped
        self.sent.append((QueueUrl, json.loads(MessageBody), DelaySeconds))


def parse(body: dict) -> Hint | None:
    hint = body.get("hint")
    if body.get("kind") != "x.notification" or not isinstance(hint, dict):
        return None
    return Hint(
        name=hint["name"],
        bucket=hint["bucket"],
        message_id=hint["id"],
        look=hint.get("look", True),
    )


def record(name, *, bucket=SOURCE, mid="m1", look=True, kind="x.notification") -> dict:
    body = {"kind": kind, "hint": {"name": name, "bucket": bucket, "id": mid, "look": look}}
    return {"eventSource": "aws:sqs", "messageId": f"sqs-{mid}", "body": json.dumps(body)}


@pytest.fixture
def world():
    with mock_aws():
        s3, table = make_aws()
        hints.forget_seen()
        yield make_world(s3, table)


@pytest.fixture
def worker(world):
    w = Worker(
        table=world.table,
        pk=PK,
        load_settings=lambda: world.settings,
        make_store=lambda _p, _s: world.store,
        parse_hint=parse,
        platform=world.platform,
        lambda_client=FakeLambda(),
        function_name="control",
        sqs_client=FakeSqs(),
        s3_client=world.s3,
        landing_bucket=LANDING,
        copy_queue_url="copy-q",
        report_queue_url="report-q",
        now=world.clock,
    )
    w.fake_sqs = w._sqs
    w.fake_lambda = w._lambda
    return w


def batch(*records) -> dict:
    return {"Records": list(records)}


def copies(worker) -> list[dict]:
    return [m for url, m, _ in worker.fake_sqs.sent if url == "copy-q"]


def mark_copied(world, name):
    facts = world.store.describe(name)
    world.rows.update_file(
        file_id_of(name),
        {
            "status": COPIED,
            "name": name,
            "key": name,
            "copied_version_id": facts.version,
            "version_id": facts.version,
            "size": facts.size,
        },
    )


# --------------------------------------------------------------- hints: 6.4 table


def test_a_finalize_hint_reads_the_object_and_queues_a_copy(world, worker):
    world.store.put("raw/a.mov")
    assert worker.handle_hints(batch(record("raw/a.mov"))) == {"batchItemFailures": []}
    assert [m["name"] for m in copies(worker)] == ["raw/a.mov"]
    assert world.rows.stream()["last_hint_at"]
    assert world.store.describes == ["raw/a.mov"]  # the worker asked the store


def test_a_hint_for_an_object_that_is_not_there_makes_no_row(world, worker):
    worker.handle_hints(batch(record("ghost.mov")))
    assert copies(worker) == [] and world.rows.file(file_id_of("ghost.mov")) is None


def test_a_hint_for_an_overwritten_copy_makes_a_new_version(world, worker):
    world.store.put("a.mov", b"1")
    mark_copied(world, "a.mov")
    world.store.put("a.mov", b"22")
    worker.handle_hints(batch(record("a.mov")))
    assert [m["kind"] for m in copies(worker)] == ["update"]


def mark_copied_with_hash(world, name):
    """What the copy function leaves after a copy from a store that gives a content hash."""
    facts = world.store.describe(name)
    mark_copied(world, name)
    world.rows.update_file(file_id_of(name), {"copied_checksum": facts.checksum.encode()})
    return facts.version


def test_a_new_version_with_the_same_bytes_is_not_copied_and_the_row_takes_it(world, worker):
    world.store.checksum_algorithm = "md5"
    world.store.put("a.mov", b"same")
    old = mark_copied_with_hash(world, "a.mov")
    new = world.store.put("a.mov", b"same")  # a metadata change: a new version, the same bytes
    worker.handle_hints(batch(record("a.mov")))
    assert copies(worker) == []
    row = world.rows.file(file_id_of("a.mov"))
    assert new != old and row["status"] == COPIED
    assert (row["copied_version_id"], row["version_id"]) == (new, new)
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is not None  # the asset is told
    assert [m for url, m, _ in worker.fake_sqs.sent if url == "report-q"] == [
        {"fileId": file_id_of("a.mov"), "attempt": 0}
    ]
    world.platform.assets["a.mov"] = "asset-1"
    run, _ = report_run_for(world)
    assert run.run({"fileId": file_id_of("a.mov"), "attempt": 0}) == "done"
    body = world.platform.facts[-1][1]
    assert body["versionId"] == new and body["location"]["versionId"] == new
    worker.handle_hints(batch(record("a.mov", mid="m2")))  # the new version is the copied one
    assert copies(worker) == []


def test_a_removed_object_put_back_with_the_same_bytes_is_restored_without_a_copy(world, worker):
    world.store.checksum_algorithm = "md5"
    world.store.put("a.mov", b"same")
    mark_copied_with_hash(world, "a.mov")
    world.rows.update_file(
        file_id_of("a.mov"),
        {"status": REMOVED, "removed_at": "2026-12-19T12:00:00Z", "removed_reported": True},
    )
    world.store.delete("a.mov")
    new = world.store.put("a.mov", b"same")
    worker.handle_hints(batch(record("a.mov")))
    assert copies(worker) == []
    row = world.rows.file(file_id_of("a.mov"))
    assert row["status"] == COPIED and row["copied_version_id"] == new and "removed_at" not in row
    world.platform.assets["a.mov"] = "asset-1"
    run, _ = report_run_for(world)
    run.run({"fileId": file_id_of("a.mov"), "attempt": 0})
    body = world.platform.facts[-1][1]
    assert body["removedAtSource"] is False and body["location"]["state"] == "available"


def test_a_new_version_with_other_bytes_is_copied_when_the_store_gives_a_content_hash(
    world, worker
):
    world.store.checksum_algorithm = "md5"
    world.store.put("a.mov", b"same")
    mark_copied_with_hash(world, "a.mov")
    world.store.put("a.mov", b"else")  # the same size, other bytes
    worker.handle_hints(batch(record("a.mov")))
    assert [m["kind"] for m in copies(worker)] == ["update"]


def test_a_new_version_with_the_same_bytes_is_copied_when_the_store_gives_only_a_crc(world, worker):
    world.store.put("a.mov", b"same")
    mark_copied_with_hash(world, "a.mov")
    world.store.put("a.mov", b"same")
    worker.handle_hints(batch(record("a.mov")))
    assert [m["kind"] for m in copies(worker)] == ["update"]


def test_a_hint_for_an_object_already_copied_does_nothing(world, worker):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    worker.handle_hints(batch(record("a.mov")))
    assert copies(worker) == []


def test_a_delete_hint_for_a_gone_object_is_reported_removed_after_the_store_confirms(
    world, worker
):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.store.delete("a.mov")
    worker.handle_hints(batch(record("a.mov")))
    assert world.rows.file(file_id_of("a.mov"))["status"] == REMOVED
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is not None
    assert ("report-q", {"fileId": file_id_of("a.mov"), "attempt": 0}, 0) in worker.fake_sqs.sent


def test_a_false_delete_hint_removes_nothing_the_store_still_has(world, worker):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    worker.handle_hints(batch(record("a.mov", mid="forged")))  # the store still has it
    assert world.rows.file(file_id_of("a.mov"))["status"] == COPIED
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is None


def test_an_ignored_notice_counts_as_an_arrival_and_looks_at_nothing(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov", look=False)))
    assert world.store.describes == [] and copies(worker) == []
    assert world.rows.stream()["last_hint_at"]


# --------------------------------------------------------------- hints: guards


def test_a_hint_naming_another_bucket_is_dropped(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov", bucket="someone-elses")))
    assert world.store.describes == [] and copies(worker) == []
    assert (world.rows.stream() or {}).get("last_hint_at") is None


def test_a_hint_for_this_bucket_is_taken(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov", bucket=SOURCE)))
    assert len(copies(worker)) == 1


def test_a_message_of_another_kind_or_shape_is_dropped(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(
        batch(
            record("a.mov", kind="other.notification"),
            {"eventSource": "aws:sqs", "messageId": "z", "body": "not json"},
            {"eventSource": "aws:sqs", "messageId": "y", "body": json.dumps([1])},
        )
    )
    assert world.store.describes == []


def test_hints_are_dropped_while_paused_and_taken_after_resume(world, worker):
    world.store.put("a.mov")
    worker.dispatch({"action": "webhook_pause"})
    worker.handle_hints(batch(record("a.mov")))
    assert copies(worker) == [] and world.store.describes == []
    worker.dispatch({"action": "webhook_resume"})
    worker.handle_hints(batch(record("a.mov", mid="m2")))
    assert len(copies(worker)) == 1


def test_hints_are_dropped_while_the_connector_is_closing(world, worker):
    world.store.put("a.mov")
    world.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    worker.handle_hints(batch(record("a.mov")))
    assert world.store.describes == []


def test_a_repeated_hint_and_a_second_hint_for_one_object_look_once(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov", mid="m1"), record("a.mov", mid="m2")))
    worker.handle_hints(batch(record("a.mov", mid="m1")))
    assert world.store.describes == ["a.mov"]


def test_a_failed_look_up_is_a_batch_item_failure_and_only_that_one(world, worker):
    world.store.put("a.mov")
    world.store.fail_describe = SignInLost("no", status=401)
    out = worker.handle_hints(batch(record("a.mov")))
    assert out == {"batchItemFailures": [{"itemIdentifier": "sqs-m1"}]}


# --------------------------------------------------------------- actions


def test_sync_count_then_copy_through_the_action(world, worker):
    world.store.put("a.mov", b"abc")
    out = answer(worker, {"action": "sync", "syncId": "s1", "mode": "count"})
    assert out["ok"] and out["result"]["done"]
    assert world.platform.reports[-1]["stats"]["total_bytes_scanned"] == 3
    assert copies(worker) == []
    out = answer(worker, {"action": "sync", "syncId": "s2"})  # copy is the default
    assert out["ok"] and len(copies(worker)) == 1
    bad = answer(worker, {"action": "sync", "syncId": "s3", "mode": "everything"})
    assert bad["ok"] is False and bad["error"]["status"] == 400
    assert answer(worker, {"action": "sync", "mode": "count"})["ok"] is False


def test_a_failing_sync_ends_the_platforms_job(world, worker):
    world.store.fail_list = SignInLost("no", status=401)
    out = answer(worker, {"action": "sync", "syncId": "s1", "mode": "count"})
    assert out["ok"] is False and out["error"]["code"] == "SIGN_IN_LOST"
    assert world.platform.reports[-1]["status"] == "failed"


def test_sync_retry_queues_a_failed_object_and_names_the_others(world, worker):
    world.store.put("a.mov")
    world.rows.update_file(
        file_id_of("a.mov"),
        {
            "status": "failed",
            "name": "a.mov",
            "failed_version_id": world.store.describe("a.mov").version,
        },
    )
    out = worker.dispatch({"action": "sync_retry", "syncId": "s1", "keys": ["a.mov", "gone.mov"]})
    assert out["queued"] == 1 and out["failed"] == 1
    assert copies(worker)[0]["retryKey"] == "a.mov"
    assert world.platform.reports[-1]["failures"][0]["key"] == "gone.mov"


def test_unknown_actions_and_a_closing_connector_are_refused(world, worker):
    with pytest.raises(WorkerError) as err:
        worker.dispatch({"action": "browse"})
    assert err.value.status == 400
    world.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    with pytest.raises(WorkerError) as err:
        worker.dispatch({"action": "sync", "syncId": "s", "mode": "count"})
    assert err.value.code == "CONNECTOR_CLOSING"
    assert worker.dispatch({"action": "stats"})["copies"]["copied"] == 0  # reads still work


# --------------------------------------------------------------- tick


def test_the_tick_never_lists_before_a_first_copy(world, worker):
    world.store.put("a.mov")
    out = worker.dispatch({"action": "tick"})
    assert out["scheduled"] is False and world.store.listed_pages == 0


def test_the_tick_starts_the_scheduled_check_once_after_a_first_copy_and_when_due(world, worker):
    world.store.put("a.mov")
    answer(worker, {"action": "sync", "syncId": "s1", "mode": "copy"})
    assert world.store.listed_pages == 1
    assert worker.dispatch({"action": "tick"})["scheduled"] is False  # checked a moment ago
    world.clock.advance(hours=25)
    out = worker.dispatch({"action": "tick"})
    assert out["scheduled"] is True
    job = worker.fake_lambda.calls[-1]
    assert job["action"] == "list"
    # While that listing is under way no second one starts.
    world.clock.advance(minutes=6)
    assert worker.dispatch({"action": "tick"})["scheduled"] is False
    worker.dispatch(job)
    assert world.rows.listings() == []


def test_a_weekly_schedule_waits_a_week_and_off_never_starts(world, worker):
    world.store.put("a.mov")
    answer(worker, {"action": "sync", "syncId": "s1"})
    world.settings = type(world.settings)(source=SOURCE, full_sync_schedule="weekly")
    world.clock.advance(days=2)
    assert worker.dispatch({"action": "tick"})["scheduled"] is False
    world.clock.advance(days=6)
    assert worker.dispatch({"action": "tick"})["scheduled"] is True
    world.rows.listings()
    for job in world.rows.listings():
        world.rows.delete(f"LIST#{job['job_id']}")
    world.settings = type(world.settings)(source=SOURCE, full_sync_schedule="off")
    world.clock.advance(days=30)
    assert worker.dispatch({"action": "tick"})["scheduled"] is False


def test_the_tick_continues_a_listing_that_went_quiet(world, worker):
    ctx = world.ctx()
    job = listing.start_job(ctx, "copy", listing.KIND_SCHEDULED)
    world.clock.advance(minutes=30)
    assert worker.dispatch({"action": "tick"})["listings"] == {"resumed": 1}
    assert worker.fake_lambda.calls[-1] == {"action": "list", "jobId": job}


def test_resume_after_a_pause_starts_one_full_check_if_a_first_copy_ran(world, worker):
    world.store.put("a.mov")
    answer(worker, {"action": "sync", "syncId": "s1"})
    worker.dispatch({"action": "webhook_pause"})
    worker.dispatch({"action": "webhook_resume"})
    assert world.rows.stream()["relist_due"] is True
    assert worker.dispatch({"action": "tick"})["scheduled"] is True
    assert world.rows.listings()[0]["kind"] == listing.KIND_RESUME
    worker.dispatch(worker.fake_lambda.calls[-1])
    assert "relist_due" not in world.rows.stream()


def test_a_paused_connector_starts_no_scheduled_check(world, worker):
    world.store.put("a.mov")
    answer(worker, {"action": "sync", "syncId": "s1"})
    world.clock.advance(days=3)
    worker.dispatch({"action": "webhook_pause"})
    assert worker.dispatch({"action": "tick"})["scheduled"] is False


def test_the_tick_queues_a_copy_whose_message_was_lost(world, worker):
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov")))
    worker.fake_sqs.sent.clear()
    world.clock.advance(hours=2)
    assert worker.dispatch({"action": "tick"})["stale"]["requeued"] == 1
    assert len(copies(worker)) == 1


def test_two_ticks_do_not_overlap(world, worker):
    world.rows.update_stream({"lock_until": "2999-01-01T00:00:00Z"})
    assert worker.dispatch({"action": "tick"}) == {"skipped": "another tick is running"}


# --------------------------------------------------------------- check_setup


def test_check_setup_rows_pass_warn_and_fail(world, worker):
    out = worker.dispatch({"action": "check_setup"})
    names = {c["name"]: c for c in out["checks"]}
    assert out["ok"] is True
    assert names["sign_in"]["status"] == "pass" and names["read"]["status"] == "pass"
    assert names["events"]["status"] == "warn" and names["events"]["code"] == "NO_EVENT_YET"
    world.store.put("a.mov")
    worker.handle_hints(batch(record("a.mov")))
    assert {c["name"]: c["status"] for c in worker.dispatch({"action": "check_setup"})["checks"]}[
        "events"
    ] == "pass"
    world.store.access = [
        AccessCheck("sign_in", "pass"),
        AccessCheck("read", "fail", "READ_DENIED", "denied"),
    ]
    out = worker.dispatch({"action": "check_setup"})
    assert out["ok"] is False
    assert [c["status"] for c in out["checks"] if c["name"] == "read"] == ["fail"]
    world.store.access = [AccessCheck("sign_in", "fail", "SIGN_IN_REFUSED", "no")]
    out = worker.dispatch({"action": "check_setup"})
    assert out["ok"] is False
    assert [c["name"] for c in out["checks"]] == ["sign_in", "read", "events"]


def test_check_setup_answers_a_row_when_the_store_raises(world, worker):
    def boom():
        raise RuntimeError("x")

    world.store.check_access = boom
    out = worker.dispatch({"action": "check_setup"})
    assert out["ok"] is False and out["checks"][0]["name"] == "sign_in"


# --------------------------------------------------------------- report function


def report_run_for(world):
    sent: list = []
    return ReportRun(
        rows=world.rows,
        platform=world.platform,
        settings=world.settings,
        store=world.store,
        send=lambda m, d: sent.append((m, d)),
        now=world.clock,
    ), sent


def test_the_report_waits_for_the_asset_then_sends_name_path_time_and_location(world):
    world.store.put("raw/2026/clip.mxf")
    mark_copied(world, "raw/2026/clip.mxf")
    world.rows.mark_facts(file_id_of("raw/2026/clip.mxf"), world.clock())
    run, sent = report_run_for(world)
    assert run.run({"fileId": file_id_of("raw/2026/clip.mxf"), "attempt": 0}) == "requeued"
    assert sent == [({"fileId": file_id_of("raw/2026/clip.mxf"), "attempt": 1}, 30)]
    world.platform.assets["raw/2026/clip.mxf"] = "asset-1"
    assert run.run({"fileId": file_id_of("raw/2026/clip.mxf"), "attempt": 1}) == "done"
    asset, body = world.platform.facts[-1]
    version = world.store.describe("raw/2026/clip.mxf").version
    assert asset == "asset-1"
    assert body == {
        "fileId": file_id_of("raw/2026/clip.mxf"),
        "name": "clip.mxf",
        "path": "/raw/2026",
        "followName": True,
        "versionId": version,
        "sourceModifiedAt": "2026-12-19T01:02:03.000Z",
        "location": {"key": "raw/2026/clip.mxf", "versionId": version, "state": "available"},
    }
    assert world.platform.lookups[0] == (CONNECTOR_ID, "raw/2026/clip.mxf")  # its own root
    assert world.rows.get(f"FACTS#{file_id_of('raw/2026/clip.mxf')}") is None


def test_a_removed_object_reports_removed_with_the_settings_choice(world):
    world.settings = type(world.settings)(source=SOURCE, on_source_delete="trash")
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.platform.assets["a.mov"] = "asset-1"
    world.store.delete("a.mov")
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    run, _ = report_run_for(world)
    assert run.run({"fileId": file_id_of("a.mov"), "attempt": 0}) == "done"  # found gone by look
    body = world.platform.facts[-1][1]
    assert body["removedAtSource"] is True and body["onRemoved"] == "trash"
    assert body["location"]["state"] == "deleted"
    assert world.rows.file(file_id_of("a.mov"))["removed_reported"] is True


def test_a_restored_object_clears_the_removed_mark(world):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.rows.update_file(file_id_of("a.mov"), {"removed_reported": True})
    world.platform.assets["a.mov"] = "asset-1"
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    run, _ = report_run_for(world)
    run.run({"fileId": file_id_of("a.mov"), "attempt": 0})
    assert world.platform.facts[-1][1]["removedAtSource"] is False


def test_the_report_gives_up_after_two_days_and_a_retry_marks_it_again(world):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    world.clock.advance(days=3)
    run, _ = report_run_for(world)
    assert run.run({"fileId": file_id_of("a.mov"), "attempt": 9}) == "given_up"
    assert world.rows.file(file_id_of("a.mov"))["asset_update_error"]["code"] == "ASSET_NOT_FOUND"
    out = worker_retry(world)
    assert out == {"requeued": 1, "more": False}
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is not None


def worker_retry(world):
    return report_run.retry_given_up(world.ctx())


def test_the_scheduled_check_reports_what_waits_and_a_stale_answer_is_done(world):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    world.platform.assets["a.mov"] = "asset-1"
    world.platform.facts_answer = "stale"  # a newer report is stored: nothing to do
    assert report_run.report_pending(world.ctx(), world.platform) == {
        "reported": 1,
        "waiting": 0,
        "dropped": 0,
    }


def test_a_facts_report_the_assets_service_cannot_take_yet_is_tried_again(world):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    world.platform.assets["a.mov"] = "asset-1"
    world.platform.facts_answer = "missing"  # the Original's root is not projected yet
    run, _sent = report_run_for(world)
    assert run.run({"fileId": file_id_of("a.mov"), "attempt": 0}) == "requeued"
    assert world.rows.get(f"FACTS#{file_id_of('a.mov')}") is not None


# --------------------------------------------------------------- stats and cleanup


def test_stats_has_the_copies_block_of_a7(world, worker):
    world.store.put("a.mov", b"1234")
    world.store.put("b.mov", b"12")
    mark_copied(world, "a.mov")
    world.rows.update_file(file_id_of("b.mov"), {"status": "queued", "name": "b.mov"})
    world.rows.update_file(file_id_of("c.mov"), {"status": "failed", "name": "c.mov"})
    world.rows.update_stream(
        {"last_hint_at": "2026-12-19T01:02:03Z", "last_full_check_at": "2026-12-18T03:00:00Z"}
    )
    out = worker.dispatch({"action": "stats"})
    assert out["copies"] == {
        "copied": 1,
        "waiting": 1,
        "failed": 1,
        "bytesCopied": 4,
        "lastEventAt": "2026-12-19T01:02:03Z",
        "lastFullCheckAt": "2026-12-18T03:00:00Z",
    }


def test_stats_leaves_the_two_times_out_until_something_has_happened(world, worker):
    assert worker.dispatch({"action": "stats"})["copies"] == {
        "copied": 0,
        "waiting": 0,
        "failed": 0,
        "bytesCopied": 0,
    }


def test_cleanup_aborts_open_uploads_and_removes_every_row_of_its_own(world, worker):
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    name = "open.mov"
    world.store.put(name)
    world.rows.update_file(file_id_of(name), {"status": "queued", "name": name, "key": name})
    upload = world.s3.create_multipart_upload(Bucket=LANDING, Key=name)
    world.rows.update(
        f"COPY#{file_id_of(name)}-9",
        sets={"status": "running", "upload_id": upload["UploadId"]},
    )
    world.rows.mark_facts(file_id_of("a.mov"), world.clock())
    out = worker.dispatch({"action": "cleanup"})
    assert out["done"] is True and out["aborted"] == 1
    assert not world.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    left = {
        item["SK"]
        for prefix in ("FILE#", "FACTS#", "COPY#", "LIST#", "SYNCJOB#", "STREAM#")
        for item in world.rows.query(prefix)
    }
    assert left == {"STREAM#"}
    assert world.rows.closing(world.clock())


def test_cleanup_touches_only_a_key_that_hashes_to_its_file_id(world, worker):
    world.store.put("a.mov")
    other = world.s3.create_multipart_upload(Bucket=LANDING, Key="not-ours.bin")
    world.rows.update_file(
        file_id_of("a.mov"), {"status": "queued", "name": "a.mov", "key": "not-ours.bin"}
    )
    world.rows.update(
        f"COPY#{file_id_of('a.mov')}-1",
        sets={"status": "running", "upload_id": other["UploadId"]},
    )
    out = worker.dispatch({"action": "cleanup"})
    assert out["done"] is True
    assert world.s3.list_multipart_uploads(Bucket=LANDING)["Uploads"][0]["Key"] == "not-ours.bin"


def test_cleanup_waits_for_a_listing_that_is_still_moving(world, worker):
    listing.start_job(world.ctx(), "copy", listing.KIND_SCHEDULED)
    world.store.put("a.mov")
    mark_copied(world, "a.mov")
    out = worker.dispatch({"action": "cleanup"})
    assert out["done"] is False and out["phase"] == "listings"
    world.clock.advance(minutes=5)
    assert worker.dispatch({"action": "cleanup"})["done"] is True


def test_the_workers_rows_stay_in_its_own_partition(world, worker):
    world.store.put("a.mov")
    answer(worker, {"action": "sync", "syncId": "s1"})
    world.table.put_item(Item={"PK": "TENANT#t-1#CONNECTOR#c-2", "SK": "FILE#x", "name": "x"})
    worker.dispatch({"action": "cleanup"})
    other = world.table.get_item(Key={"PK": "TENANT#t-1#CONNECTOR#c-2", "SK": "FILE#x"})
    assert "Item" in other
