"""OAuth connections.

OAuthConnectionService owns a user's (or a tenant's, or the platform's)
connection to an OAuth provider and the consent attempts that authorize it.
Tokens live only in the AgentCore Identity token vault: Media Lake never sees
the provider's code or a token.

- start: get or create the owner's connection for a server, then open an
  attempt. When ``oauth-scope`` is on the approval list (the run's, or the live
  tenant policy's from the Me page) the attempt waits for the starting user's
  approval and has no sign-in link yet. Otherwise it is ready at once
  with the authorization URL AgentCore Identity returns, for 10 minutes.
- state is ``{attemptId}.{nonce}``; the nonce is single-use and stored only as
  a SHA-256 hash.
- complete: the attempt from state (or, under the fallback, from the
  recorded session reference); the nonce must match and the signed-in user must
  be the starter, else ACTOR_MISMATCH. AgentCore Identity completes the
  session binding; the connection becomes authorized, with an account label
  only when one comes back.
- disconnect marks the connection revoked and forces authentication next time;
  a provider rejection makes it need sign-in again.
- An AgentCore Identity outage is 503 with Retry-After, and leaves no attempt
  half-made.

Pure domain service; every dependency is an injected port. Zero AWS imports.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from .errors import FabricError, FabricErrorCode, SharedErrorCode
from .models import (
    AttemptStatus,
    ConnectionOwnerScope,
    ConnectionStatus,
    OAuthAttempt,
    OAuthConnection,
)

ATTEMPT_LIFETIME = timedelta(minutes=10)
ME_PAGE_APPROVAL_WAIT = timedelta(hours=24)
RETRY_AFTER_SECONDS = 5
AGENTS_INVOKE = "agents:invoke"
AGENTS_MANAGE = "agents:manage"
PLATFORM_AGENTS_MANAGE = "platform.agents:manage"
CONNECT_PAGE = "/agents/connect"


class VaultUnavailable(Exception):
    """AgentCore Identity did not answer."""


@dataclass(frozen=True)
class Caller:
    tenant_id: str
    user_id: str
    permissions: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ServerCredential:
    """What the flow needs of a server's credential profile."""

    server_id: str
    credential_profile_id: str
    kind: str  # user-delegated | m2m | api-key | none
    provider: str
    provider_name: str  # the AgentCore credential provider
    scopes: list[str]


@dataclass
class AttemptView:
    """OAuthAttemptStart."""

    attempt_id: str
    connection_id: str
    status: str
    expires_at: str
    authorization_url: str | None = None
    approval_action_id: str | None = None

    def to_api(self) -> dict[str, Any]:
        view: dict[str, Any] = {
            "attemptId": self.attempt_id,
            "connectionId": self.connection_id,
            "status": self.status,
            "expiresAt": self.expires_at,
        }
        if self.authorization_url and self.status == "ready":
            view["authorizationUrl"] = self.authorization_url
        if self.approval_action_id:
            view["approvalActionId"] = self.approval_action_id
        return view


class ConnectionRepository(Protocol):
    def get_connection(self, connection_id: str) -> OAuthConnection | None: ...
    def find_connection(
        self, *, owner_scope: str, owner_id: str, server_id: str
    ) -> OAuthConnection | None: ...
    def list_connections(self, *, owner_scope: str, owner_id: str) -> list[OAuthConnection]: ...
    def put_connection(self, connection: OAuthConnection) -> None: ...
    def get_attempt(self, attempt_id: str) -> OAuthAttempt | None: ...
    def find_attempt_by_session(self, session_ref: str) -> OAuthAttempt | None: ...
    def find_attempt_by_action(self, action_id: str) -> OAuthAttempt | None: ...
    def put_attempt(self, attempt: OAuthAttempt) -> None: ...


def _hash(nonce: str) -> str:
    return hashlib.sha256(nonce.encode()).hexdigest()


def _iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _error(code: Any, message: str, status: int, **details: Any) -> FabricError:
    return FabricError(code, message, http_status=status, details=details or None)


class OAuthConnectionService:
    def __init__(
        self,
        repo: ConnectionRepository,
        *,
        vault: Any,
        actions: Any,
        profiles: Any,
        clock: Callable[[], str],
        ids: Callable[[], str],
        new_nonce: Callable[[], str],
        approval_list: Callable[[str], list[str]],
    ) -> None:
        self._repo = repo
        self._vault = vault
        self._actions = actions
        self._profiles = profiles
        self._clock = clock
        self._ids = ids
        self._nonce = new_nonce
        self._approval_list = approval_list

    # ------------------------------------------------------------------ owners

    @staticmethod
    def _owner(caller: Caller, owner_scope: str) -> str:
        scope = ConnectionOwnerScope(owner_scope)
        needed = {
            ConnectionOwnerScope.USER: AGENTS_INVOKE,
            ConnectionOwnerScope.TENANT: AGENTS_MANAGE,
            ConnectionOwnerScope.PLATFORM: PLATFORM_AGENTS_MANAGE,
        }[scope]
        if needed not in caller.permissions:
            raise _error(SharedErrorCode.FORBIDDEN, f"this connection needs {needed}", 403)
        return {
            ConnectionOwnerScope.USER: caller.user_id,
            ConnectionOwnerScope.TENANT: caller.tenant_id,
            ConnectionOwnerScope.PLATFORM: "platform",
        }[scope]

    def _owned(self, caller: Caller, connection_id: str) -> OAuthConnection:
        conn = self._repo.get_connection(connection_id)
        if conn is None or conn.tenant_id != caller.tenant_id:
            raise _error(SharedErrorCode.NOT_FOUND, "connection not found", 404)
        try:
            owner = self._owner(caller, conn.owner_scope.value)
        except FabricError:
            raise _error(SharedErrorCode.NOT_FOUND, "connection not found", 404) from None
        if owner != conn.owner_id:
            raise _error(SharedErrorCode.NOT_FOUND, "connection not found", 404)
        return conn

    def list(self, caller: Caller) -> list[OAuthConnection]:
        return self._repo.list_connections(owner_scope="user", owner_id=caller.user_id)

    def get(self, caller: Caller, connection_id: str) -> OAuthConnection:
        return self._owned(caller, connection_id)

    # ------------------------------------------------------------------ start (steps 2-3)

    def _credential(self, server_id: str) -> ServerCredential:
        cred = self._profiles.for_server(server_id)
        if cred is None:
            raise _error(SharedErrorCode.NOT_FOUND, "server not found", 404)
        if cred.kind != "user-delegated":
            raise _error(
                SharedErrorCode.UNPROCESSABLE_ENTITY,
                "only a user-delegated server needs a connection",
                422,
                field="serverId",
            )
        return cred

    def start(
        self,
        caller: Caller,
        *,
        server_id: str,
        owner_scope: str = "user",
        scopes: list[str] | None = None,
        run_id: str | None = None,
        run_interrupt_expires_at: str | None = None,
    ) -> AttemptView:
        owner_id = self._owner(caller, owner_scope)
        cred = self._credential(server_id)
        conn = self._repo.find_connection(
            owner_scope=owner_scope, owner_id=owner_id, server_id=server_id
        )
        if conn is None:
            conn = OAuthConnection(
                connection_id=f"conn-{self._ids()}",
                tenant_id=caller.tenant_id,
                owner_scope=ConnectionOwnerScope(owner_scope),
                owner_id=owner_id,
                server_id=server_id,
                credential_profile_id=cred.credential_profile_id,
                provider=cred.provider,
            )
        return self._open_attempt(
            caller, conn, cred, list(scopes or cred.scopes), run_id, run_interrupt_expires_at
        )

    def reconnect(self, caller: Caller, connection_id: str) -> AttemptView:
        conn = self._owned(caller, connection_id)
        cred = self._credential(conn.server_id or "")
        return self._open_attempt(caller, conn, cred, list(cred.scopes), None, None)

    def _open_attempt(
        self,
        caller: Caller,
        conn: OAuthConnection,
        cred: ServerCredential,
        scopes: list[str],
        run_id: str | None,
        run_interrupt_expires_at: str | None,
    ) -> AttemptView:
        now = _at(self._clock())
        attempt_id = f"att-{self._ids()}"
        attempt = OAuthAttempt(
            attempt_id=attempt_id,
            tenant_id=caller.tenant_id,
            connection_id=conn.connection_id,
            user_id=caller.user_id,
            # Set when the sign-in link is issued; nothing completes before.
            state_hash="",
            requested_scopes=scopes,
            run_id=run_id,
            status=AttemptStatus.READY,
            expires_at=_iso(now + ATTEMPT_LIFETIME),
        )
        if "oauth-scope" in self._approval_list(caller.tenant_id):
            expires = (
                run_interrupt_expires_at
                if run_id and run_interrupt_expires_at
                else _iso(now + ME_PAGE_APPROVAL_WAIT)
            )
            action_id = self._actions.open_scope_action(
                user_id=caller.user_id,
                run_id=run_id,
                connection_id=conn.connection_id,
                scopes=scopes,
                expires_at=expires,
            )
            attempt = attempt.model_copy(
                update={
                    "status": AttemptStatus.AWAITING_APPROVAL,
                    "approval_action_id": action_id,
                    "expires_at": expires,
                }
            )
        else:
            attempt = self._issue(attempt, conn, cred, now)
        self._repo.put_connection(conn)
        self._repo.put_attempt(attempt)
        return self._attempt_view(attempt)

    def _issue(
        self, attempt: OAuthAttempt, conn: OAuthConnection, cred: ServerCredential, now: datetime
    ) -> OAuthAttempt:
        """Ask AgentCore Identity for the sign-in link (session_binding.start).

        The single-use nonce is minted here and only its hash is kept.
        """
        nonce = self._nonce()
        try:
            started = self._vault.start(
                provider_name=cred.provider_name,
                scopes=list(attempt.requested_scopes),
                user_id=attempt.user_id,
                state=f"{attempt.attempt_id}.{nonce}",
                force=conn.force_authentication_next,
            )
        except VaultUnavailable:
            raise _error(
                SharedErrorCode.SERVICE_UNAVAILABLE,
                "sign-in is unavailable right now; try again shortly",
                503,
                retryAfter=RETRY_AFTER_SECONDS,
            ) from None
        return attempt.model_copy(
            update={
                "status": AttemptStatus.READY,
                "authorization_url": started["authorizationUrl"],
                "authorization_url_issued_at": _iso(now),
                "session_binding_ref": started.get("sessionUri"),
                "expires_at": _iso(now + ATTEMPT_LIFETIME),
                "state_hash": _hash(nonce),
            }
        )

    def on_scope_decision(self, action_id: str, *, approved: bool) -> AttemptView:
        """The scope action's decision makes the attempt ready or rejected."""
        attempt = self._repo.find_attempt_by_action(action_id)
        if attempt is None:
            raise _error(SharedErrorCode.NOT_FOUND, "attempt not found", 404)
        if attempt.status is not AttemptStatus.AWAITING_APPROVAL:
            return self._attempt_view(attempt)
        if not approved:
            attempt = attempt.model_copy(update={"status": AttemptStatus.REJECTED})
        else:
            conn = self._repo.get_connection(attempt.connection_id)
            cred = self._credential(conn.server_id or "")
            attempt = self._issue(attempt, conn, cred, _at(self._clock()))
        self._repo.put_attempt(attempt)
        return self._attempt_view(attempt)

    # ------------------------------------------------------------------ read

    def _expire(self, attempt: OAuthAttempt) -> OAuthAttempt:
        live = attempt.status in (AttemptStatus.READY, AttemptStatus.AWAITING_APPROVAL)
        if live and _at(attempt.expires_at) <= _at(self._clock()):
            attempt = attempt.model_copy(update={"status": AttemptStatus.EXPIRED})
            self._repo.put_attempt(attempt)
        return attempt

    def read(self, caller: Caller, attempt_id: str) -> AttemptView:
        attempt = self._repo.get_attempt(attempt_id)
        if attempt is None or attempt.tenant_id != caller.tenant_id:
            raise _error(SharedErrorCode.NOT_FOUND, "attempt not found", 404)
        if attempt.user_id != caller.user_id:
            raise _error(SharedErrorCode.FORBIDDEN, "only the user who started it reads it", 403)
        return self._attempt_view(self._expire(attempt))

    @staticmethod
    def _attempt_view(attempt: OAuthAttempt) -> AttemptView:
        return AttemptView(
            attempt_id=attempt.attempt_id,
            connection_id=attempt.connection_id,
            status=attempt.status.value,
            expires_at=attempt.expires_at,
            authorization_url=attempt.authorization_url,
            approval_action_id=attempt.approval_action_id,
        )

    # ------------------------------------------------------------------ complete (steps 6-7)

    def complete(
        self, caller: Caller, *, state: str | None, session_reference: str
    ) -> OAuthConnection:
        if state:
            attempt_id, _, nonce = state.partition(".")
            attempt = self._repo.get_attempt(attempt_id)
            nonce_ok = (
                attempt is not None
                and bool(nonce)
                and bool(attempt.state_hash)
                and attempt.state_hash == _hash(nonce)
            )
        else:
            # fallback: the recorded session reference finds the attempt.
            attempt = self._repo.find_attempt_by_session(session_reference)
            nonce_ok = attempt is not None
        if attempt is None or attempt.tenant_id != caller.tenant_id:
            raise _error(SharedErrorCode.NOT_FOUND, "attempt not found", 404)
        if not nonce_ok or attempt.user_id != caller.user_id:
            raise _error(
                FabricErrorCode.ACTOR_MISMATCH, "this sign-in belongs to someone else", 403
            )
        attempt = self._expire(attempt)
        if attempt.status is not AttemptStatus.READY:
            raise _error(SharedErrorCode.CONFLICT, f"the attempt is {attempt.status.value}", 409)
        try:
            done = self._vault.complete(
                session_uri=attempt.session_binding_ref or session_reference, user_id=caller.user_id
            )
        except VaultUnavailable:
            raise _error(
                SharedErrorCode.SERVICE_UNAVAILABLE,
                "sign-in is unavailable right now; try again shortly",
                503,
                retryAfter=RETRY_AFTER_SECONDS,
            ) from None
        now = self._clock()
        self._repo.put_attempt(attempt.model_copy(update={"status": AttemptStatus.COMPLETED}))
        conn = self._repo.get_connection(attempt.connection_id)
        label = (done or {}).get("accountLabel")
        conn = conn.model_copy(
            update={
                "status": ConnectionStatus.AUTHORIZED,
                "granted_scopes": list(attempt.requested_scopes),
                "last_authorized_at": now,
                "force_authentication_next": False,
                "account_label": str(label)[:200] if label else None,
            }
        )
        self._repo.put_connection(conn)
        return conn

    # ------------------------------------------------------------------ lifecycle

    def disconnect(self, caller: Caller, connection_id: str) -> OAuthConnection:
        conn = self._owned(caller, connection_id)
        conn = conn.model_copy(
            update={"status": ConnectionStatus.REVOKED, "force_authentication_next": True}
        )
        self._repo.put_connection(conn)
        return conn

    def provider_rejected(self, connection_id: str) -> None:
        conn = self._repo.get_connection(connection_id)
        if conn is not None and conn.status is ConnectionStatus.AUTHORIZED:
            self._repo.put_connection(
                conn.model_copy(update={"status": ConnectionStatus.NEEDS_AUTHORIZATION})
            )

    # ------------------------------------------------------------------ the interceptor

    def authorization_needed(self, caller: Caller, *, server_id: str) -> dict[str, Any] | None:
        """None when the caller's connection for the server is authorized; else the
        AUTHORIZATION_REQUIRED content, whose url is Media Lake's."""
        cred = self._profiles.for_server(server_id)
        if cred is None or cred.kind != "user-delegated":
            return None
        conn = self._repo.find_connection(
            owner_scope="user", owner_id=caller.user_id, server_id=server_id
        )
        if conn is not None and conn.status is ConnectionStatus.AUTHORIZED:
            return None
        return authorization_required(cred, conn.connection_id if conn else None)


def authorization_required(cred: ServerCredential, connection_id: str | None) -> dict[str, Any]:
    return {
        "code": "AUTHORIZATION_REQUIRED",
        "message": f"Sign in to {cred.provider} to use this tool.",
        "serverId": cred.server_id,
        "connectionId": connection_id,
        "provider": cred.provider,
        "scopes": list(cred.scopes),
        "url": f"{CONNECT_PAGE}?serverId={cred.server_id}",
    }
