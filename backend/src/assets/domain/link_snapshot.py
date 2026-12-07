"""What an entity relationship shows about the asset at its source end.

The entities read plane denormalises a small snapshot of the asset onto every
asset-sourced relationship document: the display it renders and the asset field values its
asset sections filter on (the tenant's predicate fields, which the entities service owns).
This module builds that snapshot from the asset's own records, so it never depends on the
asset having been indexed for search yet.

Pure: it takes the assembled tree and the partition rows and does no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from domain.base_metadata import base_value
from domain.summary_media import thumbnail_path_from_rows

__all__ = ["MAX_FIELDS", "TOMBSTONE_STATES", "build_link_snapshot", "parse_fields"]

#: Lifecycle states an asset section renders as a tombstone ("In trash" or gone).
TOMBSTONE_STATES = frozenset({"trashed", "purging", "deleted"})

#: The most predicate fields one request may name. The set is the tenant's filterable
#: asset fields; a request past this is a caller bug, not a large tenant.
MAX_FIELDS = 100

#: Capability keys whose value lives under a different name on the asset.
_ALIASES: dict[str, str] = {"id": "asset_id", "type": "asset_type"}

_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,127}$")


def parse_fields(raw: str | None) -> list[str]:
    """The comma-separated ``fields`` parameter as a de-duplicated list.

    Raises:
        ValueError: a name outside ``[A-Za-z][A-Za-z0-9_.]*`` or more than ``MAX_FIELDS``.
    """
    names: list[str] = []
    for part in (raw or "").split(","):
        name = part.strip()
        if not name or name in names:
            continue
        if not _FIELD.match(name):
            raise ValueError(f"Invalid field name {name!r}.")
        names.append(name)
    if len(names) > MAX_FIELDS:
        raise ValueError(f"At most {MAX_FIELDS} fields may be requested.")
    return names


def _snake_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _values(tree: Mapping[str, Any]) -> dict[str, Any]:
    """The asset's field values: the core record, then ``descriptive.base`` over it."""
    values = {k: v for k, v in tree.items() if not isinstance(v, (list, dict)) or k == "tags"}
    values.update({k: v for k, v in base_value(tree).items() if v is not None})
    return values


def build_link_snapshot(
    tree: Mapping[str, Any], rows: list[dict], fields: Iterable[str]
) -> dict[str, Any]:
    """``{"display": {...}, "predicates": {...}}`` for one asset.

    ``display`` is the endpoint shape every relationship document carries:
    ``title, subtitle, thumbnail, type, tombstone, status``. ``predicates`` holds each
    requested field the asset has a value for, looked up under the field name, its
    intrinsic alias (``id``, ``type``) and its snake_case form; absent and empty values
    are omitted.
    """
    status = str(tree.get("status") or "")
    values = _values(tree)
    predicates: dict[str, Any] = {}
    for field in fields:
        value = values.get(_ALIASES.get(field, field))
        if value is None:
            value = values.get(_snake_case(field))
        if value is None or value == "" or value == []:
            continue
        predicates[field] = value
    return {
        "display": {
            "title": str(values.get("title") or ""),
            "subtitle": None,
            "thumbnail": thumbnail_path_from_rows(rows),
            "type": str(tree.get("asset_type") or ""),
            "tombstone": status in TOMBSTONE_STATES,
            "status": status,
        },
        "predicates": predicates,
    }
