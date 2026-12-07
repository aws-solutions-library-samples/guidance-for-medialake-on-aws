"""Which mounts pin a block, derived from the profiles themselves.

The only source of truth for "who depends on this block major" is the mount rows. An earlier
design kept a separate dependency index (``BLOCKMAJOR#`` and ``PROFILESET#`` rows) that the
archive guard and the dependents report read, but nothing ever wrote those rows, so the guard
never fired and a mounted major could be archived. Scanning the visible profiles' mounts is
the same read ``GET /schemas/blocks/{id}/dependents`` already used for its first hop, and it
cannot fall out of step with the mounts because it is the mounts.

Pure: the caller supplies the profiles (with their mounts attached), so the visibility rule
(the caller's tenant plus the SYSTEM catalog, never another tenant) stays the repository's.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from domain.records import Mount, SchemaProfile

__all__ = ["PinningMount", "mounts_pinning"]


@dataclass(frozen=True)
class PinningMount:
    """One mount that pins the block, with the profile it belongs to."""

    profile: SchemaProfile
    mount: Mount


def mounts_pinning(
    profiles: Iterable[SchemaProfile], block_id: str, major: int | None = None
) -> list[PinningMount]:
    """Every mount of ``profiles`` targeting ``block_id`` (at ``major`` when given).

    Path mounts and slot mounts both count: either one resolves the block at its pinned
    major, so archiving that major breaks either one.
    """
    return [
        PinningMount(profile=profile, mount=mount)
        for profile in profiles
        for mount in profile.mounts
        if mount.block_id == block_id and (major is None or mount.major == major)
    ]
