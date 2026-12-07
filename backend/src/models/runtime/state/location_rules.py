"""Location status rules.

The home location is written by the deployment and is the only location in Phases
1–6. Two rules hold for it whatever API later changes a location's status:

* it **cannot be disabled while any Deployment uses it** (``LOCATION_IN_USE``);
* it **can never be decommissioned** (``LOCATION_PROTECTED``): none of the
  decommission states is reachable for ``home``, by the location API or anything else.

A Deployment "uses" a location until it is a ``removed`` tombstone: ``cleanup_pending``
and ``cleanup_abandoned`` Deployments still hold resources there.

Satellite rules (attach, decommission with approval) arrive with the location
mutation routes; nothing here refuses a satellite transition.

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..errors import ErrorCode, StateError
from .entities import Location
from .enums import DeploymentStatus, LocationKind, LocationStatus

__all__ = [
    "DECOMMISSION_STATUSES",
    "check_location_status_change",
    "deployments_using",
]

#: Statuses on the decommission path. ``home`` never enters any of them.
DECOMMISSION_STATUSES = frozenset(
    {
        LocationStatus.DECOMMISSIONING,
        LocationStatus.CLEANUP_PENDING,
        LocationStatus.CLEANUP_ABANDONED,
        LocationStatus.DECOMMISSIONED,
    }
)


def deployments_using(rows: Iterable[Mapping[str, Any]]) -> int:
    """How many Deployment rows still use their location (everything but tombstones)."""
    return sum(1 for row in rows if row.get("status") != DeploymentStatus.REMOVED.value)


def check_location_status_change(
    location: Location, to: LocationStatus, *, live_deployments: int
) -> None:
    """Refuse a status change the location rules forbid; return ``None`` when allowed."""
    if location.kind != LocationKind.HOME:
        return
    if to in DECOMMISSION_STATUSES:
        raise StateError(
            ErrorCode.LOCATION_PROTECTED,
            f"the home location can never be decommissioned (requested {to.value})",
        )
    if to == LocationStatus.DISABLED and live_deployments > 0:
        raise StateError(
            ErrorCode.LOCATION_IN_USE,
            f"the home location cannot be disabled while {live_deployments} Deployment(s) use it",
        )
