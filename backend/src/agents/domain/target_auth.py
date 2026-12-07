"""A user-delegated server's first sign-in: the gateway target's own authorization.

AgentCore creates a user-delegated (AUTHORIZATION_CODE) target in
``CREATE_PENDING_AUTH`` with ``authorizationData.oauth2 {authorizationUrl,
userId}``. Until someone signs in there the target lists no tools (validation
reports ``authorization-pending``) and cannot be deleted. The provider returns
the browser to the target's defaultReturnUrl, the UI's ``/oauth/callback``,
with ``session_id`` equal to the authorization URL's ``request_uri``;
``CompleteResourceTokenAuth(userId, sessionUri)`` with the target's userId then
completes it (live, 2026-11-05).

- ``start``: whoever may edit the server asks for the link; the session is
  recorded with its starter for 10 minutes. A target not waiting needs nothing.
- ``complete``: the landing route's session reference; only the starter may
  complete it (ACTOR_MISMATCH otherwise), within the 10 minutes (409 after).

The account that signs in is the one AgentCore uses to list the target's tools;
each user's own calls still use their own connection.

"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

from .errors import FabricError, FabricErrorCode, SharedErrorCode

ATTEMPT_SECONDS = 600
PENDING = "CREATE_PENDING_AUTH"


class TargetAuthRepository(Protocol):
    def put(self, record: dict[str, Any]) -> None: ...
    def get(self, session_ref: str) -> dict[str, Any] | None: ...
    def delete(self, session_ref: str) -> None: ...


class TargetVault(Protocol):
    def complete_target(self, *, session_uri: str, gateway_user_id: str) -> None: ...


def _at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _fmt(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def session_of(authorization_url: str) -> str:
    """The session reference AgentCore returns: the URL's request_uri."""
    return (parse_qs(urlparse(authorization_url).query).get("request_uri") or [""])[0]


class TargetAuthService:
    def __init__(self, repo: TargetAuthRepository, *, vault: TargetVault, clock: Callable[[], str]):
        self._repo = repo
        self._vault = vault
        self._clock = clock

    def start(
        self,
        *,
        tenant_id: str,
        server_id: str,
        user_id: str,
        status: str,
        authorization: dict[str, Any],
    ) -> dict[str, Any]:
        if status != PENDING:
            return {"status": "authorized"}
        url = str(authorization.get("authorizationUrl") or "")
        gateway_user = str(authorization.get("userId") or "")
        session = session_of(url) if url else ""
        if not (url and gateway_user and session):
            raise FabricError(
                SharedErrorCode.SERVICE_UNAVAILABLE,
                "the server's sign-in link is not available yet; try again shortly",
                http_status=503,
            )
        expires = _fmt(_at(self._clock()) + timedelta(seconds=ATTEMPT_SECONDS))
        self._repo.put(
            {
                "session_ref": session,
                "tenant_id": tenant_id,
                "server_id": server_id,
                "gateway_user_id": gateway_user,
                "started_by": user_id,
                "expires_at": expires,
            }
        )
        return {"status": "pending", "authorizationUrl": url, "expiresAt": expires}

    def complete(self, *, tenant_id: str, user_id: str, session_reference: str) -> str | None:
        """The server id when the reference is a target sign-in; None otherwise."""
        record = self._repo.get(session_reference)
        if record is None or record.get("tenant_id") != tenant_id:
            return None
        if record.get("started_by") != user_id:
            raise FabricError(
                FabricErrorCode.ACTOR_MISMATCH,
                "this sign-in belongs to someone else",
                http_status=403,
            )
        if _at(self._clock()) >= _at(str(record["expires_at"])):
            self._repo.delete(session_reference)
            raise FabricError(
                SharedErrorCode.CONFLICT, "the sign-in took too long", http_status=409
            )
        self._vault.complete_target(
            session_uri=session_reference, gateway_user_id=str(record["gateway_user_id"])
        )
        self._repo.delete(session_reference)
        return str(record["server_id"])
