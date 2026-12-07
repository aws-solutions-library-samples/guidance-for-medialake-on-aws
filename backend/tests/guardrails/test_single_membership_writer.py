"""Guardrail: membership and active-tenant rows have exactly one writer.

``shared_utilities.membership.MembershipStore`` is the only code allowed to
write ``PK=USER#{u}, SK=MEMBERSHIP#TENANT#{t}`` rows or the
``SK=ACTIVE_TENANT`` pointer. Six code paths used to write them, each with
its own row shape, role vocabulary and conditions; one of them wrote a role
the tenants domain rejected, and its members vanished from the member list.

This scans backend code and the custom resources with :mod:`ast`. A write
call (``put_item``, ``update_item``, ``delete_item``, ``transact_write_items``,
``batch_write_item``) is flagged when, in the same function, a string literal
or f-string spells one of the protected sort keys. Reads are not flagged.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCAN_GLOBS = ("backend/src/**/*.py", "infra/custom_resources/**/*.py")
SKIP_PARTS = {".venv", "venv", "site-packages", "__pycache__", "node_modules", "tests"}

#: The one sanctioned writer.
OWNER = "layers/shared-utilities/python/shared_utilities/membership.py"

WRITE_METHODS = {
    "put_item",
    "update_item",
    "delete_item",
    "transact_write_items",
    "batch_write_item",
}
PROTECTED_MARKERS = ("MEMBERSHIP#TENANT#", "ACTIVE_TENANT")


def _files() -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for pattern in SCAN_GLOBS:
        for path in REPO_ROOT.glob(pattern):
            if SKIP_PARTS.isdisjoint(path.relative_to(REPO_ROOT).parts):
                found.append(path)
    return sorted(found)


def _string_parts(node: ast.AST) -> list[str]:
    """Literal text in a node: plain strings and the constant parts of f-strings."""
    out: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            out.append(child.value)
    return out


def _protected_keys(func: ast.AST) -> set[str]:
    hits: set[str] = set()
    for text in _string_parts(func):
        # Docstrings and comments describing the key are fine; a key is a short
        # literal that starts with the marker (or equals the pointer SK).
        stripped = text.strip()
        if stripped == "ACTIVE_TENANT" or stripped.startswith("MEMBERSHIP#TENANT#"):
            hits.add(stripped)
    return hits


def _writes(func: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITE_METHODS
    ]


def _violations(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(REPO_ROOT).as_posix()
    found = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        writes = _writes(func)
        keys = _protected_keys(func)
        if writes and keys:
            calls = ", ".join(sorted({w.func.attr for w in writes}))
            found.append(f"{rel}:{func.lineno} {func.name}() calls {calls} with {sorted(keys)}")
    return found


FILES = _files()


def test_the_scan_covers_the_known_former_writers():
    """If these move, the scan must still see them, or it proves nothing."""
    rels = {p.relative_to(REPO_ROOT).as_posix() for p in FILES}
    for expected in (
        "backend/src/users/infra/repositories.py",
        "backend/src/tenants/infra/repository.py",
        "backend/src/me/api/repository.py",
        "backend/src/auth/post_authentication/handler.py",
        "backend/src/permissions/workers/provision_tenant/handler.py",
        "infra/custom_resources/seed_initial_user_tenant/handler.py",
    ):
        assert expected in rels, expected


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_no_membership_writes_outside_the_store(path: pathlib.Path):
    problems = _violations(path)
    assert not problems, (
        "Membership and active-tenant rows are written only by "
        f"{OWNER} (MembershipStore). Use it instead:\n  " + "\n  ".join(problems)
    )


def test_the_detector_catches_a_direct_write(tmp_path):
    """The scan must actually flag the pattern it exists to forbid."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        "def bad(table, u, t):\n"
        "    table.put_item(Item={'PK': f'USER#{u}', 'SK': f'MEMBERSHIP#TENANT#{t}'})\n"
        "def pointer(table, u):\n"
        "    table.delete_item(Key={'PK': f'USER#{u}', 'SK': 'ACTIVE_TENANT'})\n"
        "def read(table, u):\n"
        "    return table.get_item(Key={'PK': f'USER#{u}', 'SK': 'ACTIVE_TENANT'})\n"
    )
    tree = ast.parse(sample.read_text())
    flagged = [
        f.name
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef) and _writes(f) and _protected_keys(f)
    ]
    assert flagged == ["bad", "pointer"]
