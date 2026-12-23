"""The folder picker and the watch check.

``list_available_sources`` lists the folders inside one folder (the root, "All Files",
when no ``parent`` is named), a page at a time, so the dialog shows Box as a tree. With no
``parent`` the first item is the root itself (``0``, the whole account), then the top-level folders.
``check_watchable`` answers whether a folder, the root included, may be watched at all and
where it sits, so the connectors service can refuse a folder inside, around, or equal to one
already watched (by this connector, or by another on the same Box account).
"""

from __future__ import annotations

from typing import Any

import scope
from box_api import BoxClient
from box_errors import BoxGone, BoxNotFound
from box_urls import is_folder
from errors import WorkerError, invalid
from walker import FOLDER_FIELDS

MAX_LIMIT = 100
#: The label of the root item. The picker shows its own translation, flagged by ``root``.
ROOT_LABEL = "All Files (whole Box account)"


def _folder_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.isdigit() or len(value) > 32:
        raise invalid(f"{field} must be a Box folder id")
    return value.lstrip("0") or "0"


def list_available_sources(
    client: BoxClient,
    *,
    parent: Any = None,
    query: Any = None,
    cursor: Any = None,
    limit: Any = None,
) -> dict[str, Any]:
    """The folders inside ``parent``. ``nextCursor`` is Box's marker for the next page.

    With no ``parent``, the first page starts with the root itself (it has no ``parent`` and is
    flagged ``root``). Asking for ``parent=0`` lists the top-level folders only."""
    top_level = parent in (None, "")
    parent_id = scope.ROOT_FOLDER_ID if top_level else _folder_id(parent, "parent")
    size = limit if isinstance(limit, int) and 1 <= limit <= MAX_LIMIT else 50
    try:
        entries, marker = client.list_folder_page(
            parent_id, str(cursor) if cursor else None, fields="id,type,name", limit=size
        )
    except (BoxNotFound, BoxGone):
        raise WorkerError(404, "SOURCE_NOT_FOUND", "The Box folder does not exist") from None
    needle = str(query or "").strip().casefold()
    items = [
        {"sourceRef": str(e["id"]), "label": str(e.get("name") or e["id"]), "parent": parent_id}
        for e in entries
        if is_folder(e) and (not needle or needle in str(e.get("name") or "").casefold())
    ]
    if top_level and not cursor and (not needle or needle in ROOT_LABEL.casefold()):
        items.insert(0, {"sourceRef": scope.ROOT_FOLDER_ID, "label": ROOT_LABEL, "root": True})
    return {"items": items, "nextCursor": marker}


def check_watchable(client: BoxClient, source_ref: Any) -> dict[str, Any]:
    """The folder exists and is not in the trash. Answers where it sits. The root (``0``)
    is watchable: it always exists and sits in no folder."""
    ref = _folder_id(source_ref, "sourceRef")
    if ref == scope.ROOT_FOLDER_ID:
        return {"sourceRef": ref, "watchable": True, "name": ROOT_LABEL, "ancestors": []}
    try:
        meta = client.get_folder(ref, FOLDER_FIELDS)
    except (BoxNotFound, BoxGone):
        raise WorkerError(404, "SOURCE_NOT_FOUND", "The Box folder does not exist") from None
    if str(meta.get("item_status") or "active") != "active":
        raise WorkerError(409, "SOURCE_IN_TRASH", "The Box folder is in the trash")
    placed = scope.placed_in(meta.get("path_collection"))
    return {
        "sourceRef": ref,
        "watchable": True,
        "name": str(meta.get("name") or ""),
        "ancestors": list(placed.ancestors),
    }
