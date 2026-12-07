"""Tests for the callback custodian.

A callback token is a bearer credential, so the properties under test are the
ones that decide who can advance somebody else's import and what happens when the park
is already over. Both are error-path properties, which is exactly why they get tests
rather than a review.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

_TEMPLATES_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _TEMPLATES_ROOT not in sys.path:
    sys.path.insert(0, _TEMPLATES_ROOT)

from templates.domain.errors import ParkExpiredError  # noqa: E402
from templates.infra import sfn_callback  # noqa: E402


class FakeSfn:
    def __init__(self, error_code: str | None = None):
        self.error_code = error_code
        self.successes: list[dict] = []
        self.failures: list[dict] = []

    def _maybe_raise(self, operation: str):
        if self.error_code:
            raise ClientError({"Error": {"Code": self.error_code}}, operation)

    def send_task_success(self, **kwargs):
        self._maybe_raise("SendTaskSuccess")
        self.successes.append(kwargs)

    def send_task_failure(self, **kwargs):
        self._maybe_raise("SendTaskFailure")
        self.failures.append(kwargs)


@pytest.fixture
def sfn(monkeypatch):
    def _install(error_code: str | None = None) -> FakeSfn:
        fake = FakeSfn(error_code)
        monkeypatch.setattr(sfn_callback, "_sfn", fake)
        return fake

    return _install


class TestResume:
    def test_a_live_token_is_completed(self, sfn):
        fake = sfn()
        sfn_callback.resume_waiting_task(task_token="tok-1", job_id="job-1")
        assert fake.successes[0]["taskToken"] == "tok-1"

    def test_an_absent_token_is_a_park_that_already_ended(self, sfn):
        # Not a crash and not a silent success: a job holding no credential is a job
        # whose park is over, which is the same answer a dead token gets.
        sfn()
        with pytest.raises(ParkExpiredError):
            sfn_callback.resume_waiting_task(task_token="", job_id="job-1")

    @pytest.mark.parametrize(
        "code", ["TaskDoesNotExist", "TaskTimedOut", "InvalidToken", "ExecutionDoesNotExist"]
    )
    def test_every_dead_token_error_collapses_to_one_refusal(self, sfn, code):
        # All four mean the same thing to a user — the park is over — so three extra
        # codes would only give a client a difference it cannot act on.
        sfn(code)
        with pytest.raises(ParkExpiredError):
            sfn_callback.resume_waiting_task(task_token="tok-1", job_id="job-1")

    def test_an_unrelated_aws_error_is_not_disguised_as_an_expired_park(self, sfn):
        # Telling a user "your park expired" when the real problem is throttling sends
        # them to start a fresh import that will fail the same way.
        sfn("ThrottlingException")
        with pytest.raises(ClientError):
            sfn_callback.resume_waiting_task(task_token="tok-1", job_id="job-1")

    def test_the_token_never_appears_in_the_refusal(self, sfn):
        sfn("TaskTimedOut")
        with pytest.raises(ParkExpiredError) as exc:
            sfn_callback.resume_waiting_task(task_token="tok-secret", job_id="job-1")
        assert "tok-secret" not in str(exc.value)
        assert "job-1" in str(exc.value)


class TestFail:
    def test_a_live_token_is_failed_with_a_reason(self, sfn):
        fake = sfn()
        sfn_callback.fail_waiting_task(task_token="tok-1", job_id="job-1", reason="cancelled")
        assert fake.failures[0]["error"] == "ImportParkEnded"
        assert fake.failures[0]["cause"] == "cancelled"

    def test_a_dead_token_is_tolerated(self, sfn):
        # Cancel has already written its terminal transition by this point. Refusing the
        # cancel because the execution had also expired would leave a terminal job
        # reporting a failure the user cannot act on.
        sfn("TaskTimedOut")
        sfn_callback.fail_waiting_task(task_token="tok-1", job_id="job-1", reason="cancelled")

    def test_an_absent_token_is_nothing_to_do(self, sfn):
        fake = sfn()
        sfn_callback.fail_waiting_task(task_token="", job_id="job-1", reason="cancelled")
        assert fake.failures == []

    def test_an_unrelated_aws_error_still_raises(self, sfn):
        sfn("AccessDeniedException")
        with pytest.raises(ClientError):
            sfn_callback.fail_waiting_task(task_token="tok-1", job_id="job-1", reason="x")


def test_only_this_module_calls_step_functions_task_apis():
    """Exactly one module may complete or fail a waiting task.

    Asserted by scanning the source tree, because the rule is about *absence* and a
    reviewer cannot see the call that is not there. A second caller would mean "who can
    resume a parked job" had two answers and the narrower one was not the enforced one.
    """
    root = Path(_TEMPLATES_ROOT)
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "sfn_callback.py" or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "send_task_success" in text or "send_task_failure" in text:
            offenders.append(str(path.relative_to(root)))
    assert offenders == [], offenders
