"""Tests for the hot-to-cold ordering.

The one property worth more than all the others: the warm copy is never deleted
before the cold copy is confirmed. Every test that forces a failure asserts the
warm document survived, because that is what makes the tier transition lossless
rather than merely usually-lossless.
"""

from __future__ import annotations

import pytest
from shared_utilities.archival import (
    ArchivalError,
    ArchiveOutcome,
    archive_expired_record,
    process_expiry_batch,
)

RECORD = {"tenant_id": "t-1", "fact_id": "abc123", "dimension": "model_tokens", "amount": "0.06"}


def natural_key(record):
    return {"tenant_id": record["tenant_id"], "fact_id": record["fact_id"]}


class Recorder:
    """Tracks the order steps ran in, and can be told to fail at one of them."""

    def __init__(self, fail_at: str | None = None):
        self.calls: list[str] = []
        self.fail_at = fail_at

    def merge(self, record):
        self.calls.append("merge")
        if self.fail_at == "merge":
            raise RuntimeError("iceberg commit conflict")

    def write_pointer(self, record, key):
        self.calls.append("pointer")
        if self.fail_at == "pointer":
            raise RuntimeError("conditional check failed")

    def delete_index(self, record):
        self.calls.append("delete")
        if self.fail_at == "delete":
            raise RuntimeError("index_not_found")


def _archive(recorder: Recorder, **overrides):
    kwargs = dict(
        natural_key_fn=natural_key,
        cold_store=recorder,
        write_pointer_fn=recorder.write_pointer,
        delete_index_fn=recorder.delete_index,
    )
    kwargs.update(overrides)
    return archive_expired_record(RECORD, **kwargs)


class TestTheOrder:
    def test_archive_then_pointer_then_delete(self) -> None:
        recorder = Recorder()
        outcome = _archive(recorder)
        assert recorder.calls == ["merge", "pointer", "delete"]
        assert outcome == ArchiveOutcome(archived=True, pointer_written=True, index_deleted=True)

    def test_a_failed_archive_never_deletes_the_warm_copy(self) -> None:
        """The single most important property in this module."""
        recorder = Recorder(fail_at="merge")
        with pytest.raises(ArchivalError, match="warm copy retained"):
            _archive(recorder)
        assert recorder.calls == ["merge"]
        assert "delete" not in recorder.calls

    def test_a_failed_pointer_never_deletes_the_warm_copy(self) -> None:
        """Without the pointer the cold row is unreachable by the application, so
        dropping the warm doc now would lose it in practice if not in storage."""
        recorder = Recorder(fail_at="pointer")
        with pytest.raises(ArchivalError, match="cold pointer write failed"):
            _archive(recorder)
        assert recorder.calls == ["merge", "pointer"]
        assert "delete" not in recorder.calls

    def test_a_failed_delete_still_raises_so_it_retries(self) -> None:
        """The cold copy exists, so this is recoverable — but leaving a stale warm
        document unreported would double-count in search aggregations."""
        recorder = Recorder(fail_at="delete")
        with pytest.raises(ArchivalError, match="warm-tier delete failed"):
            _archive(recorder)
        assert recorder.calls == ["merge", "pointer", "delete"]


class TestOptionalSteps:
    def test_no_pointer_callback_skips_that_step(self) -> None:
        recorder = Recorder()
        outcome = _archive(recorder, write_pointer_fn=None)
        assert recorder.calls == ["merge", "delete"]
        assert outcome.pointer_written is False

    def test_no_warm_tier_skips_the_delete(self) -> None:
        recorder = Recorder()
        outcome = _archive(recorder, delete_index_fn=None)
        assert recorder.calls == ["merge", "pointer"]
        assert outcome.index_deleted is False

    def test_cold_only_is_valid(self) -> None:
        recorder = Recorder()
        outcome = _archive(recorder, write_pointer_fn=None, delete_index_fn=None)
        assert recorder.calls == ["merge"]
        assert outcome.archived is True


class TestKeyDerivation:
    def test_an_empty_key_is_refused(self) -> None:
        """A MERGE with no predicate matches nothing and appends every time."""
        recorder = Recorder()
        with pytest.raises(ArchivalError, match="natural key is empty"):
            _archive(recorder, natural_key_fn=lambda _r: {})
        assert recorder.calls == []

    def test_a_raising_key_function_is_normalised(self) -> None:
        recorder = Recorder()

        def broken(_record):
            raise KeyError("execution_id")

        with pytest.raises(ArchivalError, match="could not derive the natural key"):
            _archive(recorder, natural_key_fn=broken)
        assert recorder.calls == []

    def test_the_key_reaches_the_pointer_writer(self) -> None:
        seen = {}

        class Store:
            def merge(self, record):
                pass

        archive_expired_record(
            RECORD,
            natural_key_fn=natural_key,
            cold_store=Store(),
            write_pointer_fn=lambda record, key: seen.update(key),
        )
        assert seen == {"tenant_id": "t-1", "fact_id": "abc123"}


class TestIdempotence:
    def test_redelivery_re_merges_rather_than_appending(self) -> None:
        """At-least-once delivery is the normal case, not the exception. Safety
        comes from MERGE, not from trying to detect duplicates here."""
        recorder = Recorder()
        _archive(recorder)
        _archive(recorder)
        assert recorder.calls == ["merge", "pointer", "delete", "merge", "pointer", "delete"]


class TestBatchHandling:
    def test_a_clean_batch_reports_no_failures(self) -> None:
        recorder = Recorder()
        failures = process_expiry_batch(
            [("seq-1", RECORD), ("seq-2", RECORD)],
            natural_key_fn=natural_key,
            cold_store=recorder,
        )
        assert failures == []

    def test_one_bad_record_does_not_fail_the_batch(self) -> None:
        """And the bad one is reported so the source redelivers it, rather than
        being silently dropped."""

        class Selective:
            def merge(self, record):
                if record["fact_id"] == "bad":
                    raise RuntimeError("boom")

        failures = process_expiry_batch(
            [("seq-1", RECORD), ("seq-2", {**RECORD, "fact_id": "bad"}), ("seq-3", RECORD)],
            natural_key_fn=natural_key,
            cold_store=Selective(),
        )
        assert failures == [{"itemIdentifier": "seq-2"}]

    def test_failures_are_reported_to_the_caller(self) -> None:
        seen: list[tuple[str, str]] = []

        failures = process_expiry_batch(
            [("seq-1", RECORD)],
            natural_key_fn=natural_key,
            cold_store=Recorder(fail_at="merge"),
            on_error=lambda item, exc: seen.append((item, type(exc).__name__)),
        )
        assert failures == [{"itemIdentifier": "seq-1"}]
        assert seen == [("seq-1", "ArchivalError")]

    def test_the_failure_shape_is_what_lambda_expects(self) -> None:
        failures = process_expiry_batch(
            [("seq-1", RECORD)],
            natural_key_fn=natural_key,
            cold_store=Recorder(fail_at="merge"),
        )
        assert list(failures[0]) == ["itemIdentifier"]

    def test_an_empty_batch_is_fine(self) -> None:
        assert process_expiry_batch([], natural_key_fn=natural_key, cold_store=Recorder()) == []


class TestNoDomainKnowledge:
    def test_the_helper_serves_pipeline_executions_unchanged(self) -> None:
        """If this had cost-specific field names it would not be shared
        middleware. Pipelines keys on (tenant_id, execution_id, step_name)."""
        recorder = Recorder()
        exec_record = {
            "tenant_id": "t-1",
            "execution_id": "e-1",
            "step_name": "transcode",
            "status": "SUCCEEDED",
        }
        outcome = archive_expired_record(
            exec_record,
            natural_key_fn=lambda r: {
                "tenant_id": r["tenant_id"],
                "execution_id": r["execution_id"],
                "step_name": r.get("step_name", ""),
            },
            cold_store=recorder,
            write_pointer_fn=recorder.write_pointer,
            delete_index_fn=recorder.delete_index,
        )
        assert outcome.archived is True
        assert recorder.calls == ["merge", "pointer", "delete"]
