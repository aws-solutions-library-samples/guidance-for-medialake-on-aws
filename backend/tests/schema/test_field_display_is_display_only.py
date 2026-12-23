"""Hiding, folding or ordering a field changes where a card draws it, and nothing else.

``field_display`` (and ``unnamed_keys``) are display settings, and the job on each entry with them. A hidden
field is still returned by the asset metadata read, still searched, filtered, exported and
editable. The proof is structural: no code that reads or writes asset metadata, builds a search
mapping or filters a query mentions the keys. Only the block record, its routes, the type catalog
projection and the template and catalog loaders do.
"""

from __future__ import annotations

import re
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
#: ``field_display`` and its wire spelling are unique to this feature. ``unnamed_keys`` and
#: ``confidence_field`` are matched with their camelCase twins.
_KEYS = re.compile(
    r"field_display|fieldDisplay|unnamed_keys|unnamedKeys|confidence_field|confidenceField"
)

#: Where the keys may appear. Everything else under ``backend/src`` must not name them.
_ALLOWED_PREFIXES = (
    "schema/",
    "templates/",
    "entities/api/models.py",
    "entities/api/routes/list_entity_types.py",
    "entities/domain/entity_types.py",
    "entities/infra/repositories.py",
    "entities/workers/project_schema_types/handler.py",
    # Reads each lane's display list to find the field that holds a job (the colour key), for
    # the marker bar's colour. A lane's own colour; it changes no read, query or write.
    "assets/infra/namespace_catalog_resolver.py",
)


def _own_sources():
    for path in sorted(_SRC.rglob("*.py")):
        if ".venv" in path.parts or "__pycache__" in path.parts:
            continue
        yield path


def _mentions() -> list[str]:
    found = []
    for path in _own_sources():
        relative = path.relative_to(_SRC).as_posix()
        if relative.startswith(_ALLOWED_PREFIXES):
            continue
        if _KEYS.search(path.read_text(encoding="utf-8")):
            found.append(relative)
    return found


def test_no_read_filter_write_check_index_or_grant_code_names_the_display_settings() -> None:
    assert _mentions() == [], (
        "the display settings are display only; a module outside the allowed list uses one, "
        "which would make it more than a display setting"
    )


def test_the_asset_read_and_write_code_never_names_them() -> None:
    assets = _SRC / "assets"
    users = [
        path.relative_to(assets).as_posix()
        for path in assets.rglob("*.py")
        if ".venv" not in path.parts and _KEYS.search(path.read_text(encoding="utf-8"))
    ]
    # The one exception is the marker-bar colour read (see `_ALLOWED_PREFIXES`).
    assert users == ["infra/namespace_catalog_resolver.py"]


def test_the_schema_service_uses_them_only_where_the_block_record_is_handled() -> None:
    schema = _SRC / "schema"
    users = sorted(
        path.relative_to(schema).as_posix()
        for path in schema.rglob("*.py")
        if ".venv" not in path.parts and _KEYS.search(path.read_text(encoding="utf-8"))
    )
    forbidden = [
        u for u in users if u.startswith(("domain/mapping", "domain/granularity", "infra/index"))
    ]
    assert forbidden == [], "the index mapping must not read the display settings"
    assert not any("mapping" in u for u in users)
