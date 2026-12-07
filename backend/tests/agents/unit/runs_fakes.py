"""Shared in-memory fakes and request builders for the RunService tests.

Not a test module (no ``test_`` prefix). RunService is pure domain logic, so
these fakes stand in for the repositories, clock, id factory and rates port
that the service has injected. No AWS, no I/O.

"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import runs as r  # noqa: E402


# --------------------------------------------------------------------------- clock
class FakeClock:
    def __init__(self, now: str) -> None:
        self._now = now

    def now_iso(self) -> str:
        return self._now

    def set(self, now: str) -> None:
        self._now = now


# --------------------------------------------------------------------------- id factory
class SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self, prefix: str = "id") -> str:
        self._n += 1
        return f"{prefix}-{self._n}"


# --------------------------------------------------------------------------- repos
class RunRepo:
    """In-memory run store. ``put_actor`` / ``put_tombstone`` seed documents-route
    fixtures the service reads back."""

    def __init__(self) -> None:
        self._runs: dict[str, m.Run] = {}
        self._actors: dict[str, dict[str, str]] = {}
        self._tombstones: dict[str, dict[str, str]] = {}

    def put(self, run: m.Run) -> None:
        self._runs[run.run_id] = run

    def get(self, run_id: str) -> m.Run | None:
        return self._runs.get(run_id)

    def all(self) -> list[m.Run]:
        return list(self._runs.values())

    def children_of(self, parent_run_id: str) -> list[m.Run]:
        return [run for run in self._runs.values() if run.parent_run_id == parent_run_id]

    # Documents-route fixtures ------------------------------------------------
    def put_actor(self, run_id: str, *, actor_id: str, tenant_id: str) -> None:
        self._actors[run_id] = {"actor_id": actor_id, "tenant_id": tenant_id}

    def actor_of(self, run_id: str) -> dict[str, str] | None:
        return self._actors.get(run_id)

    def put_tombstone(self, run_id: str, *, actor_id: str, tenant_id: str) -> None:
        self._tombstones[run_id] = {"actor_id": actor_id, "tenant_id": tenant_id}

    def tombstone_of(self, run_id: str) -> dict[str, str] | None:
        return self._tombstones.get(run_id)


class SnapshotRepo:
    def __init__(self) -> None:
        self._snaps: dict[str, m.RegistrySnapshot] = {}

    def put(self, snap: m.RegistrySnapshot) -> None:
        if snap.registry_snapshot_id in self._snaps:
            raise ValueError("registry snapshot is immutable once written")
        self._snaps[snap.registry_snapshot_id] = snap

    def get(self, snapshot_id: str) -> m.RegistrySnapshot | None:
        return self._snaps.get(snapshot_id)

    def all(self) -> list[m.RegistrySnapshot]:
        return list(self._snaps.values())


class SessionRepo:
    def __init__(self) -> None:
        self._sessions: dict[str, m.FabricSession] = {}

    def seed(self, session: m.FabricSession) -> None:
        self._sessions[session.session_id] = session

    def get(self, session_id: str) -> m.FabricSession | None:
        return self._sessions.get(session_id)

    def set_selected(self, session_id: str, model_profile_id: str | None) -> None:
        self._sessions[session_id].selected_model_profile_id = model_profile_id


class PrefRepo:
    def __init__(self) -> None:
        self._defaults: dict[tuple[str, str], str | None] = {}

    def set_default(self, user_id: str, agent_id: str, model_profile_id: str | None) -> None:
        self._defaults[(user_id, agent_id)] = model_profile_id

    def get_default(self, user_id: str, agent_id: str) -> str | None:
        return self._defaults.get((user_id, agent_id))


class ActionRepo:
    def __init__(self) -> None:
        self._actions: dict[str, m.Action] = {}

    def put(self, action: m.Action) -> None:
        self._actions[action.action_id] = action

    def get(self, action_id: str) -> m.Action | None:
        return self._actions.get(action_id)

    def for_run(self, run_id: str) -> list[m.Action]:
        return [a for a in self._actions.values() if a.run_id == run_id]


class InterruptRepo:
    def __init__(self) -> None:
        self._interrupts: dict[str, m.RunInterrupt] = {}

    def put(self, interrupt: m.RunInterrupt) -> None:
        self._interrupts[interrupt.interrupt_id] = interrupt

    def get(self, interrupt_id: str) -> m.RunInterrupt | None:
        return self._interrupts.get(interrupt_id)

    def for_run(self, run_id: str) -> list[m.RunInterrupt]:
        return [i for i in self._interrupts.values() if i.run_id == run_id]


class IdempotencyRepo:
    def __init__(self) -> None:
        self._records: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, scope: str, key: str) -> dict[str, Any] | None:
        return self._records.get((scope, key))

    def put_in_progress(self, scope: str, key: str, *, tenant_id: str, request_hash: str) -> None:
        self._records[(scope, key)] = {
            "status": "in-progress",
            "tenant_id": tenant_id,
            "request_hash": request_hash,
            "result": None,
        }

    def complete(self, scope: str, key: str, *, request_hash: str, result: Any) -> None:
        self._records[(scope, key)] = {
            "status": "completed",
            "request_hash": request_hash,
            "result": result,
        }

    def release(self, scope: str, key: str) -> None:
        self._records.pop((scope, key), None)


# --------------------------------------------------------------------------- deps bundle
@dataclass
class Deps:
    runs: RunRepo
    snapshots: SnapshotRepo
    sessions: SessionRepo
    prefs: PrefRepo
    actions: ActionRepo
    interrupts: InterruptRepo
    idempotency: IdempotencyRepo
    clock: FakeClock
    ids: SeqIds


# --------------------------------------------------------------------------- builders
@dataclass
class _Cfg:
    now: str = "2026-10-25T00:00:00Z"
    healthy_deployment: bool = True
    tenant_allowed_models: list[str] | None = None
    token_teams: list[str] = field(default_factory=lambda: ["team-a"])
    tenant_teams: list[str] | None = None
    teams_lookup_fails: bool = False
    user_groups: list[str] = field(default_factory=lambda: ["team-a"])
    agent_available: bool = True
    chat_max_duration_seconds: int = 300
    model_rate: Decimal | None = Decimal("3")
    pause_on_unattended: bool = True


def build_service(**overrides: Any):
    """Construct a RunService wired to in-memory fakes. Returns (svc, deps)."""
    cfg = _Cfg(**overrides)
    clock = FakeClock(cfg.now)
    ids = SeqIds()
    deps = Deps(
        runs=RunRepo(),
        snapshots=SnapshotRepo(),
        sessions=SessionRepo(),
        prefs=PrefRepo(),
        actions=ActionRepo(),
        interrupts=InterruptRepo(),
        idempotency=IdempotencyRepo(),
        clock=clock,
        ids=ids,
    )
    # Seed a chat session so model-resolution tests have somewhere to clear.
    deps.sessions.seed(
        m.FabricSession(
            session_id="s-1",
            tenant_id="t-1",
            user_id="u-1",
            agent_id="a-1",
            title="Chat",
            created_at=cfg.now,
            updated_at=cfg.now,
        )
    )

    svc = r.RunService(
        runs=deps.runs,
        snapshots=deps.snapshots,
        sessions=deps.sessions,
        prefs=deps.prefs,
        actions=deps.actions,
        interrupts=deps.interrupts,
        idempotency=deps.idempotency,
        clock=clock,
        ids=ids,
        catalog=r.RunCatalog(
            healthy_deployment=cfg.healthy_deployment,
            tenant_allowed_models=cfg.tenant_allowed_models,
            token_teams=cfg.token_teams,
            tenant_teams=cfg.tenant_teams,
            teams_lookup_fails=cfg.teams_lookup_fails,
            user_groups=cfg.user_groups,
            agent_available=cfg.agent_available,
            chat_max_duration_seconds=cfg.chat_max_duration_seconds,
            model_rate=cfg.model_rate,
            pause_on_unattended=cfg.pause_on_unattended,
        ),
    )
    return svc, deps


def chat_start_request(
    *,
    model_profile_id: str | None = "mp-1",
    session_id: str | None = "s-1",
    agent_id: str = "a-1",
) -> r.StartRunRequest:
    return r.StartRunRequest(
        tenant_id="t-1",
        user_id="u-1",
        agent_id=agent_id,
        kind=m.RunKind.CHAT,
        session_id=session_id,
        model_profile_id=model_profile_id,
    )


def task_start_request(
    *,
    principal: str = "agent-task-node",
    role_tenant: str = "t-1",
    triggered_by: str | None = "u-7",
    tools_allowed: list[str] | None = None,
    timeout_seconds: int = 300,
) -> r.TaskRunRequest:
    return r.TaskRunRequest(
        tenant_id="t-1",
        agent_id="a-1",
        principal=principal,
        role_tenant=role_tenant,
        execution_arn="arn:aws:states:us-east-1:123456789012:execution:ml2-prod-sm:exec-1",
        execution_id="exec-1",
        pipeline_id="pipeline-1",
        node_run_id="node-1",
        triggered_by=triggered_by,
        tools_allowed=tools_allowed if tools_allowed is not None else ["s-tool"],
        timeout_seconds=timeout_seconds,
        task_instructions="do the thing",
        task_content="input",
        task_token="tok-1",
    )


def ingest_batch(
    *,
    batch_sequence: int,
    start_sequence: int | None = None,
    first_type: str = "MessageCompleted",
    count: int = 1,
    terminal: str | None = None,
    reason: str | None = None,
) -> r.IngestBatch:
    start = start_sequence if start_sequence is not None else batch_sequence
    events = []
    for i in range(count):
        events.append(
            {
                "sequence": start + i,
                "type": first_type if i == 0 else "MessageCompleted",
                "occurredAt": "2026-10-25T00:00:00Z",
                "traceId": "trace-1",
                "spanId": f"span-{start + i}",
            }
        )
    return r.IngestBatch(
        batch_sequence=batch_sequence,
        events=events,
        terminal=({"status": terminal, "reason": reason} if terminal else None),
    )
