"""SkillRegistry domain service (tests first).

The agents API skill bodies and versions, with
platform and tenant owners only for now; team and user owners come later.
A skill version holds behaviour only and never executable code, and
requested tools never grant anything.

Tests first per the custom Testing Contract.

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

from domain import models as m  # noqa: E402
from domain import skills_registry as sr  # noqa: E402

FIXED_NOW = "2026-10-25T00:00:00+00:00"


def _clock() -> str:
    return FIXED_NOW


class FakeSkillRepo:
    def __init__(self) -> None:
        self.skills: dict[str, m.FabricSkill] = {}
        self.versions: dict[tuple[str, str], m.FabricSkillVersion] = {}
        self.known_tool_ids: set[str] = {"tool-search", "tool-write"}

    def get_skill(self, skill_id: str) -> m.FabricSkill | None:
        return self.skills.get(skill_id)

    def put_skill(self, skill: m.FabricSkill) -> None:
        self.skills[skill.skill_id] = skill

    def get_version(self, skill_id: str, version: str) -> m.FabricSkillVersion | None:
        return self.versions.get((skill_id, version))

    def list_versions(self, skill_id: str) -> list[m.FabricSkillVersion]:
        return [v for (s, _), v in self.versions.items() if s == skill_id]

    def put_version(self, version: m.FabricSkillVersion) -> None:
        self.versions[(version.skill_id, version.version)] = version

    def list_skills(self):
        return list(self.skills.values())

    def tool_known(self, tool_id: str) -> bool:
        return tool_id in self.known_tool_ids


def _service(repo: FakeSkillRepo) -> sr.SkillRegistryService:
    return sr.SkillRegistryService(repo, clock=_clock)


# ---------------------------------------------------------------------------
# test_skill_bodies_and_versions_BR4_9 — the agents API bodies & versions
# ---------------------------------------------------------------------------


def test_skill_bodies_and_versions_BR4_9() -> None:
    repo = FakeSkillRepo()
    svc = _service(repo)

    skill = svc.create_skill(
        owner_scope=m.OwnerScope.TENANT,
        owner_id="t-1",
        tenant_id="t-1",
        name="summarise",
        permissions={"skills:create"},
    )
    assert skill.status is m.FabricSkillStatus.DRAFT
    assert skill.default_version is None
    assert skill.requested_tool_ids == []

    # A version holds behaviour and may request tools it cannot grant.
    v1 = svc.publish_version(
        skill.skill_id,
        {
            "description": "Does one thing. Use when asked.",
            "instructions": "Summarise the text.",
            "requested_tool_ids": ["tool-search"],
        },
        published_by="u-1",
        permissions={"skills:edit"},
    )
    assert v1.version == "1"
    assert v1.digest
    assert v1.requested_tool_ids == ["tool-search"]

    # A version carrying executable code is refused.
    with pytest.raises(sr.SkillValidationError):
        svc.publish_version(
            skill.skill_id,
            {
                "description": "Does one thing. Use when asked.",
                "instructions": "x",
                "code": "print('side effect')",
            },
            published_by="u-1",
            permissions={"skills:edit"},
        )

    # A version requesting an unregistered tool id is refused.
    with pytest.raises(sr.SkillValidationError):
        svc.publish_version(
            skill.skill_id,
            {
                "description": "Does one thing. Use when asked.",
                "instructions": "x",
                "requested_tool_ids": ["tool-ghost"],
            },
            published_by="u-1",
            permissions={"skills:edit"},
        )

    # Versions are immutable: a second publish gets the next version string,
    # not an edit.
    v2 = svc.publish_version(
        skill.skill_id,
        {"description": "Does one thing. Use when asked.", "instructions": "Summarise concisely."},
        published_by="u-1",
        permissions={"skills:edit"},
    )
    assert v2.version == "2"
    assert repo.get_version(skill.skill_id, "1").instructions == "Summarise the text."

    # Setting the default version rewrites the read-only requestedToolIds.
    updated = svc.set_default_version(skill.skill_id, "1", permissions={"skills:edit"})
    assert updated.default_version == "1"
    assert updated.requested_tool_ids == ["tool-search"]
    assert updated.status is m.FabricSkillStatus.ACTIVE


# ---------------------------------------------------------------------------
# test_platform_and_tenant_owners — phase-1 owners only (team/user are)
# ---------------------------------------------------------------------------


def test_platform_and_tenant_owners() -> None:
    repo = FakeSkillRepo()
    svc = _service(repo)

    # Platform skill needs platform.agents:manage; agents:manage alone is refused.
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.create_skill(
            owner_scope=m.OwnerScope.PLATFORM,
            owner_id="platform",
            tenant_id="platform",
            name="seeded",
            permissions={"agents:manage"},
        )
    plat = svc.create_skill(
        owner_scope=m.OwnerScope.PLATFORM,
        owner_id="platform",
        tenant_id="platform",
        name="seeded",
        permissions={"platform.agents:manage"},
    )
    assert plat.owner_scope is m.OwnerScope.PLATFORM

    # Tenant skill needs skills:create.
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.create_skill(
            owner_scope=m.OwnerScope.TENANT,
            owner_id="t-1",
            tenant_id="t-1",
            name="tenant-skill",
            permissions={"agents:read"},
        )
    tenant = svc.create_skill(
        owner_scope=m.OwnerScope.TENANT,
        owner_id="t-1",
        tenant_id="t-1",
        name="tenant-skill",
        permissions={"skills:create"},
    )
    assert tenant.owner_scope is m.OwnerScope.TENANT

    # Team and user owners need their tenant switch, which is off by default
    # test_skill_scopes.py covers them in full.
    with pytest.raises(sr.SkillOwnerCheckFailed):
        svc.create_skill(
            owner_scope=m.OwnerScope.USER,
            tenant_id="t-1",
            name="my-skill",
            caller=sr.SkillCaller(user_id="u-1", permissions={"skills:create"}),
        )

    # A retire needs skills:delete + the owner check; a switch that is off never
    # refuses it. Here the tenant owner retires their skill.
    retired = svc.retire_skill(tenant.skill_id, permissions={"skills:delete"})
    assert retired.status is m.FabricSkillStatus.RETIRED
