"""Node update availability — map one node instance's catalog facts onto the
shared :class:`UpdateAvailability` answer. Pure Python, no AWS imports.

A pipeline pins each node instance to a ``node_id`` + ``version``. The catalog
holds, per node, a ``latest_version`` pointer and a definition-level
``deprecated`` flag. This module turns those into the one shared
shape every version surface renders, with ``remedy.kind = node_version_bump``:
the remedy for a node is to re-pin the instance to a newer version on the canvas
and redeploy — there is no import job and no reconcile.

TWO THINGS IT DECIDES, BOTH DELIBERATELY HERE AND NOT IN THE ROUTE
------------------------------------------------------------------
* **Breaking** is a MAJOR-version change (``1.x -> 2.x``). Same rule the
  pre-existing ``check-updates`` route used; kept in one place so the canvas
  badge and any list count cannot disagree about what "breaking" means.
* **Deprecated-but-latest still nudges.** A node the author retired is worth
  surfacing even when the pipeline is already on its newest version — the
  upgrade path is elsewhere (a replacement node), and the ``deprecated`` flag on
  a ``current`` answer is what lets the shared chip render that notice.
"""

from __future__ import annotations

from shared_utilities.update_availability import (
    RemedyKind,
    UpdateAvailability,
    UpdateAvailabilityRemedy,
    UpdateAvailabilityState,
)

__all__ = ["compute_node_update_availability"]


def _major(version: str) -> int | None:
    """MAJOR component of a ``MAJOR.MINOR.PATCH`` string, or ``None`` if unparseable."""
    if not version:
        return None
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return None


def _is_newer(current: str, latest: str) -> bool:
    """True iff ``latest`` is a strictly higher SemVer than ``current``.

    Conservative: unparseable operands never compare as newer, so damaged
    catalog data produces the calm answer rather than a nudge nobody can act on.
    """

    def _parse(v: str) -> tuple[int, int, int] | None:
        parts = v.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        return (int(parts[0]), int(parts[1]), int(parts[2]))

    lo, hi = _parse(current), _parse(latest)
    if lo is None or hi is None:
        return False
    return hi > lo


def compute_node_update_availability(
    *,
    current_version: str,
    latest_version: str,
    deprecated: bool = False,
    deprecation_message: str | None = None,
    migration: dict | None = None,
) -> UpdateAvailability:
    """One node instance's update-availability answer.

    Args:
        current_version: the version the pipeline instance is pinned to.
        latest_version: the catalog's newest published version for this node.
        deprecated: definition-level deprecation (the admin flag).
        deprecation_message: names the replacement where one exists.
        migration: the target version's ``migration_from`` transform, if any —
            carried on the remedy for a breaking bump so the canvas can offer an
            assisted migration (Phase C follow-up). Opaque here.

    Returns:
        - ``update_available`` when a strictly newer version exists (the nudge),
          carrying ``has_breaking_changes`` and a ``node_version_bump`` remedy.
        - ``current`` with ``deprecated=True`` when on the latest but retired —
          still a nudge on the shared chip, whose remedy points at the newest.
        - ``current`` otherwise (no remedy).
    """
    newer = _is_newer(current_version, latest_version)

    if newer:
        cur_major, new_major = _major(current_version), _major(latest_version)
        breaking = cur_major is not None and new_major is not None and cur_major != new_major
        return UpdateAvailability(
            state=UpdateAvailabilityState.UPDATE_AVAILABLE,
            current_version=current_version,
            latest_version=latest_version,
            has_breaking_changes=breaking,
            deprecated=deprecated or None,
            deprecation_message=deprecation_message,
            remedy=UpdateAvailabilityRemedy(
                kind=RemedyKind.NODE_VERSION_BUMP,
                suggested_version=latest_version,
                migration=migration,
            ),
        )

    if deprecated:
        # Retired but already latest: the pipeline keeps running, the chip shows
        # a deprecation notice, and the only "target" is the latest (which may be
        # the same version — the remedy is really "move to a replacement node",
        # which the message names). suggested_version present so the chip nudges.
        return UpdateAvailability(
            state=UpdateAvailabilityState.CURRENT,
            current_version=current_version,
            deprecated=True,
            deprecation_message=deprecation_message,
            remedy=UpdateAvailabilityRemedy(
                kind=RemedyKind.NODE_VERSION_BUMP,
                suggested_version=latest_version or current_version,
            ),
        )

    return UpdateAvailability.current(current_version=current_version)
