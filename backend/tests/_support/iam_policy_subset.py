"""Check that a permissions boundary allows every grant an inline policy makes.

A runtime-created role's effective permissions are the intersection of its
inline policy and its permissions boundary. A grant the boundary does not also
allow is silently dropped by IAM and surfaces only as ``AccessDenied`` at run
time. These helpers let a backend test render the SAME boundary template CDK
deploys (``{{Name}}`` placeholders, see ``infra/constructs/core/boundary_template.py``)
and assert that every (action, resource) pair of an inline document is covered.

Matching rules, deliberately conservative (anything it cannot prove is reported):

- Actions and resources use PATTERN CONTAINMENT with IAM ``*``/``?`` semantics
  (actions case-insensitively): the boundary pattern must match every string the
  inline pattern can. So a boundary ``arn:aws:s3:::*/*`` covers an inline
  ``arn:aws:s3:::bucket/prefix/*``, a boundary ``*`` covers anything, an inline
  ``*`` is covered only by a boundary ``*``, and a boundary ``?`` never covers an
  inline ``*``.
- When the covering boundary statement has a ``Condition``, the inline statement
  must imply it: for ``StringEquals``/``StringLike`` every inline value must be
  contained in a boundary value (``StringEquals`` needs an exact, wildcard-free
  match); any other operator must appear on the inline statement with the same
  operator and a subset of the values.
- Any boundary ``Deny`` that overlaps the pair fails the check.
- A boundary ``Allow`` with ``NotResource`` covers an inline resource only when no
  ``NotResource`` pattern overlaps it (either pattern contains the other). Overlap is
  how the platform-bucket exclusion is proven: an inline grant naming a platform
  bucket is NOT covered by the wildcard statement, only by a named one.
- ``NotAction``/``NotPrincipal`` anywhere, and ``NotResource`` on an inline statement
  or a boundary ``Deny``, are rejected as unsupported rather than approved.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]

_PLACEHOLDER = re.compile(r"\{\{([A-Za-z][A-Za-z0-9]*)\}\}")


def _expand_lists(node: Any, lists: Mapping[str, list[str]]) -> Any:
    """A list element that is exactly ``"{{Name}}"`` becomes the values of ``Name``."""
    if isinstance(node, list):
        out: list[Any] = []
        for item in node:
            match = _PLACEHOLDER.fullmatch(item) if isinstance(item, str) else None
            if match and match.group(1) in lists:
                out.extend(lists[match.group(1)])
            else:
                out.append(_expand_lists(item, lists))
        return out
    if isinstance(node, dict):
        return {k: _expand_lists(v, lists) for k, v in node.items()}
    return node


def render(template_path: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Render a repo-root-relative boundary template with concrete values."""
    text = (REPO_ROOT / template_path).read_text(encoding="utf-8")
    lists = {k: v for k, v in values.items() if isinstance(v, list)}
    if lists:
        text = json.dumps(_expand_lists(json.loads(text), lists))
    scalars = {k: v for k, v in values.items() if k not in lists}
    missing = sorted(set(_PLACEHOLDER.findall(text)) - set(scalars))
    if missing:
        raise ValueError(f"{template_path}: no value for {missing}")
    rendered = _PLACEHOLDER.sub(lambda m: json.dumps(scalars[m.group(1)])[1:-1], text)
    return json.loads(rendered)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _contains(pattern: str, value: str, *, ignore_case: bool = False) -> bool:
    """Whether every string ``value`` (an IAM glob) can match is also matched by ``pattern``.

    Pattern containment, not string matching: a boundary ``?`` covers one character
    of the inline value but never an inline ``*``, which may stand for many.
    """
    if ignore_case:
        pattern, value = pattern.lower(), value.lower()
    p_len, v_len = len(pattern), len(value)
    # ok[i][j]: pattern[i:] contains value[j:]
    ok = [[False] * (v_len + 1) for _ in range(p_len + 1)]
    ok[p_len][v_len] = True
    for i in range(p_len - 1, -1, -1):
        for j in range(v_len, -1, -1):
            p = pattern[i]
            if p == "*":
                ok[i][j] = ok[i + 1][j] or (j < v_len and ok[i][j + 1])
            elif j < v_len:
                v = value[j]
                if p == "?":
                    ok[i][j] = v != "*" and ok[i + 1][j + 1]
                else:
                    ok[i][j] = v not in "*?" and p == v and ok[i + 1][j + 1]
    return ok[0][0]


_STRING_OPERATORS = {"StringEquals", "StringLike"}


def _conditions(statement: Mapping[str, Any]) -> list[tuple[str, str, list[str]]]:
    return [
        (operator, key.lower(), _as_list(values))
        for operator, block in (statement.get("Condition") or {}).items()
        for key, values in block.items()
    ]


def _implies(
    inline: list[tuple[str, str, list[str]]], operator: str, key: str, values: list[str]
) -> bool:
    """Whether the inline conditions guarantee the boundary condition ``operator key values``."""
    for inline_operator, inline_key, inline_values in inline:
        if inline_key != key:
            continue
        if operator in _STRING_OPERATORS and inline_operator in _STRING_OPERATORS:
            if operator == "StringLike":
                covered = all(any(_contains(b, v) for b in values) for v in inline_values)
            else:  # StringEquals: only exact, wildcard-free inline values qualify
                covered = all(
                    v in values and (inline_operator == "StringEquals" or not set(v) & set("*?"))
                    for v in inline_values
                )
        else:  # any other operator: the inline grant must impose the same test
            covered = inline_operator == operator and set(inline_values) <= set(values)
        if covered:
            return True
    return False


def _unsupported(statement: Mapping[str, Any], *, not_resource_ok: bool = False) -> str:
    banned = (
        ("NotAction", "NotPrincipal")
        if not_resource_ok
        else (
            "NotAction",
            "NotResource",
            "NotPrincipal",
        )
    )
    present = [k for k in banned if k in statement]
    return f"uses {present}, which this checker cannot evaluate" if present else ""


def _matches(boundary_stmt: Mapping[str, Any], action: str, resource: str) -> bool:
    actions = _as_list(boundary_stmt.get("Action"))
    if not any(_contains(a, action, ignore_case=True) for a in actions):
        return False
    if "NotResource" in boundary_stmt:
        excluded = _as_list(boundary_stmt.get("NotResource"))
        return not any(_contains(e, resource) or _contains(resource, e) for e in excluded)
    resources = _as_list(boundary_stmt.get("Resource"))
    return any(_contains(r, resource) for r in resources)


def _overlaps(boundary_stmt: Mapping[str, Any], action: str, resource: str) -> bool:
    """A boundary Deny that could apply to part of the grant (either side contains the other)."""
    actions = _as_list(boundary_stmt.get("Action"))
    resources = _as_list(boundary_stmt.get("Resource"))
    return any(
        _contains(a, action, ignore_case=True) or _contains(action, a, ignore_case=True)
        for a in actions
    ) and any(_contains(r, resource) or _contains(resource, r) for r in resources)


def uncovered(
    boundary: Mapping[str, Any],
    statements: Iterable[Mapping[str, Any]],
    extra_needs: Iterable[tuple[str, str]] = (),
) -> list[str]:
    """Return a description of every inline (action, resource) pair the boundary does not allow."""
    boundary_statements = _as_list(boundary.get("Statement")) if boundary else []
    problems = [
        f"boundary statement {s.get('Sid', '?')} "
        f"{_unsupported(s, not_resource_ok=s.get('Effect') == 'Allow')}"
        for s in boundary_statements
        if _unsupported(s, not_resource_ok=s.get("Effect") == "Allow")
    ]
    allows = [s for s in boundary_statements if s.get("Effect") == "Allow"]
    denies = [s for s in boundary_statements if s.get("Effect") == "Deny"]

    needs: list[tuple[str, str, list[tuple[str, str, list[str]]]]] = []
    for stmt in statements:
        if stmt.get("Effect", "Allow") != "Allow":
            continue
        if _unsupported(stmt):
            problems.append(f"inline statement {stmt.get('Sid', '?')} {_unsupported(stmt)}")
            continue
        conditions = _conditions(stmt)
        for action in _as_list(stmt.get("Action")):
            for resource in _as_list(stmt.get("Resource")):
                needs.append((action, resource, conditions))
    needs.extend((action, resource, []) for action, resource in extra_needs)

    for action, resource, conditions in needs:
        if any(_overlaps(d, action, resource) for d in denies):
            problems.append(f"{action} on {resource}: denied by the boundary")
            continue
        covering = [s for s in allows if _matches(s, action, resource)]
        if not covering:
            problems.append(f"{action} on {resource}: no boundary statement allows it")
            continue
        if not any(all(_implies(conditions, *c) for c in _conditions(s)) for s in covering):
            problems.append(
                f"{action} on {resource}: the boundary adds a condition the inline grant lacks"
            )
    return problems


def assert_allowed(
    boundary: Mapping[str, Any],
    statements: Iterable[Mapping[str, Any]],
    extra_needs: Iterable[tuple[str, str]] = (),
) -> None:
    """Fail when the boundary would cap any grant of ``statements`` or ``extra_needs``."""
    statements = list(statements)
    boundary_statements = _as_list(boundary.get("Statement")) if boundary else []
    assert boundary_statements, "the boundary has no statements"
    problems = uncovered(boundary, statements, extra_needs)
    assert not problems, "Boundary caps inline grants:\n  " + "\n  ".join(problems)
