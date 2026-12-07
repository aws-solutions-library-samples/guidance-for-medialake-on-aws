"""The trigger worker only imports pipelines modules that its zip actually carries.

The trigger worker ships as its own small artifact (``layers/build_config/
buildspec-pipeline-trigger.yml``): the handler plus the files that buildspec copies, on top
of the shared-utilities and Powertools layers — no pipelines domain layer and no
``requests``. A lazy ``from infra.sigv4_http import ...`` therefore passes every unit test
(the backend tree is importable there) and fails only in Lambda, where it surfaced as a
metadata-trigger that re-queued forever. This pins the handler's pipelines imports to the
buildspec's file list.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_HANDLER = _REPO / "backend" / "src" / "pipelines" / "workers" / "trigger" / "handler.py"
_BUILDSPEC = _REPO / "layers" / "build_config" / "buildspec-pipeline-trigger.yml"
#: Third-party modules not on the worker's layers (shared-utilities, Powertools).
_NOT_PACKAGED = {"requests"}


def _imports() -> set[str]:
    tree = ast.parse(_HANDLER.read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def _packaged_modules() -> set[str]:
    text = _BUILDSPEC.read_text()
    copied = re.findall(r"cp backend/src/pipelines/((?:domain|infra)/\w+)\.py", text)
    assert copied, "buildspec copies no pipelines modules — the regex no longer matches"
    return {path.replace("/", ".") for path in copied}


def test_pipelines_imports_are_in_the_trigger_zip() -> None:
    packaged = _packaged_modules()
    used = {m for m in _imports() if m.split(".")[0] in ("domain", "infra")}
    missing = sorted(used - packaged)
    assert not missing, (
        f"trigger handler imports {missing}, which buildspec-pipeline-trigger.yml does not "
        f"copy into the zip (it copies {sorted(packaged)}); copy them or avoid the import"
    )


def test_no_unpackaged_third_party_imports() -> None:
    bad = sorted(m for m in _imports() if m.split(".")[0] in _NOT_PACKAGED)
    assert not bad, f"trigger handler imports {bad}, which no layer of the trigger worker carries"
