"""SKILL.md in and out, and the Agent Skills rules (amendment 2026-11-10).

The open Agent Skills specification (agentskills.io), which AgentCore, Strands
``AgentSkills`` and SKILL.md tooling share:

* YAML frontmatter with ``name`` (1 to 64 lowercase letters, digits and single
  hyphens) and ``description`` (1 to 1,024 characters: what the skill does and
  when to use it), optional ``license``, ``compatibility`` (at most 500),
  ``metadata`` (string to string) and ``allowed-tools`` (space-separated);
* a Markdown body, the instructions loaded when the model activates the skill;
* reference files under ``references/``, one level deep, loaded on demand.

Media Lake keeps skills behaviour-only: references are text, and
``scripts/`` and ``assets/`` are not accepted. Pure: no AWS imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

NAME_MAX = 64
DESCRIPTION_MAX = 1024
INSTRUCTIONS_MAX = 65536
COMPATIBILITY_MAX = 500
LICENSE_MAX = 200
METADATA_MAX = 20
REFERENCES_MAX = 10
REFERENCE_MAX = 65536
REFERENCES_TOTAL_MAX = 200 * 1024
#: The specification's authoring advice for the body.
LINES_ADVISED = 500
TOKENS_ADVISED = 5000

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_REFERENCE = re.compile(r"^references/[a-z0-9][a-z0-9._-]*[.](md|txt)$")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.DOTALL)


class SkillMdError(ValueError):
    """A SKILL.md or skill field outside the rules, naming the field."""

    def __init__(self, message: str, *, field: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class ParsedSkill:
    name: str
    description: str
    instructions: str
    allowed_tools: list[str] = field(default_factory=list)
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not name or len(name) > NAME_MAX or not _NAME.match(name):
        raise SkillMdError(
            "name must be 1 to 64 lowercase letters, digits and single hyphens", field="name"
        )
    return name


def check_fields(
    *,
    description: Any,
    instructions: Any,
    license: Any = None,  # noqa: A002 - the specification's field name
    compatibility: Any = None,
    metadata: Any = None,
) -> None:
    if (
        not isinstance(description, str)
        or not description.strip()
        or len(description) > DESCRIPTION_MAX
    ):
        raise SkillMdError("description must be 1 to 1,024 characters", field="description")
    if (
        not isinstance(instructions, str)
        or not instructions.strip()
        or len(instructions) > INSTRUCTIONS_MAX
    ):
        raise SkillMdError("instructions must be 1 to 65,536 characters", field="instructions")
    if license is not None and (not isinstance(license, str) or len(license) > LICENSE_MAX):
        raise SkillMdError("license must be at most 200 characters", field="license")
    if compatibility is not None and (
        not isinstance(compatibility, str) or len(compatibility) > COMPATIBILITY_MAX
    ):
        raise SkillMdError("compatibility must be at most 500 characters", field="compatibility")
    if metadata is not None and (
        not isinstance(metadata, dict)
        or len(metadata) > METADATA_MAX
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in metadata.items())
    ):
        raise SkillMdError("metadata maps at most 20 strings to strings", field="metadata")


def check_references(references: Any) -> list[dict[str, str]]:
    """Text files under ``references/``, one level deep, within the size limits."""
    if references is None:
        return []
    if not isinstance(references, list) or len(references) > REFERENCES_MAX:
        raise SkillMdError("at most 10 reference files", field="references")
    seen: set[str] = set()
    total = 0
    out: list[dict[str, str]] = []
    for ref in references:
        path = ref.get("path") if isinstance(ref, dict) else None
        content = ref.get("content") if isinstance(ref, dict) else None
        if not isinstance(path, str) or not isinstance(content, str) or not _REFERENCE.match(path):
            raise SkillMdError(
                "a reference is a .md or .txt file directly under references/", field="references"
            )
        if path in seen:
            raise SkillMdError(f"reference {path} is given twice", field="references")
        size = len(content.encode("utf-8"))
        if size > REFERENCE_MAX:
            raise SkillMdError(f"reference {path} is over 64 KB", field="references")
        total += size
        if total > REFERENCES_TOTAL_MAX:
            raise SkillMdError("references are over 200 KB in total", field="references")
        seen.add(path)
        out.append({"path": path, "content": content})
    return out


def warnings(instructions: str) -> list[str]:
    """The specification's authoring advice, never a refusal."""
    out: list[str] = []
    if instructions.count("\n") + 1 > LINES_ADVISED:
        out.append("The instructions are over 500 lines; move detail into reference files.")
    # About four characters per token for English prose.
    if len(instructions) / 4 > TOKENS_ADVISED:
        out.append(
            "The instructions are over about 5,000 tokens; move detail into reference files."
        )
    return out


def parse(text: str) -> ParsedSkill:
    """A SKILL.md's frontmatter and body, checked against the rules."""
    match = _FRONTMATTER.match(text or "")
    if match is None:
        raise SkillMdError(
            "a SKILL.md starts with YAML frontmatter between --- lines", field="skillMd"
        )
    try:
        front = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise SkillMdError(f"the frontmatter is not valid YAML: {exc}", field="skillMd") from exc
    if not isinstance(front, dict):
        raise SkillMdError("the frontmatter is a mapping", field="skillMd")
    name = check_name(front.get("name"))
    instructions = match.group(2).strip()
    raw_tools = front.get("allowed-tools")
    if raw_tools is not None and not isinstance(raw_tools, str):
        raise SkillMdError("allowed-tools is a space-separated string", field="allowed-tools")
    metadata = front.get("metadata")
    if isinstance(metadata, dict):
        metadata = {str(k): v for k, v in metadata.items()}
    check_fields(
        description=front.get("description"),
        instructions=instructions,
        license=front.get("license"),
        compatibility=front.get("compatibility"),
        metadata=metadata,
    )
    return ParsedSkill(
        name=name,
        description=str(front["description"]).strip(),
        instructions=instructions,
        allowed_tools=(raw_tools or "").split(),
        license=front.get("license"),
        compatibility=front.get("compatibility"),
        metadata=dict(metadata or {}),
    )


def render(skill: ParsedSkill) -> str:
    """A SKILL.md for ``skill``, in the specification's field order."""
    front: dict[str, Any] = {"name": skill.name, "description": skill.description}
    if skill.license:
        front["license"] = skill.license
    if skill.compatibility:
        front["compatibility"] = skill.compatibility
    if skill.metadata:
        front["metadata"] = dict(skill.metadata)
    if skill.allowed_tools:
        front["allowed-tools"] = " ".join(skill.allowed_tools)
    head = yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=1000).strip()
    return f"---\n{head}\n---\n{skill.instructions.strip()}\n"
