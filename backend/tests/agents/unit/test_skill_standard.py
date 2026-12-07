"""The skill registry on the Agent Skills shape (amendment 2026-11-10).

A skill is named by a SkillName fixed at create and unique per owner. A version
carries a description (what and when), the instructions body, text references,
requested tools (a request, never a grant) and optional license, compatibility
and metadata. A SKILL.md can create a skill or publish a version, and any
version exports as one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (
    str(_BACKEND / "src" / "agents"),
    str(_BACKEND.parent / "layers" / "shared-utilities" / "python"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from domain import models as m  # noqa: E402
from domain import skill_md  # noqa: E402
from domain import skills_registry as sr  # noqa: E402
from test_skills_registry import FakeSkillRepo  # noqa: E402

TENANT_ADMIN = sr.SkillCaller(
    user_id="u-1", permissions={"skills:create", "skills:edit", "skills:delete"}
)

SKILL_MD = """---
name: asset-triage
description: Triage newly ingested assets. Use when the user asks what arrived recently.
allowed-tools: tool-search
metadata:
  owner: media
---
Search recent assets, then group them by type.
"""


class Repo(FakeSkillRepo):
    def list_skills(self):
        return list(self.skills.values())


def _svc(repo=None):
    return sr.SkillRegistryService(repo or Repo(), clock=lambda: "2026-11-10T00:00:00Z")


def _create(svc, name="asset-triage"):
    return svc.create_skill(
        owner_scope=m.OwnerScope.TENANT, tenant_id="t-1", name=name, caller=TENANT_ADMIN
    )


def _version(**over):
    body = {
        "description": "Triage newly ingested assets. Use when the user asks what arrived.",
        "instructions": "Search recent assets.",
        "references": [{"path": "references/types.md", "content": "Video, audio, image."}],
        "requested_tool_ids": ["tool-search"],
        "license": "Apache-2.0",
        "compatibility": None,
        "metadata": {"owner": "media"},
    }
    body.update(over)
    return body


def test_names_are_slugs_unique_per_owner():
    svc = _svc()
    _create(svc)
    with pytest.raises(sr.SkillValidationError) as err:
        _create(svc, name="Asset Triage")
    assert err.value.field == "name"
    with pytest.raises(sr.SkillNameTaken):
        _create(svc)
    # Another tenant's skill of the same name does not clash.
    svc.create_skill(
        owner_scope=m.OwnerScope.TENANT, tenant_id="t-2", name="asset-triage", caller=TENANT_ADMIN
    )


def test_a_retired_name_can_be_reused():
    svc = _svc()
    first = _create(svc)
    svc.retire_skill(first.skill_id, caller=TENANT_ADMIN)
    assert _create(svc).skill_id != first.skill_id


def test_a_version_carries_the_agent_skills_fields_and_sets_the_skill_description():
    svc = _svc()
    skill = _create(svc)
    version = svc.publish_version(
        skill.skill_id, _version(), published_by="u-1", caller=TENANT_ADMIN
    )
    assert (version.description, version.instructions) == (
        "Triage newly ingested assets. Use when the user asks what arrived.",
        "Search recent assets.",
    )
    assert version.references == [
        {"path": "references/types.md", "content": "Video, audio, image."}
    ]
    assert (version.license, version.metadata) == ("Apache-2.0", {"owner": "media"})
    updated = svc.set_default_version(skill.skill_id, version.version, caller=TENANT_ADMIN)
    assert updated.description == version.description
    assert updated.requested_tool_ids == ["tool-search"]


@pytest.mark.parametrize(
    "over, field",
    [
        ({"description": ""}, "description"),
        ({"instructions": ""}, "instructions"),
        ({"references": [{"path": "scripts/x.py", "content": "x"}]}, "references"),
        ({"requested_tool_ids": ["tool-unknown"]}, "requestedToolIds"),
        ({"script": "rm -rf /"}, "script"),
    ],
)
def test_a_bad_version_is_refused(over, field):
    svc = _svc()
    skill = _create(svc)
    with pytest.raises(sr.SkillValidationError) as err:
        svc.publish_version(
            skill.skill_id, _version(**over), published_by="u-1", caller=TENANT_ADMIN
        )
    assert err.value.field == field


def test_publish_from_skill_md_needs_the_same_name():
    svc = _svc()
    skill = _create(svc)
    version = svc.publish_version(
        skill.skill_id,
        {"skill_md": SKILL_MD, "references": []},
        published_by="u-1",
        caller=TENANT_ADMIN,
    )
    assert version.requested_tool_ids == ["tool-search"]
    assert version.instructions == "Search recent assets, then group them by type."
    other = _create(svc, name="other-skill")
    with pytest.raises(sr.SkillValidationError) as err:
        svc.publish_version(
            other.skill_id, {"skill_md": SKILL_MD}, published_by="u-1", caller=TENANT_ADMIN
        )
    assert err.value.field == "name"


def test_import_creates_publishes_and_sets_the_default():
    svc = _svc()
    skill, version = svc.import_skill(
        owner_scope=m.OwnerScope.TENANT,
        tenant_id="t-1",
        skill_md=SKILL_MD,
        references=[{"path": "references/types.md", "content": "Video."}],
        caller=TENANT_ADMIN,
    )
    assert (skill.name, skill.default_version, skill.status) == (
        "asset-triage",
        version.version,
        m.FabricSkillStatus.ACTIVE,
    )
    assert skill.description.startswith("Triage newly ingested")
    assert version.references == [{"path": "references/types.md", "content": "Video."}]


def test_export_is_a_skill_md_that_parses_back():
    svc = _svc()
    skill = _create(svc)
    version = svc.publish_version(
        skill.skill_id, _version(), published_by="u-1", caller=TENANT_ADMIN
    )
    exported = svc.export_version(skill.skill_id, version.version)
    assert exported["fileName"] == "SKILL.md"
    assert exported["references"] == version.references
    parsed = skill_md.parse(exported["skillMd"])
    assert (parsed.name, parsed.description, parsed.instructions) == (
        "asset-triage",
        version.description,
        version.instructions,
    )
    assert parsed.allowed_tools == ["tool-search"]


def test_a_skill_is_not_renamed():
    assert not hasattr(sr.SkillRegistryService, "rename_skill")
