"""API response shapes for ``modelctl-api`` (camelCase on the wire, AGENTS.md rule 12).

Every response is an **explicit projection**: each model copies named fields from the
domain record and nothing else, so a field added to a stored record later (a role ARN,
an external ID, a signing key ARN, a bucket policy) can never reach
a response by accident. Free-form maps are filtered to a closed key vocabulary for the
same reason.

Driver responses carry the registry's public declaration only: never the control or
invocation adapter (module paths) or the config schema path.

Installation, Deployment, Rollout and preview responses follow the same rule: a
Deployment shows its status, image key, location, driver and version and a descriptor
reduced to the invocation facts (mode, version, timeout, endpoint name); never the
driver config, physical names, registry references, a function alias ARN, I/O buckets or
any ``arn:`` value, whatever a record carries.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import Field

from shared_utilities.models import BaseResponse

from ..driver_registry import DriverCapabilities, DriverEntry
from ..licenses import license_info
from ..state.clock import format_instant
from ..state.entities import (
    Deployment,
    Location,
    MemberEvaluation,
    Model,
    PlacementPreview,
    Rollout,
    Version,
)
from ..state.enums import DeploymentStatus, RolloutOperation
from ..state.placement import PlacementMember, PlacementPolicy
from ..state.platform_binding import PLATFORM_BINDINGS
from ..state.preflight import HubTokenRecord, Preflight

__all__ = [
    "DeleteVersionAccepted",
    "DeploymentResponse",
    "DriverListResponse",
    "DriverResponse",
    "EnabledDriverResponse",
    "HealthSummaryResponse",
    "ImageContractResponse",
    "InstallAccepted",
    "InstallationListResponse",
    "InstallationResponse",
    "LocationListResponse",
    "LocationResponse",
    "PreviewResponse",
    "ResidencyResponse",
    "RetryAccepted",
    "RolloutResponse",
    "UninstallAccepted",
    "UpgradeAccepted",
]

#: Capability keys as the registry spells them (camelCase aliases). A location's
#: per-driver ``capabilities`` may only narrow these, so nothing else is shown.
CAPABILITY_KEYS = frozenset(
    (field.alias or name) for name, field in DriverCapabilities.model_fields.items()
)


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------


class EnabledDriverResponse(BaseResponse):
    id: str
    version_range: str
    capabilities: dict[str, Any]


class ResidencyResponse(BaseResponse):
    jurisdictions: list[str]
    tags: list[str]


class HealthSummaryResponse(BaseResponse):
    """``health`` reduced to when it was checked and each named check's verdict."""

    checked_at: str | None = None
    interval_seconds: int | None = None
    checks: dict[str, str]

    @classmethod
    def from_record(cls, health: dict[str, Any] | None) -> HealthSummaryResponse | None:
        if not health:
            return None
        checked_at = health.get("checked_at", health.get("checkedAt"))
        interval = health.get("interval_seconds", health.get("intervalSeconds"))
        raw_checks = health.get("checks")
        checks = (
            {k: v for k, v in raw_checks.items() if isinstance(k, str) and isinstance(v, str)}
            if isinstance(raw_checks, dict)
            else {}
        )
        return cls(
            checked_at=checked_at if isinstance(checked_at, str) else None,
            interval_seconds=interval if isinstance(interval, int) else None,
            checks=checks,
        )


class LocationResponse(BaseResponse):
    """A runtime location as the API shows it.

    Never role ARNs, external IDs, signing key ARNs, bucket policies or artifact store
    names: only the fields below, copied one by one in :meth:`from_location`.
    """

    location_id: str
    kind: str
    partition: str
    account_id: str | None = None
    region: str | None = None
    status: str
    enabled_drivers: list[EnabledDriverResponse]
    network_profile: str | None = None
    residency: ResidencyResponse
    record_version: int
    health: HealthSummaryResponse | None = None
    satellite_attachment: str | None = None

    @classmethod
    def from_location(
        cls, location: Location, satellite: Mapping[str, Any] | None = None
    ) -> LocationResponse:
        """``satellite`` supplies a satellite location's account and region."""
        return cls(
            location_id=location.location_id,
            kind=location.kind.value,
            partition=location.partition,
            account_id=location.account_id or (satellite or {}).get("account_id"),
            region=location.region or (satellite or {}).get("region"),
            status=location.status.value,
            enabled_drivers=[
                EnabledDriverResponse(
                    id=d.id,
                    version_range=d.version_range,
                    capabilities={k: v for k, v in d.capabilities.items() if k in CAPABILITY_KEYS},
                )
                for d in location.drivers
            ],
            network_profile=location.network_profile,
            residency=ResidencyResponse(
                jurisdictions=list(location.residency.jurisdictions),
                tags=list(location.residency.tags),
            ),
            record_version=location.record_version,
            health=HealthSummaryResponse.from_record(location.health),
            satellite_attachment=(
                location.satellite_attachment.value if location.satellite_attachment else None
            ),
        )


class LocationListResponse(BaseResponse):
    items: list[LocationResponse]


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------


class ImageContractResponse(BaseResponse):
    contract: str
    architectures: list[str]


class DriverResponse(BaseResponse):
    """One registry entry's public declaration."""

    id: str
    version: str
    acceptance: str
    image_contracts: list[ImageContractResponse]
    capabilities: dict[str, Any]

    @classmethod
    def from_entry(cls, entry: DriverEntry) -> DriverResponse:
        return cls(
            id=entry.id,
            version=entry.version,
            acceptance=entry.acceptance,
            image_contracts=[
                ImageContractResponse(contract=c.contract, architectures=list(c.architectures))
                for c in entry.image_contracts
            ],
            # Already camelCase: the registry's own aliases (``scaleToZero``, ``async``).
            capabilities=entry.capabilities.model_dump(
                mode="json", by_alias=True, exclude_none=True
            ),
        )


class DriverListResponse(BaseResponse):
    items: list[DriverResponse]


# ---------------------------------------------------------------------------
# Placement previews
# ---------------------------------------------------------------------------


def _instant(value: object) -> str | None:
    return format_instant(value) if isinstance(value, datetime) else None


class PlacementMemberResponse(BaseResponse):
    location_id: str
    profile: str
    driver: str
    image_key: str
    role: str
    priority: int
    weight: int

    @classmethod
    def from_member(cls, m: PlacementMember) -> PlacementMemberResponse:
        return cls(
            location_id=m.location_id,
            profile=m.profile,
            driver=m.driver,
            image_key=m.image_key,
            role=m.role.value,
            priority=m.priority,
            weight=m.weight,
        )


class PreviewMemberResponse(PlacementMemberResponse):
    """One resolved member and its evaluation (``validate``, quota, estimates)."""

    accepted: bool | None = None
    refusal_code: str | None = None
    message: str | None = None
    estimates: dict[str, Any] = {}


class RefusalResponse(BaseResponse):
    code: str
    message: str | None = None


def _camel(key: str) -> str:
    head, *rest = key.split("_")
    return head + "".join(part.capitalize() for part in rest)


#: Per-member estimates that are rates or sizes, shown per member and never summed.
_NOT_ADDITIVE = frozenset(
    {
        "storageBundleGb",
        "storageImageGb",
        "storageBundlePerGbMonthUsd",
        "storageImagePerGbMonthUsd",
        "transferPerGbUsd",
        # Latency a member adds: summing members' values means nothing.
        "addedLatencyMs",
    }
)


def _scalar_estimates(estimates: dict[str, Any]) -> dict[str, Any]:
    """Scalar estimates with camelCase keys (stored snake_case like every other field)."""
    out: dict[str, Any] = {}
    for k, v in estimates.items():
        if not isinstance(k, str) or "arn:" in str(v):
            continue
        if isinstance(v, int | float | str | bool):
            out[_camel(k)] = v
        elif isinstance(v, dict) and all(isinstance(x, int | float | str) for x in v.values()):
            # One level of named scalars, such as the latency components.
            out[_camel(k)] = {_camel(str(x)): y for x, y in v.items()}
    return out


class PreviewResponse(BaseResponse):
    """A stored preview; ``status`` is read at ``now`` (``expired`` is derived)."""

    preview_id: str
    operation: str
    status: str
    installation_id: str | None = None
    source_key: str | None = None
    target_version: str | None = None
    plan_deadline: str | None = None
    created_at: str
    expires_at: str
    consumed: bool
    warnings: list[str]
    members: list[PreviewMemberResponse]
    estimates: dict[str, Any]
    refusal: RefusalResponse | None = None

    @classmethod
    def from_preview(cls, p: PlacementPreview, *, now: datetime) -> PreviewResponse:
        results: dict[tuple[str, str, str], MemberEvaluation] = {
            r.member.member_key: r for r in p.member_results
        }
        members = []
        estimates: dict[str, Any] = {}
        for m in p.resolved_members:
            r = results.get(m.member_key)
            member_estimates = _scalar_estimates(r.estimates) if r else {}
            for k, v in member_estimates.items():
                if k in _NOT_ADDITIVE:
                    continue  # a rate or a size: summing members means nothing
                if isinstance(v, int | float) and not isinstance(v, bool):
                    estimates[k] = estimates.get(k, 0) + v
            members.append(
                PreviewMemberResponse(
                    **PlacementMemberResponse.from_member(m).model_dump(),
                    accepted=r.accepted if r else None,
                    refusal_code=r.refusal_code if r else None,
                    message=r.message if r else None,
                    estimates=member_estimates,
                )
            )
        target = p.inputs.get("target_version")
        source = p.inputs.get("source") if isinstance(p.inputs.get("source"), dict) else {}
        placement = p.placement
        return cls(
            preview_id=p.preview_id,
            operation=p.operation.value,
            status=p.status_at(now).value,
            installation_id=p.installation_id,
            source_key=p.source_key,
            target_version=target if isinstance(target, str) else source.get("version"),
            plan_deadline=placement.rollout.plan_deadline if placement else None,
            created_at=format_instant(p.created_at),
            expires_at=format_instant(p.expires_at),
            consumed=p.consumed_by is not None,
            warnings=list(p.warnings),
            members=members,
            # The estimate totals (an ``unpriced`` total replaces the summed number).
            estimates={**estimates, **_scalar_estimates(p.totals)},
            refusal=(
                RefusalResponse(code=p.refusal_code, message=p.refusal_message)
                if p.refusal_code
                else None
            ),
        )


# ---------------------------------------------------------------------------
# Installations, Deployments, Rollouts
# ---------------------------------------------------------------------------

#: Descriptor keys a response may show; everything else (``function_alias_arn``,
#: ``gateway``, ``io`` buckets, ``billing`` internals) stays in the table.
_DESCRIPTOR_KEYS = {
    "mode": "mode",
    "version": "version",
    "invocation_timeout_seconds": "invocationTimeoutSeconds",
    "endpoint_name": "endpointName",
}


def _descriptor(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key, camel in _DESCRIPTOR_KEYS.items():
        value = raw.get(key, raw.get(camel))
        if (
            isinstance(value, str | int)
            and not isinstance(value, bool)
            and "arn:" not in str(value)
        ):
            out[camel] = value
    return out or None


class DeploymentResponse(BaseResponse):
    deployment_id: str
    installation_id: str
    status: str
    location_id: str
    profile: str
    driver_id: str
    driver_version: str
    image_key: str
    current_version: str | None = None
    desired_version: str
    role: str
    priority: int = 0
    weight: int = 1
    error_code: str | None = None
    status_reason: str | None = None
    deadline_at: str | None = None
    updated_at: str | None = None
    removed_at: str | None = None
    #: Already camelCase (filtered allowlist above).
    descriptor: dict[str, Any] | None = None

    @classmethod
    def from_deployment(cls, d: Deployment) -> DeploymentResponse:
        return cls(
            deployment_id=d.deployment_id,
            installation_id=d.installation_id,
            status=d.status.value,
            location_id=d.location_id,
            profile=d.profile,
            driver_id=d.driver_id,
            driver_version=d.driver_version,
            image_key=d.image_key,
            current_version=d.current_version,
            desired_version=d.desired_version,
            role=d.role.value,
            priority=d.priority,
            weight=d.weight,
            error_code=d.error_code,
            status_reason=d.status_reason,
            deadline_at=_instant(d.deadline_at),
            updated_at=_instant(d.updated_at),
            removed_at=_instant(d.removed_at),
            descriptor=_descriptor(d.target_descriptor),
        )


class RolloutWaveResponse(BaseResponse):
    name: str
    members: list[str]
    state: str
    deadline: str
    bake: str | None = None
    started_at: str | None = None


class RolloutMemberResponse(BaseResponse):
    """One member's outcome in a Rollout (partial success).

    ``billing`` is true while the Deployment may still hold billed resources: it has physical
    names and is not ``removed``. ``resources`` lists the kinds it holds (``endpointName``,
    ``modelName``, ...), never a physical name or ARN.
    """

    deployment_id: str
    location_id: str
    driver_id: str
    status: str
    current_version: str | None = None
    error_code: str | None = None
    status_reason: str | None = None
    resources: list[str]
    billing: bool

    @classmethod
    def from_deployment(cls, d: Deployment) -> RolloutMemberResponse:
        removed = d.status == DeploymentStatus.REMOVED
        return cls(
            deployment_id=d.deployment_id,
            location_id=d.location_id,
            driver_id=d.driver_id,
            status=d.status.value,
            current_version=d.current_version,
            error_code=d.error_code,
            status_reason=d.status_reason,
            resources=[] if removed else sorted(d.physical_names),
            billing=bool(d.physical_names) and not removed,
        )


def rollout_members(r: Rollout, deployments: list[Deployment]) -> list[Deployment]:
    """The Deployments a Rollout acts on: those it created, or every live one it upgrades."""
    if r.operation == RolloutOperation.UPGRADE:
        return [d for d in deployments if d.is_live or d.created_by_rollout_id == r.rollout_id]
    return [d for d in deployments if d.created_by_rollout_id == r.rollout_id]


class RolloutResponse(BaseResponse):
    rollout_id: str
    installation_id: str
    operation: str
    status: str
    preview_id: str | None = None
    plan_id: str | None = None
    from_version: str | None = None
    to_version: str | None = None
    current_wave: int
    waves: list[RolloutWaveResponse]
    plan_deadline: str
    started_at: str
    deadline_at: str | None = None
    error_code: str | None = None
    status_reason: str | None = None
    #: Each member's outcome, resources and billing state; empty when not given.
    members: list[RolloutMemberResponse] = Field(default_factory=list)

    @classmethod
    def from_rollout(
        cls, r: Rollout, deployments: list[Deployment] | None = None
    ) -> RolloutResponse:
        members = sorted(rollout_members(r, deployments or []), key=lambda d: d.deployment_id)
        return cls(
            members=[RolloutMemberResponse.from_deployment(d) for d in members],
            rollout_id=r.rollout_id,
            installation_id=r.installation_id,
            operation=r.operation.value,
            status=r.status.value,
            preview_id=r.preview_id,
            plan_id=r.plan_id,
            from_version=r.from_version,
            to_version=r.to_version,
            current_wave=r.current_wave,
            waves=[
                RolloutWaveResponse(
                    name=w.name,
                    members=list(w.members),
                    state=w.state,
                    deadline=w.deadline,
                    bake=w.bake,
                    started_at=_instant(w.started_at),
                )
                for w in r.waves
            ],
            plan_deadline=r.plan_deadline,
            started_at=format_instant(r.started_at),
            deadline_at=_instant(r.deadline_at),
            error_code=r.error_code,
            status_reason=r.status_reason,
        )


class LicenseInfoResponse(BaseResponse):
    """A licence by name, with where its text is and whether it limits commercial use."""

    name: str
    url: str
    #: ``allowed``, ``restricted`` (conditions in ``note``) or ``non-commercial``.
    commercial_use: str
    note: str | None = None


def license_info_response(license_id: str | None) -> LicenseInfoResponse | None:
    info = license_info(license_id)
    if info is None:
        return None
    return LicenseInfoResponse(
        name=info.name, url=info.url, commercial_use=info.commercial_use, note=info.note
    )


class VersionResponse(BaseResponse):
    version: str
    status: str
    license: str | None = None
    license_info: LicenseInfoResponse | None = None
    source_commit: str | None = None
    trust: str | None = None
    record_version: int

    @classmethod
    def from_version(cls, v: Version) -> VersionResponse:
        return cls(
            version=v.version,
            status=v.status.value,
            license=v.license,
            license_info=license_info_response(v.license),
            source_commit=v.source_commit,
            trust=v.trust,
            record_version=v.record_version,
        )


class PlacementSummaryResponse(BaseResponse):
    policy_version: int
    strategy: str
    min_ready: int
    plan_deadline: str
    members: list[PlacementMemberResponse]
    failover_mode: str = "none"
    failover_unhealthy_for: str | None = None
    follow_location_set: bool = False
    on_partial_failure: str = "keep-successful"
    #: The policy's waves (location IDs or ``"*"``) and abort thresholds, so a client can
    #: edit the policy it has rather than retype it.
    waves: list[dict[str, Any]] = Field(default_factory=list)
    abort: dict[str, Any] = Field(default_factory=dict)
    #: Constraints; an absent key is unconstrained.
    constraints: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_policy(cls, p: PlacementPolicy) -> PlacementSummaryResponse:
        constraints = p.constraints.model_dump(mode="json", exclude_none=True)
        return cls(
            policy_version=p.policy_version,
            strategy=p.strategy.value,
            min_ready=p.min_ready,
            plan_deadline=p.rollout.plan_deadline,
            members=[PlacementMemberResponse.from_member(m) for m in p.members],
            failover_mode=p.failover.mode.value,
            failover_unhealthy_for=p.failover.unhealthy_for,
            follow_location_set=p.follow_location_set,
            on_partial_failure=p.on_partial_failure.value,
            waves=[
                {
                    "name": w.name,
                    "members": w.members,
                    "deadline": w.deadline,
                    **({"bake": w.bake} if w.bake else {}),
                }
                for w in p.rollout.waves
            ],
            abort={
                "maxFailedDeployments": p.rollout.abort.max_failed_deployments,
                "maxErrorRatePct": p.rollout.abort.max_error_rate_pct,
                "window": p.rollout.abort.window,
            },
            constraints={
                (
                    "maxCrossRegionTransferGBPerDay"
                    if k == "max_cross_region_transfer_gb_per_day"
                    else _camel(k)
                ): v
                for k, v in constraints.items()
            },
        )


class InstallationResponse(BaseResponse):
    """One installation: the Model, its Versions, Deployments and Rollouts."""

    installation_id: str
    source_key: str
    provider_model_id: str
    model_id: str
    variant: str
    display_slug: str
    desired_version: str
    status: str
    placement: PlacementSummaryResponse
    installed_by: str | None = None
    installed_at: str | None = None
    updated_at: str | None = None
    versions: list[VersionResponse]
    deployments: list[DeploymentResponse]
    rollouts: list[RolloutResponse]
    #: ``followLocationSet`` plans that still wait for a decision.
    pending_plans: list[PlanResponse] = Field(default_factory=list)
    #: A platform-bound model (the search intent router): installed and kept current by the
    #: platform itself, so a client lists it nowhere and offers no uninstall for it.
    platform_managed: bool = False

    @classmethod
    def from_partition(
        cls,
        model: Model,
        *,
        versions: list[Version],
        deployments: list[Deployment],
        rollouts: list[Rollout],
        plans: list[Any] = (),  # type: ignore[assignment]
        now: datetime | None = None,
    ) -> InstallationResponse:
        return cls(
            installation_id=model.installation_id,
            source_key=model.source_key,
            provider_model_id=model.provider_model_id,
            model_id=model.canonical_model_id,
            variant=model.variant,
            display_slug=model.display_slug,
            desired_version=model.desired_version,
            status=model.aggregate_status.value,
            placement=PlacementSummaryResponse.from_policy(model.placement),
            platform_managed=any(
                model.source_key == rule.source_key for rule in PLATFORM_BINDINGS.values()
            ),
            installed_by=model.installed_by,
            installed_at=_instant(model.installed_at),
            updated_at=_instant(model.updated_at),
            versions=[VersionResponse.from_version(v) for v in sorted(versions, key=_vkey)],
            deployments=[
                DeploymentResponse.from_deployment(d)
                for d in sorted(deployments, key=lambda d: d.deployment_id)
            ],
            rollouts=[
                RolloutResponse.from_rollout(r, deployments)
                for r in sorted(rollouts, key=lambda r: r.rollout_id)
            ],
            pending_plans=[
                PlanResponse.of(p, now)
                for p in sorted(plans, key=lambda p: p.plan_id)
                if now is not None and p.status_at(now).value == "pending"
            ],
        )


def _vkey(v: Version) -> tuple[int, tuple[int, ...], str]:
    """Semver versions in numeric order, then any other version string (an HF commit)."""
    parts = v.version.split(".")
    if all(p.isdigit() for p in parts):
        return (0, tuple(int(p) for p in parts), "")
    return (1, (), v.version)


class InstallationListResponse(BaseResponse):
    items: list[InstallationResponse]


# ---------------------------------------------------------------------------
# Accepted mutations (202)
# ---------------------------------------------------------------------------


class LocationCreated(BaseResponse):
    location_id: str
    status: str


class LocationAccepted(BaseResponse):
    """A location mutation was accepted (update, probe, decommission)."""

    location_id: str
    status: str
    record_version: int | None = None


class LocationHealthResponse(BaseResponse):
    """``GET …/locations/<id>/health``: the last probe, the last verified signed snapshot, and
    where the foundation is. No role ARN, key or bucket name is included."""

    location_id: str
    status: str
    probe: dict[str, Any] | None = None
    signed: dict[str, Any] | None = None
    foundation: dict[str, Any]


class LocationCapabilitiesResponse(BaseResponse):
    location_id: str
    drivers: list[EnabledDriverResponse]


class InstallAccepted(BaseResponse):
    installation_id: str
    deployment_id: str
    rollout_id: str | None = None


class UpgradeAccepted(BaseResponse):
    installation_id: str
    rollout_id: str
    target_version: str


class DeleteVersionAccepted(BaseResponse):
    installation_id: str
    version: str
    status: str


class UninstallAccepted(BaseResponse):
    installation_id: str
    status: str


class RetryAccepted(BaseResponse):
    installation_id: str
    deployment_ids: list[str]


class RolloutActionAccepted(BaseResponse):
    """An abort or rollback retry handed to the deploy worker."""

    installation_id: str
    rollout_id: str
    action: str


class PlanResponse(BaseResponse):
    """A ``followLocationSet`` plan; ``status`` is read at ``now`` (expired is derived)."""

    installation_id: str
    plan_id: str
    status: str
    reason: str | None = None
    add: list[PlacementMemberResponse]
    remove: list[str]
    cost: dict[str, Any]
    residency: dict[str, Any]
    created_at: str
    expires_at: str

    @classmethod
    def of(cls, plan: Any, now: Any) -> PlanResponse:
        from ..state.clock import format_instant  # noqa: PLC0415

        return cls(
            installation_id=plan.installation_id,
            plan_id=plan.plan_id,
            status=plan.status_at(now).value,
            reason=plan.reason,
            add=[PlacementMemberResponse.from_member(a) for a in plan.add],
            remove=list(plan.remove),
            cost=dict(plan.cost),
            residency=dict(plan.residency),
            created_at=format_instant(plan.created_at),
            expires_at=format_instant(plan.expires_at),
        )


class PlanActionAccepted(BaseResponse):
    installation_id: str
    plan_id: str
    status: str
    policy_version: int | None = None
    rollout_id: str | None = None


class PlacementChangeAccepted(BaseResponse):
    """A confirmed placement change: the diff and the Rollout that adds members."""

    installation_id: str
    policy_version: int
    rollout_id: str | None = None
    added_deployment_ids: list[str]
    removed_deployment_ids: list[str]


class DeploymentChangeAccepted(BaseResponse):
    """An added or removed Deployment handed to the deploy worker."""

    installation_id: str
    deployment_id: str
    policy_version: int
    rollout_id: str | None = None


class CleanupActionAccepted(BaseResponse):
    """A break-glass abandon (applied) or a reconciliation handed to the worker."""

    installation_id: str
    deployment_id: str
    status: str


class FailoverApplied(BaseResponse):
    """A confirmed manual failover: the new active location and policy version."""

    installation_id: str
    policy_version: int
    active_location_id: str


def _serving(profile_id: str) -> dict[str, Any] | None:
    from ..hub_package import PROFILES  # noqa: PLC0415 - avoid a cycle at import

    profile = PROFILES.get(profile_id)
    return profile.serving() if profile else None


class PreflightResponse(BaseResponse):
    """A Hub preflight. ``status`` is read at ``now`` (``expired`` is derived).

    ``result`` is the redacted vetting outcome: the selected files with their hashes, the
    license, gating, fit and every refusal with its rule and, where there is something to do,
    a ``help`` block with links (a gated repository's terms).
    """

    preflight_id: str
    operation: str
    status: str
    installation_id: str | None = None
    source_key: str
    repo: str
    revision: str
    profile: str
    variant: str
    admin_import: bool
    trust: str
    token_used: bool
    created_at: str
    expires_at: str
    finished_at: str | None = None
    error_code: str | None = None
    message: str | None = None
    result: dict[str, Any]
    #: How the profile runs (driver, image key, endpoint or Lambda); see ``HubProfile.serving``.
    serving: dict[str, Any] | None = None

    @classmethod
    def from_preflight(cls, p: Preflight, *, now: datetime) -> PreflightResponse:
        b = p.binding
        return cls(
            preflight_id=p.preflight_id,
            operation=b.operation,
            status=p.status_at(now).value,
            installation_id=b.installation_id,
            source_key=b.source_key,
            repo=b.repo,
            revision=b.revision,
            profile=b.profile,
            variant=b.variant,
            admin_import=b.admin_import,
            trust="unreviewed" if b.admin_import else "catalog",
            token_used=p.token_used,
            created_at=format_instant(p.created_at),
            expires_at=format_instant(p.expires_at),
            finished_at=format_instant(p.finished_at) if p.finished_at else None,
            error_code=p.error_code,
            message=p.message,
            result=dict(p.result),
            serving=_serving(b.profile),
        )


class HubTokenResponse(BaseResponse):
    """The Hub import token's state, never its value."""

    status: str
    reason: str | None = None
    account: str | None = None
    can_read_gated_repos: bool | None = None
    forbidden_permissions: list[str] = []
    updated_at: str | None = None
    checked_at: str | None = None

    @classmethod
    def from_record(cls, r: HubTokenRecord | None) -> HubTokenResponse:
        if r is None:
            return cls(status="not_set")
        facts = r.facts or {}
        return cls(
            status=r.status.value,
            reason=r.reason,
            account=facts.get("account"),
            can_read_gated_repos=facts.get("canReadGatedRepos"),
            forbidden_permissions=list(facts.get("forbiddenPermissions") or []),
            updated_at=format_instant(r.updated_at),
            checked_at=format_instant(r.checked_at) if r.checked_at else None,
        )


# ---------------------------------------------------------------------------
# Hugging Face import catalog
# ---------------------------------------------------------------------------


class HubCatalogInstallation(BaseResponse):
    installation_id: str
    status: str
    version: str
    #: The catalog pins a newer reviewed commit than the one served.
    upgrade_available: bool


class HubCatalogCompanion(BaseResponse):
    repo: str
    revision: str
    #: Where it is staged and what it is: ``controlnet``.
    mount: str
    license: str
    size_bytes: int
    file_count: int


class HubCatalogEntryResponse(BaseResponse):
    repo: str
    variant: str
    revision: str
    task: str
    profile: str
    instance_type: str | None = None
    #: Every instance the weights fit, the fitted one first; an install may name another.
    instance_choices: list[str] = []
    license: str
    license_info: LicenseInfoResponse | None = None
    trust: str
    reviewed_at: str
    trust_evidence: dict[str, Any] | None = None
    size_bytes: int
    file_count: int
    #: Repositories installed with this model (a ControlNet beside its base): the model is one
    #: installable, these are what it additionally downloads and runs.
    companions: list[HubCatalogCompanion] = []
    installation: HubCatalogInstallation | None = None
    #: How the profile runs (driver, image key, endpoint or Lambda); see ``HubProfile.serving``.
    serving: dict[str, Any] | None = None
    #: Whether the home region offers ``instance_type`` (``None``: not checked or no instance).
    instance_offered: bool | None = None

    @classmethod
    def from_entry(cls, entry: Any, part: Any | None) -> HubCatalogEntryResponse:
        from ..hub_package import PROFILES, unsplittable_gpu_floor  # noqa: PLC0415 - avoid a cycle

        profile = PROFILES.get(entry.profile)
        # The fit counts every repository the install stages (a ControlNet's weights too).
        weights = sum(f.size for f in entry.all_files if f.file.endswith(".safetensors"))
        floor = (
            unsplittable_gpu_floor(
                [(f.file, f.size) for f in entry.all_files], profile.headroom_min_bytes
            )
            if profile
            else 0
        )
        installation = None
        if part is not None and part.model is not None:
            m = part.model
            installation = HubCatalogInstallation(
                installation_id=m.installation_id,
                status=m.aggregate_status.value,
                version=m.desired_version,
                upgrade_available=m.desired_version != entry.revision,
            )
        return cls(
            repo=entry.repo,
            variant=entry.variant,
            revision=entry.revision,
            task=entry.task,
            profile=entry.profile,
            instance_type=profile.fit_instance(weights) if profile else None,
            instance_choices=profile.instance_choices(weights, floor) if profile else [],
            license=entry.license,
            license_info=license_info_response(entry.license),
            trust=entry.trust,
            reviewed_at=entry.reviewed_at.isoformat(),
            trust_evidence=(
                entry.trust_evidence.model_dump(mode="json") if entry.trust_evidence else None
            ),
            size_bytes=sum(f.size for f in entry.all_files),
            file_count=len(entry.all_files),
            companions=[
                HubCatalogCompanion(
                    repo=c.repo,
                    revision=c.revision,
                    mount=c.mount,
                    license=c.license,
                    size_bytes=sum(f.size for f in c.files),
                    file_count=len(c.files),
                )
                for c in entry.companions
            ],
            installation=installation,
            serving=profile.serving() if profile else None,
        )


class HubCatalogResponse(BaseResponse):
    items: list[HubCatalogEntryResponse]
    admin_import_enabled: bool


class PackageCatalogEntryResponse(BaseResponse):
    """One built-in model package the platform ships: what the install confirmation shows."""

    model_id: str
    #: The newest shipped release; an install names it.
    version: str
    name: str
    description: str
    capability: str
    license: str
    license_info: LicenseInfoResponse | None = None
    #: ``None`` when the package ships no other variant than the default.
    variant: str | None = None
    #: How it runs: ``{kind: lambda|endpoint, driver, imageKey, instanceType?, memoryMb?}``.
    serving: dict[str, Any] | None = None
    #: The instance an endpoint package runs on (``None`` for a Lambda package), and every
    #: one its first driver names.
    instance_type: str | None = None
    instance_choices: list[str] = []
    instance_offered: bool | None = None
    installation: HubCatalogInstallation | None = None


class PackageCatalogResponse(BaseResponse):
    items: list[PackageCatalogEntryResponse]


# PlanResponse is defined after InstallationResponse, which lists pending plans.
InstallationResponse.model_rebuild()


# ---------------------------------------------------------------------------
# Model × location matrix
# ---------------------------------------------------------------------------


class MatrixLocationResponse(BaseResponse):
    location_id: str
    region: str | None = None
    status: str


class MatrixCellResponse(BaseResponse):
    """One live Deployment: runtime (driver and image key), version, health and cost.

    Costs are USD: ``runtimePerHourUsd`` while one instance runs, ``oneInstanceMonthUsd``
    for a month of one instance (the endpoint scales to zero, so a ceiling per instance,
    not a bill) and ``storagePerMonthUsd`` for the bundle and image. ``None``: unpriced.
    """

    location_id: str
    deployment_id: str
    driver: str
    image_key: str
    profile: str
    role: str
    version: str | None = None
    status: str
    status_reason: str | None = None
    region: str | None = None
    instance_type: str | None = None
    runtime_per_hour_usd: float | None = None
    one_instance_month_usd: float | None = None
    storage_per_month_usd: float | None = None


def _display_name(model: Any) -> str:
    """``owner/name`` for a Hub source key (``hf:owner/name#variant``), else the slug."""
    key = str(getattr(model, "source_key", "") or "")
    if key.startswith("hf:"):
        repo, _, variant = key[3:].partition("#")
        return repo if variant in ("", "default") else f"{repo} ({variant})"
    return str(getattr(model, "model_id", None) or model.display_slug)


class MatrixRowResponse(BaseResponse):
    installation_id: str
    display_slug: str
    #: A readable name: the Hub repository for a Hub install, else the package model id.
    display_name: str
    status: str
    cells: list[MatrixCellResponse]


class MatrixResponse(BaseResponse):
    locations: list[MatrixLocationResponse]
    rows: list[MatrixRowResponse]
    #: Per location: the sum of its cells' one-instance month and storage; a location with
    #: any unpriced cell has ``None`` for that part so a partial sum never reads as a total.
    location_totals: dict[str, dict[str, float | None]]

    @classmethod
    def build(cls, locations: list[Any], rows: list[Any]) -> MatrixResponse:
        locs = [
            MatrixLocationResponse(
                location_id=loc.location_id,
                region=getattr(loc, "region", None),
                status=str(getattr(loc.status, "value", loc.status)),
            )
            for loc in locations
        ]
        out_rows = []
        totals: dict[str, dict[str, float | None]] = {}
        for row in rows:
            cells = []
            for c in row.cells:
                d = c.deployment
                cells.append(
                    MatrixCellResponse(
                        location_id=d.location_id,
                        deployment_id=d.deployment_id,
                        driver=d.driver_id,
                        image_key=d.image_key,
                        profile=d.profile,
                        role=d.role.value,
                        version=d.current_version,
                        status=d.status.value,
                        status_reason=getattr(d, "status_reason", None),
                        region=c.region,
                        instance_type=c.instance_type,
                        runtime_per_hour_usd=c.runtime_per_hour_usd,
                        one_instance_month_usd=c.one_instance_month_usd,
                        storage_per_month_usd=c.storage_per_month_usd,
                    )
                )
                t = totals.setdefault(
                    d.location_id, {"oneInstanceMonthUsd": 0.0, "storagePerMonthUsd": 0.0}
                )
                for key, value in (
                    ("oneInstanceMonthUsd", c.one_instance_month_usd),
                    ("storagePerMonthUsd", c.storage_per_month_usd),
                ):
                    # A Deployment with no instance (a Lambda function) has no instance-month
                    # to add; leaving it out keeps the location's instance total priced.
                    if key == "oneInstanceMonthUsd" and c.instance_type is None and value is None:
                        continue
                    prev = t[key]
                    t[key] = None if prev is None or value is None else round(prev + value, 4)
            out_rows.append(
                MatrixRowResponse(
                    installation_id=row.model.installation_id,
                    display_slug=row.model.display_slug,
                    display_name=_display_name(row.model),
                    status=row.model.aggregate_status.value,
                    cells=cells,
                )
            )
        return cls(locations=locs, rows=out_rows, location_totals=totals)
