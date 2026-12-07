"""Skills owned by a team or a user (tests first).

A team skill needs a teamId, which any other scope refuses. and
A team skill is created, edited and retired by a tenant admin
(agents:manage) or that team's admin, asked of the teams route only when the
caller lacks agents:manage; a user skill is created and edited by its
owner, and retired by its owner or a tenant admin. create and edit need
the tenant switch for that owner and kind; a retire never does. Who sees a
skill: everyone in the tenant sees platform and tenant skills,
a team's members see its skills, and a user sees their own.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))
_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain import models as m  # noqa: E402
from domain import skills_registry as sr  # noqa: E402
from domain.errors import FabricError, SharedErrorCode  # noqa: E402

CREATE = {"skills:create", "skills:edit", "skills:delete"}
ADMIN = CREATE | {"agents:manage"}


class Repo:
    def __init__(self) -> None:
        self.skills: dict[str, m.FabricSkill] = {}
        self.versions: dict[tuple[str, str], m.FabricSkillVersion] = {}

    def get_skill(self, skill_id):
        return self.skills.get(skill_id)

    def put_skill(self, skill):
        self.skills[skill.skill_id] = skill

    def get_version(self, skill_id, version):
        return self.versions.get((skill_id, version))

    def list_versions(self, skill_id):
        return [v for (s, _), v in self.versions.items() if s == skill_id]

    def put_version(self, version):
        self.versions[(version.skill_id, version.version)] = version

    def list_skills(self):
        return list(self.skills.values())

    def tool_known(self, tool_id):
        return True


class Teams:
    def __init__(self, admins: set[tuple[str, str]], *, down: bool = False) -> None:
        self.admins = admins
        self.down = down
        self.calls: list[tuple[str, str]] = []

    def __call__(self, team_id: str, user_id: str) -> bool:
        self.calls.append((team_id, user_id))
        if self.down:
            raise FabricError(SharedErrorCode.SERVICE_UNAVAILABLE, "teams down", http_status=503)
        return (team_id, user_id) in self.admins


def _svc(*, team_on=True, user_on=True, admins=frozenset(), down=False):
    teams = Teams(set(admins), down=down)
    switches = {("team", "skills"): team_on, ("user", "skills"): user_on}
    svc = sr.SkillRegistryService(
        Repo(),
        clock=lambda: "2026-10-30T00:00:00Z",
        team_admin=teams,
        owner_kind_allowed=lambda owner, kind: switches[(owner, kind)],
    )
    return svc, teams


def _caller(user: str, permissions=CREATE, teams=()):
    return sr.SkillCaller(user_id=user, permissions=set(permissions), team_ids=list(teams))


def _team_skill(svc, caller, team="team-a"):
    return svc.create_skill(
        owner_scope=m.OwnerScope.TEAM, tenant_id="t-1", name="t", team_id=team, caller=caller
    )


_USER_SKILLS = iter(f"u-{i}" for i in range(1000))


def _user_skill(svc, caller):
    return svc.create_skill(
        owner_scope=m.OwnerScope.USER, tenant_id="t-1", name=next(_USER_SKILLS), caller=caller
    )


# ----------------------------------------------------------------- create


def test_team_skill_needs_a_team_id_and_other_scopes_refuse_one_BR4_10():
    svc, _ = _svc()
    with pytest.raises(sr.SkillValidationError):
        svc.create_skill(
            owner_scope=m.OwnerScope.TEAM, tenant_id="t-1", name="t", caller=_caller("u", ADMIN)
        )
    for scope in (m.OwnerScope.TENANT, m.OwnerScope.USER):
        with pytest.raises(sr.SkillValidationError):
            svc.create_skill(
                owner_scope=scope,
                tenant_id="t-1",
                name="x",
                team_id="team-a",
                caller=_caller("u", ADMIN),
            )


def test_tenant_admin_creates_a_team_skill_without_asking_teams_BR21_2():
    svc, teams = _svc()
    skill = _team_skill(svc, _caller("admin", ADMIN))
    assert (skill.owner_scope, skill.team_id, skill.owner_id, skill.tenant_id) == (
        m.OwnerScope.TEAM,
        "team-a",
        "team-a",
        "t-1",
    )
    assert teams.calls == []


def test_team_admin_creates_a_team_skill_others_are_refused_BR2_6():
    svc, teams = _svc(admins={("team-a", "lead")})
    assert _team_skill(svc, _caller("lead")).team_id == "team-a"
    with pytest.raises(sr.SkillOwnerCheckFailed):
        _team_skill(svc, _caller("member"))
    assert teams.calls == [("team-a", "lead"), ("team-a", "member")]


def test_a_failed_team_lookup_never_allows_BR21_2():
    svc, _ = _svc(down=True)
    with pytest.raises(FabricError) as exc:
        _team_skill(svc, _caller("lead"))
    assert exc.value.http_status == 503


def test_switches_gate_create_BR3_2():
    svc, _ = _svc(team_on=False, user_on=False)
    with pytest.raises(sr.SkillOwnerCheckFailed):
        _team_skill(svc, _caller("admin", ADMIN))
    with pytest.raises(sr.SkillOwnerCheckFailed):
        _user_skill(svc, _caller("u-1"))


def test_user_skill_is_owned_by_its_creator_BR4_10():
    svc, teams = _svc()
    skill = _user_skill(svc, _caller("u-1"))
    assert (skill.owner_scope, skill.owner_id, skill.team_id) == (m.OwnerScope.USER, "u-1", None)
    assert teams.calls == []


def test_create_needs_skills_create():
    svc, _ = _svc()
    with pytest.raises(sr.SkillOwnerCheckFailed):
        _user_skill(svc, _caller("u-1", permissions=set()))


# ----------------------------------------------------------- edit and retire


def test_user_skill_edits_are_the_owners_BR2_2():
    svc, _ = _svc()
    skill = _user_skill(svc, _caller("u-1"))
    body = {"description": "Does one thing. Use when asked.", "instructions": "Do it."}
    svc.publish_version(skill.skill_id, body, published_by="u-1", caller=_caller("u-1"))
    for other in (_caller("u-2"), _caller("admin", ADMIN)):
        with pytest.raises(sr.SkillOwnerCheckFailed):
            svc.publish_version(skill.skill_id, body, published_by=other.user_id, caller=other)


def test_user_skill_retire_by_owner_or_tenant_admin_BR4_12():
    svc, _ = _svc()
    a = _user_skill(svc, _caller("u-1"))
    b = _user_skill(svc, _caller("u-1"))
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.retire_skill(a.skill_id, caller=_caller("u-2"))
    assert svc.retire_skill(a.skill_id, caller=_caller("u-1")).status is m.FabricSkillStatus.RETIRED
    assert svc.retire_skill(b.skill_id, caller=_caller("admin", ADMIN)).status is (
        m.FabricSkillStatus.RETIRED
    )


def test_switch_off_refuses_edits_but_never_a_retire_BR3_2():
    svc, _ = _svc(admins={("team-a", "lead")})
    team = _team_skill(svc, _caller("lead"))
    mine = _user_skill(svc, _caller("u-1"))
    svc._owner_kind_allowed = lambda owner, kind: False  # the admin turns both off
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.publish_version(
            team.skill_id,
            {"description": "d", "instructions": "x"},
            published_by="lead",
            caller=_caller("lead"),
        )
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.publish_version(
            mine.skill_id,
            {"description": "Does one thing. Use when asked.", "instructions": "x"},
            published_by="u-1",
            caller=_caller("u-1"),
        )
    svc.retire_skill(team.skill_id, caller=_caller("lead"))
    svc.retire_skill(mine.skill_id, caller=_caller("u-1"))


def test_team_skill_edit_and_retire_by_team_admin_BR2_6():
    svc, _ = _svc(admins={("team-a", "lead")})
    skill = _team_skill(svc, _caller("lead"))
    v = svc.publish_version(
        skill.skill_id,
        {"description": "Does one thing. Use when asked.", "instructions": "x"},
        published_by="lead",
        caller=_caller("lead"),
    )
    svc.set_default_version(skill.skill_id, v.version, caller=_caller("lead"))
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.retire_skill(skill.skill_id, caller=_caller("member", teams=["team-a"]))
    svc.retire_skill(skill.skill_id, caller=_caller("lead"))


def test_platform_and_tenant_rules_are_unchanged():
    svc, _ = _svc()
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.create_skill(
            owner_scope=m.OwnerScope.PLATFORM, tenant_id="t-1", name="p", caller=_caller("u", ADMIN)
        )
    tenant = svc.create_skill(
        owner_scope=m.OwnerScope.TENANT, tenant_id="t-1", name="t", caller=_caller("u")
    )
    assert tenant.owner_id == "t-1"


# ----------------------------------------------------------------- visibility


def test_who_sees_a_skill_FR5_2():
    svc, _ = _svc(admins={("team-a", "lead")})
    team = _team_skill(svc, _caller("lead"))
    mine = _user_skill(svc, _caller("u-1"))
    tenant = svc.create_skill(
        owner_scope=m.OwnerScope.TENANT, tenant_id="t-1", name="t", caller=_caller("u")
    )
    member = _caller("u-2", teams=["team-a"])
    outsider = _caller("u-3")
    admin = _caller("boss", ADMIN)
    assert sr.visible_to(team, member) and not sr.visible_to(team, outsider)
    assert sr.visible_to(mine, _caller("u-1")) and not sr.visible_to(mine, member)
    assert all(sr.visible_to(tenant, c) for c in (member, outsider))
    # A tenant admin sees every skill in the tenant, so they can retire kept ones.
    assert sr.visible_to(team, admin) and sr.visible_to(mine, admin)


def test_entitlement_follows_the_switch_BR3_2():
    team = m.FabricSkill(
        skill_id="s",
        owner_scope=m.OwnerScope.TEAM,
        owner_id="team-a",
        tenant_id="t-1",
        team_id="team-a",
        name="t",
        status=m.FabricSkillStatus.ACTIVE,
        default_version="1",
    )
    member = _caller("u-2", teams=["team-a"])
    assert sr.entitled(team, member, owner_kind_allowed=lambda o, k: True)
    assert not sr.entitled(team, member, owner_kind_allowed=lambda o, k: False)
    assert not sr.entitled(
        team.model_copy(update={"status": m.FabricSkillStatus.RETIRED}),
        member,
        owner_kind_allowed=lambda o, k: True,
    )
