"""Download jobs survive transient failures and duplicate deliveries (review fixes).

Every step can fail half-way (SQS is at-least-once, S3 and DynamoDB return 5xx), and
the message is then redelivered. These tests inject one failure at each point a step
used to leave the job permanently stuck, and assert the redelivery finishes the job.
"""

from __future__ import annotations

import pytest
from domain.download_jobs import DownloadLimits, SelectionItem
from domain.download_ports import StorageError

from tests.assets.domain.download_fakes import Ctx, World, legacy_restore_required_job


def _items(*ids):
    return [SelectionItem(asset_id=i) for i in ids]


def drain_with_redelivery(world: World, *, max_steps: int = 2_000) -> int:
    """Run the queue; a step that raises is put back, as SQS would after visibility."""
    failures = 0
    steps = 0
    while world.queue.messages and steps < max_steps:
        message = world.queue.messages.pop(0)
        try:
            world.worker.handle(message)
        except Exception:  # noqa: BLE001 — the test is about what happens next
            failures += 1
            world.queue.messages.append(message)
        steps += 1
    assert not world.queue.messages, "the queue never drained"
    return failures


def _fail_once(target, name: str, exc: Exception, *, after: bool = False):
    original = getattr(target, name)
    state = {"done": False}

    def wrapper(*args, **kwargs):
        if not state["done"]:
            state["done"] = True
            if after:
                original(*args, **kwargs)
            raise exc
        return original(*args, **kwargs)

    setattr(target, name, wrapper)


def _two_assets(world: World, *, big: bool = False) -> str:
    size = 40 * 1024 * 1024 if big else 300
    world.asset("a1", "A.mov", files={"k/a": bytes(range(256)) * (size // 256)})
    world.asset("a2", "B.mov", files={"k/b": b"b" * 300})
    return world.service.start(Ctx(), _items("a1", "a2"))["job"]["job_id"]


def _state(world: World, job_id: str) -> str:
    return world.jobs.get_job("t1", job_id)["state"]


@pytest.mark.parametrize("fast", [True, False], ids=["fast-tier", "fan-out"])
def test_a_transient_part_upload_failure_is_retried(fast: bool) -> None:
    w = World(None if fast else DownloadLimits(fast_tier_max_files=0))
    job_id = _two_assets(w)
    _fail_once(w.storage, "upload_part", StorageError("SlowDown"))
    assert drain_with_redelivery(w) == 1
    assert _state(w, job_id) == "ready"
    with w.zip_of(job_id) as zf:
        assert zf.testzip() is None


@pytest.mark.parametrize("fast", [True, False], ids=["fast-tier", "fan-out"])
def test_a_lost_complete_response_still_finishes_the_job(fast: bool) -> None:
    """S3 completed the upload but the response was lost; the retry sees NoSuchUpload."""
    w = World(None if fast else DownloadLimits(fast_tier_max_files=0))
    job_id = _two_assets(w)
    _fail_once(w.storage, "complete_multipart", StorageError("InternalError"), after=True)
    assert drain_with_redelivery(w) == 1
    assert _state(w, job_id) == "ready"
    assert [type(e).__name__ for e in w.events] == ["DownloadReady"]


def test_a_failed_parts_fan_out_is_resent() -> None:
    w = World(DownloadLimits(fast_tier_max_files=0))
    job_id = _two_assets(w, big=True)
    original = w.queue.send_many
    state = {"failed": False}

    def flaky(messages):
        if not state["failed"] and messages and messages[0]["type"] == "parts":
            state["failed"] = True
            raise RuntimeError("SQS throttled")
        original(messages)

    w.queue.send_many = flaky
    assert drain_with_redelivery(w) == 1
    assert _state(w, job_id) == "ready"


def test_a_failed_assemble_send_after_the_crc_pass_is_retried() -> None:
    w = World(DownloadLimits(fast_tier_max_files=0))
    job_id = _two_assets(w)
    original = w.queue.send_many
    state = {"failed": False}

    def flaky(messages):
        if not state["failed"] and messages and messages[0]["type"] == "assemble":
            state["failed"] = True
            raise RuntimeError("SQS throttled")
        original(messages)

    w.queue.send_many = flaky
    assert drain_with_redelivery(w) == 1
    assert _state(w, job_id) == "ready"


def test_overlapping_sweeps_do_not_start_the_zip_while_a_file_is_archived() -> None:
    w = World()
    w.asset("a1", "Cold1.mov", storage_class="GLACIER")
    w.asset("a2", "Cold2.mov", storage_class="GLACIER")
    job_id = w.service.start(Ctx(), _items("a1", "a2"), restore_tier="Standard")["job"]["job_id"]
    w.queue.drain(w.worker)

    # Only the first file is back; two sweeps overlapping both see its due row.
    w.storage.objects[
        ("ingest-bucket", "a1/Cold1.mov")
    ].restore = 'ongoing-request="false", expiry-date="Fri, 01 Jan 2027 00:00:00 GMT"'
    w.now += 3600
    original = w.jobs.due_restore_waits
    w.jobs.due_restore_waits = lambda now, *, limit: (
        [r for r in original(now, limit=limit) if r["index"] == 0] * 2
    )
    w.worker.sweep()
    assert _state(w, job_id) == "restoring"
    assert w.jobs.get_job("t1", job_id)["restore_pending"] == 1


def test_a_redelivered_restore_message_notifies_once() -> None:
    w = World()
    w.asset("a1", "Cold.mov", storage_class="GLACIER")
    w.asset("a2", "Hot.mov")
    job_id = w.service.start(Ctx(), _items("a1", "a2"), restore_tier="Bulk")["job"]["job_id"]
    message = w.queue.messages.pop(0)
    w.worker.handle(message)
    w.worker.handle(message)
    assert [type(e).__name__ for e in w.events] == ["DownloadRestoreStarted"]
    assert len(w.storage.restores) == 1
    assert _state(w, job_id) == "restoring"


def test_a_failed_plan_send_after_restore_is_retried_by_the_next_sweep() -> None:
    w = World()
    w.asset("a1", "Cold.mov", storage_class="GLACIER")
    w.asset("a2", "Hot.mov")
    job_id = w.service.start(Ctx(), _items("a1", "a2"), restore_tier="Expedited")["job"]["job_id"]
    w.queue.drain(w.worker)
    w.storage.finish_restores()
    w.now += 600
    original = w.queue.send_many
    state = {"failed": False}

    def flaky(messages):
        if not state["failed"]:
            state["failed"] = True
            raise RuntimeError("SQS throttled")
        original(messages)

    w.queue.send_many = flaky
    assert w.worker.sweep()["advanced"] == 0
    assert _state(w, job_id) == "restoring"
    w.now += 120
    assert w.worker.sweep()["advanced"] == 1
    w.queue.drain(w.worker)
    assert _state(w, job_id) == "ready"


class TestReuseAndStartFailures:
    def test_a_ready_zip_is_not_reused_once_a_source_changes(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        first = w.service.start(Ctx(), _items("a1", "a2"))["job"]["job_id"]
        w.queue.drain(w.worker)
        assert w.service.start(Ctx(), _items("a1", "a2"))["reused"] is True
        w.storage.objects[("ingest-bucket", "a1/A.mov")].etag = '"new-bytes"'
        again = w.service.start(Ctx(), _items("a1", "a2"))
        assert again["reused"] is False and again["job"]["job_id"] != first

    def test_a_different_archive_name_is_a_different_zip(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        w.service.start(Ctx(), _items("a1", "a2"), archive_name="One")
        w.queue.drain(w.worker)
        assert w.service.start(Ctx(), _items("a1", "a2"), archive_name="Two")["reused"] is False

    def test_a_metadata_sidecar_zip_is_always_rebuilt(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.service.start(Ctx(), _items("a1"), include_metadata=True)
        w.queue.drain(w.worker)
        assert w.service.start(Ctx(), _items("a1"), include_metadata=True)["reused"] is False

    def test_a_repeat_while_building_gets_the_same_job(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        first = w.service.start(Ctx(), _items("a1", "a2"))
        again = w.service.start(Ctx(), _items("a1", "a2"))
        assert again["reused"] is True and again["job"]["job_id"] == first["job"]["job_id"]
        assert len(w.jobs.jobs) == 1
        assert sum(m["type"] == "plan" for m in w.queue.messages) == 1, "built once"

    def test_parallel_identical_requests_make_one_job(self) -> None:
        # Found on a test deployment: five identical requests in parallel made four jobs.
        from concurrent.futures import ThreadPoolExecutor

        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        with ThreadPoolExecutor(5) as pool:
            outs = list(pool.map(lambda _: w.service.start(Ctx(), _items("a1", "a2")), range(5)))
        assert len({o["job"]["job_id"] for o in outs}) == 1
        assert len(w.jobs.jobs) == 1
        assert sum(o["reused"] is False for o in outs) == 1

    def test_a_confirmed_restore_clicked_twice_restores_once(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        one = w.service.start(Ctx(), _items("a1"), restore_tier="Standard")
        two = w.service.start(Ctx(), _items("a1"), restore_tier="Standard")
        assert two["reused"] is True and two["job"]["job_id"] == one["job"]["job_id"]
        w.queue.drain(w.worker)
        assert len(w.storage.restores) == 1

    def test_a_cancelled_job_is_not_reused(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        first = w.service.start(Ctx(), _items("a1", "a2"))["job"]["job_id"]
        w.service.cancel(Ctx(), first)
        again = w.service.start(Ctx(), _items("a1", "a2"))
        assert again["reused"] is False and again["job"]["job_id"] != first

    def test_other_users_never_share_a_job(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        mine = w.service.start(Ctx(), _items("a1", "a2"))["job"]["job_id"]
        theirs = w.service.start(Ctx(user_id="u2"), _items("a1", "a2"))
        assert theirs["reused"] is False and theirs["job"]["job_id"] != mine

    def test_a_metadata_zip_in_progress_is_shared_but_a_ready_one_is_rebuilt(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        first = w.service.start(Ctx(), _items("a1"), include_metadata=True)["job"]["job_id"]
        building = w.service.start(Ctx(), _items("a1"), include_metadata=True)
        assert building["reused"] is True and building["job"]["job_id"] == first
        w.queue.drain(w.worker)
        assert w.service.start(Ctx(), _items("a1"), include_metadata=True)["reused"] is False

    @pytest.mark.parametrize("archived", [False, True])
    def test_a_job_that_cannot_be_queued_fails_visibly(self, archived: bool) -> None:
        from domain.download_service import DownloadUnavailableError

        w = World()
        w.asset("a1", "A.mov", storage_class="GLACIER" if archived else "STANDARD")
        w.asset("a2", "B.mov")

        def broken(_messages):
            raise RuntimeError("SQS unavailable")

        w.queue.send_many = broken
        with pytest.raises(DownloadUnavailableError):
            w.service.start(
                Ctx(), _items("a1", "a2"), restore_tier="Standard" if archived else None
            )
        (job,) = w.jobs.jobs.values()
        assert job["state"] == "failed" and job["error_code"] == "DOWNLOAD_ENQUEUE_FAILED"

    def test_a_restore_confirmation_that_cannot_be_queued_fails_visibly(self) -> None:
        from domain.download_service import DownloadUnavailableError

        w = World()
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        w.asset("a2", "B.mov")
        job_id = legacy_restore_required_job(w, Ctx(), _items("a1", "a2"))

        def broken(_messages):
            raise RuntimeError("SQS unavailable")

        w.queue.send_many = broken
        with pytest.raises(DownloadUnavailableError):
            w.service.confirm_restore(Ctx(), job_id, tier="Standard")
        assert _state(w, job_id) == "failed"


def test_an_unconfirmed_restore_past_its_horizon_reads_as_expired_and_cannot_be_confirmed() -> None:
    from domain.download_service import DownloadConflictError

    w = World()
    w.asset("a1", "Cold.mov", storage_class="GLACIER")
    w.asset("a2", "Hot.mov")
    job_id = legacy_restore_required_job(w, Ctx(), _items("a1", "a2"))
    restores_before = list(w.storage.restores)
    w.now += 30 * 86_400  # past restore_days + zip_retention_days; the TTL has not run
    assert w.service.get(Ctx(), job_id)["state"] == "expired"
    with pytest.raises(DownloadConflictError):
        w.service.confirm_restore(Ctx(), job_id, tier="Standard")
    assert w.storage.restores == restores_before


def test_start_refuses_a_restore_tier_an_archived_file_cannot_use() -> None:
    from domain.download_service import DownloadError

    w = World()
    w.asset("a1", "Deep.mov", storage_class="DEEP_ARCHIVE")
    w.asset("a2", "Hot.mov")
    with pytest.raises(DownloadError) as caught:
        w.service.start(Ctx(), _items("a1", "a2"), restore_tier="Expedited")
    assert caught.value.details["offered"] == ["Bulk", "Standard"]
    assert w.jobs.jobs == {} and w.queue.messages == []


def test_cancelling_a_job_that_just_finished_sends_no_cleanup() -> None:
    from domain.download_service import DownloadConflictError

    w = World()
    w.asset("a1", "A.mov")
    w.asset("a2", "B.mov")
    job_id = w.service.start(Ctx(), _items("a1", "a2"))["job"]["job_id"]
    stale = w.jobs.get_job("t1", job_id)  # read while still QUEUED
    w.queue.drain(w.worker)  # ...and it finishes before the cancel lands
    w.jobs.get_job = lambda *_a: dict(stale)
    with pytest.raises(DownloadConflictError):
        w.service.cancel(Ctx(), job_id)
    assert w.queue.messages == []
