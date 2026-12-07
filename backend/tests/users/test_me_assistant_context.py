"""GET /me/assistant-context — the assistant's view of who it acts as (the get_context tool)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import routes.me_assistant_context as route  # noqa: E402  (conftest puts users/api on sys.path)


def _ctx(**over):
    c = MagicMock()
    c.user_id = "sub-1"
    c.tenant_id = "default"
    c.email = ""  # a Gateway call carries no e-mail
    c.teams = ["Viewers", "Editors"]
    c.permissions = [
        "search:read",
        "assets:read",
        "assets:update",
        "assets.comments:write",
        "pipelines:list",
    ]
    for k, v in over.items():
        setattr(c, k, v)
    return c


def _call(ctx, repo=None):
    repo = repo or MagicMock()
    repo.get_profile.return_value = {"display_name": "Sam"}
    repo.get_tenant.return_value = {"id": "default", "name": "Example News"}
    with (
        patch.object(route, "_repository", repo),
        patch.object(route, "get_current_context", return_value=ctx),
    ):
        r = route.get_assistant_context()
    return json.loads(r.body)["data"]


def test_reports_identity_tenant_teams_and_a_permission_summary():
    d = _call(_ctx())
    assert d == {
        "id": "sub-1",
        "name": "Sam",
        "tenantId": "default",
        "tenantName": "Example News",
        "teams": ["Editors", "Viewers"],
        "can": {
            "search": ["read"],
            "assets": ["comments:write", "read", "update"],
            "pipelines": ["list"],
        },
    }


def test_no_email_or_account_metadata():
    d = _call(_ctx(email="sam@example.com"))
    assert "email" not in d and "mfaEnabled" not in d and "memberSince" not in d
    # Nor the e-mail's local part as a stand-in name: without a display name, no name.
    repo = MagicMock()
    repo.get_profile.return_value = {}
    repo.get_tenant.return_value = {"id": "default", "name": "Example News"}
    with (
        patch.object(route, "_repository", repo),
        patch.object(
            route, "get_current_context", return_value=_ctx(email="sam.jones@example.com")
        ),
    ):
        assert json.loads(route.get_assistant_context().body)["data"].get("name") is None


def test_wildcards_read_as_everything():
    assert route.summarize_permissions(["*:*"])["assets"] == ["*"]
    assert route.summarize_permissions(["assets:*", "assets:read"])["assets"] == ["*"]
    assert route.summarize_permissions([]) == {}
    assert "platform" not in route.summarize_permissions(["platform.nodes:manage"])


def test_empty_permissions_report_nothing():
    d = _call(_ctx(permissions=[], teams=[]))
    assert d["can"] == {} and d["teams"] == []


def test_the_repository_is_built_the_way_the_lambda_builds_it(monkeypatch):
    """The route constructs ``SelfServiceRepository`` itself on first use. A wrong constructor call
    would pass every mocked test above and fail on the first real request (it did)."""
    monkeypatch.setattr(route, "_repository", None)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    repo = route._repo()
    assert isinstance(repo, route.SelfServiceRepository)
    assert route._repo() is repo
