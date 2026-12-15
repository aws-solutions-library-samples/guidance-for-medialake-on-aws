"""Team role resolution: the Teams admin lookup, a per-request cache, and failing closed."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from domain.access import caller_from_context, resolve_team_roles
from infra import team_roles as team_roles_module
from infra.team_roles import MAX_TEAMS, TeamsApiRoles

from .support import TENANT


class Port:
    def __init__(self, answer=None, error: Exception | None = None) -> None:
        self.answer, self.error, self.calls = answer or {}, error, []

    def roles(self, tenant_id, user_id, team_ids):
        self.calls.append((tenant_id, user_id, list(team_ids)))
        if self.error:
            raise self.error
        return self.answer


@pytest.fixture(autouse=True)
def _service_url(monkeypatch):
    monkeypatch.setattr(
        team_roles_module, "service_url", lambda path, sub="": f"https://api{path}{sub}"
    )


def api(answers, calls=None):
    def fetch(url, tenant_id):
        if calls is not None:
            calls.append((url, tenant_id))
        team = url.split("/teams/")[1].split("/")[0]
        answer = answers.get(team)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return TeamsApiRoles(fetch=fetch, configured=lambda: True)


class TestResolveFailsClosed:
    def test_every_team_is_a_member_without_a_source(self):
        assert resolve_team_roles(None, TENANT, "u", ["t-1", "t-2"]) == {
            "t-1": "member",
            "t-2": "member",
        }

    def test_a_known_role_is_used_and_an_unknown_team_stays_member(self):
        port = Port({"t-1": "admin"})
        assert resolve_team_roles(port, TENANT, "u", ["t-1", "t-2"]) == {
            "t-1": "admin",
            "t-2": "member",
        }
        assert port.calls == [(TENANT, "u", ["t-1", "t-2"])]

    @pytest.mark.parametrize("role", ["superuser", "", None, 7, "ADMINISTRATOR"])
    def test_an_unknown_role_is_a_member(self, role):
        assert resolve_team_roles(Port({"t-1": role}), TENANT, "u", ["t-1"]) == {"t-1": "member"}

    def test_a_failing_source_gives_member_never_a_higher_role(self):
        port = Port(error=RuntimeError("down"))
        assert resolve_team_roles(port, TENANT, "u", ["t-1"]) == {"t-1": "member"}

    def test_a_role_for_a_team_not_in_the_claim_is_ignored(self):
        assert resolve_team_roles(Port({"t-9": "admin"}), TENANT, "u", ["t-1"]) == {"t-1": "member"}

    def test_no_teams_means_no_lookup(self):
        port = Port()
        assert resolve_team_roles(port, TENANT, "u", []) == {}
        assert port.calls == []

    def test_the_caller_takes_roles_from_the_port(self):
        ctx = SimpleNamespace(
            user_id="u",
            tenant_id=TENANT,
            teams=["t-1", "t-2"],
            has_permission=lambda p: p == "collections:admin",
        )
        caller = caller_from_context(ctx, Port({"t-2": "admin"}))
        assert caller.team_roles == {"t-1": "member", "t-2": "admin"}
        assert caller.is_tenant_admin
        assert caller_from_context(ctx).team_roles == {"t-1": "member", "t-2": "member"}


class TestTeamsApiRoles:
    def test_admin_and_member_from_the_signed_admin_check(self):
        calls: list = []
        roles = api(
            {
                "t-1": {"data": {"teamId": "t-1", "userId": "u", "isAdmin": True}},
                "t-2": {"data": {"isAdmin": False}},
            },
            calls,
        )
        assert roles.roles(TENANT, "u", ["t-1", "t-2"]) == {"t-1": "admin", "t-2": "member"}
        urls = sorted(url for url, _ in calls)
        assert urls == [
            f"https://api/teams/t-1/admin-check?tenantId={TENANT}&userId=u",
            f"https://api/teams/t-2/admin-check?tenantId={TENANT}&userId=u",
        ]
        assert {tenant for _, tenant in calls} == {TENANT}

    def test_answers_are_cached_for_the_life_of_the_instance(self):
        calls: list = []
        roles = api({"t-1": {"data": {"isAdmin": True}}}, calls)
        roles.roles(TENANT, "u", ["t-1"])
        roles.roles(TENANT, "u", ["t-1"])
        assert len(calls) == 1
        roles.roles(TENANT, "other-user", ["t-1"])
        assert len(calls) == 2

    @pytest.mark.parametrize(
        "answer",
        [None, {}, {"data": {}}, {"data": {"isAdmin": "yes"}}, {"data": "x"}, RuntimeError("boom")],
    )
    def test_an_unusable_answer_leaves_the_team_out(self, answer):
        assert api({"t-1": answer}).roles(TENANT, "u", ["t-1"]) == {}

    def test_a_failed_lookup_resolves_to_member_through_the_caller(self):
        roles = api({"t-1": RuntimeError("down"), "t-2": {"data": {"isAdmin": True}}})
        assert resolve_team_roles(roles, TENANT, "u", ["t-1", "t-2"]) == {
            "t-1": "member",
            "t-2": "admin",
        }

    def test_unconfigured_base_url_gives_nothing(self):
        roles = TeamsApiRoles(fetch=lambda *_: pytest.fail("called"), configured=lambda: False)
        assert roles.roles(TENANT, "u", ["t-1"]) == {}

    def test_team_ids_are_encoded_and_bounded(self):
        calls: list = []
        roles = api({}, calls)
        roles.roles(TENANT, "u", [f"t-{n}" for n in range(MAX_TEAMS + 10)])
        assert len(calls) == MAX_TEAMS
        calls.clear()
        TeamsApiRoles(fetch=lambda url, tenant: calls.append(url), configured=lambda: True).roles(
            TENANT, "u", ["a/b?c"]
        )
        assert "/teams/a%2Fb%3Fc/admin-check" in calls[0]
