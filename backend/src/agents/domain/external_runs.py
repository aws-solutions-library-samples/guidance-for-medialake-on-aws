"""External MCP client runs.

An external client (the external public client, through the external gateway)
works inside one **external run** per tenant, user and client, taken from the
verified token (never an MCP session id). The interceptor binds every
call to it:

- An open external run for the key is reused; otherwise one opens, running
  at once, with the signed-in user as actor, the tenant's external
  permission cap and the token's teams kept to the tenant's.
- It ends after 8 idle hours (the timer stops while a child run is open) or 7
  days from opening, whichever is first. An idle end completes with
  ``idle-timeout``; the lifetime end completes with ``lifetime-cap`` and
  cancels every open child (their own children get ``parent-cancelled``).
- Children stay reachable across external runs of the same key.
- Teams follow the token: refreshed only when the ``custom:teams`` claim
  changes; a failed refresh refuses the call (fail closed).
- An external run is never paused: a gated direct call opens its
  interrupt on the run without changing its status.

The "at most one open per key" rule holds through a current-run pointer the
repository swaps conditionally.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

#: The three agent-run tools every external client sees.
EXTERNAL_RUN_TOOLS: tuple[str, ...] = ("start_agent_run", "get_agent_run", "respond_to_agent_run")

IDLE_SECONDS = 8 * 3600
LIFETIME_SECONDS = 7 * 24 * 3600
#: At most 20 open external runs per tenant; the 21st key is refused.
MAX_OPEN_EXTERNAL_RUNS = 20

_TERMINAL = frozenset({"completed", "failed", "cancelled", "partial", "outcome-unknown"})


@dataclass(frozen=True)
class ExternalKey:
    tenant_id: str
    user_id: str
    client_id: str

    def as_tuple(self) -> tuple[str, str, str]:
        return (self.tenant_id, self.user_id, self.client_id)


class ExternalRunPort(Protocol):
    def get(self, run_id: str) -> Any: ...
    def put(self, run: Any) -> None: ...
    def children_of(self, run_id: str) -> list[Any]: ...
    def current_external(self, key: ExternalKey) -> str | None: ...
    def current_externals(self, tenant_id: str) -> list[str]: ...
    def swap_current_external(
        self, key: ExternalKey, run_id: str, previous: str | None
    ) -> bool: ...


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _fmt(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def external_expires_at(opened_at: str, last_call_at: str, *, child_open: bool) -> str:
    """The earlier of the idle end (not while a child is open) and the lifetime end."""
    lifetime_end = _parse(opened_at) + timedelta(seconds=LIFETIME_SECONDS)
    if child_open:
        return _fmt(lifetime_end)
    return _fmt(min(lifetime_end, _parse(last_call_at) + timedelta(seconds=IDLE_SECONDS)))


def pauses_run(kind: str) -> bool:
    """An interrupt pauses its run, except on an external run."""
    return kind != "external"


def _status(run: Any) -> str:
    return getattr(run.status, "value", run.status)


class ExternalRuns:
    def __init__(
        self,
        *,
        runs: ExternalRunPort,
        clock: Any,
        ids: Any,
        keep_to_tenant_teams: Callable[[list[str]], list[str]],
        policy_snapshot_id: str,
    ) -> None:
        self.runs = runs
        self.clock = clock
        self.ids = ids
        self.keep = keep_to_tenant_teams
        self.policy_snapshot_id = policy_snapshot_id

    # -- bind: open or reuse the external run ----------------------------
    def bind(
        self, key: ExternalKey, *, token_teams: list[str], permission_cap: list[str] | None
    ) -> Any:
        """The open external run for the key (opening one when needed), with
        its idle timer reset and its teams brought up to the token's."""
        now = self.clock.now_iso()
        current_id = self.runs.current_external(key)
        run = self.runs.get(current_id) if current_id else None
        if run is not None and _status(run) not in _TERMINAL and not self._ended(run, now):
            self._refresh_teams(run, token_teams, now)
            run.external = {**run.external, "last_call_at": now}
            run.expires_at = external_expires_at(
                run.started_at, now, child_open=self._child_open(run.run_id)
            )
            self.runs.put(run)
            return run
        self._require_slot(key.tenant_id, now)
        fresh = self._open(key, token_teams=token_teams, permission_cap=permission_cap, now=now)
        if not self.runs.swap_current_external(key, fresh.run_id, current_id):
            # Another call opened one first; use it (at most one per key).
            winner = self.runs.get(self.runs.current_external(key))
            if winner is not None:
                return winner
        self.runs.put(fresh)
        return fresh

    def _require_slot(self, tenant_id: str, now: str) -> None:
        """Refuse a new external run when the tenant has 20 open.

        Each current-run pointer names one key's run; a run whose time is up is
        closed here, which frees its slot. The open runs keep working.
        """
        from .errors import FabricError, FabricErrorCode

        open_count = 0
        for run_id in self.runs.current_externals(tenant_id):
            run = self.runs.get(run_id)
            if run is None or _status(run) in _TERMINAL or self._ended(run, now):
                continue
            open_count += 1
            if open_count >= MAX_OPEN_EXTERNAL_RUNS:
                raise FabricError(
                    FabricErrorCode.LIMIT_EXCEEDED,
                    f"this tenant already has {MAX_OPEN_EXTERNAL_RUNS} open external runs, "
                    "the most allowed; one frees when a client goes idle",
                )

    def _child_open(self, run_id: str) -> bool:
        return any(_status(c) not in _TERMINAL for c in self.runs.children_of(run_id))

    def _ended(self, run: Any, now: str) -> bool:
        """Close the run when its time is up; True when it was closed."""
        lifetime_end = _parse(run.started_at) + timedelta(seconds=LIFETIME_SECONDS)
        if _parse(now) >= lifetime_end:
            self._close(run, "lifetime-cap", now)
            self._cancel_children(run.run_id, "lifetime-cap", now)
            return True
        if self._child_open(run.run_id):
            return False
        last = str((run.external or {}).get("last_call_at") or run.started_at)
        if _parse(now) >= _parse(last) + timedelta(seconds=IDLE_SECONDS):
            self._close(run, "idle-timeout", now)
            return True
        return False

    def _close(self, run: Any, reason: str, now: str) -> None:
        from .models import RunStatus

        run.status = RunStatus.COMPLETED
        run.terminal_reason = reason
        run.ended_at = now
        self.runs.put(run)

    def _cancel_children(self, run_id: str, reason: str, now: str) -> None:
        from .models import RunStatus

        for child in self.runs.children_of(run_id):
            if _status(child) in _TERMINAL:
                continue
            child.status = RunStatus.CANCELLED
            child.terminal_reason = reason
            child.ended_at = now
            self.runs.put(child)
            self._cancel_children(child.run_id, "parent-cancelled", now)

    def _refresh_teams(self, run: Any, token_teams: list[str], now: str) -> None:
        claim = sorted(token_teams)
        if (run.external or {}).get("teams_claim") == claim:
            return
        kept = self.keep(list(token_teams))  # raises: the call is refused (fail closed)
        run.teams = {"team_ids": kept, "source": "token-claim", "taken_at": now}
        run.external = {**(run.external or {}), "teams_claim": claim}

    def _open(
        self,
        key: ExternalKey,
        *,
        token_teams: list[str],
        permission_cap: list[str] | None,
        now: str,
    ) -> Any:
        from .models import Run, RunKind, RunStatus
        from .runs import AGENT_TASK_PERMISSION_SET

        run_id = self.ids.new_id("run")
        cap = (
            {"permissions": list(permission_cap), "source": "external-cap"}
            if permission_cap is not None
            else {"permissions": list(AGENT_TASK_PERMISSION_SET), "source": "agent-task"}
        )
        return Run(
            run_id=run_id,
            tenant_id=key.tenant_id,
            kind=RunKind.EXTERNAL,
            status=RunStatus.RUNNING,  # external run created running
            actor={"type": "user", "id": key.user_id, "on_behalf_of": None},
            root_run_id=run_id,
            root_run_kind=RunKind.EXTERNAL,
            depth=0,
            remaining_delegation_depth=3,
            policy_snapshot_id=self.policy_snapshot_id,
            cap=cap,
            teams={
                "team_ids": self.keep(list(token_teams)),
                "source": "token-claim",
                "taken_at": now,
            },
            memory_enabled=False,
            trace_id=self.ids.new_id("trace"),
            correlation_id=self.ids.new_id("corr"),
            expires_at=external_expires_at(now, now, child_open=False),
            started_at=now,
            external={
                "client_id": key.client_id,
                "last_call_at": now,
                "teams_claim": sorted(token_teams),
            },
        )

    # -- child reachability ----------------------------------------------
    def child_reachable(self, key: ExternalKey, child_run_id: str) -> bool:
        """A child under any external run of the same tenant, user and client."""
        child = self.runs.get(child_run_id)
        if child is None or child.tenant_id != key.tenant_id:
            return False
        root = self.runs.get(child.root_run_id) if child.root_run_id != child.run_id else child
        return (
            root is not None
            and getattr(root.kind, "value", root.kind) == "external"
            and root.actor.get("id") == key.user_id
            and (root.external or {}).get("client_id") == key.client_id
        )
