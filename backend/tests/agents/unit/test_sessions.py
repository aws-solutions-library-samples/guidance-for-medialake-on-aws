"""Sessions, history and model choice (tests first).

Exercises ``SessionService`` (``backend/src/agents/domain/sessions.py``
[assumption: path]): chat ownership, canonical history as Media Lake message
records with large payloads kept in the run store, deletion, and memory scope.

The service is a *pure* domain service: repositories, the clock, the run store
(large payloads) and the model catalogue are injected as protocols. No AWS
imports, no boto3 (AGENTS.md domain rule).

Tests first per the custom Testing Contract: a failing test, then the service
that makes it pass.

"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import sessions as s  # noqa: E402

# -----------------------------------------------------------------------------
# Test doubles — in-memory implementations of the injected protocols.
# -----------------------------------------------------------------------------


class FixedClock:
    """A monotonically advancing clock the service injects for timestamps."""

    def __init__(self, start: str = "2026-10-25T00:00:00Z") -> None:
        self._now = start
        self.calls = 0

    def now(self) -> str:
        self.calls += 1
        return self._now

    def set(self, value: str) -> None:
        self._now = value


@dataclass
class FakeSessionRepository:
    sessions: dict[str, m.FabricSession] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)

    def get(self, tenant_id: str, session_id: str) -> m.FabricSession | None:
        found = self.sessions.get(session_id)
        if found is None or found.tenant_id != tenant_id:
            return None
        return found

    def put(self, session: m.FabricSession) -> None:
        self.sessions[session.session_id] = session

    def delete(self, tenant_id: str, session_id: str) -> None:
        self.deleted.append(session_id)
        self.sessions.pop(session_id, None)


@dataclass
class FakeMessageRepository:
    messages: dict[str, list[m.FabricMessage]] = field(default_factory=dict)
    deleted_sessions: list[str] = field(default_factory=list)

    def list(self, session_id: str) -> list[m.FabricMessage]:
        return list(self.messages.get(session_id, []))

    def append(self, message: m.FabricMessage) -> None:
        self.messages.setdefault(message.session_id, []).append(message)

    def delete_for_session(self, session_id: str) -> None:
        self.deleted_sessions.append(session_id)
        self.messages.pop(session_id, None)


@dataclass
class FakeRunStore:
    """Stores large message-part bodies out of the record."""

    bodies: dict[str, bytes] = field(default_factory=dict)
    puts: list[tuple[str, str]] = field(default_factory=list)

    def put_body(self, *, tenant_id: str, run_id: str, body: bytes) -> dict[str, Any]:
        import hashlib

        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        ref = f"TENANT#{tenant_id}#RUN#{run_id}/body/{digest}"
        self.bodies[ref] = body
        self.puts.append((tenant_id, run_id))
        return {
            "ref": ref,
            "digest": digest,
            "sizeBytes": len(body),
            "truncated": False,
        }


@dataclass
class FakeMemoryProjector:
    """Projects messages into AgentCore Memory and deletes projected events."""

    projected: list[tuple[str, int]] = field(default_factory=list)
    deleted_sessions: list[str] = field(default_factory=list)
    actors: list[str] = field(default_factory=list)

    def project(self, *, message: m.FabricMessage, actor_id: str) -> None:
        self.projected.append((message.session_id, message.sequence))
        self.actors.append(actor_id)

    def delete_for_session(self, session_id: str) -> None:
        self.deleted_sessions.append(session_id)


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def sessions_repo() -> FakeSessionRepository:
    return FakeSessionRepository()


@pytest.fixture
def messages_repo() -> FakeMessageRepository:
    return FakeMessageRepository()


@pytest.fixture
def run_store() -> FakeRunStore:
    return FakeRunStore()


@pytest.fixture
def memory() -> FakeMemoryProjector:
    return FakeMemoryProjector()


@pytest.fixture
def service(
    sessions_repo: FakeSessionRepository,
    messages_repo: FakeMessageRepository,
    run_store: FakeRunStore,
    memory: FakeMemoryProjector,
    clock: FixedClock,
) -> s.SessionService:
    return s.SessionService(
        sessions=sessions_repo,
        messages=messages_repo,
        run_store=run_store,
        memory=memory,
        clock=clock,
    )


def _seed_session(
    repo: FakeSessionRepository,
    *,
    session_id: str = "s-1",
    tenant_id: str = "t-1",
    user_id: str = "u-1",
    agent_id: str = "a-1",
) -> m.FabricSession:
    session = m.FabricSession(
        session_id=session_id,
        tenant_id=tenant_id,
        user_id=user_id,
        agent_id=agent_id,
        title="Chat",
        created_at="2026-10-25T00:00:00Z",
        updated_at="2026-10-25T00:00:00Z",
    )
    repo.put(session)
    return session


def _text_part(text: str = "hi") -> dict[str, Any]:
    return {"id": "p1", "type": "text", "version": "1.0.0", "payload": {"text": text}}


# -----------------------------------------------------------------------------
# Chat ownership
# -----------------------------------------------------------------------------


def test_chat_ownership_BR23_1(service, sessions_repo):
    """A chat belongs to the user who created it; another caller sees
    404 NOT_FOUND, and the service behaves as if it does not exist."""
    _seed_session(sessions_repo, user_id="u-1")

    owner = service.get_session(tenant_id="t-1", user_id="u-1", session_id="s-1")
    assert owner.session_id == "s-1"

    # A different user in the same tenant.
    with pytest.raises(s.SessionNotFound):
        service.get_session(tenant_id="t-1", user_id="u-2", session_id="s-1")

    # A different tenant, same user id.
    with pytest.raises(s.SessionNotFound):
        service.get_session(tenant_id="t-9", user_id="u-1", session_id="s-1")

    # The refusal carries the NOT_FOUND code the API surface returns.
    try:
        service.get_session(tenant_id="t-1", user_id="u-2", session_id="s-1")
    except s.SessionNotFound as err:
        assert err.code == s.NOT_FOUND


# -----------------------------------------------------------------------------
# Canonical history, append-only, model recorded on assistant
# -----------------------------------------------------------------------------


def test_canonical_history_records_BR23_2(service, sessions_repo, messages_repo, clock):
    """Media Lake message records are the canonical history.
    User messages come from run start/input; assistant messages come from
    ingest and record the model profile that answered; sequence is contiguous
    and append-only."""
    _seed_session(sessions_repo)

    user_msg = service.append_user_message(
        tenant_id="t-1",
        user_id="u-1",
        session_id="s-1",
        run_id="r-1",
        parts=[_text_part("hello")],
    )
    assert user_msg.sequence == 0
    assert user_msg.role == "user"

    assistant_msg = service.ingest_message(
        tenant_id="t-1",
        session_id="s-1",
        run_id="r-1",
        role="assistant",
        parts=[_text_part("hi there")],
        model_profile_id="mp-1",
    )
    assert assistant_msg.sequence == 1
    assert assistant_msg.role == "assistant"
    # The answering model is recorded on the assistant message.
    assert assistant_msg.model_profile_id == "mp-1"

    history = service.list_messages(tenant_id="t-1", user_id="u-1", session_id="s-1")
    assert [msg.sequence for msg in history] == [0, 1]
    # messageCount tracks the canonical history.
    session = service.get_session(tenant_id="t-1", user_id="u-1", session_id="s-1")
    assert session.message_count == 2
    # updatedAt moves on every new message (orders the chat list).
    assert session.updated_at == clock.now()


def test_canonical_history_is_owner_scoped(service, sessions_repo, messages_repo):
    """Listing history for a non-owner is a 404, not a leak."""
    _seed_session(sessions_repo)
    service.append_user_message(
        tenant_id="t-1", user_id="u-1", session_id="s-1", run_id="r-1", parts=[_text_part()]
    )
    with pytest.raises(s.SessionNotFound):
        service.list_messages(tenant_id="t-1", user_id="u-2", session_id="s-1")


# -----------------------------------------------------------------------------
# (SessionService part) — large payloads go to the run store
# -----------------------------------------------------------------------------


def test_large_payload_in_run_store(service, sessions_repo, run_store, messages_repo):
    """A message part at most 64 KB stays inline; a larger part's
    body is stored under the run's own tenant and run, and the part keeps a
    reference (digest, sizeBytes) instead of the inline payload."""
    _seed_session(sessions_repo)

    # Inline: under the 64 KB limit.
    small = service.ingest_message(
        tenant_id="t-1",
        session_id="s-1",
        run_id="r-1",
        role="assistant",
        parts=[_text_part("x" * 10)],
        model_profile_id="mp-1",
    )
    assert small.parts[0]["payload"] == {"text": "x" * 10}
    assert "resultRef" not in small.parts[0]
    assert run_store.puts == []

    # Over the limit: body stored by reference.
    big_text = "y" * (s.MAX_INLINE_PART_BYTES + 1)
    big_part = {
        "id": "p2",
        "type": "tool.result",
        "version": "1.0.0",
        "payload": {"text": big_text},
    }
    big = service.ingest_message(
        tenant_id="t-1",
        session_id="s-1",
        run_id="r-1",
        role="tool",
        parts=[big_part],
        model_profile_id=None,
    )
    stored = big.parts[0]
    # The inline payload is replaced by a reference under the run store.
    assert "payload" not in stored or stored.get("payload") in (None, {})
    assert "resultRef" in stored
    ref = stored["resultRef"]
    assert ref["sizeBytes"] == len(big_text.encode("utf-8"))
    assert ref["digest"].startswith("sha256:")
    assert "TENANT#t-1#RUN#r-1" in ref["ref"]
    assert run_store.puts == [("t-1", "r-1")]


# -----------------------------------------------------------------------------
# Deletion
# -----------------------------------------------------------------------------


def test_session_deletion_BR23_4(service, sessions_repo, messages_repo, memory):
    """Deleting a chat deletes its messages and its projected memory
    events. A non-owner delete is a 404 and deletes nothing."""
    _seed_session(sessions_repo)
    service.append_user_message(
        tenant_id="t-1", user_id="u-1", session_id="s-1", run_id="r-1", parts=[_text_part()]
    )

    # A non-owner cannot delete.
    with pytest.raises(s.SessionNotFound):
        service.delete_session(tenant_id="t-1", user_id="u-2", session_id="s-1")
    assert sessions_repo.deleted == []
    assert messages_repo.deleted_sessions == []

    service.delete_session(tenant_id="t-1", user_id="u-1", session_id="s-1")
    assert sessions_repo.deleted == ["s-1"]
    assert messages_repo.deleted_sessions == ["s-1"]
    assert memory.deleted_sessions == ["s-1"]


# -----------------------------------------------------------------------------
# Memory scope / projection
# -----------------------------------------------------------------------------


def test_memory_scope_BR23_5(service, sessions_repo, memory):
    """When the run's pinned memory switch is on, messages are projected
    with an actor id built from the verified tenant, user and agent; when off,
    nothing is projected."""
    _seed_session(sessions_repo, tenant_id="t-1", user_id="u-1", agent_id="a-1")

    # Memory on: projected with a composed actor id.
    service.ingest_message(
        tenant_id="t-1",
        session_id="s-1",
        run_id="r-1",
        role="assistant",
        parts=[_text_part("remembered")],
        model_profile_id="mp-1",
        memory_on=True,
    )
    assert memory.projected == [("s-1", 0)]
    actor = memory.actors[0]
    assert "t-1" in actor and "u-1" in actor and "a-1" in actor

    # Memory off: nothing projected.
    service.ingest_message(
        tenant_id="t-1",
        session_id="s-1",
        run_id="r-1",
        role="assistant",
        parts=[_text_part("forgotten")],
        model_profile_id="mp-1",
        memory_on=False,
    )
    assert memory.projected == [("s-1", 0)]
