"""An object the store says cannot be copied, a version that is an opaque string, and a store
with no checksum: what the shared worker does with each (what a second store needs)."""

from __future__ import annotations

import functools
from datetime import UTC, datetime

import pytest
from copy_worker_world import CONNECTOR_ID, LANDING, PK, make_aws, make_world
from moto import mock_aws
from shared_utilities.copy_worker import hints, listing, syncjob
from shared_utilities.copy_worker.copy_run import CopyRun
from shared_utilities.copy_worker.decide import COPY_NEW, SKIPPED, decide
from shared_utilities.copy_worker.objects import consider
from shared_utilities.copy_worker.state import COPIED, REMOVED, file_id_of
from shared_utilities.copy_worker.state import SKIPPED as SKIPPED_STATUS
from shared_utilities.copy_worker.store import (
    ObjectFacts,
    decode_version,
    encode_version,
    source_object,
)
from shared_utilities.copy_worker.worker import Worker
from shared_utilities.remote_copy import copy_to_s3
from test_copy_worker_worker import FakeLambda, FakeSqs, batch, copies, parse, record

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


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
    return w


def facts(version="2", **kw) -> ObjectFacts:
    return ObjectFacts(name="a.mov", version=version, size=3, **kw)


def run_listing(world, mode, sync_id="s1"):
    ctx = world.ctx()
    syncjob.create(world.rows, sync_id, mode)
    job = listing.start_job(ctx, mode, listing.KIND_SYNC, sync_id=sync_id)
    return listing.run_job(ctx, world.platform, job, lambda: 900.0, world.continued.append)


def runner(world) -> CopyRun:
    return CopyRun(
        rows=world.rows,
        platform=world.platform,
        settings=world.settings,
        store=world.store,
        s3=world.s3,
        bucket=LANDING,
        send=lambda m, d: world.copies.append((m, d)),
        connector_id=CONNECTOR_ID,
        source_system="x",
        remaining=lambda: 1800.0,
        now=world.clock,
        copier=functools.partial(copy_to_s3, part_size=5 * 1024 * 1024, parallelism=2),
    )


# ----------------------------------------------------------------- the decision


class TestDecide:
    def test_an_object_with_a_reason_is_skipped_whatever_the_row(self):
        for row in (None, {"status": "failed", "failed_version_id": "2"}, {"status": "queued"}):
            d = decide(
                row,
                facts(skip_reason="page_blob_unsupported"),
                name="a.mov",
                name_filter=None,
                now=NOW,
            )
            assert (d.action, d.reason) == (SKIPPED, "page_blob_unsupported")

    def test_a_version_already_copied_is_left_as_it_is(self):
        row = {"status": "copied", "copied_version_id": "2"}
        d = decide(row, facts(skip_reason="archived"), name="a.mov", name_filter=None, now=NOW)
        assert d.action != SKIPPED

    def test_a_new_version_with_a_reason_is_skipped_even_when_an_older_one_was_copied(self):
        row = {"status": "copied", "copied_version_id": "1"}
        d = decide(row, facts("2", skip_reason="archived"), name="a.mov", name_filter=None, now=NOW)
        assert d.action == SKIPPED

    def test_the_same_object_without_a_reason_is_copied(self):
        assert decide(None, facts(), name="a.mov", name_filter=None, now=NOW).action == COPY_NEW

    def test_an_excluded_name_is_ignored_not_skipped(self):
        d = decide(
            None,
            facts(skip_reason="archived"),
            name="a.mov",
            name_filter={"include": [], "exclude": ["a."]},
            now=NOW,
        )
        assert d.action == "ignored"

    @pytest.mark.parametrize("reason", ["", "Page Blob", "x" * 70, "1abc", "a-b"])
    def test_a_reason_must_be_a_short_lower_case_code(self, reason):
        with pytest.raises(ValueError, match="skip_reason"):
            facts(skip_reason=reason)


# --------------------------------------------------------- recorded, not retried


def test_a_hint_for_a_skipped_object_records_it_and_queues_nothing(world, worker):
    world.store.put("a.mov")
    world.store.skips["a.mov"] = "archive_tier"
    assert worker.handle_hints(batch(record("a.mov"))) == {"batchItemFailures": []}
    assert copies(worker) == []
    row = world.rows.file(file_id_of("a.mov"))
    assert row["status"] == SKIPPED_STATUS and row["skip_reason"] == "archive_tier"
    assert row["skipped_version_id"] == row["version_id"]
    assert "copied_version_id" not in row


def test_a_skipped_object_is_not_written_again_until_its_version_changes(world, worker):
    world.store.put("a.mov")
    world.store.skips["a.mov"] = "archive_tier"
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    before = world.rows.file(file_id_of("a.mov"))
    world.clock.advance(hours=1)
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    assert world.rows.file(file_id_of("a.mov")) == before  # not even a timestamp moved
    assert world.copies == []


def test_when_the_object_changes_and_can_be_copied_it_is_copied(world):
    world.store.put("a.mov")
    world.store.skips["a.mov"] = "archive_tier"
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    world.store.put("a.mov", b"new")  # a new version
    del world.store.skips["a.mov"]
    d = consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    assert d.action == COPY_NEW and len(world.copies) == 1


def test_a_skipped_object_that_is_deleted_is_marked_removed(world):
    world.store.put("a.mov")
    world.store.skips["a.mov"] = "archive_tier"
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    world.store.delete("a.mov")
    consider(world.ctx(), "a.mov", None)
    assert world.rows.file(file_id_of("a.mov"))["status"] == REMOVED


def test_a_copy_message_for_an_object_now_skipped_copies_nothing(world):
    world.store.put("a.mov", b"abc")
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    message = world.copies.pop()[0]
    world.store.skips["a.mov"] = "archive_tier"
    assert runner(world).run(message) == "changed"
    assert world.rows.file(file_id_of("a.mov"))["status"] == SKIPPED_STATUS
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)


# ------------------------------------------------------------------- the listing


def test_a_copy_listing_counts_a_skipped_object_as_skipped_and_the_rest_as_scanned(world):
    world.store.put("a.mov", b"123")
    world.store.put("b.mov", b"45")
    world.store.skips["b.mov"] = "append_blob_unsupported"
    run_listing(world, "copy")
    stats = world.platform.reports[-1]["stats"]
    assert stats["objects_skipped"] == 1
    assert [m["name"] for m, _ in world.copies] == ["a.mov"]
    # the skipped row was stamped by the listing, so the sweep did not ask about it again
    assert world.store.describes == []


def test_a_second_listing_does_not_retry_a_skipped_object(world):
    world.store.put("b.mov", b"45")
    world.store.skips["b.mov"] = "append_blob_unsupported"
    run_listing(world, "copy")
    run_listing(world, "copy", sync_id="s2")
    assert world.copies == []
    assert world.platform.reports[-1]["stats"]["objects_skipped"] == 1


def test_a_count_does_not_count_a_skipped_object_in_objects_or_bytes(world):
    world.store.put("a.mov", b"123")
    world.store.put("b.mov", b"45")
    world.store.skips["b.mov"] = "archive_tier"
    run_listing(world, "count")
    stats = world.platform.reports[-1]["stats"]
    assert (stats["total_objects_scanned"], stats["total_bytes_scanned"]) == (1, 3)
    assert stats["objects_skipped"] == 1
    assert list(world.rows.query("FILE#")) == []  # a count writes no object row


# ------------------------------------------------------------------------ stats


def test_stats_shows_skipped_objects_and_their_reasons(world, worker):
    for name, reason in (("a", "archive_tier"), ("b", "archive_tier"), ("c", "page_blob")):
        world.store.put(name)
        world.store.skips[name] = reason
        consider(world.ctx(), name, world.store.describe(name))
    world.store.put("d")
    world.rows.update_file(file_id_of("d"), {"status": COPIED, "name": "d", "size": 1})
    out = worker.dispatch({"action": "stats"})
    assert out["files"]["skipped"] == 3
    assert out["files"]["skipReasons"] == {"archive_tier": 2, "page_blob": 1}
    assert out["files"]["tracked"] == 4
    # a skipped object is not a failure and not waiting
    assert out["copies"]["failed"] == 0 and out["copies"]["waiting"] == 0


# ------------------------------------------------------------- opaque versions


class TestVersions:
    @pytest.mark.parametrize(
        "raw", ["1734561234567890", "2026-12-19T01:02:03.1234567Z", "0x8DC1A2B"]
    )
    def test_a_version_that_fits_is_kept_as_it_is(self, raw):
        assert encode_version(raw) == raw and decode_version(raw) == raw

    @pytest.mark.parametrize("raw", ['"0x8DC1A2B"', "W/abc", "with space", "x-looks-encoded", "é"])
    def test_any_other_string_round_trips_through_hex(self, raw):
        encoded = encode_version(raw)
        assert encoded.startswith("x-") and decode_version(encoded) == raw
        assert facts(encoded).version == encoded  # it is a version the core takes

    def test_an_empty_or_far_too_long_string_is_refused(self):
        with pytest.raises(ValueError):
            encode_version("")
        with pytest.raises(ValueError):
            encode_version("é" * 100)

    @pytest.mark.parametrize("bad", ["", '"0x8"', "a b", "x" * 257, "é"])
    def test_the_core_refuses_a_version_that_cannot_travel_in_a_tag(self, bad):
        with pytest.raises(ValueError, match="version"):
            facts(bad)

    def test_a_string_version_pins_the_engine_to_that_version(self):
        assert source_object(facts("0x8DC1A2B")).version_id == "0x8DC1A2B"


# ----------------------------------------------------------- no checksum at all


def test_a_copy_with_no_checksum_is_checked_by_size_and_read_pinned_to_the_version(world):
    world.store.no_checksum = True
    world.store.put("a.mov", b"hello world")
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    message = world.copies.pop()[0]
    assert runner(world).run(message) == "done"
    body = world.s3.get_object(Bucket=LANDING, Key="a.mov")["Body"].read()
    assert body == b"hello world"
    tags = {
        t["Key"]: t["Value"]
        for t in world.s3.get_object_tagging(Bucket=LANDING, Key="a.mov")["TagSet"]
    }
    assert "medialake-copy-checksum" not in tags
    assert tags["medialake-copy-version-id"] == message["versionId"]
    assert world.rows.file(file_id_of("a.mov"))["copied_checksum"] == ""


def test_a_copy_with_no_checksum_is_dropped_when_the_version_changes_under_it(world):
    world.store.no_checksum = True
    world.store.put("a.mov", b"hello world")
    consider(world.ctx(), "a.mov", world.store.describe("a.mov"))
    message = world.copies.pop()[0]
    world.store.change_on_read = 1  # the store no longer has that version at the first read
    assert runner(world).run(message) == "changed"
    assert "Contents" not in world.s3.list_objects_v2(Bucket=LANDING)
