"""Placement previews: the evaluator and the single-confirmation decision.

* :func:`evaluate_preview` evaluates a proposal **without side effects** and returns the
  immutable :class:`PlacementPreview` to store: bound to its operation and inputs, the
  Model's ``versionToken`` and ``policyVersion``, the record versions of the Version and
  every location it read, the frozen selector resolution, each member's evaluation and
  warnings such as ``MIN_READY_VIOLATION``. A hard refusal makes it ``refused``.
* :func:`check_preview_use` is what the mutating call runs before (and the adapter after a
  failed condition in) its transaction: ``PREVIEW_NOT_FOUND`` / ``PREVIEW_EXPIRED`` /
  ``PREVIEW_CONSUMED`` / ``PREVIEW_MISMATCH`` / ``PREVIEW_STALE``, the recorded refusal of a
  refused preview, or the go-ahead (with ``replay`` for the consuming call's own retry).

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..errors import ErrorCode, PlacementError, PreviewError
from .entities import (
    PREVIEW_RETENTION,
    PREVIEW_TTL,
    Deployment,
    EvaluationSnapshot,
    Location,
    MemberEvaluation,
    Model,
    PlacementPreview,
    Rollout,
    Version,
)
from .enums import (
    DeploymentRole,
    DeploymentStatus,
    PlacementStrategy,
    PreviewOperation,
    PreviewStatus,
    RolloutStatus,
)
from .identity import is_ulid, new_id, ulid_created_at
from .placement import FailoverPolicy, PlacementMember, PlacementPolicy
from .placement_rules import (
    DEFAULT_HOME_DRIVERS,
    freeze_resolution,
    resolve_members,
    validate_placement,
)
from .platform_binding import validate_platform_binding
from .status import open_rollout

__all__ = [
    "failover_policy",
    "remove_policy",
    "PreviewRequest",
    "PreviewUse",
    "check_preview_use",
    "evaluate_preview",
    "location_record_key",
    "missing_preview_error",
    "version_record_key",
]

#: ``validate`` + quota + estimates for one resolved member (the driver's job).
MemberValidator = Callable[[PlacementMember], MemberEvaluation]
#: The trusted-registry admission of one resolved member, checked before the phase gate:
#: raises :class:`PlacementError` (for example ``DRIVER_NOT_ACCEPTED`` for a ``planned``
#: driver) so the refusal names why the driver cannot run at all, not merely that this
#: phase does not place it.
MemberAdmission = Callable[[PlacementMember], None]

_ROLLOUT_GATED = frozenset(
    {
        PreviewOperation.ADD_DEPLOYMENT,
        PreviewOperation.REMOVE_DEPLOYMENT,
        PreviewOperation.PLACEMENT_CHANGE,
        PreviewOperation.FAILOVER,
        PreviewOperation.UPGRADE,
    }
)


def version_record_key(version: str) -> str:
    return f"VERSION#{version}"


def location_record_key(location_id: str) -> str:
    return f"LOCATION#{location_id}"


@dataclass(frozen=True)
class PreviewRequest:
    """``POST /models/runtime/placement-previews`` body, in domain terms."""

    operation: PreviewOperation
    installation_id: str | None = None
    source_key: str | None = None
    target_version: str | None = None
    placement: PlacementPolicy | None = None
    member: PlacementMember | None = None  # add-deployment
    deployment_id: str | None = None  # remove-deployment
    promote_location_id: str | None = None  # failover
    extra: dict[str, Any] = field(default_factory=dict)

    def inputs(self) -> dict[str, Any]:
        return {
            "target_version": self.target_version,
            "placement": self.placement.model_dump(mode="json") if self.placement else None,
            "member": self.member.model_dump(mode="json") if self.member else None,
            "deployment_id": self.deployment_id,
            "promote_location_id": self.promote_location_id,
            **self.extra,
        }


class _Refusal(Exception):
    def __init__(self, code: ErrorCode | str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = message


def _policy_for(
    request: PreviewRequest, model: Model | None
) -> tuple[PlacementPolicy, list[PlacementMember] | None]:
    """The proposed policy, and for add-deployment the explicit proposed member list."""
    op = request.operation
    if op == PreviewOperation.INSTALL:
        if request.placement is None:
            raise _Refusal(ErrorCode.PLACEMENT_INVALID, "install needs a placement")
        return request.placement, None
    if model is None:
        raise _Refusal(ErrorCode.NOT_FOUND, f"{op} needs an existing installation")
    if op == PreviewOperation.FAILOVER:
        return failover_policy(model.placement, request.promote_location_id), None
    if op in (
        PreviewOperation.UPGRADE,
        PreviewOperation.REMOVE_DEPLOYMENT,
    ):
        return model.placement, None
    if op == PreviewOperation.PLACEMENT_CHANGE:
        if request.placement is None:
            raise _Refusal(ErrorCode.PLACEMENT_INVALID, "placement-change needs a placement")
        return request.placement, None
    # add-deployment: the current frozen members plus the one proposed
    if request.member is None:
        raise _Refusal(ErrorCode.PLACEMENT_INVALID, "add-deployment needs a member")
    if any(m.member_key == request.member.member_key for m in model.placement.members):
        raise _Refusal(
            ErrorCode.DEPLOYMENT_EXISTS,
            f"the placement already has a member at {request.member.location_id} "
            f"({request.member.profile}, {request.member.driver})",
        )
    return model.placement, [*model.placement.members, request.member]


def failover_policy(policy: PlacementPolicy, promote_location_id: str | None) -> PlacementPolicy:
    """The policy after a manual failover to ``promote_location_id``.

    The promoted passive member becomes active with priority 0; the old active member becomes
    passive with the promoted member's priority; ``policyVersion`` + 1. Nothing else changes.
    """
    if policy.strategy != PlacementStrategy.ACTIVE_PASSIVE:
        raise _Refusal(
            ErrorCode.FAILOVER_UNSUPPORTED, f"failover needs active-passive, not {policy.strategy}"
        )
    target = next((m for m in policy.members if m.location_id == promote_location_id), None)
    if target is None or target.role != DeploymentRole.PASSIVE:
        raise _Refusal(
            ErrorCode.PLACEMENT_INVALID,
            f"{promote_location_id!r} is not a passive member of this placement",
        )
    members = []
    for m in policy.members:
        if m is target:
            members.append(m.model_copy(update={"role": DeploymentRole.ACTIVE, "priority": 0}))
        elif m.role == DeploymentRole.ACTIVE:
            members.append(
                m.model_copy(update={"role": DeploymentRole.PASSIVE, "priority": target.priority})
            )
        else:
            members.append(m)
    return policy.model_copy(
        update={"members": members, "policy_version": policy.policy_version + 1}
    )


def remove_policy(
    policy: PlacementPolicy, deployment_id: str | None, deployments: Iterable[Deployment]
) -> PlacementPolicy:
    """The policy after removing one Deployment's member.

    The last member cannot be removed (that is uninstall). With one member left the strategy
    becomes ``single`` (no failover); ``minReady`` is at most the members left. The confirming
    call increments ``policyVersion``.
    """
    target = next((d for d in deployments if d.deployment_id == deployment_id), None)
    if target is None:  # pragma: no cover - _remove_warnings refused already
        raise PlacementError(ErrorCode.NOT_FOUND, f"no Deployment {deployment_id}")
    key = (target.location_id, target.profile, target.driver_id)
    remaining = [m for m in policy.members if m.member_key != key]
    if not remaining:
        raise PlacementError(
            ErrorCode.PLACEMENT_INVALID, "the last Deployment is removed by uninstalling the model"
        )
    update: dict[str, Any] = {
        "members": remaining,
        "min_ready": min(policy.min_ready, len(remaining)),
    }
    if len(remaining) == 1:
        update |= {
            "strategy": PlacementStrategy.SINGLE,
            "members": [remaining[0].model_copy(update={"role": DeploymentRole.ACTIVE})],
            "failover": FailoverPolicy(),
        }
    return policy.model_copy(update=update)


def _rollout_gate(
    request: PreviewRequest, rollout: Rollout | None, deployments: list[Deployment]
) -> None:
    if rollout is None or request.operation not in _ROLLOUT_GATED:
        return
    if (
        rollout.status == RolloutStatus.ROLLBACK_FAILED
        and request.operation == PreviewOperation.REMOVE_DEPLOYMENT
        and any(
            d.deployment_id == request.deployment_id
            and d.created_by_rollout_id == rollout.rollout_id
            for d in deployments
        )
    ):
        return  # the recovery exception: remove a Deployment the failed Rollout touched
    raise _Refusal(
        ErrorCode.ROLLOUT_IN_PROGRESS, f"Rollout {rollout.rollout_id} is {rollout.status}"
    )


def _remove_warnings(
    request: PreviewRequest, model: Model, deployments: list[Deployment]
) -> list[str]:
    target = next((d for d in deployments if d.deployment_id == request.deployment_id), None)
    if target is None or not target.is_live:
        raise _Refusal(ErrorCode.NOT_FOUND, f"no live Deployment {request.deployment_id}")
    ready_after = sum(
        1
        for d in deployments
        if d.status == DeploymentStatus.READY and d.deployment_id != target.deployment_id
    )
    if ready_after < model.placement.min_ready:
        return [ErrorCode.MIN_READY_VIOLATION.value]
    return []


def evaluate_preview(
    request: PreviewRequest,
    *,
    now: datetime,
    locations: Mapping[str, Location],
    model: Model | None = None,
    version: Version | None = None,
    deployments: Iterable[Deployment] = (),
    rollouts: Iterable[Rollout] = (),
    validate_member: MemberValidator | None = None,
    admit_member: MemberAdmission | None = None,
    accepted_home_drivers: Collection[str] = DEFAULT_HOME_DRIVERS,
    preview_id: str | None = None,
    platform_binding: str | None = None,
) -> PlacementPreview:
    """Evaluate one proposal. Never raises for a refusal: it is recorded.

    ``admit_member`` runs on every resolved member before :func:`validate_placement`;
    ``validate_member`` runs on each after it.
    """
    deployments = list(deployments)
    rollouts = list(rollouts)
    if model is not None and request.installation_id not in (None, model.installation_id):
        raise ValueError("the request names another installation than the model passed")
    snapshot = EvaluationSnapshot(
        version_token=model.version_token if model else None,
        policy_version=model.placement.policy_version if model else None,
        record_versions=(
            {version_record_key(version.version): version.record_version} if version else {}
        ),
    )
    resolved: list[PlacementMember] = []
    resolved_at: datetime | None = None
    frozen: PlacementPolicy | None = None
    results: list[MemberEvaluation] = []
    warnings: list[str] = []
    refusal: _Refusal | None = None
    read_locations: set[str] = set()
    try:
        _rollout_gate(request, open_rollout(rollouts), deployments)
        policy, explicit = _policy_for(request, model)
        if request.operation == PreviewOperation.FAILOVER:
            # The promoted member must be serving: a failover never routes to nothing.
            promoted = next(
                (
                    d
                    for d in deployments
                    if d.is_live and d.location_id == request.promote_location_id
                ),
                None,
            )
            if promoted is None or promoted.status != DeploymentStatus.READY:
                raise _Refusal(
                    ErrorCode.LOCATION_NOT_READY,
                    f"the Deployment in {request.promote_location_id} is "
                    f"{promoted.status.value if promoted else 'missing'}",
                )
        if request.operation == PreviewOperation.REMOVE_DEPLOYMENT:
            if model is None:  # pragma: no cover - _policy_for refused already
                raise _Refusal(ErrorCode.NOT_FOUND, "remove-deployment needs an installation")
            warnings += _remove_warnings(request, model, deployments)
            remaining = remove_policy(policy, request.deployment_id, deployments)
            resolved = list(remaining.members)
            read_locations |= {m.location_id for m in policy.members}
            validate_placement(
                remaining,
                resolved,
                locations=locations,
                accepted_home_drivers=accepted_home_drivers,
            )
            frozen = remaining
        else:
            if explicit is not None:
                resolved = explicit
            else:
                resolved = resolve_members(policy, locations.values())
                if policy.selector is not None:
                    read_locations |= set(locations)  # a selector reads every location
                    resolved_at = now
            read_locations |= {m.location_id for m in resolved}
            # The binding's own refusal first: it is more specific than the driver or
            # placement rule a wrong placement of a bound package would also break.
            validate_platform_binding(
                platform_binding,
                request.source_key or (model.source_key if model else ""),
                policy,
                resolved,
            )
            if admit_member is not None:
                for member in resolved:
                    admit_member(member)
            validate_placement(
                policy, resolved, locations=locations, accepted_home_drivers=accepted_home_drivers
            )
            frozen = freeze_resolution(policy, resolved, resolved_at or policy.resolved_at or now)
            if validate_member is not None:
                for member in resolved:
                    result = validate_member(member)
                    results.append(result)
                    if not result.accepted and refusal is None:
                        refusal = _Refusal(
                            result.refusal_code or ErrorCode.PLACEMENT_INVALID,
                            result.message or f"{member.location_id} refused",
                        )
    except PlacementError as exc:
        refusal = _Refusal(exc.code, exc.message)
    except _Refusal as exc:
        refusal = exc
    for loc_id in sorted(read_locations):
        if loc_id in locations:
            snapshot.record_versions[location_record_key(loc_id)] = locations[loc_id].record_version
    expires_at = now + PREVIEW_TTL
    return PlacementPreview(
        preview_id=preview_id or new_id(at=now),
        operation=request.operation,
        installation_id=model.installation_id if model else request.installation_id,
        source_key=model.source_key if model else request.source_key,
        inputs=request.inputs(),
        snapshot=snapshot,
        resolved_members=resolved,
        resolved_at=resolved_at,
        placement=frozen,
        member_results=results,
        warnings=warnings,
        refusal_code=refusal.code if refusal else None,
        refusal_message=refusal.message if refusal else None,
        status=PreviewStatus.REFUSED if refusal else PreviewStatus.APPLICABLE,
        created_at=now,
        expires_at=expires_at,
        ttl=int((expires_at + PREVIEW_RETENTION).timestamp()),
    )


@dataclass(frozen=True)
class PreviewUse:
    """The go-ahead: use ``preview``. ``replay`` means this Idempotency-Key consumed it."""

    preview: PlacementPreview
    replay: bool = False


def missing_preview_error(preview_id: str, now: datetime) -> PreviewError:
    """The refusal for a ``previewId`` with no stored item.

    ``PREVIEW_EXPIRED`` for a ULID more than one hour old (its retention ended and the TTL
    deleted it), ``PREVIEW_NOT_FOUND`` for anything else: malformed, never issued, or a
    ULID still inside its hour.
    """
    return _expired_unknown(preview_id, now)


def _issued_at(preview_id: str) -> datetime | None:
    """The instant a ULID ``previewId`` encodes; ``None`` for anything else.

    A string can have ULID shape and still encode an instant no clock can hold (``"x" *
    26`` decodes past year 9999): that is an unknown ID, not an error.
    """
    if not is_ulid(preview_id):
        return None
    try:
        return ulid_created_at(preview_id)
    except (ValueError, OverflowError, OSError):
        return None


def _expired_unknown(preview_id: str, now: datetime) -> PreviewError:
    issued = _issued_at(preview_id)
    if issued is not None and now - issued > PREVIEW_TTL:
        return PreviewError(ErrorCode.PREVIEW_EXPIRED, f"preview {preview_id} has expired")
    return PreviewError(ErrorCode.PREVIEW_NOT_FOUND, f"no preview {preview_id}")


def _stale(bound: EvaluationSnapshot, current: EvaluationSnapshot) -> list[str]:
    drift = []
    if bound.version_token != current.version_token:
        drift.append("versionToken")
    if bound.policy_version != current.policy_version:
        drift.append("policyVersion")
    for key, value in bound.record_versions.items():
        if current.record_versions.get(key) != value:
            drift.append(key)
    return drift


def check_preview_use(
    preview: PlacementPreview | None,
    *,
    preview_id: str,
    operation: PreviewOperation,
    installation_id: str | None,
    idempotency_key: str,
    current: EvaluationSnapshot,
    now: datetime,
) -> PreviewUse:
    """Decide whether a mutating call may consume ``preview``.

    ``preview`` is the stored item (``None`` when there is none); ``current`` holds the
    versions the call re-read. First failing check wins, in this order:

    1. no item: ``PREVIEW_EXPIRED`` for a ULID more than one hour old (the TTL deleted
       it), else ``PREVIEW_NOT_FOUND``;
    2. ``PREVIEW_MISMATCH`` for another operation or installation;
    3. consumed: the consuming key's own retry is a replay; any other key is
       ``PREVIEW_CONSUMED``;
    4. ``PREVIEW_EXPIRED`` from ``expires_at`` on;
    5. a refused preview returns its recorded refusal code;
    6. ``PREVIEW_STALE`` when any bound version changed.
    """
    if preview is None or preview.preview_id != preview_id:
        raise _expired_unknown(preview_id, now)
    if preview.operation != operation or preview.installation_id != installation_id:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview_id} is for {preview.operation} on {preview.installation_id}",
        )
    if preview.status == PreviewStatus.CONSUMED:
        if preview.consumed_by == idempotency_key:
            return PreviewUse(preview, replay=True)
        raise PreviewError(ErrorCode.PREVIEW_CONSUMED, f"preview {preview_id} was already used")
    if preview.status_at(now) == PreviewStatus.EXPIRED:
        raise PreviewError(ErrorCode.PREVIEW_EXPIRED, f"preview {preview_id} has expired")
    if preview.status == PreviewStatus.REFUSED:
        code = preview.refusal_code or ErrorCode.PLACEMENT_INVALID.value
        try:
            error_code = ErrorCode(code)
        except ValueError:
            error_code = ErrorCode.PLACEMENT_INVALID
        raise PreviewError(error_code, preview.refusal_message or code)
    drift = _stale(preview.snapshot, current)
    if drift:
        raise PreviewError(
            ErrorCode.PREVIEW_STALE, f"preview {preview_id} is stale: {', '.join(drift)} changed"
        )
    return PreviewUse(preview)
