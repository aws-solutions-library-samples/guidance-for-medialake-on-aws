"""One-shot helper: regenerate the exported manifest schema.

Run with ``-k regenerate --no-header`` when ``domain.manifests`` changes shape. It
lives as a test rather than a script because the test harness is the only place the
Lambda-style ``shared_utilities`` import resolves.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from templates.domain.manifests import build_source_manifest_schema

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[3].parent / "docs" / "api" / "templates-manifests.schema.json"
)


@pytest.mark.skipif(
    os.environ.get("REGENERATE_MANIFEST_SCHEMA") != "1",
    reason="set REGENERATE_MANIFEST_SCHEMA=1 to rewrite the exported schema",
)
def test_regenerate_exported_schema() -> None:
    existing = _SCHEMA_PATH.read_text(encoding="utf-8")
    indent = 2 if existing.startswith("{\n  ") else 4
    text = json.dumps(build_source_manifest_schema(), indent=indent, ensure_ascii=False)
    _SCHEMA_PATH.write_text(text + ("\n" if existing.endswith("\n") else ""), encoding="utf-8")
