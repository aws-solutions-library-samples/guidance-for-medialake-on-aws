"""expiry_job worker Lambda entry point.

Runs on a schedule (the expiry-job rule). Four sweeps per invocation, each
reading its due pointers from the Fabric ``FABRIC#DUE#*`` partitions (a Query
``SK <= now``, never a scan — the pointers are written/cleared with the state
change that opens/clears them), loading the real rows through the Fabric
repositories, and driving the owning domain rule:

* open interrupts past ``expiresAt`` → ``InterruptService.expire_if_due``,
 cancelling each expired interrupt's run with the kind's reason;
* runs past ``runtimeExpectedBy`` → ``RunService.sweep_runtime_start``;
* executing actions whose run ended more than 15 minutes ago →
  ``ActionService.sweep_executing_after_run_end``;
* chat runs answered but not resumed by ``expiresAt`` →
  ``InterruptService.sweep_answered_not_resumed``.

The domain rules own the decisions; this handler scans the due pointers and
drives them. Each sweep is best-effort per row so one bad record never stalls
the scan.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import (
        sweep_answered_not_resumed,
        sweep_executing_actions,
        sweep_interrupts,
        sweep_runtime_starts,
    )
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import (  # type: ignore[no-redef]
        sweep_answered_not_resumed,
        sweep_executing_actions,
        sweep_interrupts,
        sweep_runtime_starts,
    )

from shared_utilities import background_middleware
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: How many due pointers one sweep reads per invocation (bounded; the schedule
#: repeats, so a backlog drains over successive runs).
_DUE_PAGE = 200


def _due_repo() -> Any:
    """The Fabric due-pointer repository (one Query per sweep partition)."""
    from infra.fabric_repositories import DueRepository

    return DueRepository()


def _interrupt_repo() -> Any:
    from infra.fabric_repositories import InterruptRepository

    return InterruptRepository()


def _action_repo() -> Any:
    from infra.fabric_repositories import ActionRepository

    return ActionRepository()


def _run_repo() -> Any:
    from infra.fabric_repositories import RunRepository

    return RunRepository()


# -- the sweeps: one due pointer at a time --------------------------------------
#
# Each sweep reads its partition's due pointers, loads the real row and drives
# the domain rule. A pointer is cleared once handled (acted on, or found not to
# apply any more); a row that raised keeps its pointer for the next run. A row
# whose due time moved later gets a new pointer from its own write, so the old
# one is simply cleared.

#: How long an executing action of a still-open run waits before it is checked
#: again (the 15-minute grace counts from the run's end).
_ACTION_RECHECK_SECONDS = 15 * 60


def _count(name: str, value: int, **dims: str) -> None:
    """Publish one catalogue metric (``domain.metrics``) with exactly its dimensions.

    Written as an EMF line, not through Powertools, which adds a ``service``
    dimension the alarms do not read.
    """
    import json
    import sys
    import time

    from domain.metrics import METRIC_NAMESPACE

    sys.stdout.write(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": METRIC_NAMESPACE,
                            "Dimensions": [list(dims)],
                            "Metrics": [{"Name": name, "Unit": "Count"}],
                        }
                    ],
                },
                **dims,
                name: value,
            }
        )
        + "\n"
    )


def _later(seconds: int) -> str:
    from datetime import datetime, timedelta

    now = datetime.fromisoformat(utc_iso().replace("Z", "+00:00"))
    return (now + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _each(pk: str, handle: Any) -> int:
    """Run ``handle(pointer)`` on each due pointer; clear the handled ones."""
    due = _due_repo()
    handled = 0
    for pointer in due.due(pk, now=utc_iso(), limit=_DUE_PAGE):
        # RunService's cascade reads a run's actions and children through ports
        # that take the tenant from the request context; a scheduled job has
        # none, so each row runs under its own tenant.
        set_request_context(RequestContext(tenant_id=pointer.get("tenant_id", "")))
        try:
            handle(pointer)
        except Exception:  # noqa: BLE001 - one bad row never stalls the sweep
            logger.exception(
                "sweep row failed", extra={"pk": pk, "item_id": pointer.get("item_id")}
            )
            continue
        finally:
            clear_request_context()
        due.clear(pk, pointer)
        handled += 1
    return handled


def _run_of(tenant_id: str, run_id: str | None) -> Any:
    return _run_repo().get(run_id, tenant_id=tenant_id) if run_id else None


def _sweep_interrupts() -> None:
    """Expire the due open interrupts and cancel their runs."""
    from infra.fabric_repositories import DUE_OPEN_INTERRUPT_PK

    expired = 0

    def handle(pointer: dict[str, Any]) -> None:
        nonlocal expired
        interrupt = _interrupt_repo().get_by_id(pointer["tenant_id"], pointer["item_id"])
        if interrupt is None:
            return
        result = sweep_interrupts([interrupt], interrupts=_interrupt_service())
        if result.failed_interrupt_ids:
            raise RuntimeError("interrupt expiry failed")
        expired += len(result.expired_interrupt_ids)
        for run_id, reason in result.runs_to_cancel:
            run = _run_of(interrupt.tenant_id, run_id)
            if run is not None and run.ended_at is None:
                _run_service().expire_run(run_id, reason=reason)

    _each(DUE_OPEN_INTERRUPT_PK, handle)
    metrics.add_metric(name="InterruptsExpired", unit=MetricUnit.Count, value=expired)


def _sweep_runtime_starts() -> None:
    """End the runs past their runtime watchdog."""
    from infra.fabric_repositories import DUE_RUNTIME_PK

    def handle(pointer: dict[str, Any]) -> None:
        result = sweep_runtime_starts([{"run_id": pointer["item_id"]}], runs=_run_service())
        if result.failed_run_ids:
            raise RuntimeError("runtime-start sweep failed")

    swept = _each(DUE_RUNTIME_PK, handle)
    metrics.add_metric(name="RunsSweptRuntimeStart", unit=MetricUnit.Count, value=swept)


def _sweep_executing_actions() -> None:
    """End executing actions 15 minutes after their run ended."""
    from infra.fabric_repositories import DUE_EXECUTING_ACTION_PK

    swept = 0

    def handle(pointer: dict[str, Any]) -> None:
        nonlocal swept
        action = _action_repo().get_by_id(pointer["tenant_id"], pointer["item_id"])
        if action is None or action.status.value != "executing":
            return
        run = _run_of(action.tenant_id, action.run_id)
        ended_at = getattr(run, "ended_at", None) if run is not None else action.created_at
        if not ended_at:
            # The run is still open: look again later (the grace counts from its end).
            _due_repo().put_pointer(
                DUE_EXECUTING_ACTION_PK,
                due_at=_later(_ACTION_RECHECK_SECONDS),
                tenant_id=action.tenant_id,
                item_id=action.action_id,
            )
            return
        result = sweep_executing_actions(
            [{"action": action, "run_ended_at": ended_at}], actions=_action_service()
        )
        if result.failed_action_ids:
            raise RuntimeError("executing-action sweep failed")
        if not result.swept_action_ids:
            # Inside the grace: look again when it ends.
            _due_repo().put_pointer(
                DUE_EXECUTING_ACTION_PK,
                due_at=_later(_ACTION_RECHECK_SECONDS),
                tenant_id=action.tenant_id,
                item_id=action.action_id,
            )
            return
        swept += 1

    _each(DUE_EXECUTING_ACTION_PK, handle)
    metrics.add_metric(name="ActionsSweptOutcomeUnknown", unit=MetricUnit.Count, value=swept)
    if swept:
        _count("OutcomeUnknownActions", swept)


def _sweep_answered_not_resumed() -> None:
    """Cancel chat runs answered but not resumed by expiry."""
    from infra.fabric_repositories import DUE_ANSWERED_INTERRUPT_PK

    cancelled = 0

    def handle(pointer: dict[str, Any]) -> None:
        nonlocal cancelled
        interrupt = _interrupt_repo().get_by_id(pointer["tenant_id"], pointer["item_id"])
        if interrupt is None:
            return
        result = sweep_answered_not_resumed([interrupt], interrupts=_interrupt_service())
        if result.failed_interrupt_ids:
            raise RuntimeError("answered sweep failed")
        for run_id, reason in result.runs_to_cancel:
            run = _run_of(interrupt.tenant_id, run_id)
            if run is not None and run.ended_at is None:
                _run_service().expire_run(run_id, reason=reason)
                cancelled += 1

    _each(DUE_ANSWERED_INTERRUPT_PK, handle)
    metrics.add_metric(name="RunsSweptResumeExpired", unit=MetricUnit.Count, value=cancelled)


def _sweep_reconcile() -> None:
    """Close runs and actions with no terminal record 24 h past due."""
    from domain.reconciliation import (
        action_due_at,
        is_run_terminal,
        reconcile_action,
        reconcile_run,
        run_due_at,
    )
    from infra.fabric_repositories import DUE_RECONCILE_PK

    closed = {"run": 0, "action": 0}
    unknown = 0

    def repoint(tenant_id: str, item_id: str, due_at: str, kind: str) -> None:
        if due_at > utc_iso():
            due = _due_repo()
            due.table.put_item(
                Item={
                    **due._pointer_item(DUE_RECONCILE_PK, due_at, tenant_id, item_id),
                    "kind": kind,
                }
            )

    def handle(pointer: dict[str, Any]) -> None:
        nonlocal unknown
        tenant_id, item_id = pointer["tenant_id"], pointer["item_id"]
        now = utc_iso()
        if pointer.get("kind") == "action":
            action = _action_repo().get_by_id(tenant_id, item_id)
            if action is None:
                return
            run = _run_of(tenant_id, action.run_id)
            run_open = run is not None and not is_run_terminal(run)
            done = reconcile_action(action, now=now, run_open=run_open)
            if done is None:
                if run_open or action.status.value in (
                    "proposed",
                    "authorized",
                    "awaiting-approval",
                    "executing",
                ):
                    repoint(tenant_id, item_id, action_due_at(action), "action")
                    if run_open and action_due_at(action) <= now:
                        # Waits for its run: look again with the run's own window.
                        repoint(tenant_id, item_id, run_due_at(run), "action")
                return
            _action_repo().put_action(done)
            closed["action"] += 1
            if done.status.value == "outcome-unknown":
                unknown += 1
            return
        run = _run_repo().get(item_id, tenant_id=tenant_id)
        if run is None:
            return
        done = reconcile_run(run, now=now)
        if done is None:
            if not is_run_terminal(run):
                repoint(tenant_id, item_id, run_due_at(run), "run")
            return
        _run_repo().put(done)
        closed["run"] += 1

    _each(DUE_RECONCILE_PK, handle)
    for target, value in closed.items():
        _count("MissingTerminalRecords", value, Target=target)
        if value:
            logger.warning(
                "reconciled records with no terminal record",
                extra={"target": target, "count": value},
            )
    if unknown:
        _count("OutcomeUnknownActions", unknown)


def sweep_all() -> None:
    """The five sweeps, in an order where each one's result feeds the next."""
    _sweep_interrupts()
    _sweep_answered_not_resumed()
    _sweep_runtime_starts()
    _sweep_executing_actions()
    _sweep_reconcile()


# -- domain-service construction ----------------------------------------------
#
# The scheduled sweeps drive the committed domain services, built from the
# Fabric repositories. Each sweep method used here reads only the service's repo
# and clock; the other ports are required by the constructors but not touched on
# this path, so they are satisfied with inert stubs. A builder per service keeps
# the construction in one place and lets a test inject a fake instead.


class _SystemClock:
    """A ``Clock`` port: the current UTC instant as an ISO-8601 ``Z`` string."""

    def now_iso(self) -> str:
        return utc_iso()

    now = now_iso

    def __call__(self) -> str:
        return utc_iso()


class _InertPort:
    """A do-nothing stand-in for a constructor port a sweep never calls.

    Every attribute access returns a callable that accepts anything and returns
    ``None``, so an unused ``notifier`` / ``resume`` / ``teams`` / ``ids`` /
    ``catalog`` port satisfies its constructor without doing anything. The sweep
    methods used here touch only the repo and clock, so none of these are hit.
    """

    def __getattr__(self, _name: str) -> Any:
        def _noop(*_args: Any, **_kwargs: Any) -> None:
            return None

        return _noop


def _interrupt_service() -> Any:
    """Build the InterruptService from the Fabric repositories (per deploy).

    ``expire_if_due`` and ``sweep_answered_not_resumed`` use only the interrupt
    repo and the clock; notifier/resume/teams are inert here.
    """
    from domain.interrupts import InterruptService

    inert = _InertPort()
    return InterruptService(
        repo=_interrupt_repo(),
        clock=_SystemClock(),
        notifier=inert,
        resume_port=inert,
        teams=inert,
    )


def _run_service() -> Any:
    """Build the RunService from the Fabric repositories (per deploy).

    ``sweep_runtime_start`` uses the run repo, the clock and the cancel cascade
    (which reads the run's children through the same repo); the remaining ports
    are inert on this path.
    """
    from domain.runs import RunService

    inert = _InertPort()
    service = RunService(
        runs=_run_repo(),
        snapshots=inert,
        sessions=inert,
        prefs=inert,
        actions=_action_repo(),
        interrupts=_interrupt_repo(),
        idempotency=inert,
        clock=_SystemClock(),
        ids=inert,
        catalog=inert,
    )
    # Upward cancel; the delegation service is tenant-free for this path.
    service.relay = _relay()
    return service


def _relay() -> Any:
    from infra.delegation_ports import delegation_service

    return delegation_service("platform")


def _action_service() -> Any:
    """Build the ActionService from the Fabric repositories (per deploy)."""
    from domain.actions import ActionService

    return ActionService(repo=_action_repo(), clock=_SystemClock())


@background_middleware(logger, tracer, metrics)
def handler(_event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Run the scheduled sweeps."""
    sweep_all()
    return {"status": "ok"}
