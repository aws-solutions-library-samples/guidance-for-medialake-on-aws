"""Composition root helpers for the run and session routes.

The ``api/routes`` modules are the composition root (AGENTS.md backend rule):
they hand ``infra`` adapters to the committed ``domain`` services. This module
holds the per-request wiring so each route module stays thin and every route
builds the same object graph against the one agents table.

Clock and id factory are real-time adapters here (the domain takes them as
protocols so tests inject deterministic ones).
"""

from __future__ import annotations

import os

from domain.runs import RunService
from domain.sessions import SessionService
from infra.fabric_repositories import (
    ActionRepository,
    IdempotencyRepository,
    InterruptRepository,
    MessageRepository,
    PreferenceRepository,
    RunRepository,
    SessionRepository,
    SnapshotRepository,
)
from infra.run_store import RunStore

from shared_utilities import new_id, utc_iso

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")
RUN_BUCKET = os.environ.get("AGENTS_RUN_BUCKET", "")


class _Clock:
    def now_iso(self) -> str:
        return utc_iso()

    # SessionService's Clock protocol names the method ``now``.
    def now(self) -> str:
        return utc_iso()


class _Ids:
    def new_id(self, prefix: str = "id") -> str:
        return f"{prefix}_{new_id()}"


def run_repository() -> RunRepository:
    return RunRepository(TABLE_NAME)


def run_store() -> RunStore:
    return RunStore(bucket=RUN_BUCKET)


def run_service() -> RunService:
    """Assemble RunService from the committed fabric repositories.

    The run catalog (agent version, policy snapshot, healthy deployment, rates)
    is a start-time concern assembled by ``start_run`` / ``start_task_run`` from
    the registry, policy and router services; the read, lifecycle and ingest
    routes used here do not need it, so a minimal catalog placeholder is passed.
    Full catalog assembly for the start routes is wired by ``run_service_for_run``
    / ``catalog_assembler``.
    """
    service = RunService(
        runs=run_repository(),
        snapshots=SnapshotRepository(TABLE_NAME),
        sessions=SessionRepository(TABLE_NAME),
        prefs=PreferenceRepository(TABLE_NAME),
        actions=ActionRepository(TABLE_NAME),
        interrupts=InterruptRepository(TABLE_NAME),
        idempotency=IdempotencyRepository(TABLE_NAME),
        clock=_Clock(),
        ids=_Ids(),
        catalog=None,  # set per start request; read/lifecycle routes never read it
    )
    service.relay = _delegations(_current_tenant())
    return service


def catalog_assembler(tenant_id: str):
    """The start-time run catalog assembler.

    Imported lazily so the read/lifecycle routes (and their tests) do not pull in
    the rates/teams clients they never use.
    """
    from infra.run_catalog import RunCatalogAssembler

    return RunCatalogAssembler(tenant_id=tenant_id, table_name=TABLE_NAME)


class _TenantSessionReader:
    """The RunService ``sessions`` port: ``get(session_id)`` bound to a tenant.

    ``RunService._resolve_model`` calls ``sessions.get(session_id)`` with a single
    argument (it has no tenant to hand), so this wraps the tenant-scoped
    ``SessionRepository.get(tenant_id, session_id)`` with the request's tenant and
    exposes the ``set_selected`` the refused-choice clear needs.
    """

    def __init__(self, tenant_id: str) -> None:
        self._tenant_id = tenant_id
        self._repo = SessionRepository(TABLE_NAME)

    def get(self, session_id: str):
        return self._repo.get(self._tenant_id, session_id)

    def set_selected(self, session_id: str, model_profile_id: str | None) -> None:
        session = self._repo.get(self._tenant_id, session_id)
        if session is None:
            return
        self._repo.put(session.model_copy(update={"selected_model_profile_id": model_profile_id}))


def run_service_with_catalog(catalog, *, tenant_id: str = "") -> RunService:
    """A RunService bound to a resolved ``RunCatalog`` for a start request.

    Same object graph as ``run_service`` but with the catalog the start routes
    resolve, so ``start_run`` / ``start_task_run`` read the real agent version,
    policy snapshot, healthy deployment and rates rather than a placeholder. When
    a ``tenant_id`` is given the session and snapshot adapters are bound to it, so
    the start works outside a request context too (the domain tests).
    """
    tid = tenant_id or _current_tenant()
    return RunService(
        runs=run_repository(),
        snapshots=SnapshotRepository(TABLE_NAME, tenant_id=tid),
        sessions=_TenantSessionReader(tid),
        prefs=PreferenceRepository(TABLE_NAME),
        actions=ActionRepository(TABLE_NAME),
        interrupts=InterruptRepository(TABLE_NAME),
        idempotency=IdempotencyRepository(TABLE_NAME),
        clock=_Clock(),
        ids=_Ids(),
        catalog=catalog,
    )


def _current_tenant() -> str:
    """The request's tenant, or empty outside a request context."""
    try:
        from shared_utilities import get_current_context

        return get_current_context().tenant_id or ""
    except Exception:  # noqa: BLE001
        return ""


def session_service(tenant_id: str = "") -> SessionService:
    """Assemble SessionService for the message, options and model routes.

    The message repository is tenant-scoped (``for_tenant``) because the agents
    table partitions messages by tenant; the route passes the caller's tenant
    from ``get_current_context()``.
    """
    from infra.run_catalog import ModelCatalogueAdapter

    tid = tenant_id or _current_tenant()
    messages = MessageRepository(TABLE_NAME)
    if tid:
        messages = messages.for_tenant(tid)
    return SessionService(
        sessions=SessionRepository(TABLE_NAME),
        clock=_Clock(),
        messages=messages,
        preferences=PreferenceRepository(TABLE_NAME),
        run_store=run_store(),
        catalogue=ModelCatalogueAdapter(tenant_id=tid, table_name=TABLE_NAME),
    )


def clock() -> _Clock:
    """The service clock (both ``now()`` and ``now_iso()``)."""
    return _Clock()


class _ResumeWorkerPort:
    """InterruptService's resume port: a non-chat run goes to the resume worker.

    A chat run is resumed by its browser (POST /agents/runs/{runId}/input), so
    nothing is sent for it. The queue URL is set by the agents stack; without it
    (a unit test) the dispatch is skipped.
    """

    def resume(self, run_id: str, *, via: str) -> None:
        if via != "resume-worker":
            return
        import os

        from shared_utilities.sqs_send import send_message

        queue_url = os.environ.get("AGENTS_RESUME_QUEUE_URL", "")
        if not queue_url:
            return
        send_message(
            queue_url,
            {"run_id": run_id, "via": "resume-worker"},
            tenant_id=_current_tenant(),
        )


class _NoNotifier:
    """Notifications go through the AgentInterruptOpened bridge, not here."""

    def interrupt_opened(self, interrupt) -> None:  # noqa: ARG002
        return None


class _TenantTeams:
    """InterruptService's member source, bound to the request's tenant."""

    def __init__(self, tenant_id: str) -> None:
        from infra.teams_client import TeamsClient

        self._tenant_id = tenant_id
        self._client = TeamsClient()

    def members(self, team_id: str) -> list[str]:
        return self._client.members(team_id, tenant_id=self._tenant_id)


def interrupt_service(tenant_id: str = ""):
    """InterruptService bound to the Fabric repositories, for answer and resume."""
    from domain.interrupts import InterruptService

    return InterruptService(
        repo=InterruptRepository(TABLE_NAME),
        clock=_Clock(),
        notifier=_NoNotifier(),
        resume_port=_ResumeWorkerPort(),
        teams=_TenantTeams(tenant_id or _current_tenant()),
    )


class _LazyPricing:
    """pricing, built on first use so a batch with no usage reads no rates."""

    def __init__(self) -> None:
        self._client = None

    def price_call(self, **kwargs):
        if self._client is None:
            from infra.pricing_client import PricingClient

            self._client = PricingClient()
        return self._client.price_call(**kwargs)


class _RunStoreOutputs:
    """A task run's answer under its own run-store prefix, as an s3:// URI."""

    def put_output(self, *, tenant_id: str, run_id: str, body: bytes) -> str:
        store = run_store()
        key = RunStore.payload_key(tenant_id, run_id, "output.json")
        store.s3.put_object(
            Bucket=store._bucket, Key=key, Body=body, ContentType="application/json"
        )
        return f"s3://{store._bucket}/{key}"


def ingest_effects(*, tenant_id: str, pricing=None, costs=None, outputs=None):
    """The ingest side effects (messages, interrupts, cost, events) for one tenant."""
    import os

    from domain.actions import ActionService
    from domain.ingest_effects import IngestEffects
    from infra.fabric_repositories import ActionRepository, RunEventRepository

    if costs is None:
        from infra.cost_facts_repository import CostFactsRepository

        costs = CostFactsRepository()
    actions = ActionRepository(TABLE_NAME)
    return IngestEffects(
        tenant_id=tenant_id,
        runs=RunRepository(TABLE_NAME),
        events=RunEventRepository(TABLE_NAME),
        sessions=session_service(tenant_id),
        interrupts=InterruptRepository(TABLE_NAME),
        interrupt_service=interrupt_service(tenant_id),
        actions=actions,
        action_service=ActionService(repo=actions, clock=_Clock()),
        pricing=pricing or _LazyPricing(),
        costs=costs,
        outputs=outputs if outputs is not None else _RunStoreOutputs(),
        ui_base_url=os.environ.get("AGENTS_UI_BASE_URL", ""),
        delegations=_delegations(tenant_id),
    )


def _delegations(tenant_id: str):
    from infra.delegation_ports import delegation_service

    return delegation_service(tenant_id, table_name=TABLE_NAME)


def record_audit(record) -> None:
    """Write one audit record for route work that changes no row.

    Never masks the request's own answer: a failed write is logged and counted.
    """
    try:
        run_repository().record_audits([record])
    except Exception as exc:  # noqa: BLE001 — the audit write must not change the answer
        import logging

        logging.getLogger(__name__).warning(
            "audit write failed", extra={"error": type(exc).__name__}
        )


def audit_content_read(ctx, *, run_id: str, subject_id: str) -> None:
    """One run_content_read per read of another user's run."""
    from datetime import UTC, datetime

    from domain.audit_records import run_content_read

    record_audit(
        run_content_read(
            tenant_id=ctx.tenant_id,
            run_id=run_id,
            reader_id=ctx.user_id,
            subject_id=subject_id,
            correlation_id=getattr(ctx, "correlation_id", "")
            or getattr(ctx, "request_id", "")
            or run_id,
            now=datetime.now(UTC).isoformat(),
        )
    )


def audit_refused_start(ctx, *, agent_id: str, code: str) -> None:
    """A start the run service refused: there is no run row to audit."""
    from datetime import UTC, datetime

    from domain.audit_records import run_start_refused

    record_audit(
        run_start_refused(
            tenant_id=ctx.tenant_id,
            performed_by=ctx.user_id or ctx.principal_id or "agents",
            agent_id=agent_id,
            code=code,
            correlation_id=getattr(ctx, "correlation_id", "")
            or getattr(ctx, "request_id", "")
            or agent_id,
            now=datetime.now(UTC).isoformat(),
        )
    )
