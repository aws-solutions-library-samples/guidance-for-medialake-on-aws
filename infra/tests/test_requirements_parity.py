"""``infra/requirements.txt`` and ``infra/pyproject.toml`` declare the same dependencies.

Customers install the CDK app with ``pip install -r infra/requirements.txt``; developers
and CI resolve ``pyproject.toml`` through ``uv.lock``. If the two lists drift, one path
synthesizes with libraries the other never tested.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]


def _normalize(requirement: str) -> str:
    name, spec = re.match(r"^\s*([A-Za-z0-9._\[\]-]+)\s*(.*)$", requirement).groups()
    name = re.sub(r"[-_.]+", "-", name).lower()
    spec = ",".join(sorted(part.strip() for part in spec.split(",") if part.strip()))
    return f"{name}{spec}"


def _requirements_txt() -> set[str]:
    lines = (INFRA / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return {_normalize(line) for line in lines if line.strip() and not line.startswith("#")}


def _pyproject() -> set[str]:
    data = tomllib.loads((INFRA / "pyproject.toml").read_text(encoding="utf-8"))
    return {_normalize(dep) for dep in data["project"]["dependencies"]}


def test_requirements_txt_matches_pyproject():
    txt, toml = _requirements_txt(), _pyproject()
    assert txt == toml, (
        "infra/requirements.txt and [project].dependencies in infra/pyproject.toml differ.\n"
        f"  only in requirements.txt: {sorted(txt - toml)}\n"
        f"  only in pyproject.toml:   {sorted(toml - txt)}"
    )


def test_requirements_use_lower_bounds_only():
    """Pins lock customers to one build; caps need a recorded reason in pyproject.toml."""
    for requirement in _requirements_txt():
        assert "==" not in requirement, f"{requirement}: use a lower bound (>=), not a pin"


def test_requirements_resolve_without_overrides():
    """A pip install must reach the same versions uv does; uv-only overrides break that."""
    data = tomllib.loads((INFRA / "pyproject.toml").read_text(encoding="utf-8"))
    overrides = data.get("tool", {}).get("uv", {}).get("override-dependencies", [])
    assert not overrides, f"uv overrides are invisible to pip: {overrides}"
