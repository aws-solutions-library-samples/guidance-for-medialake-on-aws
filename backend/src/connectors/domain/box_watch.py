"""Which Box folders a connector may watch.

Checked where a folder is added (``PUT /connectors/{id}/sources/{ref}``), with the folder's
position in Box as the connector's worker answers it (``check_watchable``: the ids of the
folders that contain it).

* a connector watches at most :data:`MAX_FOLDERS` folders;
* no folder may sit inside, or around, another watched folder, whether the other is watched
  by this connector or by another connector on the same Box integration (one account's
  files are never copied twice, or into two places, by two connectors);
* watching the same folder again is the connector's own idempotent re-watch, not an overlap;
* the root folder ("All Files", id :data:`ROOT_FOLDER_ID`) may be watched, and it overlaps
  every folder: a root watch is refused while any other folder of the integration is watched
  (``ROOT_WATCH_OVERLAP``), and a folder watch is refused while the root is watched
  (``ROOT_WATCHED``). A root watch counts as one folder toward :data:`MAX_FOLDERS`.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

__all__ = ["MAX_FOLDERS", "ROOT_FOLDER_ID", "BoxFolder", "WatchRefused", "check_watch"]

MAX_FOLDERS = 100
#: Box's root folder ("All Files"): every item sits under it.
ROOT_FOLDER_ID = "0"


@dataclass(frozen=True)
class BoxFolder:
    """A folder some connector of the integration watches. ``ancestors`` is ``None`` when
    its worker has not looked at it yet (the folder-around-folder check then skips it)."""

    connector_id: str
    ref: str
    ancestors: Sequence[str] | None = None


class WatchRefused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def check_watch(
    *,
    connector_id: str,
    ref: str,
    ancestors: Iterable[str],
    watched: Iterable[BoxFolder],
) -> None:
    """Raise :class:`WatchRefused` unless ``ref`` (inside ``ancestors``) may be watched by
    ``connector_id`` beside the ``watched`` folders of every connector on its integration."""
    above = set(ancestors)
    own = 0
    for other in watched:
        mine = other.connector_id == connector_id
        if mine and other.ref == ref:
            continue  # watching it again
        if mine:
            own += 1
        if other.ref == ROOT_FOLDER_ID:
            raise WatchRefused(
                "ROOT_WATCHED",
                f"The whole Box account is already watched by {_owner(mine, other)}, "
                "so no folder of it can be watched on its own",
            )
        if ref == ROOT_FOLDER_ID:
            raise WatchRefused(
                "ROOT_WATCH_OVERLAP",
                f"The whole Box account cannot be watched while a folder is watched by "
                f"{_owner(mine, other)} (folder {other.ref})",
            )
        if other.ref == ref or other.ref in above:
            raise WatchRefused(
                "FOLDER_OVERLAP",
                _where(mine, other, "is inside a folder that is already watched"),
            )
        if other.ancestors is not None and ref in other.ancestors:
            raise WatchRefused(
                "FOLDER_OVERLAP",
                _where(mine, other, "contains a folder that is already watched"),
            )
    if own >= MAX_FOLDERS:
        raise WatchRefused(
            "TOO_MANY_FOLDERS", f"A Box connector watches at most {MAX_FOLDERS} folders"
        )


def _owner(mine: bool, other: BoxFolder) -> str:
    return "this connector" if mine else f"connector {other.connector_id}"


def _where(mine: bool, other: BoxFolder, what: str) -> str:
    return f"The folder {what} by {_owner(mine, other)} (folder {other.ref})"


def folders_of(
    connector_id: str, rows: Iterable[tuple[Mapping, Mapping | None]]
) -> list[BoxFolder]:
    """The watched folders of one connector from its ``list_sources`` rows."""
    out = []
    for source, state in rows:
        if source.get("status") != "watching":
            continue
        ancestors = (state or {}).get("ancestors")
        out.append(
            BoxFolder(
                connector_id=connector_id,
                ref=str(source.get("source_ref")),
                ancestors=[str(a) for a in ancestors] if isinstance(ancestors, list) else None,
            )
        )
    return out
