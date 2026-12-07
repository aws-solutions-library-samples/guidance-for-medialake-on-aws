#!/usr/bin/env python3
"""Fail when the ruff settings that must agree across the repo have drifted.

Three things decide whether ruff answers the same question locally and in CI:

1. The pinned ruff VERSION. It lives in three places that must match —
   ``infra/pyproject.toml``, ``backend/pyproject.toml`` and the
   ``ruff-pre-commit`` rev in ``.pre-commit-config.yaml``. A mismatch is silent
   and one-directional: pre-commit passes on the files you touched, then the CI
   `lint` job reports findings you were never shown. That is not theoretical —
   the CI job's own comment records a 0.14 install passing clean while the job
   failed on two I001 findings 0.15 reports.

2. ``line-length`` and ``target-version``. These decide where the formatter
   wraps, so a project that disagrees produces diffs that another project's
   gate rejects.

3. The ``[tool.ruff.format]`` block, for the same reason.

Deliberately NOT compared: ``select``, ``ignore`` and ``isort`` settings. Those
are per-project on purpose (backend excludes UP042 with a documented reason,
and each has its own first-party modules). Both pre-commit and CI read the same
per-project config, so those cannot diverge between local and CI.

``extensions/ruff.toml`` is included because it has no CI gate — nothing else
would catch it drifting from the projects it sits beside.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: Files carrying a `[tool.ruff]`-shaped config, and the table path to read.
CONFIGS: dict[str, tuple[str, ...]] = {
    "infra/pyproject.toml": ("tool", "ruff"),
    "backend/pyproject.toml": ("tool", "ruff"),
    "extensions/ruff.toml": (),
}

#: Settings that MUST be identical everywhere (see module docstring).
SHARED_KEYS = ("target-version", "line-length")

#: Dependency-pin locations for the ruff version.
PIN_SOURCES = ("infra/pyproject.toml", "backend/pyproject.toml")

_PIN_RE = re.compile(r"""ruff\s*==\s*([0-9]+\.[0-9]+\.[0-9]+)""")
_REV_RE = re.compile(
    r"""repo:\s*https://github\.com/astral-sh/ruff-pre-commit\s*\n\s*rev:\s*v?([0-9]+\.[0-9]+\.[0-9]+)""",
    re.MULTILINE,
)


def _table(path: Path, keys: tuple[str, ...]) -> dict:
    """Read the config table at *keys* from the TOML at *path*."""
    data = tomllib.loads(path.read_text())
    for key in keys:
        data = data.get(key, {})
    return data if isinstance(data, dict) else {}


def check_versions(problems: list[str]) -> None:
    """Every pinned ruff version — dependency pins + the hook rev — must match."""
    found: dict[str, str] = {}
    for rel in PIN_SOURCES:
        path = ROOT / rel
        if not path.exists():
            continue
        match = _PIN_RE.search(path.read_text())
        if match is None:
            problems.append(f"{rel}: no `ruff==<version>` pin found")
            continue
        found[rel] = match.group(1)

    hook_config = ROOT / ".pre-commit-config.yaml"
    match = _REV_RE.search(hook_config.read_text())
    if match is None:
        problems.append(".pre-commit-config.yaml: no ruff-pre-commit rev found")
    else:
        found[".pre-commit-config.yaml (rev)"] = match.group(1)

    if len(set(found.values())) > 1:
        rendered = ", ".join(f"{k} -> {v}" for k, v in sorted(found.items()))
        problems.append(
            "pinned ruff versions disagree, so pre-commit and the CI lint job "
            f"will report different findings: {rendered}"
        )


def check_shared_settings(problems: list[str]) -> None:
    """line-length / target-version / [format] must be identical everywhere."""
    tables: dict[str, dict] = {}
    for rel, keys in CONFIGS.items():
        path = ROOT / rel
        if path.exists():
            tables[rel] = _table(path, keys)

    for key in SHARED_KEYS:
        values = {rel: table.get(key) for rel, table in tables.items()}
        present = {rel: v for rel, v in values.items() if v is not None}
        missing = sorted(rel for rel, v in values.items() if v is None)
        if missing:
            problems.append(f"`{key}` is not set in: {', '.join(missing)}")
        if len({str(v) for v in present.values()}) > 1:
            rendered = ", ".join(f"{k} -> {v!r}" for k, v in sorted(present.items()))
            problems.append(f"`{key}` disagrees across configs: {rendered}")

    fmt = {rel: table.get("format", {}) for rel, table in tables.items()}
    distinct = {repr(sorted(v.items())) for v in fmt.values()}
    if len(distinct) > 1:
        rendered = ", ".join(f"{k} -> {sorted(v.items())}" for k, v in sorted(fmt.items()))
        problems.append(f"[tool.ruff.format] disagrees across configs: {rendered}")


def main() -> int:
    problems: list[str] = []
    check_versions(problems)
    check_shared_settings(problems)

    if problems:
        print("ruff settings parity check FAILED:\n")
        for problem in problems:
            print(f"  - {problem}")
        print(
            "\nThese settings decide whether ruff answers the same question in "
            "pre-commit, `make lint` and the CI lint job. Bring them back into "
            "step rather than pinning one side."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
