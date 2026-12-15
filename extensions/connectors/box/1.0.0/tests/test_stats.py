"""``stats``: the numbers on the connector's page, read from its own rows."""

from __future__ import annotations

import stats
from datetime import timedelta

import pytest

from tests import world
from tests.world import NOW, PK, PREFIX, watch


def file_row(table, file_id: str, status: str, size: int = 10) -> None:
    table.put_item(
        Item={"PK": PK, "SK": f"FILE#{file_id}", "file_id": file_id, "status": status, "size": size}
    )


@pytest.fixture
def worker(make_worker, table, monkeypatch):
    monkeypatch.setenv("COPY_TARGET_PREFIX", PREFIX)
    watch(table, "10")
    watch(table, "20")
    return make_worker(target_bucket=world.BUCKET)


def test_the_files_are_counted_by_state(worker, table) -> None:
    for number, status in enumerate(
        ["copied", "copied", "queued", "failed", "removed", "baseline"], start=1
    ):
        file_row(table, str(number), status, size=100)
    answer = worker.dispatch({"action": "stats"})
    assert answer["files"] == {
        "tracked": 6,
        "copied": 2,
        "copying": 1,
        "failed": 1,
        "removedAtSource": 1,
        "notCopied": 1,
        "bytesCopied": 200,
        "assetUpdateFailed": 0,
        "exact": True,
    }
    assert answer["watchedFolders"] == 2


def test_open_copies_are_the_running_ledger_rows(worker, table) -> None:
    for number, status in enumerate(["running", "running", "failed", "done"]):
        table.put_item(Item={"PK": PK, "SK": f"COPY#c{number}", "status": status})
    assert worker.dispatch({"action": "stats"})["openCopies"] == 2


def test_the_change_check_and_walk_times(worker, table) -> None:
    polled = (NOW - timedelta(minutes=7)).isoformat().replace("+00:00", "Z")
    worker.rows.update_stream(
        {"position": "p", "polled_at": polled, "full_sync_at": "2026-12-01T00:00:00Z"}
    )
    worker.rows.set_source_state("10", {"last_walk_at": "2026-12-08T00:00:00Z"})
    worker.rows.set_source_state(
        "20", {"last_walk_at": "2026-12-05T00:00:00Z", "error": {"code": "BOX_SIGN_IN_LOST"}}
    )
    changes = (answer := worker.dispatch({"action": "stats"}))["changes"]
    assert changes["lastCheckedAt"] == polled
    assert changes["behindSeconds"] == 420
    assert changes["pollIntervalMinutes"] == 1
    assert changes["lastError"] == {"code": "BOX_SIGN_IN_LOST"}
    assert answer["lastFullWalkAt"] == "2026-12-08T00:00:00Z"


def test_a_connector_that_never_checked_says_so(worker) -> None:
    answer = worker.dispatch({"action": "stats"})
    assert answer["changes"]["lastCheckedAt"] is None
    assert answer["changes"]["behindSeconds"] is None
    assert answer["lastFullWalkAt"] is None
    assert answer["files"]["tracked"] == 0


def test_the_destination_is_the_target(worker) -> None:
    assert worker.dispatch({"action": "stats"})["destination"] == {
        "connectorId": "s3-1",
        "bucket": world.BUCKET,
        "prefix": PREFIX,
    }


def test_a_large_partition_is_capped_and_says_so(worker, table, monkeypatch) -> None:
    monkeypatch.setattr(stats, "MAX_FILE_ROWS", 3)
    for number in range(5):
        file_row(table, str(number), "copied")
    files = worker.dispatch({"action": "stats"})["files"]
    assert files["exact"] is False
    assert files["tracked"] == 3


def test_an_answer_is_reused_for_a_moment_and_never_writes(worker, table) -> None:
    first = worker.dispatch({"action": "stats"})
    file_row(table, "1", "copied")
    assert worker.dispatch({"action": "stats"}) is first
    before = table.scan()["Items"]
    worker._stats_cache.clear()
    assert worker.dispatch({"action": "stats"})["files"]["tracked"] == 1
    assert table.scan()["Items"] == before


def test_stats_is_answered_while_the_connector_is_closing(worker) -> None:
    worker.rows.update_stream({"closing_until": "2999-01-01T00:00:00Z"})
    assert worker.dispatch({"action": "stats"})["files"]["tracked"] == 0
