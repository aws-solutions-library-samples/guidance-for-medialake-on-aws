"""Placement validation and selector resolution.

* :func:`resolve_members` turns a selector into explicit members **once**, when a preview
  is created; :func:`freeze_resolution` stores that resolution on the policy. Confirmation
  applies the preview's frozen members and never re-resolves.
* :func:`validate_placement` checks the strategy and member roles (``single``: one member;
  ``active-active``: two or more, all active; ``active-passive``: one active and passive
  members with distinct priorities), each member on its own location (home: drivers this
  deployment may install, :func:`installable_home_drivers`; a satellite location: enabled,
  and a driver that runs outside home), failover only for ``active-passive`` and ``minReady``
  at most the member count. Waves must cover every member exactly once. A
  ``planDeadline`` above ``PT24H`` or a wave deadline longer than the plan deadline is
  refused here, so a preview records it as a refusal instead of failing to parse.

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime

from ..driver_registry import DriverRegistry, can_install
from ..errors import ErrorCode, PlacementError
from .clock import MAX_PLAN_DEADLINE, parse_duration
from .entities import HOME_LOCATION_ID, Location
from .enums import DeploymentRole, FailoverMode, LocationStatus, PlacementStrategy
from .placement import PlacementMember, PlacementPolicy, PlacementSelector
from .rollout_waves import resolve_waves

__all__ = [
    "DEFAULT_HOME_DRIVERS",
    "HOME_DRIVER_CANDIDATES",
    "freeze_resolution",
    "installable_home_drivers",
    "resolve_members",
    "validate_deadlines",
    "validate_placement",
]

#: Drivers that run outside home: their platform calls go to the location's agent.
REMOTE_DRIVERS: frozenset[str] = frozenset({"sagemaker-async"})
#: The default when a caller passes no set: the driver accepted at the first release gate.
DEFAULT_HOME_DRIVERS: frozenset[str] = frozenset({"sagemaker-async"})
#: Drivers single-home placement may ever accept; each also has to be installable.
#: Mirrors ``ModelRuntime.HOME_DRIVER_CANDIDATES``, which decides what ``LOCATION#home``
#: lists, so a placement and the home record agree.
HOME_DRIVER_CANDIDATES: tuple[str, ...] = ("sagemaker-async", "lambda-container")


def installable_home_drivers(
    registry: DriverRegistry, environment: str, experimental_drivers: Collection[str] = ()
) -> frozenset[str]:
    """The candidates whose newest registry entry this deployment may install.

    An ``accepted`` candidate is installable everywhere (both are, since their release gate).
    An ``experimental`` one would be installable only in a nonprod deployment whose
    ``models.runtime.experimental_drivers`` names it.
    """
    ids = set(registry.driver_ids)
    return frozenset(
        d
        for d in HOME_DRIVER_CANDIDATES
        if d in ids and can_install(registry.versions(d)[-1], environment, experimental_drivers)
    )


def _location_order(location: Location) -> tuple[int, str]:
    return (0 if location.location_id == HOME_LOCATION_ID else 1, location.location_id)


def _matches(selector: PlacementSelector, location: Location) -> str | None:
    """The driver a selector would use at ``location``, or ``None`` when it does not match."""
    if location.status != LocationStatus.ENABLED:
        return None
    if selector.jurisdictions and not set(selector.jurisdictions) & set(
        location.residency.jurisdictions
    ):
        return None
    if selector.residency and not set(selector.residency) & (
        set(location.residency.tags) | set(location.residency.jurisdictions)
    ):
        return None
    if selector.cost_tier and location.cost_tier not in selector.cost_tier:
        return None
    enabled = set(location.enabled_driver_ids())
    return next((d for d in selector.drivers if d in enabled), None)


def resolve_members(
    policy: PlacementPolicy, locations: Iterable[Location]
) -> list[PlacementMember]:
    """Explicit members plus the selector's matches, deterministically ordered.

    Each matched location gets one member on the first selector driver it enables; a
    location an explicit member already covers for that (profile, driver) is not added
    again. Order: explicit members as written, then matches with ``home`` first and the
    rest by location ID, so two previews over the same records resolve identically.
    """
    members = list(policy.members)
    if policy.selector is None:
        return members
    taken = {m.member_key for m in members}
    for location in sorted(locations, key=_location_order):
        driver = _matches(policy.selector, location)
        if driver is None:
            continue
        member = PlacementMember(
            location_id=location.location_id,
            profile=policy.selector.profile,
            driver=driver,
            image_key=policy.selector.image_key,
            role=policy.selector.role,
        )
        if member.member_key not in taken:
            taken.add(member.member_key)
            members.append(member)
    return members


def freeze_resolution(
    policy: PlacementPolicy, members: list[PlacementMember], at: datetime
) -> PlacementPolicy:
    """The policy with its selector resolution frozen into ``members``."""
    return policy.model_copy(update={"members": list(members), "resolved_at": at})


def validate_deadlines(policy: PlacementPolicy) -> None:
    """``planDeadline`` ≤ ``PT24H`` and every wave deadline ≤ the plan deadline."""
    plan = parse_duration(policy.rollout.plan_deadline)
    if plan > MAX_PLAN_DEADLINE:
        raise PlacementError(
            ErrorCode.ROLLOUT_DEADLINE_INVALID,
            f"planDeadline {policy.rollout.plan_deadline} exceeds the PT24H maximum",
        )
    for wave in policy.rollout.waves:
        if parse_duration(wave.deadline) > plan:
            raise PlacementError(
                ErrorCode.ROLLOUT_DEADLINE_INVALID,
                f"wave {wave.name!r} deadline {wave.deadline} is longer than the plan deadline",
            )


def _unsupported(message: str) -> PlacementError:
    return PlacementError(ErrorCode.PLACEMENT_UNSUPPORTED, message)


def _validate_satellite_member(member: PlacementMember, locations: Mapping[str, Location]) -> None:
    """A single member in a satellite location: enabled, and its driver runs there."""
    location = locations.get(member.location_id)
    if location is None:
        raise _unsupported(f"location {member.location_id!r} is not an enabled location")
    if location.status != LocationStatus.ENABLED:
        raise _unsupported(f"location {member.location_id!r} is {location.status.value}")
    if member.driver not in REMOTE_DRIVERS:
        raise _unsupported(f"driver {member.driver!r} does not run outside home yet")
    if member.driver not in location.enabled_driver_ids():
        raise _unsupported(f"{member.location_id} does not enable driver {member.driver!r}")


def _validate_home_member(
    member: PlacementMember,
    locations: Mapping[str, Location],
    accepted_home_drivers: Collection[str],
) -> None:
    if member.driver not in accepted_home_drivers:
        if member.driver in HOME_DRIVER_CANDIDATES:
            # A home driver this deployment may not install: experimental and unflagged,
            # or experimental in a production-named deployment.
            raise PlacementError(
                ErrorCode.DRIVER_NOT_ACCEPTED,
                f"driver {member.driver!r} is not installable in this deployment",
            )
        raise _unsupported(f"driver {member.driver!r} is not placeable at home in this phase")
    home = locations.get(HOME_LOCATION_ID)
    if home is None or home.status != LocationStatus.ENABLED:
        raise _unsupported("the home location is not enabled")
    if member.driver not in home.enabled_driver_ids():
        raise _unsupported(f"home does not enable driver {member.driver!r}")


def _validate_roles(policy: PlacementPolicy, members: list[PlacementMember]) -> None:
    """The member roles each strategy needs."""
    roles = [m.role for m in members]
    if policy.strategy == PlacementStrategy.SINGLE:
        if len(members) != 1:
            raise _unsupported(f"strategy single needs exactly one member, got {len(members)}")
        return
    if len(members) < 2:
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID,
            f"strategy {policy.strategy} needs at least two members, got {len(members)}",
        )
    if policy.strategy == PlacementStrategy.ACTIVE_ACTIVE:
        if DeploymentRole.PASSIVE in roles:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID, "active-active members are all active"
            )
        if not any(m.weight > 0 for m in members):
            raise PlacementError(ErrorCode.PLACEMENT_INVALID, "active-active needs a weight > 0")
        return
    # active-passive: exactly one active member; passive members are ordered by priority.
    if roles.count(DeploymentRole.ACTIVE) != 1:
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID,
            f"active-passive needs exactly one active member, got {roles.count(DeploymentRole.ACTIVE)}",
        )
    priorities = [m.priority for m in members if m.role == DeploymentRole.PASSIVE]
    if len(priorities) != len(set(priorities)):
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID, "passive members need distinct priorities"
        )


def validate_placement(
    policy: PlacementPolicy,
    members: list[PlacementMember],
    *,
    locations: Mapping[str, Location],
    accepted_home_drivers: Collection[str] = DEFAULT_HOME_DRIVERS,
) -> None:
    """Refuse a placement this deployment cannot run. ``members`` is the resolved set.

    Order is fixed so a preview records the same first refusal every time: deadlines,
    strategy and roles, each member's location and driver, then failover,
    ``followLocationSet``, ``minReady`` and the constraints.
    """
    validate_deadlines(policy)
    resolve_waves(policy.model_copy(update={"members": list(members)}), now=datetime.now(UTC))
    _validate_roles(policy, members)
    for member in members:
        if member.location_id == HOME_LOCATION_ID:
            _validate_home_member(member, locations, accepted_home_drivers)
        else:
            _validate_satellite_member(member, locations)
    if policy.failover.mode != FailoverMode.NONE and policy.strategy != (
        PlacementStrategy.ACTIVE_PASSIVE
    ):
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID, "failover applies to active-passive placements only"
        )
    if policy.follow_location_set and policy.selector is None:
        # Only a selector can follow the location set; explicit members never re-resolve.
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID, "followLocationSet needs a selector to re-resolve"
        )
    if policy.min_ready > len(members):
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID,
            f"minReady {policy.min_ready} exceeds the {len(members)} member(s) placed",
        )
    allowed = policy.constraints.allowed_jurisdictions
    if allowed is not None:
        for m in members:
            loc = locations[m.location_id]
            if not set(loc.residency.jurisdictions) & set(allowed):
                raise PlacementError(
                    ErrorCode.DATA_RESIDENCY_REFUSED,
                    f"{m.location_id} is outside the allowed jurisdictions {sorted(allowed)}",
                )
