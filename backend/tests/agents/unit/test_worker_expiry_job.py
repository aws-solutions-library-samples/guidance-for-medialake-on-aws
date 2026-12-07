"""Agents expiry-job worker — the scheduled sweep for the two interim timings.

Two things expire on a clock, not an event: an open interrupt past its
``expiresAt``, and a run whose runtime never started or never came back
after a resume (interim 2-minute watchdog). This worker scans for both
and drives the domain rules — ``InterruptService.expire_if_due`` and
``RunService.sweep_runtime_start`` — so the policy stays in one place.

What matters: an interrupt past expiry is flagged (and its run cancelled with the
kind's reason), a still-open interrupt is left alone, and a run past
``runtimeExpectedBy`` is ended failed with the right reason.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "expiry_job"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_expiry_job_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_expiry_job_logic", None)


class FakeInterruptService:
    """Stands in for InterruptService.expire_if_due (returns an outcome or None)."""

    def __init__(self, due_ids: set[str]):
        self._due = due_ids
        self.expired: list[str] = []

    def expire_if_due(self, interrupt):
        if interrupt["interrupt_id"] in self._due:
            self.expired.append(interrupt["interrupt_id"])

            class _Outcome:
                run_terminal_reason = "approval-expired"
                interrupt_status = "expired"

            return _Outcome()
        return None


class FakeRunService:
    """Stands in for RunService.sweep_runtime_start (ends a stuck run)."""

    def __init__(self, stuck_ids: set[str]):
        self._stuck = stuck_ids
        self.swept: list[str] = []

    def sweep_runtime_start(self, run_id: str) -> None:
        self.swept.append(run_id)


class TestInterruptExpiry:
    def test_flags_expired_interrupts(self, logic) -> None:
        """An interrupt past expiresAt is expired via the domain rule."""
        svc = FakeInterruptService(due_ids={"int-1"})
        candidates = [
            {"interrupt_id": "int-1", "run_id": "run-1"},
            {"interrupt_id": "int-2", "run_id": "run-2"},
        ]
        result = logic.sweep_interrupts(candidates, interrupts=svc)
        assert svc.expired == ["int-1"]
        assert result.expired_interrupt_ids == ["int-1"]
        # The still-open one is left alone.
        assert "int-2" not in result.expired_interrupt_ids

    def test_an_expiry_outcome_names_the_run_to_cancel(self, logic) -> None:
        svc = FakeInterruptService(due_ids={"int-1"})
        candidates = [{"interrupt_id": "int-1", "run_id": "run-1"}]
        result = logic.sweep_interrupts(candidates, interrupts=svc)
        assert result.runs_to_cancel == [("run-1", "approval-expired")]


class TestStuckRuns:
    def test_flags_stuck_runs_BR7_14(self, logic) -> None:
        """A run past runtimeExpectedBy is ended through the domain rule."""
        svc = FakeRunService(stuck_ids={"run-1"})
        candidates = [{"run_id": "run-1"}, {"run_id": "run-2"}]
        result = logic.sweep_runtime_starts(candidates, runs=svc)
        # The sweep calls sweep_runtime_start for every candidate; the domain
        # rule itself decides whether each is actually past its watchdog.
        assert svc.swept == ["run-1", "run-2"]
        assert result.swept_run_ids == ["run-1", "run-2"]

    def test_one_bad_run_does_not_stop_the_sweep(self, logic) -> None:
        class Flaky(FakeRunService):
            def sweep_runtime_start(self, run_id: str) -> None:
                if run_id == "run-2":
                    raise RuntimeError("transient")
                super().sweep_runtime_start(run_id)

        svc = Flaky(stuck_ids=set())
        result = logic.sweep_runtime_starts(
            [{"run_id": "run-1"}, {"run_id": "run-2"}, {"run_id": "run-3"}], runs=svc
        )
        assert svc.swept == ["run-1", "run-3"]
        assert result.failed_run_ids == ["run-2"]


class TestNewSweeps:
    """The two sweeps added in Step 18 wiring (answered, executing)."""

    class _AnsweredService:
        def __init__(self, due_ids):
            self._due = due_ids

        def sweep_answered_not_resumed(self, interrupt):
            iid = (
                interrupt["interrupt_id"] if isinstance(interrupt, dict) else interrupt.interrupt_id
            )
            if iid in self._due:

                class _Outcome:
                    run_terminal_reason = "resume-expired"
                    interrupt_status = "answered"

                return _Outcome()
            return None

    class _ActionService:
        def __init__(self, swept_ids):
            self._swept = swept_ids
            self.seen = []

        def sweep_executing_after_run_end(self, action, *, run_ended_at):
            aid = action["action_id"] if isinstance(action, dict) else action.action_id
            self.seen.append((aid, run_ended_at))
            return aid in self._swept

    def test_answered_not_resumed_names_run_to_cancel_BR10_13(self, logic) -> None:
        svc = self._AnsweredService(due_ids={"int-1"})
        candidates = [
            {"interrupt_id": "int-1", "run_id": "run-1"},
            {"interrupt_id": "int-2", "run_id": "run-2"},
        ]
        result = logic.sweep_answered_not_resumed(candidates, interrupts=svc)
        assert result.runs_to_cancel == [("run-1", "resume-expired")]

    def test_answered_sweep_one_bad_row_continues(self, logic) -> None:
        class Flaky(self._AnsweredService):
            def sweep_answered_not_resumed(self, interrupt):
                iid = interrupt["interrupt_id"]
                if iid == "int-2":
                    raise RuntimeError("transient")
                return super().sweep_answered_not_resumed(interrupt)

        svc = Flaky(due_ids={"int-1", "int-3"})
        result = logic.sweep_answered_not_resumed(
            [
                {"interrupt_id": "int-1", "run_id": "run-1"},
                {"interrupt_id": "int-2", "run_id": "run-2"},
                {"interrupt_id": "int-3", "run_id": "run-3"},
            ],
            interrupts=svc,
        )
        assert result.failed_interrupt_ids == ["int-2"]
        assert ("run-1", "resume-expired") in result.runs_to_cancel
        assert ("run-3", "resume-expired") in result.runs_to_cancel

    def test_executing_action_sweep_BR9_9(self, logic) -> None:
        svc = self._ActionService(swept_ids={"act-1"})
        candidates = [
            {"action": {"action_id": "act-1"}, "run_ended_at": "2026-10-25T00:00:00Z"},
            {"action": {"action_id": "act-2"}, "run_ended_at": "2026-10-25T00:00:00Z"},
        ]
        result = logic.sweep_executing_actions(candidates, actions=svc)
        # The sweep is driven for every candidate; the domain rule decides.
        assert svc.seen == [
            ("act-1", "2026-10-25T00:00:00Z"),
            ("act-2", "2026-10-25T00:00:00Z"),
        ]
        assert result.swept_action_ids == ["act-1"]

    def test_executing_action_one_bad_row_continues(self, logic) -> None:
        class Flaky(self._ActionService):
            def sweep_executing_after_run_end(self, action, *, run_ended_at):
                if action["action_id"] == "act-2":
                    raise RuntimeError("transient")
                return super().sweep_executing_after_run_end(action, run_ended_at=run_ended_at)

        svc = Flaky(swept_ids={"act-1", "act-3"})
        result = logic.sweep_executing_actions(
            [
                {"action": {"action_id": "act-1"}, "run_ended_at": "t"},
                {"action": {"action_id": "act-2"}, "run_ended_at": "t"},
                {"action": {"action_id": "act-3"}, "run_ended_at": "t"},
            ],
            actions=svc,
        )
        assert result.failed_action_ids == ["act-2"]
        assert result.swept_action_ids == ["act-1", "act-3"]


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_expiry_job_handler", None)
            sys.modules.pop("agents_expiry_job_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_runs_all_five_sweeps(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        calls: list[str] = []
        monkeypatch.setattr(handler_module, "_sweep_interrupts", lambda: calls.append("interrupts"))
        monkeypatch.setattr(handler_module, "_sweep_runtime_starts", lambda: calls.append("runs"))
        monkeypatch.setattr(
            handler_module, "_sweep_executing_actions", lambda: calls.append("actions")
        )
        monkeypatch.setattr(
            handler_module, "_sweep_answered_not_resumed", lambda: calls.append("answered")
        )
        monkeypatch.setattr(handler_module, "_sweep_reconcile", lambda: calls.append("reconcile"))
        result = handler_module.handler({}, lambda_context)
        assert calls == ["interrupts", "answered", "runs", "actions", "reconcile"]
        assert result["status"] == "ok"

    def test_handler_real_path_reads_due_pointers_from_moto(
        self, handler_module, agents_backend, monkeypatch, lambda_context
    ) -> None:
        """The handler's REAL candidate reads run against the moto table (not a stub).

        Writes an open-interrupt due pointer and the interrupt it points at
        through the Fabric repositories, then drives the handler with a fake
        InterruptService. The handler's ``_open_interrupt_candidates`` reads the
        ``FABRIC#DUE#INTERRUPT`` partition and resolves the interrupt by id via
        GSI1 — the exact production read path — and the pure sweep expires it.
        """
        import infra.fabric_repositories as fr
        from domain.models import InterruptKind, InterruptStatus, RunInterrupt

        due_repo = fr.DueRepository(table=agents_backend)
        interrupt_repo = fr.InterruptRepository(table=agents_backend)

        interrupt = RunInterrupt(
            interrupt_id="int-due",
            tenant_id="t-1",
            run_id="run-1",
            root_run_id="run-1",
            kind=InterruptKind.APPROVAL,
            message="approve?",
            url="https://x",
            approver_rule={},
            opened_at="2020-01-01T00:00:00Z",
            expires_at="2020-01-01T00:00:00Z",  # long past
            status=InterruptStatus.OPEN,
        )
        interrupt_repo.put(interrupt)
        due_repo.put_pointer(
            fr.DUE_OPEN_INTERRUPT_PK,
            due_at="2020-01-01T00:00:00Z",
            tenant_id="t-1",
            item_id="int-due",
        )

        expired: list[str] = []

        class _FakeInterruptService:
            def expire_if_due(self, loaded):
                expired.append(loaded.interrupt_id)

                class _Outcome:
                    run_terminal_reason = "approval-expired"
                    interrupt_status = "expired"

                return _Outcome()

        monkeypatch.setattr(handler_module, "_interrupt_service", lambda: _FakeInterruptService())
        # Point the handler's repositories at the moto-backed table.
        monkeypatch.setattr(
            handler_module, "_due_repo", lambda: fr.DueRepository(table=agents_backend)
        )
        monkeypatch.setattr(
            handler_module,
            "_interrupt_repo",
            lambda: fr.InterruptRepository(table=agents_backend),
        )

        handler_module._sweep_interrupts()
        assert expired == ["int-due"]
