"""The connector end to end against the in-memory Google: the event table (design 6.4), the
compare table (4.9), count then copy, versions, deletes, a changed object, a large object, the
checksum path, check_setup, cleanup, stats, token refresh and the guards."""

from __future__ import annotations

import base64

import pytest
from shared_utilities.copy_worker.copy_run import ledger_id
from shared_utilities.copy_worker.state import COPIED, FAILED, REMOVED, file_id_of
from shared_utilities.remote_copy import DynamoCopyLedger, copy_to_s3
from shared_utilities.remote_copy.ledger import CopyState

from tests.conftest import COPY_Q, PART
from tests.world import BUCKET, CONNECTOR_ID, LANDING, hint_record

NAME = "raw/2026/clip.mxf"


def copy_in(env, name=NAME, data=b"hello", **kw):
    """Put an object in Google, tell the worker, run the copy and the report."""
    env.google.put(name, data, **kw)
    env.hint(hint_record(name, message_id=f"m-{name}-{len(env.google.live)}-{len(data)}"))
    assert env.drain_copies()
    env.platform.assets[name] = f"asset-{len(env.platform.assets) + 1}"
    env.drain_reports()


# ---------------------------------------------------------------- 6.4: the event table


def test_finalize_reads_the_object_copies_it_and_reports_name_path_time_and_original(env):
    copy_in(env, data=b"hello world")
    assert env.landing_object(NAME) == b"hello world"  # the key is the object's name
    row = env.rows.file(file_id_of(NAME))
    assert row["status"] == COPIED
    asset, body = env.platform.facts[-1]
    assert asset == env.platform.assets[NAME]
    generation = env.google.resource(NAME)["generation"]
    assert body == {
        "fileId": file_id_of(NAME),
        "name": "clip.mxf",
        "path": "/raw/2026",
        "followName": True,
        "versionId": generation,
        "sourceModifiedAt": "2026-12-19T01:02:03.456Z",
        "location": {"key": NAME, "versionId": generation, "state": "available"},
    }


def test_the_copy_carries_the_tags_of_the_contract_with_a_crc32c(env):
    from shared_utilities.source_copy_tags import parse_source_copy_tags

    copy_in(env, data=b"123456789")
    tags = env.s3.get_object_tagging(Bucket=LANDING, Key=NAME)["TagSet"]
    parsed = parse_source_copy_tags({t["Key"]: t["Value"] for t in tags})
    assert parsed.source_system == "gcs" and parsed.connector_id == CONNECTOR_ID
    assert parsed.file_id == file_id_of(NAME)
    assert parsed.version_id == env.google.resource(NAME)["generation"]
    assert parsed.checksum.encode() == "crc32c:e3069283"


def test_a_delete_with_an_overwritten_by_generation_is_ignored(env):
    copy_in(env)
    env.google.put(NAME, b"v2")  # the overwrite: Google sends a delete and a finalize
    env.google.calls.clear()
    env.hint(hint_record(NAME, event_type="OBJECT_DELETE", overwritten_by="999", message_id="d1"))
    assert env.google.calls == [] and env.sqs.sent == []
    assert env.rows.file(file_id_of(NAME))["status"] == COPIED


def test_a_delete_notice_for_a_gone_object_is_reported_removed_and_keeps_the_asset(env):
    copy_in(env)
    env.google.delete(NAME)
    env.hint(hint_record(NAME, event_type="OBJECT_DELETE", message_id="d2"))
    assert env.rows.file(file_id_of(NAME))["status"] == REMOVED
    env.drain_reports()
    _, body = env.platform.facts[-1]
    assert body["removedAtSource"] is True and body["onRemoved"] == "keep"
    assert body["location"]["state"] == "deleted" and body["location"]["key"] == NAME
    assert env.landing_object(NAME) == b"hello"  # the copy stays


def test_the_delete_choice_trash_reaches_the_report(env):
    env.raw_config = env.raw_config.replace(
        '"fullSyncSchedule"', '"onSourceDelete": "trash", "fullSyncSchedule"'
    )
    copy_in(env)
    env.google.delete(NAME)
    env.hint(hint_record(NAME, event_type="OBJECT_DELETE", message_id="d3"))
    env.drain_reports()
    assert env.platform.facts[-1][1]["onRemoved"] == "trash"


def test_an_archive_notice_is_read_as_a_delete_when_the_object_is_gone(env):
    copy_in(env)
    env.google.delete(NAME)
    env.hint(hint_record(NAME, event_type="OBJECT_ARCHIVE", message_id="a1"))
    assert env.rows.file(file_id_of(NAME))["status"] == REMOVED


def test_an_archive_notice_of_an_overwrite_finds_the_new_generation_and_copies_it(env):
    copy_in(env, data=b"one")
    env.google.put(NAME, b"two!")
    env.hint(hint_record(NAME, event_type="OBJECT_ARCHIVE", message_id="a2"))
    env.drain_copies()
    assert env.landing_object(NAME) == b"two!"


def test_a_metadata_update_is_ignored(env):
    copy_in(env)
    env.google.calls.clear()
    env.hint(hint_record(NAME, event_type="OBJECT_METADATA_UPDATE", message_id="u1"))
    assert env.google.calls == []
    assert env.sqs.sent == []


def test_a_notice_that_lies_about_a_delete_removes_nothing_google_still_has(env):
    copy_in(env)
    env.hint(hint_record(NAME, event_type="OBJECT_DELETE", message_id="forged"))
    assert env.rows.file(file_id_of(NAME))["status"] == COPIED
    assert env.rows.get(f"FACTS#{file_id_of(NAME)}") is None


def test_a_notice_for_an_object_deleted_before_it_was_copied_makes_no_asset(env):
    env.google.put(NAME, b"x")
    env.google.delete(NAME)
    env.hint(hint_record(NAME, message_id="f1"))
    assert env.sqs.sent == [] and env.rows.file(file_id_of(NAME)) is None
    assert env.landing_keys() == []


# ---------------------------------------------------------------- 4.9: compare, count, copy


def test_count_then_copy(env):
    for i in range(3):
        env.google.put(f"in/o{i}.mov", b"1234567890")
    env.google.put("in/skip/", b"")  # a folder marker
    worker = env.worker()
    counted = worker.dispatch({"action": "sync", "syncId": "c1", "mode": "count"})
    assert counted["done"] is True
    stats = env.platform.reports[-1]["stats"]
    assert (stats["total_objects_scanned"], stats["total_bytes_scanned"]) == (3, 30)
    assert env.landing_keys() == [] and env.sqs.sent == []
    worker.dispatch({"action": "sync", "syncId": "c2", "mode": "copy"})
    assert len(env.drain_copies()) == 3
    assert sorted(env.landing_keys()) == ["in/o0.mov", "in/o1.mov", "in/o2.mov"]
    last = env.platform.reports[-1]
    assert last["status"] == "completed" and last["stats"]["objects_created"] == 3
    assert last["stats"]["bytes_copied"] == 30


def test_a_second_listing_copies_only_the_difference(env):
    env.google.put("a.mov", b"1")
    env.google.put("b.mov", b"2")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1"})
    env.drain_copies()
    env.google.put("b.mov", b"22")  # overwritten
    env.google.put("c.mov", b"3")  # new
    env.google.delete("a.mov")  # gone
    worker.dispatch({"action": "sync", "syncId": "s2"})
    outcomes = env.drain_copies()
    assert outcomes == ["done", "done"]
    assert env.rows.file(file_id_of("a.mov"))["status"] == REMOVED
    assert env.landing_object("b.mov") == b"22" and env.landing_object("c.mov") == b"3"
    last = env.platform.reports[-1]
    assert last["stats"]["objects_created"] == 1 and last["stats"]["objects_updated"] == 1


def test_an_overwrite_makes_a_new_version_of_the_same_asset(env):
    copy_in(env, data=b"one")
    first = env.google.resource(NAME)["generation"]
    env.google.put(NAME, b"two!")
    env.hint(hint_record(NAME, message_id="f-over"))
    env.hint(hint_record(NAME, message_id="f-over2"))  # the same version again: queued once
    assert [m["kind"] for u, m, _ in env.sqs.sent if u == COPY_Q] == ["update"]
    env.drain_copies()
    env.drain_reports()
    second = env.google.resource(NAME)["generation"]
    assert first != second
    assert env.landing_object(NAME) == b"two!"
    body = env.platform.facts[-1][1]
    assert body["versionId"] == second and body["location"]["versionId"] == second
    assert env.rows.file(file_id_of(NAME))["copied_version_id"] == second


def test_names_with_odd_characters_are_copied_under_the_same_key(env):
    name = "My Media/ünï code/clip #1 (final)?.mov"
    copy_in(env, name=name, data=b"abc")
    assert env.landing_object(name) == b"abc"
    assert env.platform.facts[-1][1]["name"] == "clip #1 (final)?.mov"


# ---------------------------------------------------------------- the copy's hard cases


def test_an_object_that_changes_during_the_copy_is_dropped_and_the_new_one_copied(env):
    env.google.put(NAME, b"original")
    env.hint(hint_record(NAME, message_id="f-change"))
    env.google.change_on_media = 1  # the first read finds the generation gone
    outcomes = env.drain_copies()
    assert "changed" in outcomes and outcomes[-1] == "done"
    assert env.landing_object(NAME) == b"changed under the copy"


def test_a_large_object_is_copied_across_several_runs_with_crc32c_checked(env):
    data = (bytes(range(256)) * ((2 * PART + 1000) // 256 + 1))[: 2 * PART + 1000]
    assert len(data) == 2 * PART + 1000
    env.google.put("big.mxf", data)
    env.hint(hint_record("big.mxf", message_id="f-big"))
    message = env._queue(COPY_Q)[0]
    copy_id = ledger_id(message["fileId"], message["versionId"], 0)
    ledger = DynamoCopyLedger(env.table, env.rows.pk)
    upload = env.s3.create_multipart_upload(Bucket=LANDING, Key="big.mxf")
    assert ledger.init(
        CopyState(
            copy_id=copy_id,
            upload_id=upload["UploadId"],
            part_size=PART,
            size=len(data),
            version_id=message["versionId"],
        )
    )

    def one_part_a_run(source, ref, **kw):
        state = ledger.get(copy_id)
        held = [n for n in range(1, 4) if n not in state.parts][1:]
        for n in held:
            assert ledger.claim(copy_id, n, "other", 1e12)
        try:
            return copy_to_s3(source, ref, **{**kw, "part_size": PART, "parallelism": 1})
        finally:
            for n in held:
                ledger.release(copy_id, n, "other")

    env.copier = one_part_a_run
    env.sqs.sent.append((COPY_Q, message, 0))
    outcomes = env.drain_copies()
    assert outcomes == ["requeued", "requeued", "done"]
    assert env.landing_object("big.mxf") == data
    assert env.rows.file(file_id_of("big.mxf"))["status"] == COPIED
    assert env.rows.file(file_id_of("big.mxf"))["copied_checksum"].startswith("crc32c:")


def test_a_checksum_mismatch_fails_the_copy_after_three_tries_and_leaves_nothing(env):
    env.google.put(NAME, b"x" * 100)
    env.google.crc_override = base64.b64encode(bytes.fromhex("00000000")).decode()
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    outcomes = env.drain_copies()
    assert outcomes[-1] == "failed" and outcomes.count("requeued") == 2
    row = env.rows.file(file_id_of(NAME))
    assert row["status"] == FAILED and row["error"]["code"] == "checksum_mismatch"
    assert env.landing_keys() == []
    failure = [f for r in env.platform.reports for f in r.get("failures") or []]
    assert failure[-1]["key"] == NAME


def test_a_multipart_checksum_mismatch_aborts_the_upload(env):
    env.google.put("big.mxf", b"y" * (2 * PART + 1))
    env.google.crc_override = base64.b64encode(bytes.fromhex("0badf00d")).decode()
    env.hint(hint_record("big.mxf", message_id="f-bad2"))
    env.drain_copies()
    assert not env.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    assert env.landing_keys() == []


def test_a_token_that_google_stopped_accepting_is_replaced_in_the_middle_of_a_run(env):
    env.google.put("a.mov", b"abc")
    env.google.put("b.mov", b"def")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    env.google.expire_token()  # revoked between the listing and the copies
    assert env.drain_copies() == ["done", "done"]
    assert env.landing_keys() == ["a.mov", "b.mov"]
    assert len(env.google.tokens) >= 2


def test_a_lost_sign_in_makes_the_copy_wait_and_is_not_the_objects_failure(env):
    env.google.put("a.mov", b"abc")
    env.hint(hint_record("a.mov", message_id="f-wait"))
    env.google.sts_status = 403
    outcomes = env.drain_copies(limit=1)
    assert outcomes == ["requeued"]
    assert env.rows.file(file_id_of("a.mov"))["status"] == "queued"
    assert [delay for url, _message, delay in env.sqs.sent if url == COPY_Q] == [300]


# ---------------------------------------------------------------- the guards, both directions


def test_a_notice_naming_another_bucket_is_dropped_and_this_buckets_is_taken(env):
    env.google.put("a.mov", b"abc")
    env.hint(hint_record("a.mov", bucket="someone-elses-bucket", message_id="g1"))
    assert env.sqs.sent == [] and env.google.calls == []
    assert (env.rows.stream() or {}).get("last_hint_at") is None
    env.hint(hint_record("a.mov", bucket=BUCKET, message_id="g2"))
    assert [m["name"] for m in env._queue(COPY_Q)] == ["a.mov"]


def test_a_notice_for_an_excluded_name_copies_nothing_and_an_included_one_does(env):
    env.raw_config = env.raw_config.replace(
        '"fullSyncSchedule"',
        '"exclude": ["tmp/", "*.part"], "include": ["media/"], "fullSyncSchedule"',
    )
    env.google.put("tmp/a.mov", b"1")
    env.google.put("media/a.part", b"2")
    env.google.put("other/a.mov", b"3")
    env.google.put("media/a.mov", b"4")
    env.hint(
        hint_record("tmp/a.mov", message_id="h1"),
        hint_record("media/a.part", message_id="h2"),
        hint_record("other/a.mov", message_id="h3"),
    )
    assert env.sqs.sent == []
    env.hint(hint_record("media/a.mov", message_id="h4"))
    assert [m["name"] for m in env._queue(COPY_Q)] == ["media/a.mov"]


def test_a_notice_of_the_wrong_kind_or_shape_is_dropped(env):
    env.google.put("a.mov", b"abc")
    wrong = hint_record("a.mov", message_id="k1")
    wrong["body"] = wrong["body"].replace("gcs.notification", "azure.notification")
    empty = hint_record("a.mov", message_id="k2")
    empty["body"] = empty["body"].replace('"name": "a.mov"', '"name": ""')
    env.hint(wrong, empty)
    assert env.sqs.sent == [] and env.google.calls == []


def test_notices_are_dropped_while_the_connector_is_paused_and_a_resume_starts_a_full_check(env):
    env.google.put("a.mov", b"abc")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1"})
    env.drain_copies()
    worker.dispatch({"action": "webhook_pause"})
    env.google.put("b.mov", b"def")
    env.google.calls.clear()
    env.hint(hint_record("b.mov", message_id="p1"))
    assert env.google.calls == []
    worker.dispatch({"action": "webhook_resume"})
    assert worker.dispatch({"action": "tick"})["scheduled"] is True
    worker.dispatch(env.lam.calls[-1])
    assert [m["name"] for m in env._queue(COPY_Q)] == ["b.mov"]


# ---------------------------------------------------------------- check_setup


def test_check_setup_rows_pass_and_warn_until_an_event_arrives(env):
    env.google.put("a.mov", b"abc")
    answer = env.worker().dispatch({"action": "check_setup"})
    rows = {c["name"]: c for c in answer["checks"]}
    assert answer["ok"] is True
    assert rows["sign_in"]["status"] == "pass" and rows["read"]["status"] == "pass"
    assert rows["events"]["status"] == "warn" and rows["events"]["code"] == "NO_EVENT_YET"
    env.hint(hint_record("a.mov", message_id="c1"))
    answer = env.worker().dispatch({"action": "check_setup"})
    assert {c["name"]: c["status"] for c in answer["checks"]}["events"] == "pass"


def test_check_setup_fails_by_name_when_google_refuses_or_the_read_is_denied(env):
    env.google.sts_status = 400
    answer = env.worker().dispatch({"action": "check_setup"})
    assert answer["ok"] is False
    assert [(c["name"], c["status"]) for c in answer["checks"]][:2] == [
        ("sign_in", "fail"),
        ("read", "fail"),
    ]
    env.google.sts_status = 200
    env.google.list_denied = True
    answer = env.worker().dispatch({"action": "check_setup"})
    names = {c["name"]: c for c in answer["checks"]}
    assert names["sign_in"]["status"] == "pass"
    assert names["read"]["status"] == "fail" and names["read"]["code"] == "READ_DENIED"
    assert answer["ok"] is False


def test_the_check_setup_answer_parses_with_the_platforms_reader(env):
    import sys

    sys.path.insert(0, str(_backend_src()))
    from connectors.domain.setup_check import parse_setup_check

    answer = env.worker().dispatch({"action": "check_setup"})
    assert parse_setup_check(answer).passed is True
    env.google.list_denied = True
    assert parse_setup_check(env.worker().dispatch({"action": "check_setup"})).passed is False


def _backend_src():
    from pathlib import Path

    return Path(__file__).resolve().parents[5] / "backend" / "src"


# ---------------------------------------------------------------- cleanup, stats


def test_stats_has_the_copies_block(env):
    copy_in(env, data=b"1234")
    env.google.put("b.mov", b"12")
    env.hint(hint_record("b.mov", message_id="s-b"))
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s0", "mode": "copy"})
    env._queue(COPY_Q)
    stats = worker.dispatch({"action": "stats"})
    copies = stats["copies"]
    assert (copies["copied"], copies["waiting"], copies["failed"]) == (1, 1, 0)
    assert copies["bytesCopied"] == 4
    assert copies["lastEventAt"] and copies["lastFullCheckAt"]


def test_cleanup_aborts_an_open_upload_removes_its_rows_and_touches_no_google_object(env):
    copy_in(env)
    env.google.put("open.mov", b"z")
    env.hint(hint_record("open.mov", message_id="cl1"))
    upload = env.s3.create_multipart_upload(Bucket=LANDING, Key="open.mov")
    env.rows.update(
        f"COPY#{file_id_of('open.mov')}-1",
        sets={"status": "running", "upload_id": upload["UploadId"]},
    )
    live_before = dict(env.google.live)
    answer = env.worker().dispatch({"action": "cleanup"})
    assert answer["done"] is True and answer["aborted"] == 1
    assert not env.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    assert list(env.rows.query("FILE#")) == [] and list(env.rows.query("COPY#")) == []
    assert env.google.live == live_before
    assert all(c["method"] == "GET" for c in env.google.calls if "storage" in c["url"])


def test_after_cleanup_a_notice_changes_nothing(env):
    copy_in(env)
    env.worker().dispatch({"action": "cleanup"})
    env.google.put("late.mov", b"x")
    env.hint(hint_record("late.mov", message_id="late"))
    assert list(env.rows.query("FILE#")) == []


@pytest.mark.parametrize("action", ["tick", "stats"])
def test_the_actions_answer_on_an_empty_connector(env, action):
    assert isinstance(env.worker().dispatch({"action": action}), dict)
