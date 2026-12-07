"""Guardrail — a privately cacheable API answer carries ``Vary: Authorization``.

``Cache-Control: private, max-age=N`` lets the browser's own cache answer a repeat
request for N seconds, keyed by URL alone. Two people signed in one after the other in
the same browser profile then share that cache: the second gets the first one's answer.
The API authenticates with the ``Authorization`` header only (the custom authorizer's
identity source), so ``Vary: Authorization`` is what keys the cached entry to the
caller.

This sweeps every non-test Python file under ``backend/src`` for a headers dict whose
``Cache-Control`` is ``private`` with a ``max-age`` — written inline or through a
module-level string constant — and fails unless the same dict sets ``Vary`` to include
``Authorization``. A ``headers["Cache-Control"] = ...`` assignment needs a ``Vary``
assignment in the same function.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"


def _is_private_max_age(value: str) -> bool:
    directives = {part.strip().split("=", 1)[0].lower() for part in value.split(",")}
    return "private" in directives and "max-age" in directives


def _module_constants(tree: ast.Module) -> dict[str, str]:
    constants: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value.value
    return constants


def _string(node: ast.AST | None, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _header_key(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.lower()
    return None


def _offenders_in(path: Path, root: Path = BACKEND_SRC) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    constants = _module_constants(tree)
    offenders: list[str] = []
    rel = path.relative_to(root)

    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            headers = {
                _header_key(k): _string(v, constants)
                for k, v in zip(node.keys, node.values, strict=True)
                if _header_key(k) is not None
            }
            cache = headers.get("cache-control")
            if cache and _is_private_max_age(cache):
                vary = headers.get("vary") or ""
                if "authorization" not in vary.lower():
                    offenders.append(f"{rel}:{node.lineno}")
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            sets_private, sets_vary = None, False
            for stmt in ast.walk(node):
                if not isinstance(stmt, ast.Assign):
                    continue
                for target in stmt.targets:
                    if not isinstance(target, ast.Subscript):
                        continue
                    key = _header_key(target.slice)
                    value = _string(stmt.value, constants) or ""
                    if key == "cache-control" and _is_private_max_age(value):
                        sets_private = stmt.lineno
                    if key == "vary" and "authorization" in value.lower():
                        sets_vary = True
            if sets_private and not sets_vary:
                offenders.append(f"{rel}:{sets_private}")
    return offenders


def _source_files() -> list[Path]:
    return [
        path
        for path in BACKEND_SRC.rglob("*.py")
        if "__pycache__" not in path.parts
        and "tests" not in path.parts
        and not path.name.startswith("test_")
    ]


def test_private_max_age_answers_vary_on_authorization():
    offenders = [o for path in _source_files() for o in _offenders_in(path)]
    assert not offenders, (
        "Cache-Control: private, max-age=... without Vary: Authorization lets one "
        "user's cached answer be served to the next user of the same browser:\n  "
        + "\n  ".join(sorted(offenders))
    )


def test_the_sweep_sees_inline_and_constant_cache_headers(tmp_path):
    """The detector itself: both spellings are caught, and Vary clears them."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text(
        '_C = "private, max-age=300"\n'
        'x = {"Cache-Control": _C}\n'
        'y = {"Cache-Control": "private, max-age=60"}\n'
        'z = {"Cache-Control": "private, max-age=60", "Vary": "Authorization"}\n'
        'p = {"Cache-Control": "public, max-age=60"}\n'
        'n = {"Cache-Control": "private"}\n'
        "def f(r):\n"
        '    r.headers["cache-control"] = "private, max-age=5"\n'
    )
    assert sorted(_offenders_in(src / "a.py", root=src)) == ["a.py:2", "a.py:3", "a.py:8"]
