"""TeamsClient over the teams AWS_IAM routes.

Team-admin authority is asked of the Teams service too (``GET
/teams/{id}/admin-check``), the way Collections and Pipelines ask it: the agents
service no longer reads the Teams table at all.

Found earlier: is_team_admin and keep_tenant_teams still read the teams
table, which the agents API cannot read (took the grant away), and
members() parsed ``memberIds`` and sent ``nextToken``, while the route answers
the standard envelope and pages with ``cursor``. All three now go through the
signed routes.

A failed admin check or keep-existing call raises TeamsUnavailable (503 with
Retry-After, never an allow); a failed member lookup stays
best-effort.
"""

from __future__ import annotations

import infra.teams_client as tc  # noqa: E402
import pytest

BASE = "https://api.example.com/v1"


class _Resp:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status
        self.ok = 200 <= status < 300

    def json(self):
        return self._body


@pytest.fixture
def http(monkeypatch):
    import shared_utilities.http_client as hc

    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    calls: list[dict] = []
    answers: list = []

    def record(method):
        def send(self, path, *, params=None, headers=None, data=None, **_kw):
            calls.append(
                {
                    "method": method,
                    "path": path,
                    "params": dict(params or {}),
                    "headers": dict(headers or {}),
                    "json": __import__("json").loads(data) if data else None,
                }
            )
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return send

    monkeypatch.setattr(hc.HttpClient, "get", record("GET"), raising=True)
    monkeypatch.setattr(hc.HttpClient, "post", record("POST"), raising=True)
    monkeypatch.setattr(hc.HttpClient, "close", lambda self: None, raising=True)
    return calls, answers


def _envelope(data):
    return {"data": data, "meta": {}}


def test_keep_existing_asks_about_every_team_once(aws, http):
    """Every team is a tenant Teams row: no system-team carve-out."""
    calls, answers = http
    answers.append(_Resp(_envelope({"teams": [{"teamId": "team-real", "teamName": "Real"}]})))
    kept = tc.TeamsClient().keep_tenant_teams(
        tenant_id="t-1", teams=["Editors", "team-real", "team-ghost", "team-real"]
    )
    assert kept == ["team-real"]
    (call,) = calls
    assert (call["method"], call["path"]) == ("POST", "/teams/keep-existing")
    assert call["json"] == {"tenantId": "t-1", "teamIds": ["Editors", "team-real", "team-ghost"]}
    assert call["headers"]["X-Tenant-ID"] == "t-1" and "Authorization" in call["headers"]


def test_keep_existing_with_no_teams_makes_no_call(aws, http):
    calls, _ = http
    assert tc.TeamsClient().keep_tenant_teams(tenant_id="t-1", teams=[]) == []
    assert calls == []


def test_keep_existing_fails_closed(aws, http):
    _, answers = http
    answers.append(_Resp({}, status=502))
    with pytest.raises(tc.TeamsUnavailable):
        tc.TeamsClient().keep_tenant_teams(tenant_id="t-1", teams=["team-real"])


def test_members_reads_the_standard_envelope(aws, http):
    calls, answers = http
    answers.append(
        _Resp(
            _envelope(
                {"items": ["u-1", "u-2"], "pagination": {"nextCursor": "c1", "hasMore": True}}
            )
        )
    )
    answers.append(
        _Resp(_envelope({"items": ["u-3"], "pagination": {"nextCursor": None, "hasMore": False}}))
    )
    assert tc.TeamsClient().members("team-a", tenant_id="t-1") == ["u-1", "u-2", "u-3"]
    assert calls[0]["path"] == "/teams/team-a/member-ids"
    assert calls[0]["params"] == {"tenantId": "t-1", "pageSize": "50"}
    assert calls[1]["params"]["cursor"] == "c1"


def test_members_stays_best_effort(aws, http):
    _, answers = http
    answers.append(RuntimeError("down"))
    assert tc.TeamsClient().members("team-a", tenant_id="t-1") == []


def test_no_base_url_fails_closed_for_checks(aws, monkeypatch):
    monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
    with pytest.raises(tc.TeamsUnavailable):
        tc.TeamsClient().keep_tenant_teams(tenant_id="t-1", teams=["team-a"])
    with pytest.raises(tc.TeamsUnavailable):
        tc.TeamsClient().is_team_admin("team-a", "lead", tenant_id="t-1")
    assert tc.TeamsClient().members("team-a", tenant_id="t-1") == []


@pytest.mark.parametrize("answer", [True, False])
def test_admin_check_asks_the_teams_route(aws, http, answer):
    calls, answers = http
    answers.append(_Resp(_envelope({"teamId": "team a", "userId": "lead", "isAdmin": answer})))
    assert tc.TeamsClient().is_team_admin("team a", "lead", tenant_id="t-1") is answer
    (call,) = calls
    assert (call["method"], call["path"]) == ("GET", "/teams/team%20a/admin-check")
    assert call["params"] == {"tenantId": "t-1", "userId": "lead"}
    assert call["headers"]["X-Tenant-ID"] == "t-1"
    assert call["headers"]["X-Source-Service"] == "agents-api"
    assert "Authorization" in call["headers"]


@pytest.mark.parametrize(
    "answer",
    [
        _Resp({}, status=403),
        _Resp({}, status=503),
        RuntimeError("down"),
        _Resp(_envelope({"isAdmin": "yes"})),
        _Resp(_envelope({})),
    ],
)
def test_admin_check_fails_closed(aws, http, answer):
    """A refused, failed or malformed answer is a 503, never an allow."""
    _, answers = http
    answers.append(answer)
    with pytest.raises(tc.TeamsUnavailable):
        tc.TeamsClient().is_team_admin("team-a", "lead", tenant_id="t-1")


def test_admin_check_with_a_blank_id_is_not_admin_and_makes_no_call(aws, http):
    calls, _ = http
    assert tc.TeamsClient().is_team_admin("", "lead", tenant_id="t-1") is False
    assert tc.TeamsClient().is_team_admin("team-a", "", tenant_id="t-1") is False
    assert tc.TeamsClient().is_team_admin("team-a", "lead", tenant_id="") is False
    assert calls == []


def test_the_registry_routes_ask_the_teams_service():
    """Skills and MCP servers decide team-admin authority through TeamsClient."""
    import inspect

    from api.routes import registry

    source = inspect.getsource(registry._team_admin)
    assert "TeamsClient" in source and "team_rows" not in source


def test_the_agents_service_has_no_team_rows_module():
    import importlib.util

    assert importlib.util.find_spec("infra.team_rows") is None


def test_a_signed_call_carries_a_caller_proof_bound_to_this_api(aws, monkeypatch):
    # service-caller-proof design, sections 2 and 3: agents-api proves its role.
    from urllib.parse import parse_qs, urlsplit

    url = "https://abc123.execute-api.us-east-1.amazonaws.com/v1/teams/keep-existing"
    headers = tc._sign("POST", url, None, "{}", "t-1")
    proof = headers["X-ML-Caller-Proof"]
    parts = urlsplit(proof)
    assert parts.netloc == "sts.us-east-1.amazonaws.com"
    assert "x-ml-audience" in parse_qs(parts.query)["X-Amz-SignedHeaders"][0].split(";")
    signed = headers["Authorization"].split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
    assert "x-ml-caller-proof" in signed


def test_a_url_that_is_not_an_api_sends_no_proof(aws):
    headers = tc._sign("GET", "https://example.com/teams/x", None, None, "t-1")
    assert "X-ML-Caller-Proof" not in headers
