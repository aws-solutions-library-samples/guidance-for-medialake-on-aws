"""Guardrail: the domain layer has no AWS SDK imports.

AGENTS.md backend rule 1 — "Domain layer has no AWS imports." — is what keeps
domain logic unit-testable without AWS and keeps adapters swappable. This test
parses every ``backend/src/*/domain/**/*.py`` with :mod:`ast` and fails on any
``import boto3`` / ``import botocore`` / ``from boto3...`` / ``from botocore...``
at ANY nesting depth (a lazy ``import boto3`` inside a function is still SDK
coupling; that was the shape of the permissions violation).

``ALLOWLIST`` records accepted debt with the reason it is accepted. Add an
entry only together with the decision that accepts it.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
DOMAIN_GLOB = "backend/src/*/domain/**/*.py"

FORBIDDEN_ROOTS: frozenset[str] = frozenset({"boto3", "botocore"})

#: repo-relative path -> reason the SDK import is accepted for now.
ALLOWLIST: dict[str, str] = {
    # Imports only the ``ClientError`` exception type to catch what the
    # cognito/repository adapters let through. Translating those into a domain
    # exception changes the adapter contract that routes key on
    # (``e.response["Error"]["Code"]``) — tracked as the remainder.
    "backend/src/users/domain/services.py": "botocore.exceptions.ClientError catch-only",
}


def _domain_files() -> list[pathlib.Path]:
    return sorted(
        p
        for p in REPO_ROOT.glob(DOMAIN_GLOB)
        if "__pycache__" not in p.parts and ".venv" not in p.parts and "/tests/" not in str(p)
    )


def _sdk_imports(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_ROOTS:
                    hits.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in FORBIDDEN_ROOTS:
                hits.append((node.lineno, node.module))
    return hits


_FILES = _domain_files()


def test_glob_matches_domain_modules() -> None:
    """Fail loudly if the layout moves and the glob stops matching anything."""
    assert len(_FILES) > 20, f"only {len(_FILES)} domain files matched {DOMAIN_GLOB}"


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_domain_module_has_no_aws_sdk_import(path: pathlib.Path) -> None:
    rel = str(path.relative_to(REPO_ROOT))
    hits = _sdk_imports(ast.parse(path.read_text(encoding="utf-8"), filename=rel))
    if rel in ALLOWLIST:
        assert hits, f"{rel} is allowlisted but imports no AWS SDK — remove the entry"
        return
    assert not hits, (
        f"{rel} imports the AWS SDK in the domain layer: "
        + ", ".join(f"line {ln}: {name}" for ln, name in hits)
        + ". Move the SDK work into the service's infra/ adapter and inject it."
    )
