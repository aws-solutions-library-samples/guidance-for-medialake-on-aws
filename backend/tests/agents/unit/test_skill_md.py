"""Skills on the Agent Skills standard: SKILL.md in and out, and its rules.

The specification (agentskills.io): YAML frontmatter with ``name`` (1 to 64
lowercase letters, digits and single hyphens) and ``description`` (1 to 1,024
characters), optional ``license``, ``compatibility`` (at most 500), ``metadata``
(string to string) and ``allowed-tools`` (space-separated), then a Markdown body.
Reference files sit under ``references/``, one level deep.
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

from domain import skill_md  # noqa: E402

SAMPLE = """---
name: asset-discovery
description: Find media assets by query, tags or type. Use when the user asks to find or inspect assets.
license: Apache-2.0
compatibility: Media Lake interface agent
metadata:
  owner: media-team
allowed-tools: medialake-api___search_assets medialake-api___get_asset
---
# Asset discovery

Call search_assets first.
"""


def test_parse_reads_frontmatter_and_body():
    parsed = skill_md.parse(SAMPLE)
    assert parsed.name == "asset-discovery"
    assert parsed.description.startswith("Find media assets")
    assert parsed.license == "Apache-2.0"
    assert parsed.compatibility == "Media Lake interface agent"
    assert parsed.metadata == {"owner": "media-team"}
    assert parsed.allowed_tools == ["medialake-api___search_assets", "medialake-api___get_asset"]
    assert parsed.instructions == "# Asset discovery\n\nCall search_assets first."


def test_render_round_trips():
    parsed = skill_md.parse(SAMPLE)
    again = skill_md.parse(skill_md.render(parsed))
    assert again == parsed
    assert skill_md.render(parsed).startswith("---\nname: asset-discovery\n")


@pytest.mark.parametrize(
    "text, field",
    [
        ("no frontmatter at all", "skillMd"),
        ("---\nname: [unclosed\n---\nbody", "skillMd"),
        ("---\ndescription: d\n---\nbody", "name"),
        ("---\nname: ok\n---\nbody", "description"),
        ("---\nname: ok\ndescription: d\n---\n   ", "instructions"),
        ("---\nname: ok\ndescription: d\nmetadata: {a: [1]}\n---\nbody", "metadata"),
    ],
)
def test_parse_refuses_a_malformed_file(text, field):
    with pytest.raises(skill_md.SkillMdError) as err:
        skill_md.parse(text)
    assert err.value.field == field


@pytest.mark.parametrize("name", ["pdf", "asset-discovery", "a1-b2", "x" * 64])
def test_valid_names(name):
    skill_md.check_name(name)


@pytest.mark.parametrize(
    "name", ["", "PDF", "-pdf", "pdf-", "pdf--x", "pdf_x", "pdf x", "x" * 65, "café"]
)
def test_invalid_names(name):
    with pytest.raises(skill_md.SkillMdError) as err:
        skill_md.check_name(name)
    assert err.value.field == "name"


def test_field_limits():
    skill_md.check_fields(description="d" * 1024, instructions="i", compatibility="c" * 500)
    for kwargs, field in (
        ({"description": "", "instructions": "i"}, "description"),
        ({"description": "d" * 1025, "instructions": "i"}, "description"),
        ({"description": "d", "instructions": ""}, "instructions"),
        ({"description": "d", "instructions": "i" * 65537}, "instructions"),
        ({"description": "d", "instructions": "i", "compatibility": "c" * 501}, "compatibility"),
        ({"description": "d", "instructions": "i", "license": "l" * 201}, "license"),
        (
            {
                "description": "d",
                "instructions": "i",
                "metadata": {f"k{i}": "v" for i in range(21)},
            },
            "metadata",
        ),
    ):
        with pytest.raises(skill_md.SkillMdError) as err:
            skill_md.check_fields(**kwargs)
        assert err.value.field == field


def test_reference_rules():
    ok = [
        {"path": "references/guide.md", "content": "x"},
        {"path": "references/a-1.txt", "content": "y"},
    ]
    assert skill_md.check_references(ok) == ok
    for refs in (
        [{"path": "guide.md", "content": "x"}],
        [{"path": "references/deep/guide.md", "content": "x"}],
        [{"path": "references/../secret.md", "content": "x"}],
        [{"path": "references/run.py", "content": "x"}],
        [{"path": "references/a.md", "content": "x"}, {"path": "references/a.md", "content": "y"}],
        [{"path": f"references/r{i}.md", "content": "x"} for i in range(11)],
        [{"path": "references/big.md", "content": "x" * 65537}],
        [{"path": f"references/r{i}.md", "content": "x" * 60000} for i in range(4)],
        [{"path": "references/a.md"}],
    ):
        with pytest.raises(skill_md.SkillMdError) as err:
            skill_md.check_references(refs)
        assert err.value.field == "references"


def test_authoring_warnings():
    assert skill_md.warnings("short body") == []
    long_lines = "\n".join(["line"] * 501)
    assert any("500 lines" in w for w in skill_md.warnings(long_lines))
    many_tokens = "word " * 21000
    assert any("5,000 tokens" in w for w in skill_md.warnings(many_tokens))
