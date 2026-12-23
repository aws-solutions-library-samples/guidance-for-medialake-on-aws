"""resolve-team-members 1.0.0: paging, de-duplication, the 500 cap, emails, missing teams."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceDeniedError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example.com/v1"


class _Response:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Http:
    """Teams as ``{team_id: [user ids]}``, served 100 per page; every member has an email."""

    def __init__(self, teams: dict[str, list[str]] | None = None, status: int = 200) -> None:
        self.teams = teams or {}
        self.status = status
        self.calls: list[tuple[str, Any]] = []

    def get(self, url: str, params: Any = None, **_: Any) -> _Response:
        self.calls.append((url, params))
        if self.status != 200:
            return _Response(self.status, {"error": {"code": "FORBIDDEN", "message": "no"}})
        team_id = url.removeprefix(f"{BASE}/teams/").removesuffix("/members")
        if team_id not in self.teams:
            return _Response(404, {"error": {"code": "NOT_FOUND", "message": "gone"}})
        users = self.teams[team_id]
        start = int(params.get("cursor") or 0)
        page = users[start : start + params["pageSize"]]
        nxt = str(start + len(page)) if start + len(page) < len(users) else None
        items = [{"userId": u, "email": f"{u}@example.com", "name": u.upper()} for u in page]
        return _Response(200, {"data": {"items": items, "pagination": {"nextCursor": nxt}}})


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _ctx(http, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_team",
        correlation_id="c1",
        node_id="resolve-team-members",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-resolve-team-members"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.http = http
    return ctx


def _run(ctx):
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


def test_include_email_off_gives_no_emails():
    out = _run(_ctx(_Http({"t1": ["u1", "u2"]}), team_ids=["t1"]))
    assert out.routing_key == "members"
    assert out.data["members"] == [{"user_id": "u1"}, {"user_id": "u2"}]
    assert all("email" not in m for m in out.data["members"])
    assert_output_matches_manifest(
        out.data, _MANIFEST, handle="members", absent_ok=("members[].email",)
    )


def test_include_email_on_adds_emails_only():
    out = _run(_ctx(_Http({"t1": ["u1"]}), team_ids=["t1"], include_email=True))
    assert out.data["members"] == [{"user_id": "u1", "email": "u1@example.com"}]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="members")


def test_members_are_de_duplicated_across_teams_and_pages_are_followed():
    users = [f"u{i}" for i in range(250)]
    http = _Http({"t1": users, "t2": ["u0", "x1"]})
    out = _run(_ctx(http, team_ids=["t1", "t2"]))
    assert out.data["count"] == 251 and out.data["team_ids"] == ["t1", "t2"]
    assert [m["user_id"] for m in out.data["members"]][-1] == "x1"
    assert len(http.calls) == 4  # three pages for t1, one for t2


def test_exactly_500_members_pass():
    out = _run(_ctx(_Http({"t1": [f"u{i}" for i in range(500)]}), team_ids=["t1"]))
    assert out.data["count"] == 500


def test_a_team_over_500_fails():
    with pytest.raises(NodePermanentError, match="more than 500"):
        _run(_ctx(_Http({"t1": [f"u{i}" for i in range(501)]}), team_ids=["t1"]))


def test_teams_together_over_500_fail():
    http = _Http({"t1": [f"a{i}" for i in range(300)], "t2": [f"b{i}" for i in range(300)]})
    with pytest.raises(NodePermanentError, match="more than 500 members together"):
        _run(_ctx(http, team_ids=["t1", "t2"]))


def test_a_missing_team_is_listed_and_the_rest_go_on():
    out = _run(_ctx(_Http({"t1": ["u1"]}), team_ids=["t1", "gone"]))
    assert out.routing_key == "members" and out.data["missing_team_ids"] == ["gone"]


def test_only_missing_teams_route_to_not_found():
    out = _run(_ctx(_Http(), team_ids=["gone"]))
    assert out.routing_key == "not_found" and out.data["members"] == []
    assert_output_matches_manifest(out.data, _MANIFEST, handle="not_found")


def test_fail_when_missing_fails_the_step():
    with pytest.raises(NodePermanentError, match="1 of 2 teams not found"):
        _run(_ctx(_Http({"t1": ["u1"]}), team_ids=["t1", "gone"], fail_when_missing=True))


def test_no_team_fails_unless_fail_when_empty_is_off():
    http = _Http()
    with pytest.raises(NodePermanentError, match="No team"):
        _run(_ctx(http, team_ids=[]))
    out = _run(_ctx(http, team_ids="", fail_when_empty=False))
    assert out.routing_key == "not_found" and http.calls == []


def test_more_than_50_teams_fail_before_any_call():
    http = _Http()
    with pytest.raises(NodePermanentError, match="At most 50"):
        _run(_ctx(http, team_ids=[f"t{i}" for i in range(51)]))
    assert http.calls == []


def test_a_denied_read_fails_the_step():
    with pytest.raises(ServiceDeniedError):
        _run(_ctx(_Http({"t1": ["u1"]}, status=403), team_ids=["t1"]))


def test_a_comma_string_is_accepted():
    out = _run(_ctx(_Http({"t1": ["u1"], "t2": ["u2"]}), team_ids="t1, t2,t1"))
    assert out.data["team_ids"] == ["t1", "t2"]
