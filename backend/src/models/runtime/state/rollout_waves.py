"""Rollout waves resolved from a placement policy.

A wave names member location IDs, or ``"*"`` for every member no earlier wave named. Waves are
resolved once, when the Rollout is created, so a Rollout always records the exact locations each
wave touches.
"""

from __future__ import annotations

from datetime import datetime

from ..errors import ErrorCode, PlacementError
from .entities import HOME_LOCATION_ID, RolloutWave
from .placement import PlacementPolicy

__all__ = ["resolve_waves"]


def resolve_waves(policy: PlacementPolicy, *, now: datetime) -> list[RolloutWave]:
    """The policy's waves over its member locations; the first one ``running`` from ``now``.

    Refused with ``PLACEMENT_INVALID`` when a wave names a location that is not a member, two
    waves name the same location, ``"*"`` is not the last wave, a wave would be empty, or a member
    is in no wave.
    """
    members = sorted({m.location_id for m in policy.members}) or [HOME_LOCATION_ID]
    left = list(members)
    waves: list[RolloutWave] = []
    specs = policy.rollout.waves
    for i, spec in enumerate(specs):
        if spec.members == "*":
            if i != len(specs) - 1:
                raise _invalid(f"wave {spec.name!r}: '*' is allowed only in the last wave")
            named = list(left)
        else:
            named = sorted(set(spec.members))
            for loc in named:
                if loc not in members:
                    raise _invalid(f"wave {spec.name!r} names {loc!r}, which is not a member")
                if loc not in left:
                    raise _invalid(f"wave {spec.name!r} names {loc!r} again")
        if not named:
            raise _invalid(f"wave {spec.name!r} has no members")
        left = [loc for loc in left if loc not in named]
        first = i == 0
        waves.append(
            RolloutWave(
                name=spec.name,
                members=named,
                bake=spec.bake,
                deadline=spec.deadline,
                started_at=now if first else None,
                state="running" if first else "pending",
            )
        )
    if left:
        raise _invalid(f"members {left} are in no rollout wave")
    if len({w.name for w in waves}) != len(waves):
        raise _invalid("rollout wave names must be distinct")
    return waves


def _invalid(message: str) -> PlacementError:
    return PlacementError(ErrorCode.PLACEMENT_INVALID, message)
