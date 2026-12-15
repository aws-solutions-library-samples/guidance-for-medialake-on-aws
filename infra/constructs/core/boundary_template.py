"""Permissions-boundary documents rendered from JSON templates at synth.

A runtime-created IAM role (a per-connector role, the satellite redrive role)
is capped by a CloudFormation-owned managed policy used as its permissions
boundary. The boundary's statements live as a JSON template BESIDE the code
that creates the role (``backend/src/<domain>/...``), not in CDK, so the
backend unit tests can check every inline policy the provisioner writes against
the very document IAM will enforce. A grant the boundary would cap then fails a
test instead of a production call with ``AccessDenied``.

Templates use ``{{Name}}`` placeholders. :func:`render_boundary_document`
substitutes a fixed set of values (CDK tokens allowed), parses the result and
returns an ``iam.PolicyDocument``. Every mismatch raises ``ValueError`` so a
wrong boundary fails ``cdk synth``, never a deploy: a missing file, invalid
JSON, a placeholder with no value, a value the template does not use, or a
document without ``Version`` and a non-empty ``Statement`` list.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aws_cdk import aws_iam as iam

from repo_paths import repo_path

__all__ = ["render_boundary_document", "render_boundary_json"]

_PLACEHOLDER = re.compile(r"\{\{([A-Za-z][A-Za-z0-9]*)\}\}")


def _template_text(relative_path: str) -> str:
    path = Path(repo_path(*relative_path.split("/")))
    if not path.is_file():
        raise ValueError(f"Permissions-boundary template not found: {relative_path}")
    return path.read_text(encoding="utf-8")


def _expand_lists(relative_path: str, text: str, lists: Mapping[str, list[str]]) -> str:
    """Replace a list element that is exactly ``"{{Name}}"`` with the values of ``Name``.

    Lets a template carry a list the template cannot spell out, such as the platform
    bucket ARN patterns of a ``NotResource``. A list value used anywhere else is an error.
    """
    if not lists:
        return text
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{relative_path}: invalid JSON ({exc})") from exc
    used: set[str] = set()

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            out: list[Any] = []
            for item in node:
                match = _PLACEHOLDER.fullmatch(item) if isinstance(item, str) else None
                if match and match.group(1) in lists:
                    used.add(match.group(1))
                    out.extend(lists[match.group(1)])
                else:
                    out.append(walk(item))
            return out
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        return node

    expanded = json.dumps(walk(document))
    unused = sorted(set(lists) - used)
    if unused:
        raise ValueError(
            f"{relative_path}: list value(s) {unused} must replace a whole list element"
        )
    return expanded


def render_boundary_json(
    relative_path: str, values: Mapping[str, str | list[str]]
) -> dict[str, Any]:
    """Render the template at ``relative_path`` (repo-root relative) to a policy dict.

    Raises:
        ValueError: missing file, invalid JSON, an unresolved placeholder, an
            unused value, or a document without ``Version``/``Statement``.
    """
    text = _template_text(relative_path)
    lists = {k: v for k, v in values.items() if isinstance(v, list)}
    text = _expand_lists(relative_path, text, lists)
    values = {k: v for k, v in values.items() if k not in lists}
    used = set(_PLACEHOLDER.findall(text))
    missing = sorted(used - set(values))
    if missing:
        raise ValueError(f"{relative_path}: no value for placeholder(s) {missing}")
    unused = sorted(set(values) - used)
    if unused:
        raise ValueError(f"{relative_path}: value(s) {unused} not used by the template")

    def _substitute(match: re.Match[str]) -> str:
        value = values[match.group(1)]
        if not isinstance(value, str):
            raise ValueError(f"{relative_path}: value for {match.group(1)} must be a string")
        # Escape for a JSON string context; CDK tokens are plain ASCII and pass through.
        return json.dumps(value)[1:-1]

    rendered = _PLACEHOLDER.sub(_substitute, text)
    try:
        document = json.loads(rendered)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{relative_path}: invalid JSON ({exc})") from exc
    statements = document.get("Statement") if isinstance(document, dict) else None
    if not isinstance(document, dict) or "Version" not in document or not statements:
        raise ValueError(f"{relative_path}: needs a Version and a non-empty Statement list")
    if not isinstance(statements, list):
        raise ValueError(f"{relative_path}: Statement must be a list")
    return document


def render_boundary_document(
    relative_path: str, values: Mapping[str, str | list[str]]
) -> iam.PolicyDocument:
    """Render the template at ``relative_path`` into an ``iam.PolicyDocument``."""
    return iam.PolicyDocument.from_json(render_boundary_json(relative_path, values))
