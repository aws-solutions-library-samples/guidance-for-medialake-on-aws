"""The deploy worker follows up a provisioning Lambda Deployment itself (post-deploy QA).

Lambda emits no state-change event like SageMaker's, so without this a function that was
Active within two minutes stayed "installing" until the 15-minute reconcile.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from models.runtime.errors import ErrorCode, StateError
from models.runtime.workers.deploy_model import handler as worker
from models.runtime.workers.deploy_model.dispatcher import Outcome
from models.runtime.workers.deploy_model.events import parse_event

IID, LAMBDA, SAGEMAKER = "01IID", "01DLAMBDA", "01DSAGEMAKER"


NOW = datetime(2026, 11, 19, 5, 0, tzinfo=UTC)


def _dispatcher(statuses: list, deadline: datetime | None = None) -> MagicMock:
    d = MagicMock()
    d.table.read_model.return_value = SimpleNamespace(
        deployments=[
            SimpleNamespace(
                deployment_id=LAMBDA, driver_id="lambda-container", deadline_at=deadline
            ),
            SimpleNamespace(
                deployment_id=SAGEMAKER, driver_id="sagemaker-async", deadline_at=deadline
            ),
        ]
    )
    d.observe_deployment.side_effect = statuses
    d.now.return_value = NOW
    return d


def _context(remaining_ms: list[int]) -> MagicMock:
    c = MagicMock()
    c.get_remaining_time_in_millis.side_effect = lambda: remaining_ms[0]
    c.invoked_function_arn = "arn:aws:lambda:eu-west-1:1:function:ml-dev-modelctl-deploy-model"
    return c


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    remaining = [280_000]

    def sleep(seconds: float) -> None:
        remaining[0] -= int(seconds * 1000)

    monkeypatch.setattr(worker, "_sleep", sleep)
    sent: list[dict] = []
    monkeypatch.setattr(worker, "_invoke_self", lambda _ctx, payload: sent.append(payload))
    return SimpleNamespace(remaining=remaining, sent=sent)


def _install_outcome(**statuses: str) -> Outcome:
    return Outcome("ok", "install", IID, deployments=statuses)


def test_a_lambda_deployment_is_observed_until_it_settles(clock) -> None:
    d = _dispatcher(["provisioning", "ready"])
    cmd = parse_event({"action": "install", "installationId": IID})
    worker._follow_up_lambda(
        d, cmd, _install_outcome(**{LAMBDA: "provisioning"}), _context(clock.remaining)
    )
    assert [c.args[:2] for c in d.observe_deployment.call_args_list] == [(IID, LAMBDA)] * 2
    assert clock.sent == []


def test_a_sagemaker_deployment_is_left_to_its_state_change_event(clock) -> None:
    d = _dispatcher([])
    cmd = parse_event({"action": "install", "installationId": IID})
    worker._follow_up_lambda(
        d, cmd, _install_outcome(**{SAGEMAKER: "provisioning"}), _context(clock.remaining)
    )
    d.observe_deployment.assert_not_called()
    assert clock.sent == []


def test_still_provisioning_at_the_end_of_the_budget_hands_off_to_a_new_invocation(clock) -> None:
    clock.remaining[0] = worker.FOLLOW_UP_MARGIN_MS + worker.FOLLOW_UP_POLL_SECONDS * 1000 + 1
    d = _dispatcher(["provisioning"] * 5)
    cmd = parse_event({"action": "install", "installationId": IID})
    worker._follow_up_lambda(
        d, cmd, _install_outcome(**{LAMBDA: "provisioning"}), _context(clock.remaining)
    )
    assert clock.sent == [
        {"action": "observe", "installationId": IID, "deploymentId": LAMBDA, "attempt": 1}
    ]


def test_the_chain_ends_after_its_attempts_and_reconcile_takes_over(clock) -> None:
    clock.remaining[0] = 0
    d = _dispatcher([])
    cmd = parse_event(
        {
            "action": "observe",
            "installationId": IID,
            "deploymentId": LAMBDA,
            "attempt": worker.FOLLOW_UP_MAX_ATTEMPTS,
        }
    )
    outcome = Outcome("ok", "observe", IID, deployments={LAMBDA: "provisioning"})
    worker._follow_up_lambda(d, cmd, outcome, _context(clock.remaining))
    assert clock.sent == []


def test_a_locked_model_is_looked_at_again_next_round(clock) -> None:
    d = _dispatcher([StateError(ErrorCode.MODEL_LOCKED, "busy"), "ready"])
    cmd = parse_event({"action": "install", "installationId": IID})
    worker._follow_up_lambda(
        d, cmd, _install_outcome(**{LAMBDA: "provisioning"}), _context(clock.remaining)
    )
    assert d.observe_deployment.call_count == 2 and clock.sent == []


def test_a_failure_never_fails_the_command(clock) -> None:
    d = _dispatcher([RuntimeError("boom")])
    cmd = parse_event({"action": "install", "installationId": IID})
    worker._follow_up_lambda(
        d, cmd, _install_outcome(**{LAMBDA: "provisioning"}), _context(clock.remaining)
    )


def test_observe_needs_a_deployment() -> None:
    with pytest.raises(ValueError):
        parse_event({"action": "observe", "installationId": IID})


# -- draining (uninstall / remove) -----------------------------------------


def test_a_draining_deployment_is_removed_once_its_deadline_passes(clock) -> None:
    """Uninstall waited for the 15-minute reconcile after the drain bound; now it does not."""
    d = _dispatcher(["removed"], deadline=NOW + timedelta(seconds=40))
    times = iter([NOW, NOW + timedelta(seconds=15), NOW + timedelta(seconds=45)])
    d.now.side_effect = lambda: next(times)
    cmd = parse_event({"action": "uninstall", "installationId": IID})
    outcome = Outcome("ok", "uninstall", IID, deployments={LAMBDA: "draining"})
    worker._follow_up_lambda(d, cmd, outcome, _context(clock.remaining))
    # Not observed while in-flight work may still run; observed once, after the deadline.
    assert d.observe_deployment.call_count == 1 and clock.sent == []


def test_a_draining_sagemaker_deployment_is_followed_too(clock) -> None:
    d = _dispatcher(["removed"], deadline=NOW)
    cmd = parse_event({"action": "uninstall", "installationId": IID})
    outcome = Outcome("ok", "uninstall", IID, deployments={SAGEMAKER: "draining"})
    worker._follow_up_lambda(d, cmd, outcome, _context(clock.remaining))
    assert [c.args[:2] for c in d.observe_deployment.call_args_list] == [(IID, SAGEMAKER)]


def test_a_long_drain_hands_off_to_a_new_invocation(clock) -> None:
    clock.remaining[0] = worker.FOLLOW_UP_MARGIN_MS + 3 * worker.FOLLOW_UP_POLL_SECONDS * 1000
    d = _dispatcher([], deadline=NOW + timedelta(minutes=15))
    cmd = parse_event({"action": "uninstall", "installationId": IID})
    outcome = Outcome("ok", "uninstall", IID, deployments={LAMBDA: "draining"})
    worker._follow_up_lambda(d, cmd, outcome, _context(clock.remaining))
    d.observe_deployment.assert_not_called()
    assert clock.sent == [
        {"action": "observe", "installationId": IID, "deploymentId": LAMBDA, "attempt": 1}
    ]


def test_a_finished_uninstall_whose_rows_are_gone_ends_the_follow_up(clock) -> None:
    d = _dispatcher([StateError(ErrorCode.NOT_FOUND, "gone")], deadline=NOW)
    cmd = parse_event({"action": "uninstall", "installationId": IID})
    outcome = Outcome("ok", "uninstall", IID, deployments={LAMBDA: "draining"})
    worker._follow_up_lambda(d, cmd, outcome, _context(clock.remaining))
    assert clock.sent == []
