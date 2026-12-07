"""The skill catalog a run pins, and the skills the run context carries (amendment 2026-11-10).

Order, deduplicated by name (first wins), at most 24: the agent version's
``skillRefs`` (pinned versions), tenant then platform skill assignments (each at
the skill's default version), then, for a chat run whose version accepts
user-supplied tools, the caller's entitled team and personal skills. The pins go
in the run's registry snapshot; the context resolves them to the name,
description, instructions, references and requested tools the runtime needs.
"""

from __future__ import annotations

import pytest

TENANT = "t-1"


def _skill(
    table,
    skill_id,
    name,
    *,
    scope="tenant",
    owner=TENANT,
    team=None,
    status="active",
    versions=("1",),
):
    from domain.models import FabricSkill, FabricSkillVersion
    from infra.fabric_repositories import SkillRegistryRepository

    repo = SkillRegistryRepository(table.name, tenant_id=TENANT)
    tenant = "platform" if scope == "platform" else TENANT
    repo.put_skill(
        FabricSkill(
            skill_id=skill_id,
            owner_scope=scope,
            owner_id=owner,
            tenant_id=tenant,
            team_id=team,
            name=name,
            status=status,
            default_version=versions[-1] if versions else None,
            description=f"{name} description",
        )
    )
    for v in versions:
        repo.put_version(
            FabricSkillVersion(
                skill_id=skill_id,
                version=v,
                digest=f"sha256:{skill_id}-{v}",
                description=f"{name} v{v}. Use when asked.",
                instructions=f"{name} instructions v{v}",
                references=[{"path": "references/a.md", "content": f"{name} ref"}],
                requested_tool_ids=["s-tool"],
            )
        )


_ASSIGNMENTS = iter(range(1, 10**6))


def _assign(table, skill_id, *, scope="tenant"):
    from domain.models import AgentItemAssignment
    from infra.fabric_repositories import AssignmentRepository

    AssignmentRepository(table.name, tenant_id=TENANT).put(
        AgentItemAssignment(
            assignment_id=f"asg-{next(_ASSIGNMENTS)}",
            tenant_id="platform" if scope == "platform" else TENANT,
            agent_id="agent-1",
            item_type="skill",
            item_id=skill_id,
            scope=scope,
            assigned_by="admin",
            created_at="2026-11-10T00:00:00Z",
        )
    )


class _Version:
    def __init__(self, refs, accepts=False):
        self.skill_refs = refs
        self.accepts_user_supplied_tools = accepts


@pytest.fixture
def assembler(agents_backend):
    from infra.run_catalog import RunCatalogAssembler

    a = RunCatalogAssembler(tenant_id=TENANT, table_name=agents_backend.name)
    # The tenant switches for team and personal skills are on here.
    a._owner_kind_allowed = lambda owner, kind: True
    return a


def test_the_catalog_order_dedupe_and_sources(agents_backend, assembler):
    t = agents_backend
    _skill(t, "sk-pinned", "asset-discovery", versions=("1", "2"))
    _skill(t, "sk-tenant", "clip-review")
    _skill(t, "sk-dup", "asset-discovery")  # same name as the pinned one
    _skill(t, "sk-plat", "pipeline-authoring", scope="platform", owner="platform")
    _skill(t, "sk-retired", "old-skill", status="retired")
    _skill(t, "sk-team", "team-notes", scope="team", owner="team-a", team="team-a")
    _skill(t, "sk-other-team", "other-notes", scope="team", owner="team-b", team="team-b")
    _skill(t, "sk-mine", "my-notes", scope="user", owner="u-1")
    _skill(t, "sk-theirs", "their-notes", scope="user", owner="u-2")
    _assign(t, "sk-tenant")
    _assign(t, "sk-dup")
    _assign(t, "sk-retired")
    _assign(t, "sk-plat", scope="platform")

    refs = assembler.skill_catalog(
        _Version([{"skill_id": "sk-pinned", "version": "1"}], accepts=True),
        agent_id="agent-1",
        user_id="u-1",
        team_ids=["team-a"],
        chat=True,
    )
    assert [(r["skill_id"], r["version"], r["source"]) for r in refs] == [
        ("sk-pinned", "1", "version"),
        ("sk-tenant", "1", "assignment"),
        ("sk-plat", "1", "assignment"),
        ("sk-team", "1", "team"),
        ("sk-mine", "1", "user"),
    ]
    assert refs[0]["digest"] == "sha256:sk-pinned-1"


def test_team_and_personal_skills_need_a_chat_and_the_version_switch(agents_backend, assembler):
    _skill(agents_backend, "sk-mine", "my-notes", scope="user", owner="u-1")
    for version, chat in ((_Version([], accepts=False), True), (_Version([], accepts=True), False)):
        assert (
            assembler.skill_catalog(
                version, agent_id="agent-1", user_id="u-1", team_ids=[], chat=chat
            )
            == []
        )


def test_the_catalog_is_capped_at_24(agents_backend, assembler):
    for i in range(30):
        _skill(agents_backend, f"sk-{i:02d}", f"skill-{i:02d}")
        _assign(agents_backend, f"sk-{i:02d}")
    refs = assembler.skill_catalog(
        _Version([]), agent_id="agent-1", user_id="u-1", team_ids=[], chat=True
    )
    assert len(refs) == 24


def test_the_context_resolves_the_pins(agents_backend, assembler):
    _skill(agents_backend, "sk-pinned", "asset-discovery", versions=("1", "2"))
    skills = assembler.context_skills(
        [
            {
                "skill_id": "sk-pinned",
                "version": "1",
                "digest": "sha256:sk-pinned-1",
                "source": "version",
            }
        ]
    )
    assert skills == [
        {
            "skillId": "sk-pinned",
            "name": "asset-discovery",
            "description": "asset-discovery v1. Use when asked.",
            "version": "1",
            "digest": "sha256:sk-pinned-1",
            "instructions": "asset-discovery instructions v1",
            "references": [{"path": "references/a.md", "content": "asset-discovery ref"}],
            "requestedToolIds": ["s-tool"],
            "source": "version",
        }
    ]
    # A pin whose version no longer exists is left out rather than sent empty.
    assert (
        assembler.context_skills(
            [{"skill_id": "sk-gone", "version": "1", "digest": "x", "source": "version"}]
        )
        == []
    )


def test_a_run_start_pins_the_catalog_in_its_snapshot():
    from dataclasses import fields

    from domain.runs import RunCatalog

    assert "skill_version_refs" in {f.name for f in fields(RunCatalog)}
