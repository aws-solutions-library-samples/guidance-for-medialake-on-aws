"""Tests for Re-drive & Abort domain + provisioner."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from domain.models import ExecutionStatus
from domain.redrive import (
    DefinitionChoice,
    RedriveError,
    RedriveMode,
    is_abort_eligible,
    is_redrive_eligible,
    offered_modes,
    resume_blocker,
    succeeded_rerun_warning,
    validate_redrive,
    within_redrive_window,
)

DAY = 24 * 60 * 60


class TestEligibility:
    def test_terminal_is_redrivable_running_is_not(self):
        for s in (
            ExecutionStatus.SUCCEEDED,
            ExecutionStatus.FAILED,
            ExecutionStatus.TIMED_OUT,
            ExecutionStatus.ABORTED,
        ):
            assert is_redrive_eligible(s) is True
        assert is_redrive_eligible(ExecutionStatus.RUNNING) is False

    def test_abort_only_running(self):
        assert is_abort_eligible(ExecutionStatus.RUNNING) is True
        assert is_abort_eligible(ExecutionStatus.FAILED) is False


def _event(kind: str, state: str | None = None) -> dict:
    event: dict = {"type": kind}
    if state:
        event["stateEnteredEventDetails"] = {"name": state}
    return event


class TestResumeBlocker:
    """A redrive restarts at the state that failed last; a Fail state would fail again."""

    def test_a_run_that_ended_in_a_fail_state_cannot_resume(self):
        events = [
            _event("ExecutionFailed"),
            _event("FailStateEntered", "tx__failed"),
            _event("PassStateExited"),
            _event("ExecutionStarted"),
        ]
        reason = resume_blocker(events)
        assert reason is not None
        assert "tx__failed" in reason
        assert "Re-run" in reason

    def test_a_run_that_failed_at_a_task_can_resume(self):
        events = [
            _event("ExecutionFailed"),
            _event("TaskFailed"),
            _event("TaskStateEntered", "transcode"),
            _event("ExecutionStarted"),
        ]
        assert resume_blocker(events) is None

    def test_a_fail_state_of_an_earlier_attempt_does_not_count(self):
        events = [
            _event("ExecutionFailed"),
            _event("TaskFailed"),
            _event("ExecutionRedriven"),
            _event("FailStateEntered", "old__failed"),
            _event("ExecutionStarted"),
        ]
        assert resume_blocker(events) is None

    def test_no_events_is_not_a_blocker(self):
        assert resume_blocker([]) is None


class TestOfferedModes:
    def test_failed_in_window_offers_resume_and_rerun(self):
        modes = offered_modes(ExecutionStatus.FAILED, age_seconds=1 * DAY)
        assert RedriveMode.RESUME in modes
        assert RedriveMode.RERUN in modes

    def test_failed_outside_window_offers_only_rerun(self):
        modes = offered_modes(ExecutionStatus.FAILED, age_seconds=20 * DAY)
        assert modes == [RedriveMode.RERUN]

    def test_succeeded_offers_only_rerun(self):
        assert offered_modes(ExecutionStatus.SUCCEEDED, age_seconds=1 * DAY) == [RedriveMode.RERUN]

    def test_running_offers_nothing(self):
        assert offered_modes(ExecutionStatus.RUNNING, age_seconds=1 * DAY) == []


class TestValidate:
    def test_resume_rejected_outside_window(self):
        with pytest.raises(RedriveError, match="redrive window"):
            validate_redrive(ExecutionStatus.FAILED, RedriveMode.RESUME, age_seconds=20 * DAY)

    def test_resume_rejected_for_succeeded(self):
        with pytest.raises(RedriveError, match="cannot be resumed"):
            validate_redrive(ExecutionStatus.SUCCEEDED, RedriveMode.RESUME, age_seconds=1 * DAY)

    def test_rerun_ok_for_any_terminal(self):
        validate_redrive(ExecutionStatus.SUCCEEDED, RedriveMode.RERUN, age_seconds=99 * DAY)

    def test_running_rejected(self):
        with pytest.raises(RedriveError, match="terminal only"):
            validate_redrive(ExecutionStatus.RUNNING, RedriveMode.RERUN, age_seconds=0)

    def test_within_window(self):
        assert within_redrive_window(13 * DAY) is True
        assert within_redrive_window(15 * DAY) is False


class TestWarnings:
    def test_succeeded_rerun_warns(self):
        assert succeeded_rerun_warning(ExecutionStatus.SUCCEEDED) is not None
        assert succeeded_rerun_warning(ExecutionStatus.FAILED) is None


class TestDefinitionChoice:
    def test_choices(self):
        assert DefinitionChoice.AS_RAN == "as_ran"
        assert DefinitionChoice.CURRENT == "current"


class TestProvisionerActions:
    def test_redrive_execution_calls_native_api(self):
        from infra.provisioner import PipelineProvisioner

        stub = MagicMock()
        prov = PipelineProvisioner(
            region="us-east-1",
            account_id="1",
            resource_prefix="mlake",
            environment="test",
            sfn_client=stub,
        )
        prov.redrive_execution("arn:aws:states:us-east-1:1:execution:sm:run-1")
        stub.redrive_execution.assert_called_once_with(
            executionArn="arn:aws:states:us-east-1:1:execution:sm:run-1"
        )

    def test_stop_execution_calls_native_api(self):
        from infra.provisioner import PipelineProvisioner

        stub = MagicMock()
        prov = PipelineProvisioner(
            region="us-east-1",
            account_id="1",
            resource_prefix="mlake",
            environment="test",
            sfn_client=stub,
        )
        prov.stop_execution("arn:aws:states:us-east-1:1:execution:sm:run-1", cause="user abort")
        stub.stop_execution.assert_called_once()
        assert stub.stop_execution.call_args.kwargs["cause"] == "user abort"
