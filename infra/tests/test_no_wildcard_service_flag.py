"""Guardrail: ALLOW_UNCONFIGURED_SERVICE_WILDCARD must never appear in source.

This env var was a development-only escape hatch that granted wildcard authority
to any IAM-authenticated service when AUTH_TABLE_NAME was not configured. It has
been removed from the codebase. This test ensures it never comes back — in CDK
stack definitions, Lambda environment configs, deploy scripts, or CI pipelines.

"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# Directories that should never reference the wildcard flag
SEARCH_DIRS = [
    REPO_ROOT / "infra",
    REPO_ROOT / "backend" / "src",
    REPO_ROOT / "cicd",
    REPO_ROOT / "scripts",
]

# File extensions to check
SEARCH_EXTENSIONS = {".py", ".ts", ".js", ".yaml", ".yml", ".json", ".sh"}

# This test file itself references the name (for documentation) — exclude it.
THIS_FILE = Path(__file__).resolve()

FORBIDDEN_PATTERN = re.compile(r"ALLOW_UNCONFIGURED_SERVICE_WILDCARD")


def test_no_wildcard_service_flag_in_source():
    """No source file may reference ALLOW_UNCONFIGURED_SERVICE_WILDCARD."""
    violations: list[str] = []

    for search_dir in SEARCH_DIRS:
        if not search_dir.exists():
            continue
        for path in search_dir.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in SEARCH_EXTENSIONS:
                continue
            if path.resolve() == THIS_FILE:
                continue
            # Skip lock files and generated artifacts
            if "uv.lock" in path.name or "node_modules" in str(path):
                continue
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if FORBIDDEN_PATTERN.search(content):
                violations.append(str(path.relative_to(REPO_ROOT)))

    assert not violations, (
        "ALLOW_UNCONFIGURED_SERVICE_WILDCARD has been removed from the platform. "
        f"Found references in: {violations}"
    )
