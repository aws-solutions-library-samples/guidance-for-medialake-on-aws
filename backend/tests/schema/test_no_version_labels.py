"""The schema service has one model, so its code and contract carry no model version labels.

Names and prose that said which model a thing belonged to ("the V2 catalog", "V1's
namespace routes") outlived the second model and only misled. This guard keeps them from
coming back in the schema service, its frontend feature and its HTTP contract.

``/v1/`` is the API stage path, not a model, and the two API Gateway payload formats
(REST API v1, HTTP API v2) are AWS's names, so both are allowed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_ROOTS = (
    _REPO / "backend" / "src" / "schema",
    _REPO / "backend" / "src" / "entities" / "domain" / "schema_events.py",
    _REPO / "frontend" / "src" / "features" / "schema",
    _REPO / "docs" / "api" / "schema.yaml",
    _REPO / "openwiki" / "domains" / "schema",
)
_SUFFIXES = {".py", ".json", ".ts", ".tsx", ".yaml", ".md"}

_LABEL = re.compile(r"\b[vV][123]\b")
#: Allowed spellings: the API stage path and AWS's own payload-format names.
#: ``stateDiagram-v2`` is the Mermaid diagram keyword used in the schema domain pages.
_ALLOWED = re.compile(r"/v1/|REST API v1|HTTP API v2|stateDiagram-v2")


def _files() -> list[Path]:
    out: list[Path] = []
    for root in _ROOTS:
        if root.is_file():
            out.append(root)
            continue
        out.extend(
            p
            for p in root.rglob("*")
            if p.is_file() and p.suffix in _SUFFIXES and "__pycache__" not in p.parts
        )
    return sorted(out)


def test_the_scan_covers_the_schema_service() -> None:
    files = _files()
    assert any(p.name == "lifecycle.py" for p in files)
    assert any(p.name == "schema.yaml" for p in files)


@pytest.mark.parametrize("path", _files(), ids=lambda p: str(p.relative_to(_REPO)))
def test_no_model_version_label(path: Path) -> None:
    offenders = [
        f"{path.relative_to(_REPO)}:{number}: {line.strip()[:120]}"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _LABEL.search(_ALLOWED.sub("", line))
    ]
    assert not offenders, "\n".join(offenders)
