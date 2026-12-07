"""SKILL.md import and export over the agents API (amendment 2026-11-10)."""

from __future__ import annotations

from c1_schemas import validate

EDITOR = "skills:create,skills:edit,skills:delete"

SKILL_MD = """---
name: clip-review
description: Review a clip's metadata. Use when the user asks whether a clip is ready to publish.
metadata:
  reviewTeam: Media Ops
---
Check the title, rights and transcript, then say what is missing.
"""


def _post(invoke, claims, path, body, key):
    return invoke("POST", path, claims=claims, body=body, headers={"Idempotency-Key": key})


def test_import_then_export_round_trips(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    created = _post(
        invoke,
        editor,
        "/agents/skills",
        {
            "ownerScope": "tenant",
            "skillMd": SKILL_MD,
            "references": [{"path": "references/rights.md", "content": "Rights rules."}],
        },
        "key-30000001",
    )
    assert created["statusCode"] == 201, created["body"]
    skill = created["body"]["data"]
    validate("Skill", skill)
    assert (skill["name"], skill["status"], skill["defaultVersion"]) == (
        "clip-review",
        "active",
        "1",
    )
    assert skill["description"].startswith("Review a clip")

    versions = invoke("GET", f"/agents/skills/{skill['id']}/versions", claims=editor)
    (v1,) = versions["body"]["data"]["items"]
    validate("SkillVersion", v1)
    assert v1["metadata"] == {"reviewTeam": "Media Ops"}
    assert v1["references"] == [{"path": "references/rights.md", "content": "Rights rules."}]
    assert v1["warnings"] == []

    exported = invoke("GET", f"/agents/skills/{skill['id']}/versions/1/skill-md", claims=editor)
    assert exported["statusCode"] == 200, exported["body"]
    data = exported["body"]["data"]
    validate("SkillMd", data)
    assert data["skillMd"].startswith("---\nname: clip-review\n")
    assert "reviewTeam: Media Ops" in data["skillMd"]
    assert data["references"] == v1["references"]

    # A second skill of the same name for the same owner is a conflict.
    again = _post(
        invoke,
        editor,
        "/agents/skills",
        {"ownerScope": "tenant", "skillMd": SKILL_MD},
        "key-30000002",
    )
    assert again["statusCode"] == 409, again["body"]


def test_publish_from_skill_md_and_bad_files(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    skill = _post(
        invoke,
        editor,
        "/agents/skills",
        {"ownerScope": "tenant", "name": "clip-review"},
        "key-30000003",
    )["body"]["data"]
    published = _post(
        invoke,
        editor,
        f"/agents/skills/{skill['id']}/versions",
        {"skillMd": SKILL_MD},
        "key-30000004",
    )
    assert published["statusCode"] == 201, published["body"]
    assert published["body"]["data"]["name"] == "clip-review"
    for body, field in (
        ({"skillMd": "no frontmatter"}, "skillMd"),
        ({"skillMd": SKILL_MD.replace("clip-review", "other-name")}, "name"),
        (
            {
                "description": "d",
                "instructions": "x",
                "references": [{"path": "scripts/run.py", "content": "x"}],
            },
            "references",
        ),
    ):
        bad = _post(
            invoke,
            editor,
            f"/agents/skills/{skill['id']}/versions",
            body,
            f"key-3{hash(field) % 10**7:07d}",
        )
        assert bad["statusCode"] == 422, bad["body"]
        assert bad["body"]["error"]["details"]["field"] == field
    missing = invoke("GET", f"/agents/skills/{skill['id']}/versions/9/skill-md", claims=editor)
    assert missing["statusCode"] == 404
