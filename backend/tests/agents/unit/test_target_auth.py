"""A user-delegated server's first sign-in (the gateway target's own authorization).

Live (2026-11-05): AgentCore creates a user-delegated target in
CREATE_PENDING_AUTH with authorizationData.oauth2 {authorizationUrl, userId}.
Someone signs in at that URL; AgentCore returns the browser to the target's
defaultReturnUrl (/oauth/callback) with session_id equal to the URL's
request_uri; CompleteResourceTokenAuth(userId=that userId, sessionUri=session_id)
then lets the target list its tools.
"""

from __future__ import annotations

import pytest
from domain.errors import FabricError, FabricErrorCode, SharedErrorCode
from domain.target_auth import TargetAuthService

NOW = "2026-11-05T00:00:00Z"
URL = "https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/authorize?request_uri=urn%3Aietf%3Aparams%3Aoauth%3Arequest_uri%3AABC"
SESSION = "urn:ietf:params:oauth:request_uri:ABC"


class Repo:
    def __init__(self):
        self.rows = {}

    def put(self, record):
        self.rows[record["session_ref"]] = dict(record)

    def get(self, session_ref):
        return self.rows.get(session_ref)

    def delete(self, session_ref):
        self.rows.pop(session_ref, None)


class Vault:
    def __init__(self):
        self.completed = []

    def complete_target(self, *, session_uri, gateway_user_id):
        self.completed.append((session_uri, gateway_user_id))


def _svc(clock=NOW):
    repo, vault = Repo(), Vault()
    return TargetAuthService(repo, vault=vault, clock=lambda: clock), repo, vault


def test_start_records_the_session_and_returns_the_link():
    svc, repo, _ = _svc()
    got = svc.start(
        tenant_id="t-1",
        server_id="srv-1",
        user_id="u-1",
        status="CREATE_PENDING_AUTH",
        authorization={"authorizationUrl": URL, "userId": "gw-user"},
    )
    assert got == {
        "status": "pending",
        "authorizationUrl": URL,
        "expiresAt": "2026-11-05T00:10:00Z",
    }
    row = repo.get(SESSION)
    assert (row["server_id"], row["started_by"], row["gateway_user_id"]) == (
        "srv-1",
        "u-1",
        "gw-user",
    )


def test_a_target_not_waiting_needs_no_sign_in():
    svc, repo, _ = _svc()
    got = svc.start(
        tenant_id="t-1", server_id="srv-1", user_id="u-1", status="READY", authorization={}
    )
    assert got == {"status": "authorized"}
    assert repo.rows == {}


def test_complete_binds_the_target_for_the_starter_only():
    svc, repo, vault = _svc()
    svc.start(
        tenant_id="t-1",
        server_id="srv-1",
        user_id="u-1",
        status="CREATE_PENDING_AUTH",
        authorization={"authorizationUrl": URL, "userId": "gw-user"},
    )
    assert svc.complete(tenant_id="t-1", user_id="u-1", session_reference="urn:other") is None
    with pytest.raises(FabricError) as other:
        svc.complete(tenant_id="t-1", user_id="u-2", session_reference=SESSION)
    assert other.value.code is FabricErrorCode.ACTOR_MISMATCH
    assert svc.complete(tenant_id="t-1", user_id="u-1", session_reference=SESSION) == "srv-1"
    assert vault.completed == [(SESSION, "gw-user")]
    assert repo.rows == {}


def test_a_late_completion_is_refused():
    svc, repo, _ = _svc()
    svc.start(
        tenant_id="t-1",
        server_id="srv-1",
        user_id="u-1",
        status="CREATE_PENDING_AUTH",
        authorization={"authorizationUrl": URL, "userId": "gw-user"},
    )
    late = TargetAuthService(repo, vault=Vault(), clock=lambda: "2026-11-05T00:11:00Z")
    with pytest.raises(FabricError) as too_late:
        late.complete(tenant_id="t-1", user_id="u-1", session_reference=SESSION)
    assert too_late.value.code is SharedErrorCode.CONFLICT


def test_a_pending_target_without_a_link_is_unavailable():
    svc, _, _ = _svc()
    with pytest.raises(FabricError) as missing:
        svc.start(
            tenant_id="t-1",
            server_id="srv-1",
            user_id="u-1",
            status="CREATE_PENDING_AUTH",
            authorization={},
        )
    assert missing.value.http_status == 503
