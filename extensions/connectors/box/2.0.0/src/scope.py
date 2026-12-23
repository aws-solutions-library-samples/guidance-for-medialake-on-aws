"""Where a Box file is, whether a watched folder covers it, and what its copy is called.

Pure: no I/O. A Box item's ``path_collection`` lists the folders from the root to the
item's parent, the root ("All Files", id ``0``) first. The root is left out of every
ancestor list and path here (a file at the root sits at ``/`` with no ancestors), yet it can be
watched: a root watch (``sourceRef`` ``0``) covers every file of the account (see
:func:`covering_ref`).
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

ROOT_FOLDER_ID = "0"
#: The most bytes of a file name kept in the copy's key (S3 keys are 1,024 bytes).
MAX_NAME_BYTES = 200
_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]")
_GLOB_CHARS = ("*", "?", "[")


@dataclass(frozen=True)
class Placed:
    """Where a file sits: the folders that contain it (outermost first), its parent and
    the display path of its parent (``/Marketing/Spring``; ``/`` for the root)."""

    ancestors: tuple[str, ...]
    parent_id: str
    folder_path: str

    def display_path(self, name: str) -> str:
        """The path the include and exclude patterns match: folders and name, no leading /."""
        return f"{self.folder_path.strip('/')}/{name}".lstrip("/")


def placed_in(path_collection: Mapping[str, Any] | None) -> Placed:
    """The :class:`Placed` of an item from its ``path_collection``."""
    entries = [
        entry
        for entry in ((path_collection or {}).get("entries") or [])
        if isinstance(entry, Mapping) and str(entry.get("id")) != ROOT_FOLDER_ID
    ]
    ids = tuple(str(entry["id"]) for entry in entries)
    names = [str(entry.get("name") or "") for entry in entries]
    return Placed(
        ancestors=ids,
        parent_id=ids[-1] if ids else ROOT_FOLDER_ID,
        folder_path="/" + "/".join(names),
    )


def root_placed() -> Placed:
    """Where the root folder's own files sit: no ancestors, parent ``0``, path ``/``."""
    return Placed(ancestors=(), parent_id=ROOT_FOLDER_ID, folder_path="/")


def folder_placed(
    folder_id: str, folder_name: str, path_collection: Mapping[str, Any] | None
) -> Placed:
    """Where the files listed directly in the folder ``folder_id`` sit. The root is a folder
    like the others for this, except that it adds nothing to the ancestors or the path."""
    if folder_id == ROOT_FOLDER_ID:
        return root_placed()
    return placed_under(placed_in(path_collection), folder_id, folder_name)


def placed_under(folder: Placed, folder_id: str, folder_name: str) -> Placed:
    """The :class:`Placed` of a file listed directly in the folder ``folder_id`` whose own
    placement is ``folder``."""
    return Placed(
        ancestors=(*folder.ancestors, folder_id),
        parent_id=folder_id,
        folder_path=f"{folder.folder_path.rstrip('/')}/{folder_name}",
    )


def covering_ref(placed: Placed, watched: Mapping[str, Mapping[str, Any]]) -> str | None:
    """The watched folder that covers a file placed at ``placed``, or ``None``.

    ``watched`` is ``{sourceRef: SOURCE# row}``; a folder's ``config.recursive`` (default on)
    decides whether it covers its subfolders. The deepest watched folder wins, though the
    platform refuses overlapping folders. A watched root (``0``) is the outermost folder of
    every file: it covers a file at the root, and the rest when it is recursive.
    """
    for folder_id in reversed(placed.ancestors):
        row = watched.get(folder_id)
        if row is None:
            continue
        if folder_id == placed.parent_id or _recursive(row):
            return folder_id
    root = watched.get(ROOT_FOLDER_ID)
    if root is not None and (placed.parent_id == ROOT_FOLDER_ID or _recursive(root)):
        return ROOT_FOLDER_ID
    return None


def covers_subfolders(row: Mapping[str, Any]) -> bool:
    """Whether a watched folder's ``SOURCE#`` row covers its subfolders (``recursive``, on by
    default)."""
    return _recursive(row)


def can_have_webhook(folder_id: str) -> bool:
    """Whether Box accepts a webhook on this folder. It never does on the root (``0``). A
    recursive root watch gets one webhook on each top-level folder instead (see
    :func:`box_webhooks.plan`); the top-level files stay on the change list.
    A webhook is created only on a folder this answers yes for."""
    return folder_id != ROOT_FOLDER_ID


def _recursive(row: Mapping[str, Any]) -> bool:
    config = row.get("config")
    value = config.get("recursive") if isinstance(config, Mapping) else None
    return value is not False


def import_existing(row: Mapping[str, Any]) -> bool:
    config = row.get("config")
    value = config.get("importExisting") if isinstance(config, Mapping) else None
    return value is not False


def safe_name(name: str) -> str:
    """The file name as it appears in the copy's key: no slash, backslash or control
    character, at most :data:`MAX_NAME_BYTES` bytes with the extension kept."""
    cleaned = _UNSAFE.sub("_", name).strip().strip(".") or "file"
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= MAX_NAME_BYTES:
        return cleaned
    stem, dot, ext = cleaned.rpartition(".")
    if not dot or len(ext.encode("utf-8")) > 20:
        stem, ext = cleaned, ""
    else:
        ext = "." + ext
    room = MAX_NAME_BYTES - len(ext.encode("utf-8"))
    cut = stem.encode("utf-8")[:room].decode("utf-8", errors="ignore").rstrip()
    return (cut or "file") + ext


def copy_key(file_id: str, name: str) -> str:
    """``{boxFileId}/{name at first copy}``, in the connector's own landing bucket. Never
    changes afterwards."""
    return f"{file_id}/{safe_name(name)}"


def original_key(file_id: str) -> str:
    """The key of the file's Original location on the asset: ``files/{boxFileId}``."""
    return f"files/{file_id}"


def copy_id(file_id: str, version_id: str) -> str:
    """The copy engine's ledger id: one per file version."""
    return f"{file_id}-{version_id}"


def file_id_of(key_or_id: str) -> str | None:
    """The Box file id of a copy key (or of a bare id), as a failure list names files."""
    candidate = key_or_id.split("/", 1)[0]
    return candidate if candidate.isdigit() else None


def _pattern_matches(path: str, pattern: str) -> bool:
    if any(ch in pattern for ch in _GLOB_CHARS):
        # fnmatchcase: Box paths are case-sensitive here on every platform.
        return fnmatch.fnmatchcase(path, pattern)
    return path.startswith(pattern)


def _patterns(value: Any) -> list[str]:
    """Blank entries are dropped: an empty pattern is a zero-length prefix that matches
    every path, so one stray blank row would include or exclude everything."""
    if not isinstance(value, list):
        return []
    return [p for p in value if isinstance(p, str) and p.strip()]


def matches_filter(path: str, name_filter: Mapping[str, Any] | None) -> bool:
    """The S3 connector's key-filter rules, over a Box display path: copied when it matches an
    include pattern (or include is empty) and no exclude pattern; exclusion wins."""
    if not name_filter:
        return True
    if any(_pattern_matches(path, p) for p in _patterns(name_filter.get("exclude"))):
        return False
    include = _patterns(name_filter.get("include"))
    return not include or any(_pattern_matches(path, p) for p in include)
