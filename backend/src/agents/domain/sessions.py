"""Agent Fabric SessionService — sessions, canonical history and model choice.

A pure domain service for the chat surface (Session, Message,
SessionToolSelection ownership, UserAgentPreference). It owns:

* chat ownership — a chat belongs to the user who created it; any other caller
  is answered as if it does not exist;
* canonical history — Media Lake message records are the record, append-only,
  with the answering model recorded on assistant messages, and large part
  bodies kept in the run store;
* deletion — deleting a chat deletes its messages and its projected memory
  events;
* memory scope — projection and retrieval run only when the run's pinned memory
  switch is on, with an actor id built from the verified tenant, user and agent;
* model choice — the chat options' model list with the agent and user defaults,
  the user's saved default model per agent,
  and a model change that applies from the next turn.

Design: this is a *pure* domain service with **zero AWS imports and no boto3**
(AGENTS.md domain rule). Every collaborator is injected as a protocol — the
session/message/preference repositories, a clock, the run store (for large
payloads) and the model catalogue. The adapters that implement these protocols
over DynamoDB / S3 / AgentCore Memory are wired later, outside the domain.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from .errors import FabricError, FabricErrorCode, NotFoundError, SharedErrorCode
from .models import (
    FabricMessage,
    FabricSession,
    FabricSessionStatus,
    ModelProfile,
    UserAgentPreference,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterable

# -----------------------------------------------------------------------------
# Constants
# -----------------------------------------------------------------------------

#: A message part is inline up to 64 KiB; a larger body is stored by reference
#: in the run store. The threshold matches the stored payload reference's minimum size
#: minus one: a reference's body is strictly greater than 65 536 bytes.
#: [assumption] A shared Fabric payload constant; belongs in models.py.
MAX_INLINE_PART_BYTES = 64 * 1024

#: The session service answers a non-owner read or write as 404 NOT_FOUND.
NOT_FOUND = SharedErrorCode.NOT_FOUND

# Re-exported so callers can catch the base Fabric error without importing
# errors.py directly.
__all__ = [
    "MAX_INLINE_PART_BYTES",
    "NOT_FOUND",
    "FabricError",
    "FabricErrorCode",
    "SessionNotFound",
    "SessionService",
]


# -----------------------------------------------------------------------------
# Typed refusal
# -----------------------------------------------------------------------------


class SessionNotFound(NotFoundError):
    """A session the caller does not own, or that does not exist."""

    def __init__(self, message: str = "session not found") -> None:
        super().__init__(message)


# -----------------------------------------------------------------------------
# Injected protocols
# -----------------------------------------------------------------------------


@runtime_checkable
class Clock(Protocol):
    """Supplies the ISO-8601 timestamps the service writes."""

    def now(self) -> str: ...


@runtime_checkable
class SessionRepository(Protocol):
    """Stores and reads Session rows, partitioned by tenant."""

    def get(self, tenant_id: str, session_id: str) -> FabricSession | None: ...
    def put(self, session: FabricSession) -> None: ...
    def delete(self, tenant_id: str, session_id: str) -> None: ...
    def list_for_user(self, tenant_id: str, user_id: str) -> list[FabricSession]: ...


@runtime_checkable
class MessageRepository(Protocol):
    """Appends and reads Message rows, grouped with their session."""

    def list(self, session_id: str) -> list[FabricMessage]: ...
    def append(self, message: FabricMessage) -> None: ...
    def delete_for_session(self, session_id: str) -> None: ...


@runtime_checkable
class PreferenceRepository(Protocol):
    """Stores and reads UserAgentPreference rows (the saved default)."""

    def get(self, tenant_id: str, user_id: str, agent_id: str) -> UserAgentPreference | None: ...
    def put(self, pref: UserAgentPreference) -> None: ...
    def delete(self, tenant_id: str, user_id: str, agent_id: str) -> None: ...
    def list_for_user(self, tenant_id: str, user_id: str) -> list[UserAgentPreference]: ...


@runtime_checkable
class RunStore(Protocol):
    """Stores a large message-part body outside the record.

    Returns a PayloadReference-shaped mapping: ``ref`` (a location under the
    run's own tenant and run), ``digest`` (SHA-256), ``sizeBytes`` and
    ``truncated``.
    """

    def put_body(self, *, tenant_id: str, run_id: str, body: bytes) -> dict[str, Any]: ...


@runtime_checkable
class MemoryProjector(Protocol):
    """Projects messages into long-term memory and deletes projected events.

    Scoped per user per agent; the actor id is built by the service from the
    verified tenant, user and agent.
    """

    def project(self, *, message: FabricMessage, actor_id: str) -> None: ...
    def delete_for_session(self, session_id: str) -> None: ...


@runtime_checkable
class ModelCatalogue(Protocol):
    """The models allowed by the tenant, supported by the agent and active.

    This is the model slice of chat options; the effective-tools service
    supplies the server/tool slice separately. ``allowed_for_agent`` already
    applies the tenant allow-list, the agent version's supported set and
    the active filter.
    """

    def allowed_for_agent(self, tenant_id: str, agent_id: str) -> list[ModelProfile]: ...
    def default_for_agent(self, tenant_id: str, agent_id: str) -> str: ...
    def is_allowed(self, tenant_id: str, agent_id: str, model_profile_id: str) -> bool: ...


# -----------------------------------------------------------------------------
# ChatModelOptions — the model slice of ChatOptions
# -----------------------------------------------------------------------------


class ChatModelOptions:
    """The models a user may pick in a chat, with the agent and user defaults.

    A plain value object (not an InternalModel storage row): chat options are a
    computed, convenience-only view, assembled per request and never
    persisted. The API layer merges this with the server/tool slice to build the
    full ``ChatOptions`` response.
    """

    __slots__ = ("default_model_profile_id", "models", "user_default_model_profile_id")

    def __init__(
        self,
        *,
        default_model_profile_id: str,
        user_default_model_profile_id: str | None,
        models: list[dict[str, Any]],
    ) -> None:
        self.default_model_profile_id = default_model_profile_id
        self.user_default_model_profile_id = user_default_model_profile_id
        self.models = models


# -----------------------------------------------------------------------------
# SessionService
# -----------------------------------------------------------------------------


class SessionService:
    """Chat ownership, canonical history, deletion, memory scope and model choice.

    Collaborators are injected as protocols and are each optional: a caller that
    only needs model choice need not wire the run store or the memory projector,
    and vice versa. A method that needs an unwired collaborator raises
    ``RuntimeError`` rather than failing obscurely.
    """

    def __init__(
        self,
        *,
        sessions: SessionRepository,
        clock: Clock,
        messages: MessageRepository | None = None,
        preferences: PreferenceRepository | None = None,
        run_store: RunStore | None = None,
        memory: MemoryProjector | None = None,
        catalogue: ModelCatalogue | None = None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._messages = messages
        self._preferences = preferences
        self._run_store = run_store
        self._memory = memory
        self._catalogue = catalogue

    # -- ownership ------------------------------------------------------------

    def _owned_session(self, *, tenant_id: str, user_id: str, session_id: str) -> FabricSession:
        """Return the session iff the caller owns it, else raise.

        A session read for a non-owner, a wrong tenant, or an id that does not
        exist is answered identically: ``SessionNotFound`` (404), so the two
        cases are indistinguishable to the caller.
        """
        session = self._sessions.get(tenant_id, session_id)
        if session is None or session.user_id != user_id:
            raise SessionNotFound()
        return session

    def get_session(self, *, tenant_id: str, user_id: str, session_id: str) -> FabricSession:
        """Read one owned session."""
        return self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)

    def create_session(
        self,
        *,
        tenant_id: str,
        user_id: str,
        agent_id: str,
        title: str = "",
        session_id: str | None = None,
    ) -> FabricSession:
        """Create a chat owned by the caller.

        ``session_id`` doubles as the AgentCore runtime session id, which needs
        at least 33 characters; a caller-chosen id shorter than that is refused,
        and an id that already exists for another chat is refused rather than
        taken over.
        """
        if session_id is not None and len(session_id) < 33:
            raise ValueError("session_id must be at least 33 characters")
        session_id = session_id or f"sess_{uuid.uuid4().hex}"
        existing = self._sessions.get(tenant_id, session_id)
        if existing is not None:
            if existing.user_id == user_id and existing.agent_id == agent_id:
                return existing  # a retried create answers the same chat
            raise SessionNotFound()
        now = self._clock.now()
        session = FabricSession(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            title=title[:200],
            created_at=now,
            updated_at=now,
        )
        self._sessions.put(session)
        return session

    def list_sessions(
        self, *, tenant_id: str, user_id: str, agent_id: str | None = None
    ) -> list[FabricSession]:
        """The caller's own chats, newest activity first, optionally for one agent."""
        rows = self._sessions.list_for_user(tenant_id, user_id)
        if agent_id:
            rows = [row for row in rows if row.agent_id == agent_id]
        return sorted(rows, key=lambda row: (row.updated_at, row.session_id), reverse=True)

    def update_session(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        title: str | None = None,
        status: FabricSessionStatus | None = None,
    ) -> FabricSession:
        """Rename or archive an owned chat (SessionPatch)."""
        session = self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        changes: dict[str, Any] = {"updated_at": self._clock.now()}
        if title is not None:
            changes["title"] = title[:200]
        if status is not None:
            changes["status"] = status
        updated = session.model_copy(update=changes)
        self._sessions.put(updated)
        return updated

    # -- canonical history ----------------------------------------------------

    def list_messages(
        self, *, tenant_id: str, user_id: str, session_id: str
    ) -> list[FabricMessage]:
        """Return the owned session's canonical history, ordered by sequence."""
        self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        return self._require_messages().list(session_id)

    def append_user_message(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        run_id: str,
        parts: Iterable[dict[str, Any]],
    ) -> FabricMessage:
        """Append a user message from run start / run input.

        User messages are the only ones callers write; assistant and tool
        messages arrive through ``ingest_message`` from the runtime.
        """
        session = self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        return self._append(
            session=session,
            tenant_id=tenant_id,
            run_id=run_id,
            role="user",
            parts=list(parts),
            model_profile_id=None,
            memory_on=False,
        )

    def ingest_message(
        self,
        *,
        tenant_id: str,
        session_id: str,
        run_id: str,
        role: str,
        parts: Iterable[dict[str, Any]],
        model_profile_id: str | None = None,
        memory_on: bool = False,
    ) -> FabricMessage:
        """Append an assistant or tool message from the runtime's ingest.

        Ingest is a runtime-to-service call, not an owner request, so it does not
        carry a user id and does not re-check ownership (the run's own tenant and
        session were pinned at run start). The answering model profile is
        recorded on assistant messages.
        """
        session = self._sessions.get(tenant_id, session_id)
        if session is None:
            raise SessionNotFound()
        return self._append(
            session=session,
            tenant_id=tenant_id,
            run_id=run_id,
            role=role,
            parts=list(parts),
            model_profile_id=model_profile_id,
            memory_on=memory_on,
        )

    def _append(
        self,
        *,
        session: FabricSession,
        tenant_id: str,
        run_id: str,
        role: str,
        parts: list[dict[str, Any]],
        model_profile_id: str | None,
        memory_on: bool,
    ) -> FabricMessage:
        now = self._clock.now()
        sequence = session.message_count
        stored_parts = [
            self._externalize_part(part, tenant_id=tenant_id, run_id=run_id) for part in parts
        ]
        message = FabricMessage(
            session_id=session.session_id,
            sequence=sequence,
            role=role,  # type: ignore[arg-type]  # validated by the pydantic Literal
            parts=stored_parts,
            run_id=run_id,
            model_profile_id=model_profile_id,
            created_at=now,
        )
        self._require_messages().append(message)

        # messageCount tracks the canonical history; updatedAt moves on every new
        # message so the chat list orders by recency.
        updated = session.model_copy(update={"message_count": sequence + 1, "updated_at": now})
        self._sessions.put(updated)

        # Project only when the run's pinned memory switch is on.
        if memory_on and self._memory is not None:
            actor_id = self._memory_actor_id(
                tenant_id=tenant_id, user_id=session.user_id, agent_id=session.agent_id
            )
            self._memory.project(message=message, actor_id=actor_id)

        return message

    def _externalize_part(
        self, part: dict[str, Any], *, tenant_id: str, run_id: str
    ) -> dict[str, Any]:
        """Keep a part inline up to 64 KiB; store a larger body by reference.

        The body stored is the part's ``payload`` encoded as UTF-8 JSON-ish
        bytes; tool parts carry the reference as ``argumentsRef`` (tool.call) or
        ``resultRef`` (tool.result), other parts as ``payloadRef``.
        """
        payload = part.get("payload")
        if payload is None:
            return dict(part)
        body = self._encode_payload(payload)
        if len(body) <= MAX_INLINE_PART_BYTES:
            return dict(part)

        reference = self._require_run_store().put_body(
            tenant_id=tenant_id, run_id=run_id, body=body
        )
        externalized = {k: v for k, v in part.items() if k != "payload"}
        externalized[self._ref_field(part.get("type", ""))] = reference
        return externalized

    @staticmethod
    def _encode_payload(payload: Any) -> bytes:
        if isinstance(payload, (bytes, bytearray)):
            return bytes(payload)
        if isinstance(payload, str):
            return payload.encode("utf-8")
        if isinstance(payload, dict) and isinstance(payload.get("text"), str):
            # Text-bearing parts size by their text, matching the stream adapter.
            return payload["text"].encode("utf-8")
        import json

        return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")

    @staticmethod
    def _ref_field(part_type: str) -> str:
        if part_type == "tool.call":
            return "argumentsRef"
        if part_type == "tool.result":
            return "resultRef"
        return "payloadRef"

    @staticmethod
    def _memory_actor_id(*, tenant_id: str, user_id: str, agent_id: str) -> str:
        """The per-user-per-agent actor id for long-term memory."""
        return f"TENANT#{tenant_id}#USER#{user_id}#AGENT#{agent_id}"

    # -- deletion -------------------------------------------------------------

    def delete_session(self, *, tenant_id: str, user_id: str, session_id: str) -> None:
        """Delete an owned chat, its messages and its projected memory.

        A non-owner delete is a 404 and deletes nothing. Long-term records
        already extracted are not purged here; they expire after AgentCore
        Memory's 90 days.
        """
        self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        self._require_messages().delete_for_session(session_id)
        if self._memory is not None:
            self._memory.delete_for_session(session_id)
        self._sessions.delete(tenant_id, session_id)

    # -- model choice ---------------------------------------------------------

    def get_model_options(
        self, *, tenant_id: str, user_id: str, session_id: str
    ) -> ChatModelOptions:
        """The models slice of chat options.

        Lists the models allowed by the tenant, supported by the agent's default
        version and active, with the agent's default and the user's saved default
        for this agent (null when none). A non-owner read is a 404.
        """
        session = self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        catalogue = self._require_catalogue()
        models = [
            {
                "modelProfileId": profile.model_profile_id,
                "displayName": profile.display_name,
                "modalities": list(profile.modalities),
            }
            for profile in catalogue.allowed_for_agent(tenant_id, session.agent_id)
        ]
        user_default = self._user_default(
            tenant_id=tenant_id, user_id=user_id, agent_id=session.agent_id
        )
        return ChatModelOptions(
            default_model_profile_id=catalogue.default_for_agent(tenant_id, session.agent_id),
            user_default_model_profile_id=user_default,
            models=models,
        )

    def choose_model(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        model_profile_id: str,
        save_as_default: bool = False,
    ) -> FabricSession:
        """Set the chat's model for the next turn, optionally as the user's default.

        The options are a convenience; this still enforces: a model the
        tenant does not allow or the agent does not support is refused with
        ``MODEL_NOT_ALLOWED`` and nothing is saved. On acceptance the
        session's ``selectedModelProfileId`` is set — a run already started keeps
        its model, and the next run of the chat reads the new choice.
        """
        session = self._owned_session(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        catalogue = self._require_catalogue()
        if not catalogue.is_allowed(tenant_id, session.agent_id, model_profile_id):
            raise FabricError(
                FabricErrorCode.MODEL_NOT_ALLOWED,
                f"model {model_profile_id} is not allowed for agent {session.agent_id}",
            )

        now = self._clock.now()
        updated = session.model_copy(
            update={"selected_model_profile_id": model_profile_id, "updated_at": now}
        )
        self._sessions.put(updated)

        if save_as_default:
            self._require_preferences().put(
                UserAgentPreference(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    agent_id=session.agent_id,
                    default_model_profile_id=model_profile_id,
                    updated_at=now,
                )
            )
        return updated

    def list_model_defaults(self, *, tenant_id: str, user_id: str) -> list[UserAgentPreference]:
        """The caller's own saved defaults, newest first, rows with a default
        only (GET /agents/model-defaults)."""
        return self._require_preferences().list_for_user(tenant_id, user_id)

    def clear_model_default(self, *, tenant_id: str, user_id: str, agent_id: str) -> None:
        """Clear the caller's own saved default for one agent.

        Acts only on the caller's own row and applies from the next run; a run
        already started keeps its model.
        """
        self._require_preferences().delete(tenant_id, user_id, agent_id)

    def _user_default(self, *, tenant_id: str, user_id: str, agent_id: str) -> str | None:
        if self._preferences is None:
            return None
        pref = self._preferences.get(tenant_id, user_id, agent_id)
        return pref.default_model_profile_id if pref is not None else None

    # -- wiring guards --------------------------------------------------------

    def _require_messages(self) -> MessageRepository:
        if self._messages is None:
            raise RuntimeError("SessionService requires a message repository for this operation")
        return self._messages

    def _require_run_store(self) -> RunStore:
        if self._run_store is None:
            raise RuntimeError("SessionService requires a run store for large payloads")
        return self._run_store

    def _require_catalogue(self) -> ModelCatalogue:
        if self._catalogue is None:
            raise RuntimeError("SessionService requires a model catalogue for model options")
        return self._catalogue

    def _require_preferences(self) -> PreferenceRepository:
        if self._preferences is None:
            raise RuntimeError("SessionService requires a preference repository")
        return self._preferences
