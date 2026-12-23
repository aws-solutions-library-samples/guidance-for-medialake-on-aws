"""The two display lists a block used to carry are gone from every source file.

A block's display settings hold ONE ordered list (``field_display``). The old keys had no
migration and have no reader, so nothing may name them: not the schema, entity or template
services, not a shipped body, not a contract fixture, not the API description.

``field_order`` is an ordinary word in other services (prompt fields, search plans), so the scan
covers only the services that handle a block's display settings and the shipped content.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_OLD_KEYS = re.compile(r"collapsed_fields|collapsedFields|field_order|fieldOrder")
_ROOTS = (
    "backend/src/schema",
    "backend/src/entities",
    "backend/src/templates",
    "extensions",
    "contracts",
    "docs/api",
)
_SUFFIXES = {".py", ".json", ".yaml", ".yml", ".md"}
_SKIP_PARTS = {".venv", "__pycache__", "node_modules", ".pytest_cache"}


def _files():
    for root in _ROOTS:
        for path in sorted((_REPO / root).rglob("*")):
            if path.is_file() and path.suffix in _SUFFIXES and not _SKIP_PARTS & set(path.parts):
                yield path


def test_no_source_file_names_the_old_display_keys() -> None:
    found = [
        path.relative_to(_REPO).as_posix()
        for path in _files()
        if _OLD_KEYS.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert found == []


def test_the_scan_reads_files() -> None:
    assert sum(1 for _ in _files()) > 100
