"""OAuth connections (tests first).

OAuthConnectionService over in-memory ports: a repository, the AgentCore
Identity vault, the scope-approval action opener, a clock, ids and nonces.

"""

from __future__ import annotations

import hashlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import oauth as oa  # noqa: E402
from domain.errors import FabricError, FabricErrorCode, SharedErrorCode  # noqa: E402

T0 = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now.isoformat().replace("+00:00", "Z")


class Repo:
    def __init__(self):
        self.connections, self.attempts = {}, {}

    def get_connection(self, connection_id):
        return self.connections.get(connection_id)

    def find_connection(self, *, owner_scope, owner_id, server_id):
        return next(
            (
                c
                for c in self.connections.values()
                if (c.owner_scope.value, c.owner_id, c.server_id)
                == (owner_scope, owner_id, server_id)
            ),
            None,
        )

    def list_connections(self, *, owner_scope, owner_id):
        return [
            c
            for c in self.connections.values()
            if (c.owner_scope.value, c.owner_id) == (owner_scope, owner_id)
        ]

    def put_connection(self, c):
        self.connections[c.connection_id] = c

    def get_attempt(self, attempt_id):
        return self.attempts.get(attempt_id)

    def find_attempt_by_session(self, session_ref):
        return next(
            (a for a in self.attempts.values() if a.session_binding_ref == session_ref), None
        )

    def find_attempt_by_action(self, action_id):
        return next((a for a in self.attempts.values() if a.approval_action_id == action_id), None)

    def put_attempt(self, a):
        self.attempts[a.attempt_id] = a


class Vault:
    def __init__(self):
        self.started, self.completed = [], []
        self.down = False
        self.label = "ana@example.com"

    def start(self, *, provider_name, scopes, user_id, state, force):
        if self.down:
            raise oa.VaultUnavailable()
        self.started.append(
            {
                "provider": provider_name,
                "scopes": scopes,
                "user": user_id,
                "state": state,
                "force": force,
            }
        )
        return {
            "authorizationUrl": "https://provider.example.com/authorize?x=1",
            "sessionUri": f"sess-{len(self.started)}",
        }

    def complete(self, *, session_uri, user_id):
        if self.down:
            raise oa.VaultUnavailable()
        self.completed.append((session_uri, user_id))
        return {"accountLabel": self.label}


class Actions:
    def __init__(self):
        self.opened = []

    def open_scope_action(self, *, user_id, run_id, connection_id, scopes, expires_at):
        self.opened.append((user_id, run_id, connection_id, tuple(scopes), expires_at))
        return f"act-{len(self.opened)}"


class Profiles:
    def __init__(self, kind="user-delegated"):
        self.kind = kind

    def for_server(self, server_id):
        return oa.ServerCredential(
            server_id=server_id,
            credential_profile_id="cp-1",
            kind=self.kind,
            provider="acme",
            provider_name="m2-dev-cp-cp-1",
            scopes=["read"],
        )


def _svc(*, approval_list=(), kind="user-delegated"):
    repo, vault, actions, clock = Repo(), Vault(), Actions(), Clock()
    nonces = iter(f"nonce{i}" for i in range(100))
    ids = iter(f"id{i}" for i in range(100))
    svc = oa.OAuthConnectionService(
        repo,
        vault=vault,
        actions=actions,
        profiles=Profiles(kind),
        clock=clock,
        ids=lambda: next(ids),
        new_nonce=lambda: next(nonces),
        approval_list=lambda tenant_id: list(approval_list),
    )
    return svc, repo, vault, actions, clock


USER = oa.Caller(tenant_id="t-1", user_id="u-1", permissions={"agents:invoke"})
OTHER = oa.Caller(tenant_id="t-1", user_id="u-2", permissions={"agents:invoke"})


def test_user_delegated_and_m2m_BR19():
    svc, repo, vault, _, _ = _svc()
    start = svc.start(USER, server_id="srv-1")
    assert (start.status, start.authorization_url) == (
        "ready",
        "https://provider.example.com/authorize?x=1",
    )
    conn = repo.get_connection(start.connection_id)
    assert (conn.owner_scope.value, conn.owner_id, conn.status.value) == (
        "user",
        "u-1",
        "needs-authorization",
    )
    assert vault.started[0]["state"] == f"{start.attempt_id}.nonce0"
    # The second start for the same server reuses the connection.
    again = svc.start(USER, server_id="srv-1")
    assert again.connection_id == start.connection_id
    # Owner scopes: a tenant connection needs agents:manage, a platform one platform.agents:manage.
    with pytest.raises(FabricError) as no:
        svc.start(USER, server_id="srv-1", owner_scope="tenant")
    assert no.value.http_status == 403
    admin = oa.Caller(
        tenant_id="t-1", user_id="u-9", permissions={"agents:invoke", "agents:manage"}
    )
    assert svc.start(admin, server_id="srv-1", owner_scope="tenant").status == "ready"
    # A machine-to-machine server has no consent: there is nothing to start.
    m2m, *_ = _svc(kind="m2m")
    with pytest.raises(FabricError) as unprocessable:
        m2m.start(USER, server_id="srv-1")
    assert unprocessable.value.http_status == 422


def test_consent_prompt_not_error():
    """The interceptor turns a missing grant into AUTHORIZATION_REQUIRED."""
    svc, repo, *_ = _svc()
    prompt = svc.authorization_needed(USER, server_id="srv-1")
    assert prompt["code"] == "AUTHORIZATION_REQUIRED"
    assert prompt["provider"] == "acme" and prompt["serverId"] == "srv-1"
    assert prompt["url"].startswith("/agents/connect")  # Media Lake, never the provider
    start = svc.start(USER, server_id="srv-1")
    _complete(svc, start)
    assert svc.authorization_needed(USER, server_id="srv-1") is None


def _complete(svc, start, caller=USER, nonce="nonce0"):
    return svc.complete(caller, state=f"{start.attempt_id}.{nonce}", session_reference="sess-1")


def test_scope_approval_before_sign_in():
    svc, repo, vault, actions, clock = _svc(approval_list=["oauth-scope"])
    start = svc.start(
        USER, server_id="srv-1", run_id="run_1", run_interrupt_expires_at="2026-11-03T13:00:00Z"
    )
    assert (start.status, start.authorization_url, start.approval_action_id) == (
        "awaiting-approval",
        None,
        "act-1",
    )
    assert start.expires_at == "2026-11-03T13:00:00Z" and vault.started == []
    ready = svc.on_scope_decision(start.approval_action_id, approved=True)
    assert ready.status == "ready" and ready.authorization_url
    # From the Me page (no run) the scope action waits 24 hours.
    me = svc.start(USER, server_id="srv-2")
    assert actions.opened[-1][4] == (T0 + timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    assert svc.on_scope_decision(me.approval_action_id, approved=False).status == "rejected"


def test_single_use_10min_attempt():
    svc, repo, vault, _, clock = _svc()
    start = svc.start(USER, server_id="srv-1")
    stored = repo.get_attempt(start.attempt_id)
    assert stored.state_hash == hashlib.sha256(b"nonce0").hexdigest()
    assert "nonce0" not in repr(stored)
    assert start.expires_at == (T0 + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    conn = _complete(svc, start)
    assert (conn.status.value, conn.account_label) == ("authorized", "ana@example.com")
    assert vault.completed == [("sess-1", "u-1")]
    with pytest.raises(FabricError) as reused:
        _complete(svc, start)
    assert reused.value.http_status == 409
    late = svc.start(USER, server_id="srv-3")
    clock.now = T0 + timedelta(minutes=11)
    with pytest.raises(FabricError) as expired:
        svc.complete(USER, state=f"{late.attempt_id}.nonce1", session_reference="sess-2")
    assert expired.value.http_status == 409
    assert svc.read(USER, late.attempt_id).status == "expired"
    # A wrong nonce is refused like a wrong user.
    other = svc.start(USER, server_id="srv-4")
    with pytest.raises(FabricError) as bad:
        svc.complete(USER, state=f"{other.attempt_id}.wrong", session_reference="sess-3")
    assert bad.value.code is FabricErrorCode.ACTOR_MISMATCH


def test_actor_mismatch():
    svc, *_ = _svc()
    start = svc.start(USER, server_id="srv-1")
    with pytest.raises(FabricError) as other:
        _complete(svc, start, caller=OTHER)
    assert other.value.code is FabricErrorCode.ACTOR_MISMATCH and other.value.http_status == 403
    # Only the starter reads the attempt.
    with pytest.raises(FabricError) as read:
        svc.read(OTHER, start.attempt_id)
    assert read.value.http_status in (403, 404)
    # The fallback: no state, the recorded session reference finds the attempt.
    conn = svc.complete(USER, state=None, session_reference="sess-1")
    assert conn.status.value == "authorized"


def test_disconnect_and_reconnect_BR19_6():
    svc, repo, vault, *_ = _svc()
    start = svc.start(USER, server_id="srv-1")
    _complete(svc, start)
    svc.disconnect(USER, start.connection_id)
    conn = repo.get_connection(start.connection_id)
    assert (conn.status.value, conn.force_authentication_next) == ("revoked", True)
    with pytest.raises(FabricError) as theirs:
        svc.disconnect(OTHER, start.connection_id)
    assert theirs.value.http_status == 404
    again = svc.reconnect(USER, start.connection_id)
    assert vault.started[-1]["force"] is True and again.status == "ready"
    svc.complete(USER, state=f"{again.attempt_id}.nonce1", session_reference="sess-2")
    assert repo.get_connection(start.connection_id).force_authentication_next is False


def test_provider_rejection():
    """A provider 401/403 makes the connection need sign-in again."""
    svc, repo, *_ = _svc()
    start = svc.start(USER, server_id="srv-1")
    _complete(svc, start)
    svc.provider_rejected(start.connection_id)
    assert repo.get_connection(start.connection_id).status.value == "needs-authorization"
    assert svc.authorization_needed(USER, server_id="srv-1")["code"] == "AUTHORIZATION_REQUIRED"


def test_account_label_only_when_returned_BR19_9():
    svc, repo, vault, *_ = _svc()
    vault.label = None
    start = svc.start(USER, server_id="srv-1")
    assert _complete(svc, start).account_label is None


def test_identity_outage_T10():
    svc, repo, vault, *_ = _svc()
    vault.down = True
    with pytest.raises(FabricError) as down:
        svc.start(USER, server_id="srv-1")
    assert down.value.code is SharedErrorCode.SERVICE_UNAVAILABLE and down.value.http_status == 503
    assert down.value.details.get("retryAfter")
    # No attempt is left half-made.
    assert repo.attempts == {}
