"""Tests — the Step Functions execution NAME, which is a correctness surface.

The name is the only thing Step Functions deduplicates on. That gives it two jobs
that pull in opposite directions:

* a duplicated **submit** over one job record must NOT start two executions, so the
  name has to be stable for a given job;
* a **retry** reuses that same job id and must start a new execution, so the name
  cannot be a function of the job id alone.

Shipped code did the first and not the second, with the name fixed at
``import-{job_id}``. Every retry therefore hit ``ExecutionAlreadyExists`` against the
first execution; ``start_import`` catches broadly and returns ``None``; and the retry
route had already transitioned the job to ``in_progress`` and claimed the retry lock.
The result was a job stuck in ``in_progress`` with nothing running and no way out,
because a second retry loses the CAS against that state.

Covers the action lock these names sit behind.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[3] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from templates.infra.orchestrator import _MAX_EXECUTION_NAME, execution_name

#: Shape of a real job id: 25 chars, lowercase hex with one underscore.
_JOB_ID = "019fc1f35833_7c6cbb4adb37"


class TestExecutionName:
    def test_no_attempt_is_the_bare_name(self) -> None:
        """The submit path passes no attempt, so a duplicated submit still collides."""
        assert execution_name(_JOB_ID) == f"import-{_JOB_ID}"

    def test_attempt_zero_is_also_the_bare_name(self) -> None:
        """A falsy attempt must not change the submit path's name."""
        assert execution_name(_JOB_ID, attempt=0) == f"import-{_JOB_ID}"

    def test_an_attempt_makes_the_name_distinct(self) -> None:
        assert execution_name(_JOB_ID, attempt=3) == f"import-{_JOB_ID}-v3"

    def test_successive_attempts_are_all_distinct(self) -> None:
        """The bug in one line: without this, every retry is refused."""
        names = {execution_name(_JOB_ID, attempt=n) for n in range(1, 8)}
        assert len(names) == 7
        assert execution_name(_JOB_ID) not in names

    def test_two_jobs_never_share_a_name_at_the_same_attempt(self) -> None:
        other = "019fc1ebd556_5d72e29010b8"
        assert execution_name(_JOB_ID, attempt=2) != execution_name(other, attempt=2)

    @pytest.mark.parametrize("attempt", [None, 0, 1, 99, 100000])
    def test_the_name_fits_the_step_functions_limit(self, attempt) -> None:
        """Exceeding 80 characters is a start failure the orchestrator SWALLOWS, so it
        would look exactly like the bug this file exists to prevent."""
        name = execution_name(_JOB_ID, attempt=attempt)
        assert 0 < len(name) <= _MAX_EXECUTION_NAME

    def test_the_prefix_separates_import_from_rollback(self) -> None:
        """Rollback runs on its own machine but both names live in one namespace
        per machine; the prefix is what lets one job have both over its lifetime."""
        assert execution_name(_JOB_ID, prefix="rollback") == f"rollback-{_JOB_ID}"
        assert execution_name(_JOB_ID, prefix="rollback") != execution_name(_JOB_ID)


class TestStartImportUsesTheName:
    """The orchestrator must actually pass the attempt through to StartExecution."""

    def _fake_sfn(self, monkeypatch, *, taken: set[str]):
        from templates.infra import orchestrator

        seen: list[str] = []

        class _Client:
            def start_execution(self, *, stateMachineArn, name, input):  # noqa: N803
                seen.append(name)
                if name in taken:
                    raise RuntimeError("ExecutionAlreadyExists")
                taken.add(name)
                return {"executionArn": f"arn:...:{name}"}

        monkeypatch.setattr(orchestrator, "_client", lambda: _Client())
        monkeypatch.setenv(orchestrator.IMPORT_STATE_MACHINE_ARN_VAR, "arn:aws:states:::sm/x")
        return orchestrator, seen

    def test_a_retry_with_an_attempt_starts_where_a_repeat_would_not(self, monkeypatch) -> None:
        taken: set[str] = set()
        orchestrator, seen = self._fake_sfn(monkeypatch, taken=taken)

        first = orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID)
        assert first is not None

        # Same call again — refused, and reported as "did not start" (not raised).
        repeat = orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID)
        assert repeat is None

        # With an attempt, it starts.
        retried = orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID, attempt=2)
        assert retried is not None
        assert seen == [
            f"import-{_JOB_ID}",
            f"import-{_JOB_ID}",
            f"import-{_JOB_ID}-v2",
        ]

    def test_an_unconfigured_machine_returns_none_without_calling(self, monkeypatch) -> None:
        from templates.infra import orchestrator

        monkeypatch.setenv(orchestrator.IMPORT_STATE_MACHINE_ARN_VAR, "")
        assert orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID) is None


class TestReactivationIsAnActivationOnlyRun:
    """`mode` is a cross-boundary contract with the state machine's choice state.

    A reactivation runs the same machine over the same frozen plan, skipping the
    creation levels. If `mode` were ever absent or misspelled the choice would fall
    through to its default and the reactivation would run the creation phases — which on
    a `partial_failed` job means re-attempting its failed rows, i.e. silently becoming a
    retry. Nothing raises in that scenario, so it is asserted here.
    """

    def _capture(self, monkeypatch):
        import json

        from templates.infra import orchestrator

        calls: list[dict] = []

        class _Client:
            def start_execution(self, *, stateMachineArn, name, input):  # noqa: N803
                calls.append({"name": name, "input": json.loads(input)})
                return {"executionArn": f"arn:...:{name}"}

        monkeypatch.setattr(orchestrator, "_client", lambda: _Client())
        monkeypatch.setenv(orchestrator.IMPORT_STATE_MACHINE_ARN_VAR, "arn:aws:states:::sm/x")
        return orchestrator, calls

    def test_an_ordinary_import_declares_the_import_mode(self, monkeypatch) -> None:
        # Always present, never omitted: the choice compares it, and a missing path
        # fails the state rather than defaulting.
        orchestrator, calls = self._capture(monkeypatch)
        orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID)
        assert calls[0]["input"]["mode"] == "import"

    def test_a_reactivation_declares_the_reactivate_mode(self, monkeypatch) -> None:
        orchestrator, calls = self._capture(monkeypatch)
        orchestrator.start_reactivate(tenant_id="t-1", job_id=_JOB_ID, attempt=4)
        assert calls[0]["input"]["mode"] == "reactivate"
        assert calls[0]["input"]["job_id"] == _JOB_ID
        assert calls[0]["input"]["tenant_id"] == "t-1"

    def test_the_mode_values_are_the_run_mode_vocabulary(self, monkeypatch) -> None:
        from templates.infra.orchestrator import RunMode

        assert {m.value for m in RunMode} == {"import", "reactivate"}

    def test_a_reactivation_is_named_apart_from_the_import_it_recovers(self, monkeypatch) -> None:
        # Both run on the same machine, so a name that collided with the original
        # execution would be refused — and `start_import` swallows that, leaving the job
        # reopened with the lock held and nothing running.
        orchestrator, calls = self._capture(monkeypatch)
        orchestrator.start_import(tenant_id="t-1", job_id=_JOB_ID)
        orchestrator.start_reactivate(tenant_id="t-1", job_id=_JOB_ID, attempt=4)
        assert [c["name"] for c in calls] == [
            f"import-{_JOB_ID}",
            f"reactivate-{_JOB_ID}-v4",
        ]

    def test_successive_reactivations_are_distinct(self, monkeypatch) -> None:
        orchestrator, calls = self._capture(monkeypatch)
        for attempt in (4, 5, 6):
            orchestrator.start_reactivate(tenant_id="t-1", job_id=_JOB_ID, attempt=attempt)
        assert len({c["name"] for c in calls}) == 3

    def test_a_reactivation_name_fits_the_limit(self) -> None:
        name = execution_name(_JOB_ID, attempt=100000, prefix="reactivate")
        assert 0 < len(name) <= _MAX_EXECUTION_NAME
