"""Tests for reconciling incomplete step sets against SFN."""

from __future__ import annotations

from pipelines.workers.execution_reconciler.handler import (
    looks_incomplete,
    reconcile_execution,
)


class _History:
    def __init__(self, entries):
        self._entries = entries

    def get_step_states(self, execution_arn):
        return self._entries


class TestLooksIncomplete:
    def test_non_terminal_never_incomplete(self):
        assert looks_incomplete({"status": "running"}, set()) is False

    def test_terminal_with_no_steps_is_incomplete(self):
        assert looks_incomplete({"status": "succeeded"}, set()) is True

    def test_failed_state_missing_is_incomplete(self):
        exec_row = {"status": "failed", "failed_state_name": "transcode"}
        assert looks_incomplete(exec_row, {("other", 0)}) is True
        assert looks_incomplete(exec_row, {("transcode", 0)}) is False

    def test_terminal_with_steps_is_complete(self):
        assert looks_incomplete({"status": "succeeded"}, {("s1", 0)}) is False

    def test_a_redrive_epoch_the_table_lacks_is_incomplete(self):
        exec_row = {"status": "succeeded", "redrive_count": 1}
        assert looks_incomplete(exec_row, {("s1", 0), ("s2", 0)}) is True
        assert looks_incomplete(exec_row, {("s1", 0), ("s2", 1)}) is False


class TestReconcileExecution:
    def test_fills_only_missing_steps(self):
        applied: list[tuple] = []

        def _apply(step_name, status, epoch, attrs):
            applied.append((step_name, status.value, epoch))
            return True

        history = _History(
            [
                {"step_name": "s1", "status": "TaskSucceeded"},
                {"step_name": "s2", "status": "TaskFailed", "error_type": "E"},
            ]
        )
        repaired = reconcile_execution(
            {"execution_arn": "arn:...:run-1", "status": "failed"},
            persisted_steps={("s1", 0)},  # s1 already present
            history_source=history,
            apply_lifecycle=_apply,
        )
        assert repaired == 1
        assert applied == [("s2", "failed", 0)]  # only the missing one

    def test_no_arn_is_noop(self):
        history = _History([{"step_name": "s1", "status": "TaskSucceeded"}])
        repaired = reconcile_execution(
            {"status": "succeeded"},
            persisted_steps=set(),
            history_source=history,
            apply_lifecycle=lambda *a: True,
        )
        assert repaired == 0

    def test_unrecognized_status_skipped(self):
        history = _History([{"step_name": "s1", "status": "banana"}])
        repaired = reconcile_execution(
            {"execution_arn": "arn:...:run-1", "status": "succeeded"},
            persisted_steps=set(),
            history_source=history,
            apply_lifecycle=lambda *a: True,
        )
        assert repaired == 0  # bad status normalized-away, not written

    def test_guard_rejection_not_counted(self):
        # apply returns False (guard rejected as stale) → not counted as repair.
        history = _History([{"step_name": "s1", "status": "TaskSucceeded"}])
        repaired = reconcile_execution(
            {"execution_arn": "arn:...:run-1", "status": "succeeded"},
            persisted_steps=set(),
            history_source=history,
            apply_lifecycle=lambda *a: False,
        )
        assert repaired == 0

    def test_a_redriven_attempts_missing_row_is_backfilled(self):
        """An epoch-0 row for a step does not hide the missing epoch-1 row after a Resume."""
        applied: list[tuple] = []

        def _apply(step_name, status, epoch, attrs):
            applied.append((step_name, status.value, epoch))
            return True

        history = _History(
            [
                {"step_name": "s1", "status": "TaskFailed", "epoch": 0},
                {"step_name": "s1", "status": "TaskSucceeded", "epoch": 1},
            ]
        )
        repaired = reconcile_execution(
            {"execution_arn": "arn:...:run-1", "status": "succeeded"},
            persisted_steps={("s1", 0)},
            history_source=history,
            apply_lifecycle=_apply,
        )
        assert repaired == 1
        assert applied == [("s1", "succeeded", 1)]


class _Row:
    def __init__(self, step_name, attempt):
        self.step_name = step_name
        self.attempt = attempt


class _Repo:
    def __init__(self, rows):
        self._rows = rows
        self.writes: list[tuple] = []

    def list_step_executions(self, tenant_id, execution_id):
        return self._rows

    def advance_step_lifecycle(
        self, tenant_id, execution_id, step_name, epoch, *, status, lifecycle_attrs
    ):
        self.writes.append((step_name, epoch, status.value))
        return True


class TestReconcileTerminalExecution:
    def test_backfills_the_redriven_epoch_from_attempt_keyed_rows(self):
        from pipelines.workers.execution_reconciler.handler import reconcile_terminal_execution

        repo = _Repo([_Row("s1", 0)])
        history = _History(
            [
                {"step_name": "s1", "status": "TaskFailed", "epoch": 0},
                {"step_name": "s1", "status": "TaskSucceeded", "epoch": 1},
            ]
        )
        repaired = reconcile_terminal_execution(
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "execution_arn": "arn:...:run-1",
                "status": "succeeded",
                "redrive_count": 1,
            },
            repo=repo,
            history_source=history,
        )
        assert repaired == 1
        assert repo.writes == [("s1", 1, "succeeded")]
