"""The connector end to end against the in-memory Azure: the event table (design 7.4, E3), the
compare table (4.9), count then copy, versions, deletes, a changed blob, a large blob, the
checksum paths (with and without ``Content-MD5``), the blobs that are skipped, check_setup,
cleanup, stats, token refresh and the guards, each in both directions."""

from __future__ import annotations

import itertools

import pytest
from azure_store import version_of
from shared_utilities.copy_worker.copy_run import ledger_id
from shared_utilities.copy_worker.errors import WorkerError
from shared_utilities.copy_worker.state import COPIED, FAILED, REMOVED, SKIPPED, file_id_of
from shared_utilities.remote_copy import DynamoCopyLedger, copy_to_s3
from shared_utilities.remote_copy.ledger import CopyState
from shared_utilities.source_copy_tags import parse_source_copy_tags

from tests.conftest import COPY_Q, PART
from tests.world import (
    ACCOUNT,
    CONNECTOR_ID,
    CONTAINER,
    LANDING,
    blob_url,
    hint_record,
)

NAME = "raw/2026/clip.mxf"
_ids = itertools.count(1)


def event_id() -> str:
    return f"evt-{next(_ids)}"


def created(name=NAME, **kw):
    return hint_record(name, event_id=event_id(), **kw)


def deleted(name=NAME, **kw):
    return hint_record(name, event_type="Microsoft.Storage.BlobDeleted", event_id=event_id(), **kw)


def version(env, name=NAME):
    return version_of_blob(env.azure.live[name])


def version_of_blob(blob):
    from azure_api import BlobFacts

    return version_of(
        BlobFacts(name="x", etag=blob.etag, size=0, version_id=blob.version_id),
    )


def copy_in(env, name=NAME, data=b"hello", **kw):
    """Put a blob in Azure, tell the worker, run the copy and the report."""
    env.azure.put(name, data, **kw)
    env.hint(created(name))
    assert env.drain_copies()
    env.platform.assets[name] = f"asset-{len(env.platform.assets) + 1}"
    env.drain_reports()


# ---------------------------------------------------------------- 7.4: the event table


def test_created_reads_the_blob_copies_it_and_reports_name_path_time_and_original(env):
    copy_in(env, data=b"hello world")
    assert env.landing_object(NAME) == b"hello world"  # the key is the blob's name
    row = env.rows.file(file_id_of(NAME))
    assert row["status"] == COPIED
    asset, body = env.platform.facts[-1]
    assert asset == env.platform.assets[NAME]
    assert body == {
        "fileId": file_id_of(NAME),
        "name": "clip.mxf",
        "path": "/raw/2026",
        "followName": True,
        "versionId": version(env),
        "sourceModifiedAt": "2026-12-19T01:02:03.000Z",
        "location": {"key": NAME, "versionId": version(env), "state": "available"},
    }


def test_the_copy_carries_the_tags_of_the_contract_with_an_md5(env):
    copy_in(env, data=b"123456789")
    tags = env.s3.get_object_tagging(Bucket=LANDING, Key=NAME)["TagSet"]
    parsed = parse_source_copy_tags({t["Key"]: t["Value"] for t in tags})
    assert parsed.source_system == "azure-blob" and parsed.connector_id == CONNECTOR_ID
    assert parsed.file_id == file_id_of(NAME)
    assert parsed.version_id == version(env)
    assert parsed.checksum.algorithm == "md5"
    assert parsed.checksum.value == "25f9e794323b453885f5181f1b624d0b"  # md5("123456789")


def test_a_version_id_is_the_version_when_the_account_keeps_versions(venv):
    copy_in(venv, data=b"hello")
    blob = venv.azure.live[NAME]
    assert version(venv) == blob.version_id and not version(venv).startswith("e-")
    assert venv.rows.file(file_id_of(NAME))["copied_version_id"] == blob.version_id


def test_the_etag_is_the_version_when_the_account_keeps_none(env):
    copy_in(env, data=b"hello")
    blob = env.azure.live[NAME]
    assert env.rows.file(file_id_of(NAME))["copied_version_id"] == f"e-{blob.etag}"


def test_deleted_for_a_gone_blob_is_reported_removed_and_keeps_the_asset(env):
    copy_in(env)
    env.azure.delete(NAME)
    env.hint(deleted())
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
    env.azure.delete(NAME)
    env.hint(deleted())
    env.drain_reports()
    assert env.platform.facts[-1][1]["onRemoved"] == "trash"


def test_a_deleted_notice_that_lies_removes_nothing_azure_still_has(env):
    copy_in(env)
    env.hint(deleted())
    assert env.rows.file(file_id_of(NAME))["status"] == COPIED
    assert env.rows.get(f"FACTS#{file_id_of(NAME)}") is None


def test_a_created_notice_for_a_blob_deleted_before_it_was_copied_makes_no_asset(env):
    env.azure.put(NAME, b"x")
    env.azure.delete(NAME)
    env.hint(created())
    assert env.sqs.sent == [] and env.rows.file(file_id_of(NAME)) is None
    assert env.landing_keys() == []


def test_a_rename_event_is_ignored_in_this_version(env):
    copy_in(env)
    env.azure.calls.clear()
    env.hint(hint_record(NAME, event_type="Microsoft.Storage.BlobRenamed", event_id=event_id()))
    assert env.azure.calls == [] and env.sqs.sent == []
    assert env.rows.stream()["last_hint_at"]  # it counts as an arrival, nothing more


# ---------------------------------------------------------------- 4.9: compare, count, copy


def test_count_then_copy(env):
    for i in range(3):
        env.azure.put(f"in/o{i}.mov", b"1234567890")
    env.azure.put("in/skip/", b"")  # a folder marker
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


def test_a_listing_of_several_pages_follows_the_marker(env):
    for i in range(7):
        env.azure.put(f"p/{i}.mov", b"x")
    env.azure.max_page = 3
    env.worker().dispatch({"action": "sync", "syncId": "pg", "mode": "count"})
    pages = [c for c in env.azure.calls if c.get("params", {}).get("comp") == "list"]
    assert [p["params"].get("marker") for p in pages] == [None, "3", "6"]
    assert all(p["params"]["maxresults"] == 1000 for p in pages)
    assert env.platform.reports[-1]["stats"]["total_objects_scanned"] == 7


@pytest.mark.parametrize("fixture", ["env", "venv"])
def test_a_second_listing_copies_only_the_difference(fixture, request):
    env = request.getfixturevalue(fixture)
    env.azure.put("a.mov", b"1")
    env.azure.put("b.mov", b"2")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1"})
    env.drain_copies()
    env.azure.put("b.mov", b"22")  # overwritten
    env.azure.put("c.mov", b"3")  # new
    env.azure.delete("a.mov")  # gone
    worker.dispatch({"action": "sync", "syncId": "s2"})
    outcomes = env.drain_copies()
    assert outcomes == ["done", "done"]
    assert env.rows.file(file_id_of("a.mov"))["status"] == REMOVED
    assert env.landing_object("b.mov") == b"22" and env.landing_object("c.mov") == b"3"
    last = env.platform.reports[-1]
    assert last["stats"]["objects_created"] == 1 and last["stats"]["objects_updated"] == 1


@pytest.mark.parametrize("fixture", ["env", "venv"])
def test_a_listing_and_a_properties_call_give_the_same_version(fixture, request):
    """The compare table needs the listing's version to equal the properties call's, or every
    full check would copy every blob again."""
    e = request.getfixturevalue(fixture)
    e.azure.put("a.mov", b"1")
    listed, _ = e.store().list_page(None)
    described = e.store().describe("a.mov")
    assert listed[0].version == described.version
    assert listed[0].checksum == described.checksum and listed[0].size == described.size


@pytest.mark.parametrize("fixture", ["env", "venv"])
def test_an_overwrite_makes_a_new_version_of_the_same_asset(fixture, request):
    env = request.getfixturevalue(fixture)
    copy_in(env, data=b"one")
    first = version(env)
    env.azure.put(NAME, b"two!")
    env.hint(created())
    env.hint(created())  # the same version again: queued once
    assert [m["kind"] for u, m, _ in env.sqs.sent if u == COPY_Q] == ["update"]
    env.drain_copies()
    env.drain_reports()
    second = version(env)
    assert first != second
    assert env.landing_object(NAME) == b"two!"
    body = env.platform.facts[-1][1]
    assert body["versionId"] == second and body["location"]["versionId"] == second
    assert env.rows.file(file_id_of(NAME))["copied_version_id"] == second


@pytest.mark.parametrize("fixture", ["env", "venv"])
def test_a_change_that_leaves_the_bytes_alone_is_not_copied_again(fixture, request):
    """E48, seen on two real accounts: a metadata change gives the blob a new ETag (and a new
    version where the account keeps versions) with the same ``Content-MD5`` and size."""
    env = request.getfixturevalue(fixture)
    copy_in(env, data=b"one")
    first = version(env)
    env.azure.put(NAME, b"one")  # Set Blob Metadata: a new ETag or version, the same bytes
    env.hint(created())
    second = version(env)
    assert first != second
    assert [m for u, m, _ in env.sqs.sent if u == COPY_Q] == []  # nothing is copied
    env.drain_reports()
    row = env.rows.file(file_id_of(NAME))
    assert row["status"] == COPIED and row["copied_version_id"] == second
    body = env.platform.facts[-1][1]
    assert body["versionId"] == second and body["location"]["versionId"] == second
    assert env.landing_object(NAME) == b"one"


def test_a_blob_without_an_md5_is_copied_again_when_its_version_changes(env):
    copy_in(env, data=b"one", md5=False)
    env.azure.put(NAME, b"one", md5=False)
    env.hint(created())
    assert [m["kind"] for u, m, _ in env.sqs.sent if u == COPY_Q] == ["update"]


def test_names_with_odd_characters_are_copied_under_the_same_key(env):
    name = "My Media/ünï code/clip #1 (final)?%20+x.mov"
    copy_in(env, name=name, data=b"abc")
    assert env.landing_object(name) == b"abc"
    assert env.platform.facts[-1][1]["name"] == "clip #1 (final)?%20+x.mov"
    # every Azure call named the blob with each path segment percent-encoded
    heads = [c for c in env.azure.calls if c["method"] == "HEAD"]
    assert heads[0]["url"].endswith(
        "/My%20Media/%C3%BCn%C3%AF%20code/clip%20%231%20%28final%29%3F%2520%2Bx.mov"
    )


# ---------------------------------------------------------------- the copy's hard cases


def test_a_blob_that_changes_during_the_copy_is_dropped_and_the_new_one_copied(env):
    env.azure.put(NAME, b"original")
    env.hint(created())
    env.azure.change_on_read = 1  # the first read finds the ETag no longer matches (412)
    outcomes = env.drain_copies()
    assert "changed" in outcomes and outcomes[-1] == "done"
    assert env.landing_object(NAME) == b"changed under the copy"
    first = env.azure.read_requests[0]
    assert first["headers"]["If-Match"].startswith('"0x8DC') and "versionid" not in first["params"]


def test_with_versions_a_read_is_pinned_to_the_version_id_and_an_overwrite_cannot_break_it(venv):
    venv.azure.put(NAME, b"original")
    old = version(venv)
    venv.hint(created())
    venv.azure.change_on_read = 1  # overwritten at the first read: the old version still reads
    assert venv.drain_copies() == ["done"]
    assert venv.landing_object(NAME) == b"original"
    request = venv.azure.read_requests[0]
    assert request["params"] == {"versionid": old} and "If-Match" not in request["headers"]
    venv.hint(created())  # the notice of the overwrite
    venv.drain_copies()
    assert venv.landing_object(NAME) == b"changed under the copy"


def test_a_blob_with_content_md5_is_checked_against_it(env):
    copy_in(env, data=b"hello world")
    assert env.rows.file(file_id_of(NAME))["copied_checksum"] == (
        "md5:5eb63bbbe01eeed093cb22bb8f5acdc3"
    )


def test_a_wrong_md5_fails_the_copy_after_three_tries_and_leaves_nothing(env):
    import base64

    env.azure.put(NAME, b"x" * 100)
    env.azure.md5_override = base64.b64encode(b"\x00" * 16).decode()
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    outcomes = env.drain_copies()
    assert outcomes[-1] == "failed" and outcomes.count("requeued") == 2
    row = env.rows.file(file_id_of(NAME))
    assert row["status"] == FAILED and row["error"]["code"] == "checksum_mismatch"
    assert env.landing_keys() == []
    failure = [f for r in env.platform.reports for f in r.get("failures") or []]
    assert failure[-1]["key"] == NAME


def test_a_blob_without_content_md5_is_checked_by_size_with_no_checksum_tag(env):
    copy_in(env, data=b"hello world", md5=False)
    assert env.landing_object(NAME) == b"hello world"
    tags = {
        t["Key"]: t["Value"] for t in env.s3.get_object_tagging(Bucket=LANDING, Key=NAME)["TagSet"]
    }
    assert "medialake-copy-checksum" not in tags
    assert tags["medialake-copy-version-id"] == version(env)
    assert env.rows.file(file_id_of(NAME))["copied_checksum"] == ""


def test_a_blob_without_content_md5_still_changes_nothing_when_it_changes_under_the_copy(env):
    env.azure.put(NAME, b"original", md5=False)
    env.hint(created())
    env.azure.change_on_read = 1
    outcomes = env.drain_copies()
    assert "changed" in outcomes and outcomes[-1] == "done"
    assert env.landing_object(NAME) == b"changed under the copy"


@pytest.mark.parametrize("md5", [True, False])
def test_a_large_blob_is_copied_across_several_runs(env, md5):
    data = (bytes(range(256)) * ((2 * PART + 1000) // 256 + 1))[: 2 * PART + 1000]
    env.azure.put("big.mxf", data, md5=md5)
    env.hint(created("big.mxf"))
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
    row = env.rows.file(file_id_of("big.mxf"))
    assert row["status"] == COPIED
    assert row["copied_checksum"].startswith("md5:") if md5 else row["copied_checksum"] == ""
    # every read of every run was pinned to the one ETag
    assert {r["headers"]["If-Match"] for r in env.azure.read_requests} == {
        f'"{env.azure.live["big.mxf"].etag}"'
    }


# ---------------------------------------------------------------- blobs that cannot be copied

SKIPPED_KINDS = [
    ("page.vhd", {"blob_type": "PageBlob"}, "page_blob_unsupported"),
    ("append.log", {"blob_type": "AppendBlob"}, "append_blob_unsupported"),
    ("cold/clip.mxf", {"tier": "Archive"}, "archive_tier"),
    ("é" * 600, {}, "name_too_long"),  # 1,200 bytes of UTF-8
    ("dir", {"is_dir": True}, "directory_marker"),
]


@pytest.mark.parametrize(("name", "kw", "reason"), SKIPPED_KINDS)
def test_a_blob_that_cannot_be_copied_is_recorded_skipped_with_its_reason(env, name, kw, reason):
    env.azure.put(name, b"abc", **kw)
    env.hint(created(name))
    assert env.sqs.sent == [] and env.landing_keys() == []
    row = env.rows.file(file_id_of(name))
    assert row["status"] == SKIPPED and row["skip_reason"] == reason


@pytest.mark.parametrize(("name", "kw", "reason"), SKIPPED_KINDS)
def test_a_listing_counts_each_skipped_kind_and_a_second_listing_does_not_retry_it(
    env, name, kw, reason
):
    env.azure.put(name, b"abc", **kw)
    env.azure.put("ok.mov", b"12")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    assert env.platform.reports[-1]["stats"]["objects_skipped"] == 1
    assert [m["name"] for m in env._queue(COPY_Q)] == ["ok.mov"]
    worker.dispatch({"action": "sync", "syncId": "s2", "mode": "copy"})
    assert env._queue(COPY_Q) == []  # ok.mov is already queued; the skipped one is not retried
    assert env.rows.file(file_id_of(name))["skip_reason"] == reason
    stats = worker.dispatch({"action": "stats"})
    assert stats["files"]["skipped"] == 1 and stats["files"]["skipReasons"] == {reason: 1}


def test_a_count_leaves_skipped_blobs_out_of_the_objects_and_bytes(env):
    env.azure.put("page.vhd", b"abcdef", blob_type="PageBlob")
    env.azure.put("ok.mov", b"12")
    env.worker().dispatch({"action": "sync", "syncId": "c", "mode": "count"})
    stats = env.platform.reports[-1]["stats"]
    assert (stats["total_objects_scanned"], stats["total_bytes_scanned"]) == (1, 2)
    assert stats["objects_skipped"] == 1


def test_an_archived_blob_is_copied_once_it_is_rehydrated(env):
    env.azure.put(NAME, b"abc", tier="Archive")
    env.hint(created())
    assert env.rows.file(file_id_of(NAME))["status"] == SKIPPED
    env.azure.live[NAME].tier = "Hot"  # rehydrated: same bytes, same ETag
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    assert env.drain_copies() == ["done"]
    assert env.landing_object(NAME) == b"abc"


def test_a_page_blob_is_never_read_for_its_bytes(env):
    env.azure.put("page.vhd", b"abc", blob_type="PageBlob")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    env.hint(created("page.vhd"))
    assert env.azure.reads == 0


# ---------------------------------------------------------------- the sign-in


def test_a_token_that_azure_stopped_accepting_is_replaced_in_the_middle_of_a_run(env):
    env.azure.put("a.mov", b"abc")
    env.azure.put("b.mov", b"def")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    env.azure.expire_token()  # revoked between the listing and the copies
    assert env.drain_copies() == ["done", "done"]
    assert env.landing_keys() == ["a.mov", "b.mov"]
    assert len(env.azure.tokens) >= 2


def test_the_token_is_reused_until_five_minutes_before_it_ends(env):
    env.azure.put("a.mov", b"abc")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "count"})
    env.worker().dispatch({"action": "sync", "syncId": "s2", "mode": "count"})
    assert len(env.azure.tokens) == 1 and env.sts.count == 1
    env.now += env.azure.token_lifetime - 299  # inside the last five minutes
    env.worker().dispatch({"action": "sync", "syncId": "s3", "mode": "count"})
    assert len(env.azure.tokens) == 2 and env.sts.count == 2


def test_a_lost_sign_in_makes_the_copy_wait_and_is_not_the_blobs_failure(env):
    env.azure.put("a.mov", b"abc")
    env.hint(created("a.mov"))
    env.azure.expire_token()
    env.azure.entra_status = 401
    outcomes = env.drain_copies(limit=1)
    assert outcomes == ["requeued"]
    assert env.rows.file(file_id_of("a.mov"))["status"] == "queued"
    assert [delay for url, _message, delay in env.sqs.sent if url == COPY_Q] == [300]


# ---------------------------------------------------------------- the guards, both directions


def test_a_notice_naming_another_container_is_dropped_and_this_containers_is_taken(env):
    env.azure.put("a.mov", b"abc")
    env.hint(created("a.mov", container="someone-elses-container"))
    assert env.sqs.sent == [] and env.azure.calls == []
    assert (env.rows.stream() or {}).get("last_hint_at") is None
    env.hint(created("a.mov", container=CONTAINER))
    assert [m["name"] for m in env._queue(COPY_Q)] == ["a.mov"]


def test_a_notice_naming_another_storage_account_is_dropped_and_this_accounts_is_taken(env):
    env.azure.put("a.mov", b"abc")
    env.hint(created("a.mov", account="otheraccount"))
    assert env.sqs.sent == [] and env.azure.calls == []
    env.hint(created("a.mov", account=ACCOUNT))
    assert [m["name"] for m in env._queue(COPY_Q)] == ["a.mov"]


def test_a_notice_for_an_excluded_name_copies_nothing_and_an_included_one_does(env):
    env.raw_config = env.raw_config.replace(
        '"fullSyncSchedule"',
        '"exclude": ["tmp/", "*.part"], "include": ["media/"], "fullSyncSchedule"',
    )
    for name, data in (
        ("tmp/a.mov", b"1"),
        ("media/a.part", b"2"),
        ("other/a.mov", b"3"),
        ("media/a.mov", b"4"),
    ):
        env.azure.put(name, data)
    env.hint(created("tmp/a.mov"), created("media/a.part"), created("other/a.mov"))
    assert env.sqs.sent == []
    env.hint(created("media/a.mov"))
    assert [m["name"] for m in env._queue(COPY_Q)] == ["media/a.mov"]


def test_a_notice_of_the_wrong_kind_or_shape_is_dropped(env):
    env.azure.put("a.mov", b"abc")
    wrong = created("a.mov")
    wrong["body"] = wrong["body"].replace("azure.notification", "gcs.notification")
    empty = created("a.mov")
    empty["body"] = empty["body"].replace(blob_url("a.mov"), "https://example.test/x")
    env.hint(wrong, empty)
    assert env.sqs.sent == [] and env.azure.calls == []


def test_a_repeated_event_id_looks_once(env):
    env.azure.put("a.mov", b"abc")
    record = created("a.mov")
    env.hint(record)
    env.azure.calls.clear()
    env.hint(record)
    assert env.azure.calls == []


def test_notices_are_dropped_while_the_connector_is_paused_and_a_resume_starts_a_full_check(env):
    env.azure.put("a.mov", b"abc")
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s1"})
    env.drain_copies()
    worker.dispatch({"action": "webhook_pause"})
    env.azure.put("b.mov", b"def")
    env.azure.calls.clear()
    env.hint(created("b.mov"))
    assert env.azure.calls == []
    worker.dispatch({"action": "webhook_resume"})
    assert worker.dispatch({"action": "tick"})["scheduled"] is True
    worker.dispatch(env.lam.calls[-1])
    assert [m["name"] for m in env._queue(COPY_Q)] == ["b.mov"]


def test_a_listing_page_that_is_not_well_formed_changes_nothing(env):
    env.azure.put("a.mov", b"abc")
    env.azure.raw_listing = b"<EnumerationResults><Blobs><Blob><Name>a.mov</Name>"  # cut short
    with pytest.raises(WorkerError) as caught:
        env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    assert caught.value.code == "STORE_ERROR"
    assert list(env.rows.query("FILE#")) == [] and env.sqs.sent == []


def test_a_listing_page_with_a_doctype_changes_nothing(env):
    env.azure.put("a.mov", b"abc")
    env.azure.raw_listing = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        b"<EnumerationResults><Blobs></Blobs></EnumerationResults>"
    )
    with pytest.raises(WorkerError) as caught:
        env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    assert caught.value.code == "STORE_ERROR"
    assert list(env.rows.query("FILE#")) == [] and env.sqs.sent == []


# ---------------------------------------------------------------- check_setup


def rows_of(answer):
    return {c["name"]: c for c in answer["checks"]}


def test_check_setup_rows_pass_and_warn_until_an_event_arrives(env):
    env.azure.put("a.mov", b"abc")
    answer = env.worker().dispatch({"action": "check_setup"})
    rows = rows_of(answer)
    assert answer["ok"] is True
    assert rows["sign_in"]["status"] == "pass" and rows["read"]["status"] == "pass"
    assert rows["events"]["status"] == "warn" and rows["events"]["code"] == "NO_EVENT_YET"
    env.hint(created("a.mov"))
    assert rows_of(env.worker().dispatch({"action": "check_setup"}))["events"]["status"] == "pass"


def test_check_setup_before_the_client_id_is_typed_back_fails_sign_in_by_name(env):
    env.raw_config = env.raw_config.replace(
        '"clientId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", ', ""
    )
    answer = env.worker().dispatch({"action": "check_setup"})
    rows = rows_of(answer)
    assert answer["ok"] is False
    assert rows["sign_in"]["status"] == "fail" and rows["sign_in"]["code"] == "CLIENT_ID_MISSING"
    assert rows["read"]["status"] == "fail"  # not tried
    assert env.sts.calls == [] and env.azure.calls == []  # nothing was asked of anyone


def test_check_setup_names_what_entra_refused(env):
    env.azure.entra_status = 400
    answer = env.worker().dispatch({"action": "check_setup"})
    row = rows_of(answer)["sign_in"]
    assert answer["ok"] is False
    assert row["status"] == "fail" and row["code"] == "SIGN_IN_REFUSED"
    assert "AADSTS70021" in row["message"]


def test_check_setup_names_a_runtime_that_cannot_ask_aws_for_a_token(env):
    from tests.world import OldSts

    env.sts = OldSts()
    row = rows_of(env.worker().dispatch({"action": "check_setup"}))["sign_in"]
    assert row["status"] == "fail" and row["code"] == "WEB_IDENTITY_UNSUPPORTED"


def test_check_setup_names_an_account_that_has_not_turned_federation_on(env):
    from botocore.exceptions import ClientError

    env.sts.error = ClientError(
        {
            "Error": {"Code": "OutboundWebIdentityFederationDisabled", "Message": "x"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "GetWebIdentityToken",
    )
    row = rows_of(env.worker().dispatch({"action": "check_setup"}))["sign_in"]
    assert row["code"] == "WEB_IDENTITY_DISABLED"


def test_check_setup_names_a_read_that_is_denied_or_a_container_that_is_not_there(env):
    env.azure.list_denied = True
    answer = env.worker().dispatch({"action": "check_setup"})
    rows = rows_of(answer)
    assert rows["sign_in"]["status"] == "pass"
    assert rows["read"]["status"] == "fail" and rows["read"]["code"] == "READ_DENIED"
    assert "Storage Blob Data Reader" in rows["read"]["message"]
    assert answer["ok"] is False
    env.azure.list_denied = False
    env.azure.container = "another-container"
    assert rows_of(env.worker().dispatch({"action": "check_setup"}))["read"]["code"] == (
        "CONTAINER_NOT_FOUND"
    )


def test_the_check_setup_answer_parses_with_the_platforms_reader(env):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "backend" / "src"))
    from connectors.domain.setup_check import parse_setup_check

    assert parse_setup_check(env.worker().dispatch({"action": "check_setup"})).passed is True
    env.azure.list_denied = True
    assert parse_setup_check(env.worker().dispatch({"action": "check_setup"})).passed is False


# ---------------------------------------------------------------- cleanup, stats


def test_stats_has_the_copies_block(env):
    copy_in(env, data=b"1234")
    env.azure.put("b.mov", b"12")
    env.hint(created("b.mov"))
    worker = env.worker()
    worker.dispatch({"action": "sync", "syncId": "s0", "mode": "copy"})
    env._queue(COPY_Q)
    stats = worker.dispatch({"action": "stats"})
    copies = stats["copies"]
    assert (copies["copied"], copies["waiting"], copies["failed"]) == (1, 1, 0)
    assert copies["bytesCopied"] == 4
    assert copies["lastEventAt"] and copies["lastFullCheckAt"]


def test_cleanup_aborts_an_open_upload_removes_its_rows_and_writes_nothing_to_azure(env):
    copy_in(env)
    env.azure.put("open.mov", b"z")
    env.hint(created("open.mov"))
    upload = env.s3.create_multipart_upload(Bucket=LANDING, Key="open.mov")
    env.rows.update(
        f"COPY#{file_id_of('open.mov')}-1",
        sets={"status": "running", "upload_id": upload["UploadId"]},
    )
    live_before = dict(env.azure.live)
    answer = env.worker().dispatch({"action": "cleanup"})
    assert answer["done"] is True and answer["aborted"] == 1
    assert not env.s3.list_multipart_uploads(Bucket=LANDING).get("Uploads")
    assert list(env.rows.query("FILE#")) == [] and list(env.rows.query("COPY#")) == []
    assert env.azure.live == live_before
    # Azure was only ever read: the sign-in's POST goes to Entra, every Blob call is GET or HEAD
    assert all(
        c["method"] in ("GET", "HEAD")
        for c in env.azure.calls
        if "blob.core.windows.net" in c["url"]
    )


def test_after_cleanup_a_notice_changes_nothing(env):
    copy_in(env)
    env.worker().dispatch({"action": "cleanup"})
    env.azure.put("late.mov", b"x")
    env.hint(created("late.mov"))
    assert list(env.rows.query("FILE#")) == []


@pytest.mark.parametrize("action", ["tick", "stats"])
def test_the_actions_answer_on_an_empty_connector(env, action):
    assert isinstance(env.worker().dispatch({"action": action}), dict)


def test_nothing_signed_or_secret_is_in_what_the_worker_logged(env, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    copy_in(env, data=b"hello")
    env.azure.entra_status = 400
    env.worker().dispatch({"action": "check_setup"})
    logged = caplog.text
    for secret in [*env.azure.tokens, *env.azure.valid_assertions]:
        assert secret not in logged
    assert "aws.web.identity" not in logged and "eyJ" not in logged


def test_the_landing_key_of_a_copy_is_the_blob_name_and_the_ids_are_the_connectors(env):
    copy_in(env)
    assert env.landing_keys() == [NAME]
    assert CONNECTOR_ID in {
        t["Value"] for t in env.s3.get_object_tagging(Bucket=LANDING, Key=NAME)["TagSet"]
    }
