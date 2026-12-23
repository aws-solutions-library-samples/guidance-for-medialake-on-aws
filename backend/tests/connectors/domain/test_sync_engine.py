"""Which engine runs a connector's sync, and the report its worker sends."""

from __future__ import annotations

import pytest

from connectors.domain import sync_engine as se


class _Declaration:
    def __init__(self, *capabilities: str) -> None:
        self._capabilities = set(capabilities)

    def supports(self, capability: str) -> bool:
        return capability in self._capabilities


@pytest.mark.parametrize(
    ("capabilities", "engine"),
    [
        (("sync",), se.BATCH),
        (("sync", "poll"), se.WORKER),
        (("poll",), None),
        ((), None),
    ],
)
def test_the_engine_follows_the_declaration(capabilities, engine):
    assert se.sync_engine(_Declaration(*capabilities)) == engine


def test_a_running_report_with_stats_and_failures_parses():
    report = se.parse_report(
        {
            "status": "running",
            "stats": {"total_objects_scanned": 10, "bytes_copied": 2048},
            "failures": [{"key": "f/1", "reason": "box answered 503"}],
            "succeeded": ["f/2"],
            "message": "walking",
        }
    )
    assert report.status == "running"
    assert not report.terminal
    assert report.stats == {"total_objects_scanned": 10, "bytes_copied": 2048}
    assert report.failures == {"f/1": "box answered 503"}
    assert report.succeeded == ("f/2",)
    assert report.message == "walking"


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_completed_and_failed_end_the_sync(status):
    assert se.parse_report({"status": status}).terminal


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {"status": "cancelled"},
        {"status": "running", "stats": []},
        {"status": "running", "stats": {"deleted_everything": 1}},
        {"status": "running", "stats": {"errors": -1}},
        {"status": "running", "stats": {"errors": True}},
        {"status": "running", "stats": {"errors": "3"}},
        {"status": "running", "failures": {}},
        {"status": "running", "failures": ["f/1"]},
        {"status": "running", "failures": [{"key": "", "reason": "x"}]},
        {"status": "running", "failures": [{"key": "k" * 1025, "reason": "x"}]},
        {"status": "running", "failures": [{"key": "f/1", "reason": ""}]},
        {"status": "running", "succeeded": [3]},
        {"status": "running", "message": 3},
    ],
)
def test_a_malformed_report_is_refused(body):
    with pytest.raises(se.ReportInvalid):
        se.parse_report(body)


def test_a_report_carries_at_most_one_batch_of_rows():
    failures = [{"key": f"f/{i}", "reason": "x"} for i in range(600)]
    succeeded = [f"s/{i}" for i in range(401)]
    with pytest.raises(se.ReportInvalid, match="at most"):
        se.parse_report({"status": "running", "failures": failures, "succeeded": succeeded})


def test_long_reasons_and_messages_are_cut():
    report = se.parse_report(
        {
            "status": "failed",
            "failures": [{"key": "f/1", "reason": "r" * 900}],
            "message": "m" * 900,
        }
    )
    assert len(report.failures["f/1"]) == 500
    assert len(report.message) == 500


def test_history_stats_map_the_job_row_like_the_batch_engine():
    stats = se.history_stats_of(
        {
            "total_objects_processed": 7,
            "objects_created": 5,
            "objects_updated": 1,
            "objects_skipped": 1,
            "errors": 2,
            "bytes_copied": 4096,
        }
    )
    assert stats == {
        "objects_processed": 7,
        "objects_created": 5,
        "objects_updated": 1,
        "objects_skipped": 1,
        "objects_deleted": 0,
        "bytes_processed": 4096,
        "errors": 2,
    }
    assert se.history_stats_of({})["objects_processed"] == 0


def test_a_count_reports_objects_and_bytes_scanned_to_the_history_row():
    stats = se.history_stats_of({"total_objects_scanned": 12, "total_bytes_scanned": 3_000_000_000})
    assert stats["total_objects_scanned"] == 12
    assert stats["total_bytes_scanned"] == 3_000_000_000
    assert stats["bytes_processed"] == 0  # nothing was copied


def test_a_total_the_worker_never_reported_is_absent_from_the_history_row():
    assert "total_bytes_scanned" not in se.history_stats_of({"total_objects_scanned": 3})
    assert "total_objects_scanned" not in se.history_stats_of({"bytes_copied": 5})


def test_total_bytes_scanned_is_an_accepted_report_stat():
    report = se.parse_report(
        {"status": "completed", "stats": {"total_objects_scanned": 3, "total_bytes_scanned": 99}}
    )
    assert report.stats == {"total_objects_scanned": 3, "total_bytes_scanned": 99}


def test_total_bytes_scanned_must_be_a_non_negative_integer():
    for bad in (-1, 1.5, "9", True):
        with pytest.raises(se.ReportInvalid):
            se.parse_report({"status": "running", "stats": {"total_bytes_scanned": bad}})
