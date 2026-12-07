"""The agents API skill routes for team and user owners.

The switches come from the tenant policy, team-admin status from the
teams route (stubbed here), and teams from the token's groups. A skill
the caller does not see is not found: in the list, on read and in update
availability.
"""

from __future__ import annotations

import pytest

EDITOR = "agents:read,skills:create,skills:edit,skills:delete"
ADMIN = EDITOR + ",agents:manage"


@pytest.fixture
def switches_on(agents_backend):
    from domain.models import TenantAgentPolicy
    from infra.fabric_repositories import PolicyRepository

    PolicyRepository(agents_backend.name).put_policy(
        TenantAgentPolicy(tenant_id="t-1", user_skills_allowed=True, team_skills_allowed=True)
    )


@pytest.fixture
def team_admins(monkeypatch):
    import infra.team_rows as tr

    admins = {("team-a", "lead")}
    calls = []

    def is_team_admin(self, *, tenant_id, team_id, user_id):
        calls.append((tenant_id, team_id, user_id))
        return (team_id, user_id) in admins

    monkeypatch.setattr(tr.TeamRows, "is_team_admin", is_team_admin)
    return calls


def _post(invoke, claims, path, body, key):
    return invoke("POST", path, claims=claims, body=body, headers={"Idempotency-Key": key})


def test_team_admin_creates_and_members_see_a_team_skill(
    invoke, agents_backend, claims, switches_on, team_admins
):
    lead = claims(user="lead", permissions=EDITOR, groups="team-a")
    created = _post(
        invoke,
        lead,
        "/agents/skills",
        {"ownerScope": "team", "teamId": "team-a", "name": "clips"},
        key="key-team-00001",
    )
    assert created["statusCode"] == 201, created["body"]
    skill = created["body"]["data"]
    assert (skill["ownerScope"], skill["teamId"]) == ("team", "team-a")
    assert team_admins == [("t-1", "team-a", "lead")]

    member = claims(user="m-1", permissions="agents:read", groups="team-a")
    outsider = claims(user="o-1", permissions="agents:read")

    def ids(c):
        items = invoke("GET", "/agents/skills", claims=c)["body"]["data"]["items"]
        return [s["id"] for s in items]

    assert skill["id"] in ids(member)
    assert skill["id"] not in ids(outsider)
    assert invoke("GET", f"/agents/skills/{skill['id']}", claims=outsider)["statusCode"] == 404

    not_admin = claims(user="m-1", permissions=EDITOR, groups="team-a")
    made_default = invoke(
        "PATCH", f"/agents/skills/{skill['id']}", claims=not_admin, body={"defaultVersion": "1"}
    )
    assert made_default["statusCode"] in (403, 422)


def test_teams_lookup_failure_is_retryable(
    invoke, agents_backend, claims, switches_on, monkeypatch
):
    import infra.teams_client as tc

    def down(self, **_):
        raise tc.TeamsUnavailable()

    import infra.team_rows as tr

    monkeypatch.setattr(tr.TeamRows, "is_team_admin", down)
    lead = claims(user="lead", permissions=EDITOR, groups="team-a")
    resp = _post(
        invoke,
        lead,
        "/agents/skills",
        {"ownerScope": "team", "teamId": "team-a", "name": "clips"},
        key="key-team-00002",
    )
    assert resp["statusCode"] == 503, resp["body"]


def test_user_skill_is_private_and_retired_by_owner_or_admin(
    invoke, agents_backend, claims, switches_on
):
    owner = claims(user="u-1", permissions=EDITOR)
    created = _post(
        invoke,
        owner,
        "/agents/skills",
        {"ownerScope": "user", "name": "mine"},
        key="key-user-00001",
    )
    assert created["statusCode"] == 201, created["body"]
    skill_id = created["body"]["data"]["id"]

    other = claims(user="u-2", permissions=EDITOR)
    assert invoke("GET", f"/agents/skills/{skill_id}", claims=other)["statusCode"] == 404
    assert invoke("DELETE", f"/agents/skills/{skill_id}", claims=other)["statusCode"] == 404
    availability = invoke(
        "POST",
        "/agents/skills/update-availability",
        claims=other,
        body={"refs": [{"skillId": skill_id, "version": "1", "selector": "pinned"}]},
    )
    assert availability["statusCode"] == 200
    (row,) = availability["body"]["data"]["items"]
    assert row["skillId"] == skill_id and row.get("kind", row.get("status")) != "update-available"

    published = _post(
        invoke,
        owner,
        f"/agents/skills/{skill_id}/versions",
        {"description": "Does one thing. Use when asked.", "instructions": "Do it."},
        key="key-user-00002",
    )
    assert published["statusCode"] == 201, published["body"]

    admin = claims(user="boss", permissions=ADMIN)
    assert invoke("GET", f"/agents/skills/{skill_id}", claims=admin)["statusCode"] == 200
    assert invoke("DELETE", f"/agents/skills/{skill_id}", claims=admin)["statusCode"] == 204


def test_an_agent_version_cannot_pin_a_personal_skill(invoke, agents_backend, claims, switches_on):
    """Agents are tenant- or platform-owned, so they pin only skills
    every tenant member is entitled to; a team or user skill is 422."""
    from test_published_deployments import _seed_platform

    _seed_platform(agents_backend)
    owner = claims(user="u-1", permissions=ADMIN + ",agents:create,agents:edit")
    skill_id = _post(
        invoke,
        owner,
        "/agents/skills",
        {"ownerScope": "user", "name": "mine"},
        key="key-user-00010",
    )["body"]["data"]["id"]
    _post(
        invoke,
        owner,
        f"/agents/skills/{skill_id}/versions",
        {"description": "Does one thing. Use when asked.", "instructions": "x"},
        key="key-user-00011",
    )
    agent_id = _post(
        invoke, owner, "/agents", {"ownerScope": "tenant", "displayName": "A"}, key="key-user-00012"
    )["body"]["data"]["id"]
    published = _post(
        invoke,
        owner,
        f"/agents/{agent_id}/versions",
        {
            "description": "Does one thing. Use when asked.",
            "instructions": "Do it.",
            "defaultModelProfileId": "mp-1",
            "supportedModels": {"rule": "all-active-chat-profiles"},
            "limits": {"maxInvocations": 5, "maxDurationSeconds": 60, "maxDelegationDepth": 0},
            "skillRefs": [{"skillId": skill_id, "version": "1"}],
        },
        key="key-user-00013",
    )
    assert published["statusCode"] == 422, published["body"]
