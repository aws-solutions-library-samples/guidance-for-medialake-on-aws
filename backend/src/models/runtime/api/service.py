"""The ``modelctl-api`` use cases: previews, the confirming mutations and the reads.

Routes parse and authorize; everything else is here, taking its collaborators as one
:class:`Runtime` so a test (or two concurrent threads) can run a use case without the
resolver. It covers the install transaction and source uniqueness, placement validation,
previews, the single-home Rollout, and audit.

* **Previews** are evaluated by :func:`~..state.preview.evaluate_preview` against the
  stored ``home`` location, the package manifest (:mod:`..packages`) and the trusted
  registry: each member is first *admitted* (the registry acceptance state for this
  deployment, the package declares the driver, the image key and the profile), then the
  placement gate runs (``single`` on ``home``, deadlines), then the driver's own
  ``validate``. A refusal is recorded on a ``refused`` preview, never raised.
* **Install** and **upgrade** are the confirmation: one transaction consumes the
  preview, writes ``REQUEST#`` and creates the Rollout ``running`` with everything it
  executes; then one ``modelctl-build`` execution starts per ArtifactSet (API → state
  machine → worker). The Deployments stay ``waiting_for_artifacts`` until
  the build's finalizer hands them to ``deploy_model``.
* **Delete-version**, **uninstall** and **retry** apply an idempotent state change, record
  ``REQUEST#`` and hand off.

Every first-time mutation emits one ``PLATFORM`` audit event with the user as actor and
``location_id`` (``home``), ``driver_id``, ``driver_version``, ``installation_id`` and
``deployment_id``. An exact replay returns the stored result, emits nothing and re-sends
the hand-off: the worker's commands are idempotent, and a build execution is named by a
run ID derived from the ``Idempotency-Key``, so a replay restarts nothing that is running
(a lost hand-off is recovered by the client's retry as well as by the reconcile schedule).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.exceptions import ValidationError

from ..audit import AuditSink
from ..driver_registry import DriverRegistry, require_install
from ..drivers.base import ImageKey
from ..drivers.base import Location as DriverLocation
from ..errors import (
    DriverError,
    ErrorCode,
    PlacementError,
    PlanStaleError,
    PreflightError,
    PreviewError,
    RuntimeModelError,
    StateError,
)
from ..hub_catalog import entry_digest, import_entry
from ..hub_package import generate_hub_package, manifest_digest
from ..infra.runtime_table import (
    FailoverRequest,
    InstallRequest,
    InstallResult,
    ModelPartition,
    PolicyChangeRequest,
    RuntimeTable,
    UpgradeRequest,
)
from ..manifest import ResolvedDriverRef, ValidatedModelPackage, load_model_package
from ..packages import PackageCatalog, load_for_source
from ..state.clock import format_instant, parse_duration
from ..state.descriptor import build_model_descriptor, hub_source
from ..state.entities import (
    HOME_LOCATION_ID,
    ArtifactBundle,
    ArtifactSet,
    Deployment,
    EvaluationSnapshot,
    ImageBuild,
    Location,
    MemberEvaluation,
    Model,
    PlacementPreview,
    Plan,
    Rollout,
    Version,
    rollout_deadline_at,
)
from ..state.enums import (
    ArtifactSetStatus,
    DeploymentStatus,
    HubTokenStatus,
    ImageBuildStatus,
    LocationStatus,
    ModelStatus,
    PlanStatus,
    PreflightStatus,
    PreviewOperation,
    PreviewStatus,
    RolloutOperation,
    RolloutStatus,
    SourceKind,
    VersionStatus,
)
from ..state.estimates import (
    BUDGET_SOFT_BREACH,
    HOURS_PER_MONTH,
    POOL_TYPE_DROPPED,
    Budget,
    EstimateInputs,
    apply_estimate_rules,
)
from ..state.identity import (
    hf_source_key,
    is_ulid,
    new_id,
    package_source_key,
    parse_source_key,
    provider_model_id,
    ulid_created_at,
)
from ..state.placement import PlacementMember, PlacementPolicy, RolloutPolicy, parse_image_key
from ..state.placement_rules import installable_home_drivers
from ..state.preflight import (
    ADMIN_IMPORT_DIGEST,
    HUB_RULES_VERSION,
    PREFLIGHT_RETENTION,
    PREFLIGHT_TTL,
    HubPackage,
    HubTokenRecord,
    Preflight,
    PreflightBinding,
    check_preflight_use,
)
from ..state.preview import (
    MemberAdmission,
    MemberValidator,
    PreviewRequest,
    check_preview_use,
    evaluate_preview,
    location_record_key,
    missing_preview_error,
    version_record_key,
)
from ..state.rollout_waves import resolve_waves
from ..state.status import open_rollout
from ..workers.build_events import BuildOperation, BuildRequest, build_run_id
from ..workers.deploy_model.events import Action, DeployCommand
from . import deps
from .deps import BuildStarter, DriverFactory, RuntimeSettings, WorkerInvoker
from .errors import WorkerUnavailableError
from .idempotency import Operation, payload_digest, replay
from .requests import (
    AbandonCleanupBody,
    AddDeploymentBody,
    FailoverConfirmBody,
    HubInstallSourceBody,
    HubTokenBody,
    InstallBody,
    PackageSourceBody,
    PlacementChangeBody,
    PreflightCreateBody,
    PreviewCreateBody,
    RemoveDeploymentBody,
    RetryBody,
    UpgradeBody,
)

__all__ = [
    "PACKAGE_PROFILE",
    "Runtime",
    "create_preview",
    "delete_version",
    "abandon_cleanup",
    "add_deployment",
    "reconcile_abandoned",
    "confirm_plan",
    "get_plan",
    "reject_plan",
    "replan_following",
    "placement_change",
    "failover",
    "remove_deployment",
    "rollout_action",
    "get_installation",
    "get_preview",
    "install",
    "list_installations",
    "retry",
    "runtime",
    "uninstall",
    "upgrade",
]

logger = Logger(child=True)

#: The serving profile of every built-in package (``capability_policy.ProfileClass``).
PACKAGE_PROFILE = "package"
#: How long a fresh Deployment may wait for artifacts before reconcile looks again.
ARTIFACT_WAIT = timedelta(minutes=15)
_SUPPORTED_PREVIEWS = (
    PreviewOperation.INSTALL,
    PreviewOperation.UPGRADE,
    PreviewOperation.FAILOVER,
    PreviewOperation.ADD_DEPLOYMENT,
    PreviewOperation.REMOVE_DEPLOYMENT,
    PreviewOperation.PLACEMENT_CHANGE,
)
_RETRYABLE = (DeploymentStatus.FAILED, DeploymentStatus.WAITING_FOR_CAPACITY)


class AuditType:
    """``detail-type`` of each API audit event (source ``media-lake.models``)."""

    PREVIEW_CREATED = "ModelPlacementPreviewCreated"
    FAILOVER_APPLIED = "ModelFailoverApplied"
    DEPLOYMENT_ADDED = "ModelDeploymentAddRequested"
    PLACEMENT_CHANGED = "ModelPlacementChangeRequested"
    PLAN_CREATED = "ModelPlacementPlanCreated"
    PLAN_APPLIED = "ModelPlacementPlanApplied"
    PLAN_REJECTED = "ModelPlacementPlanRejected"
    PLAN_SUPERSEDED = "ModelPlacementPlanSuperseded"
    DEPLOYMENT_REMOVAL_REQUESTED = "ModelDeploymentRemoveRequested"
    ROLLOUT_ABORT_REQUESTED = "ModelRolloutAbortRequested"
    CLEANUP_ABANDONED = "ModelCleanupAbandoned"
    CLEANUP_RECONCILE_REQUESTED = "ModelCleanupReconcileRequested"
    ROLLBACK_RETRIED = "ModelRollbackRetryRequested"
    PREFLIGHT_STARTED = "ModelHubPreflightStarted"
    HUB_TOKEN_SET = "ModelHubTokenSet"  # lambda-security: not-a-secret (an audit event name)
    INSTALL_REQUESTED = "ModelInstallRequested"
    UPGRADE_REQUESTED = "ModelUpgradeRequested"
    DELETE_VERSION_REQUESTED = "ModelVersionDeleteRequested"
    UNINSTALL_REQUESTED = "ModelUninstallRequested"
    RETRY_REQUESTED = "ModelRetryRequested"
    LOCATION_ATTACHED = "ModelLocationAttached"
    LOCATION_UPDATED = "ModelLocationUpdated"
    LOCATION_PROBE_REQUESTED = "ModelLocationProbeRequested"
    LOCATION_DECOMMISSION_REQUESTED = "ModelLocationDecommissionRequested"


@dataclass(frozen=True)
class Runtime:
    """Every collaborator a use case needs."""

    table: RuntimeTable
    registry: DriverRegistry
    packages: PackageCatalog
    drivers: DriverFactory
    invoker: WorkerInvoker
    builds: BuildStarter
    audit: AuditSink
    settings: RuntimeSettings
    clock: Callable[[], datetime]
    #: Hub preflight and token collaborators; absent where no route needs them.
    hub: deps.HubPorts | None = None
    #: Regional instance offering for previews; absent means not checked.
    offering: deps.InstanceOffering | None = None
    #: Price List rates for previews; absent means unpriced.
    pricing: deps.InstancePricing | None = None
    #: ``PLATFORM`` satellites; absent where no config table is wired.
    satellites: deps.SatelliteReader | None = None
    #: The home location worker, invoked asynchronously (probe on demand); absent in tests.
    locations_worker: deps.WorkerInvoker | None = None
    #: Image sizes in home's repository for storage estimates; absent means unknown.
    image_sizes: deps.ImageSizes | None = None
    #: Satellite endpoint quotas, read through the location's agent; absent: unknown.
    location_quotas: deps.LocationQuotas | None = None


def runtime() -> Runtime:
    """The production collaborators, resolved through :mod:`.deps` at request time."""
    return Runtime(
        table=deps.runtime_table(),
        registry=deps.registry(),
        packages=deps.packages(),
        drivers=deps.driver_factory(),
        invoker=deps.invoker(),
        builds=deps.build_starter(),
        audit=deps.audit(),
        settings=deps.settings(),
        clock=deps.clock,
        hub=deps.hub(),
        offering=deps.instance_offering(),
        pricing=deps.instance_pricing(),
        satellites=deps.satellites(),
        locations_worker=deps.locations_worker(),
        image_sizes=deps.image_sizes(),
        location_quotas=deps.location_quotas(),
    )


# ===========================================================================
# Packages, admission and member validation
# ===========================================================================


def _resolve_package(
    rt: Runtime, model_id: str, version: str, variant: str | None
) -> tuple[ValidatedModelPackage, str]:
    package = rt.packages.load(model_id, version)
    chosen = variant or package.package.default_variant
    if chosen not in package.package.spec.variants:
        raise StateError(
            ErrorCode.SOURCE_KEY_INVALID,
            f"{model_id}@{version} declares variants {package.package.spec.variants}, "
            f"not {chosen!r}",
        )
    return package, chosen


def _driver_ref(package: ValidatedModelPackage, driver_id: str) -> ResolvedDriverRef | None:
    return next((d for d in package.drivers if d.ref.driver == driver_id), None)


def _label(package: ValidatedModelPackage) -> str:
    meta = package.package.metadata
    return f"{meta.model_id}@{meta.version}"


def _admission(rt: Runtime, package: ValidatedModelPackage) -> MemberAdmission:
    """Registry acceptance, package driver, image key and profile of one member."""

    def admit(member: PlacementMember) -> None:
        versions = rt.registry.versions(member.driver)
        if not versions:
            raise PlacementError(
                ErrorCode.DRIVER_UNKNOWN, f"no driver {member.driver!r} in the registry"
            )
        ref = _driver_ref(package, member.driver)
        entry = ref.entry if ref is not None else versions[-1]
        try:
            require_install(entry, rt.settings.environment, rt.settings.experimental_drivers)
        except DriverError as exc:
            raise PlacementError(exc.code, exc.message) from exc
        if ref is None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                f"{_label(package)} declares no {member.driver} runtime",
            )
        if parse_image_key(member.image_key) not in ref.image_keys:
            raise PlacementError(
                ErrorCode.IMAGE_CONTRACT_MISMATCH,
                f"{_label(package)} has no {member.image_key} image for {member.driver}",
            )
        if member.profile != PACKAGE_PROFILE:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                f"a built-in package is served by profile {PACKAGE_PROFILE!r}, "
                f"not {member.profile!r}",
            )
        _check_dlc_region(rt, package, member)

    return admit


def _check_dlc_region(rt: Runtime, package: ValidatedModelPackage, member: PlacementMember) -> None:
    """A DLC ``uri`` image must be resolved in the member's region."""
    from ..dlc_digests import dlc_parts, load_dlc_digests  # noqa: PLC0415

    contract, arch = parse_image_key(member.image_key)
    for image in package.package.spec.images:
        if (image.contract, image.architecture) != (contract, arch) or not image.uri:
            continue
        if dlc_parts(image.uri) is None:
            continue
        region = _region_of(rt, member.location_id)
        if region is None:
            raise PlacementError(
                ErrorCode.DLC_DIGEST_UNRESOLVED,
                f"{member.location_id} has no known region to resolve {image.uri} in",
            )
        load_dlc_digests().regional_uri(image.uri, region)


def _home_drivers(rt: Runtime) -> frozenset[str]:
    """Drivers single-home placement accepts in this deployment."""
    return installable_home_drivers(
        rt.registry, rt.settings.environment, rt.settings.experimental_drivers
    )


def _validator(
    rt: Runtime,
    package: ValidatedModelPackage,
    home: Location | None,
    *,
    served: Version | None = None,
    sizes: ArtifactSizes | None = None,
) -> MemberValidator:
    """The driver's own ``validate``: schema, contract, capability policy.

    ``served`` is the Version a member added later will run. Its driver config is the one
    the new Deployment gets, so it is the one validated: a Hub install's chosen instance
    lives there, while the stored package keeps the fitted one.
    """
    location = DriverLocation(
        location_id=HOME_LOCATION_ID,
        region=(home.region if home and home.region else rt.settings.region) or "unknown",
        resource_prefix=rt.settings.resource_prefix,
        environment=rt.settings.environment,
    )

    def validate(member: PlacementMember) -> MemberEvaluation:
        ref = _driver_ref(package, member.driver)
        if ref is None:  # pragma: no cover - admission refused it already
            return MemberEvaluation(
                member=member,
                accepted=False,
                refusal_code=ErrorCode.PLACEMENT_INVALID.value,
                message=f"{_label(package)} declares no {member.driver} runtime",
            )
        contract, arch = parse_image_key(member.image_key)
        config = dict(
            (served.driver_configs if served else {}).get(member.driver) or ref.ref.config
        )
        try:
            driver = rt.drivers(ref.entry)
            driver.validate(
                dict(config),
                location,
                member.profile,  # type: ignore[arg-type] — admission checked it
                ImageKey(contract=contract, architecture=arch),  # type: ignore[arg-type]
            )
        except RuntimeModelError as exc:
            return MemberEvaluation(
                member=member, accepted=False, refusal_code=exc.code.value, message=exc.message
            )
        refusal = _offering_refusal(rt, member, config)
        if refusal is not None:
            return refusal
        refusal, dropped = _pool_headroom_check(rt, member, config)
        if refusal is not None:
            return refusal
        if dropped:
            config = {
                **config,
                "instance_types": [t for t in config["instance_types"] if t not in dropped],
            }
        # Cost: the home SageMaker instance and its on-demand rate. Quota and
        # latency estimates are not evaluated yet.
        return MemberEvaluation(
            member=member,
            accepted=True,
            estimates={
                **_cost_estimates(rt, member, config),
                **_storage_transfer_estimates(rt, member, sizes),
            },
            warnings=[f"{POOL_TYPE_DROPPED}:{t}" for t in dropped],
        )

    return validate


def _source_input(model_id: str, version: str, variant: str) -> dict[str, str]:
    return {
        "type": SourceKind.PACKAGE.value,
        "model_id": model_id,
        "version": version,
        "variant": variant,
    }


# ===========================================================================
# Previews
# ===========================================================================


def _placeable(rt: Runtime) -> dict[str, Location]:
    """Home and every enabled satellite location: what a placement may name."""
    out: dict[str, Location] = {}
    for loc in rt.table.list_locations():
        if loc.location_id == HOME_LOCATION_ID or loc.status == LocationStatus.ENABLED:
            out[loc.location_id] = loc
    return out


def _home(rt: Runtime) -> Location | None:
    return rt.table.get_location(HOME_LOCATION_ID)


def _read(rt: Runtime, installation_id: str) -> ModelPartition:
    if not is_ulid(installation_id):
        raise StateError(ErrorCode.NOT_FOUND, f"no installation {installation_id!r}")
    part = rt.table.read_model(installation_id)
    if part.model is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no installation {installation_id!r}")
    return part


def _live_model(part: ModelPartition) -> Model:
    model = part.model
    assert model is not None  # _read guarantees it
    if model.aggregate_status in (ModelStatus.REMOVING, ModelStatus.REMOVED):
        raise StateError(
            ErrorCode.STATE_CONFLICT,
            f"installation {model.installation_id} is {model.aggregate_status.value}",
        )
    return model


def _package_identity(model: Model) -> tuple[str, str]:
    kind, ident, variant = parse_source_key(model.source_key)
    if kind != SourceKind.PACKAGE:
        raise PlacementError(
            ErrorCode.PLACEMENT_UNSUPPORTED,
            "Hub-import upgrades are not supported through this route",
        )
    return ident, variant


def create_preview(rt: Runtime, body: PreviewCreateBody, *, actor: str) -> PlacementPreview:
    """Evaluate and store one immutable preview; a refusal is recorded on it."""
    now = rt.clock()
    if body.operation not in _SUPPORTED_PREVIEWS:
        raise PlacementError(
            ErrorCode.PLACEMENT_UNSUPPORTED,
            f"{body.operation.value} previews are not supported",
        )
    home = _home(rt)
    #: The measured trust evidence the latency estimate reads.
    evidence: dict[str, Any] = {}
    # Every operation reads home and the enabled satellites: an upgrade of a model with a
    # satellite member validates that member there (found in the satellite release gate).
    locations = _placeable(rt)
    if body.operation == PreviewOperation.INSTALL:
        if body.source is None or body.placement is None:
            raise PlacementError(ErrorCode.PLACEMENT_INVALID, "install needs source and placement")
        if body.installation_id is not None or body.target_version is not None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                "install takes source and placement, not installationId or targetVersion",
            )
        src = body.source
        if isinstance(src, HubInstallSourceBody):
            preflight, package = _hub_package(
                rt,
                src.preflight_id,
                idempotency_key="",
                instance_type=src.instance_type,
                instance_types=src.instance_types,
            )
            b = preflight.binding
            source_key = b.source_key
            evidence = dict(_hub_trust(preflight)[1] or {})
            extra = {
                "source": _hub_source_input(
                    preflight, package, src.instance_type, src.instance_types
                )
            }
        else:
            package, variant = _resolve_package(rt, src.model_id, src.version, src.variant)
            source_key = package_source_key(src.model_id, variant)
            extra = {"source": _source_input(src.model_id, src.version, variant)}
        request = PreviewRequest(
            operation=PreviewOperation.INSTALL,
            source_key=source_key,
            placement=body.placement.to_policy(),
            extra=extra,
        )
        preview = evaluate_preview(
            request,
            now=now,
            locations=locations,
            admit_member=_admission(rt, package),
            validate_member=_validator(rt, package, home, sizes=_package_sizes(package)),
            platform_binding=package.package.spec.platform_binding,
            accepted_home_drivers=_home_drivers(rt),
        )
    elif body.operation == PreviewOperation.PLACEMENT_CHANGE:
        if body.installation_id is None or body.placement is None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID, "placement-change needs installationId and placement"
            )
        part = _read(rt, body.installation_id)
        model = _live_model(part)
        locations = _placeable(rt)
        current = next((v for v in part.versions if v.version == model.desired_version), None)
        evidence = dict(current.trust_evidence) if current else {}
        package = _installed_package(rt, model)
        preview = evaluate_preview(
            PreviewRequest(
                operation=PreviewOperation.PLACEMENT_CHANGE,
                installation_id=model.installation_id,
                placement=body.placement.to_policy(),
            ),
            now=now,
            locations=locations,
            model=model,
            version=current,
            deployments=part.deployments,
            rollouts=part.rollouts,
            admit_member=_add_admission(rt, package, part, model),
            validate_member=_validator(
                rt,
                package,
                home,
                served=current,
                sizes=_built_sizes(rt, part, model.desired_version, package),
            ),
            platform_binding=package.package.spec.platform_binding,
            accepted_home_drivers=_home_drivers(rt),
        )
    elif body.operation in (PreviewOperation.ADD_DEPLOYMENT, PreviewOperation.REMOVE_DEPLOYMENT):
        add = body.operation == PreviewOperation.ADD_DEPLOYMENT
        if body.installation_id is None or (body.member is None if add else not body.deployment_id):
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                "add-deployment needs installationId and member"
                if add
                else "remove-deployment needs installationId and deploymentId",
            )
        part = _read(rt, body.installation_id)
        model = _live_model(part)
        locations = _placeable(rt)
        current = next((v for v in part.versions if v.version == model.desired_version), None)
        evidence = dict(current.trust_evidence) if current else {}
        package = _installed_package(rt, model)
        member = PlacementMember.model_validate(body.member.model_dump()) if body.member else None
        preview = evaluate_preview(
            PreviewRequest(
                operation=body.operation,
                installation_id=model.installation_id,
                member=member,
                deployment_id=body.deployment_id,
            ),
            now=now,
            locations=locations,
            model=model,
            version=current,
            deployments=part.deployments,
            rollouts=part.rollouts,
            admit_member=_add_admission(rt, package, part, model) if add else None,
            validate_member=(
                _validator(
                    rt,
                    package,
                    home,
                    served=current,
                    sizes=_built_sizes(rt, part, model.desired_version, package),
                )
                if add
                else None
            ),
            platform_binding=package.package.spec.platform_binding,
            accepted_home_drivers=_home_drivers(rt),
        )
        if add and preview.member_results:
            # Only the new member is validated again; the existing ones already run.
            preview = preview.model_copy(
                update={
                    "member_results": [
                        r
                        for r in preview.member_results
                        if r.member.member_key == member.member_key
                    ]
                    or preview.member_results
                }
            )
    elif body.operation == PreviewOperation.FAILOVER:
        if body.installation_id is None or body.promote_location_id is None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID, "failover needs installationId and promoteLocationId"
            )
        part = _read(rt, body.installation_id)
        model = _live_model(part)
        package = None
        locations = _placeable(rt)
        current = next((v for v in part.versions if v.version == model.desired_version), None)
        evidence = dict(current.trust_evidence) if current else {}
        preview = evaluate_preview(
            PreviewRequest(
                operation=PreviewOperation.FAILOVER,
                installation_id=model.installation_id,
                promote_location_id=body.promote_location_id,
            ),
            now=now,
            locations=locations,
            model=model,
            version=current,
            deployments=part.deployments,
            rollouts=part.rollouts,
            accepted_home_drivers=_home_drivers(rt),
        )
    else:
        if body.installation_id is None or body.target_version is None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID, "upgrade needs installationId and targetVersion"
            )
        if body.source is not None or body.placement is not None:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                "upgrade keeps the Model's source and placement; send targetVersion only",
            )
        part = _read(rt, body.installation_id)
        model = _live_model(part)
        if body.target_version == model.desired_version:
            raise PlacementError(
                ErrorCode.PLACEMENT_INVALID,
                f"installation {model.installation_id} is already at {model.desired_version}",
            )
        if parse_source_key(model.source_key)[0] == SourceKind.HF:
            package, source_input = _hub_upgrade_package(
                rt, model, body.preflight_id, body.target_version, idempotency_key=""
            )
        else:
            model_id, variant = _package_identity(model)
            package, _ = _resolve_package(rt, model_id, body.target_version, variant)
            source_input = _source_input(model_id, body.target_version, variant)
        current = next((v for v in part.versions if v.version == model.desired_version), None)
        evidence = dict(current.trust_evidence) if current else {}
        request = PreviewRequest(
            operation=PreviewOperation.UPGRADE,
            installation_id=model.installation_id,
            target_version=body.target_version,
            extra={"source": source_input},
        )
        preview = evaluate_preview(
            request,
            now=now,
            locations=locations,
            model=model,
            version=current,
            deployments=part.deployments,
            rollouts=part.rollouts,
            admit_member=_admission(rt, package),
            validate_member=_validator(rt, package, home, sizes=_package_sizes(package)),
            platform_binding=package.package.spec.platform_binding,
            accepted_home_drivers=_home_drivers(rt),
        )
    preview = apply_estimate_rules(preview, preview.placement, _estimate_inputs(rt, evidence))
    rt.table.put_preview(preview)
    member = preview.resolved_members[0] if preview.resolved_members else None
    _emit(
        rt,
        AuditType.PREVIEW_CREATED,
        actor=actor,
        installation_id=preview.installation_id,
        resource_id=preview.preview_id,
        driver_id=member.driver if member else None,
        driver_version=_driver_version(rt, package, member),
        extra={
            "preview_id": preview.preview_id,
            "operation": preview.operation.value,
            "source_key": preview.source_key,
            "status": preview.status.value,
            "refusal_code": preview.refusal_code,
        },
    )
    return preview


def get_preview(rt: Runtime, preview_id: str) -> PlacementPreview:
    """The stored preview, or ``PREVIEW_EXPIRED`` / ``PREVIEW_NOT_FOUND``."""
    preview = rt.table.get_preview(preview_id) if is_ulid(preview_id) else None
    if preview is None:
        raise missing_preview_error(preview_id, rt.clock())
    return preview


def _driver_version(
    rt: Runtime, package: ValidatedModelPackage | None, member: PlacementMember | None
) -> str | None:
    if member is None:
        return None
    ref = _driver_ref(package, member.driver) if package is not None else None
    if ref is not None:
        return ref.entry.version
    versions = rt.registry.versions(member.driver)
    return versions[-1].version if versions else None


# ===========================================================================
# Install
# ===========================================================================


def _image_source_hash(package: ValidatedModelPackage, image_key: str) -> str:
    """A digest of the package's image declaration for ``image_key``.

    The build records the real source hash in its receipt; until it runs, the
    queued build is identified by what the package declares for that key.
    """
    contract, arch = parse_image_key(image_key)
    image = next(
        i for i in package.package.spec.images if (i.contract, i.architecture) == (contract, arch)
    )
    material = json.dumps(image.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _artifact_set(
    iid: str,
    version: str,
    profile: str,
    image_keys: list[str],
    package: ValidatedModelPackage,
    *,
    reuse_from: str | None = None,
) -> ArtifactSet:
    return ArtifactSet(
        installation_id=iid,
        reuse_from=reuse_from,
        version=version,
        profile=profile,
        # The bundle is built and its digest recorded by the build.
        bundle=ArtifactBundle(bundle_digest="", bundle_prefix=f"models/{iid}/{version}/{profile}/"),
        images={
            k: ImageBuild(
                source_hash=_image_source_hash(package, k), status=ImageBuildStatus.QUEUED
            )
            for k in sorted(image_keys)
        },
        status=ArtifactSetStatus.QUEUED,
    )


def _version(iid: str, package: ValidatedModelPackage, *, actor: str, now: datetime) -> Version:
    meta = package.package.metadata
    return Version(
        installation_id=iid,
        version=meta.version,
        source_commit=meta.source.revision,
        license=meta.license,
        driver_configs={d.ref.driver: dict(d.ref.config) for d in package.drivers},
        installed_by=actor,
        installed_at=now,
        updated_at=now,
    )


def _new_rollout(
    policy: PlacementPolicy,
    iid: str,
    operation: RolloutOperation,
    *,
    preview_id: str | None,
    to_version: str,
    from_version: str | None,
    now: datetime,
    plan_id: str | None = None,
) -> Rollout:
    """A Rollout over the policy's waves, the first one ``running``."""
    draft = Rollout(
        installation_id=iid,
        rollout_id=new_id(at=now),
        operation=operation,
        preview_id=preview_id,
        plan_id=plan_id,
        from_version=from_version,
        to_version=to_version,
        waves=resolve_waves(policy, now=now),
        plan_deadline=policy.rollout.plan_deadline,
        started_at=now,
        abort=policy.rollout.abort,
        on_partial_failure=policy.on_partial_failure,
        status=RolloutStatus.RUNNING,
        deadline_at=now + parse_duration(policy.rollout.plan_deadline),
        installed_at=now,
        updated_at=now,
    )
    # The deadline rule: the earlier of the first wave's deadline and the plan deadline.
    return draft.model_copy(update={"deadline_at": rollout_deadline_at(draft)})


def _check_source(preview: PlacementPreview, source: PackageSourceBody) -> dict[str, Any]:
    bound = preview.inputs.get("source")
    if not isinstance(bound, dict):
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH, f"preview {preview.preview_id} names no source"
        )
    requested = {
        "model_id": source.model_id,
        "version": source.version,
        "variant": source.variant or bound.get("variant"),
    }
    if any(bound.get(k) != v for k, v in requested.items()):
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} is for {bound.get('model_id')}@{bound.get('version')}"
            f"#{bound.get('variant')}",
        )
    return bound


def install(rt: Runtime, body: InstallBody, idempotency_key: str, *, actor: str) -> InstallResult:
    """Confirm an install preview: one transaction, then the async hand-off."""
    digest = payload_digest(Operation.INSTALL, body.model_dump(mode="json", by_alias=True))
    stored = replay(rt.table, idempotency_key, Operation.INSTALL, digest)
    if stored is not None:
        result = _install_result(stored.result, replayed=True)
        _start_builds(rt, result.installation_id, BuildOperation.INSTALL, idempotency_key)
        return result
    now = rt.clock()
    current = EvaluationSnapshot(
        record_versions={
            location_record_key(loc_id): loc.record_version
            for loc_id, loc in _placeable(rt).items()
        }
    )
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.INSTALL,
        installation_id=None,
        idempotency_key=idempotency_key,
        current=current,
        now=now,
    )
    preview = use.preview
    _require_budget_ack(preview, body.acknowledge_budget_breach)
    hub: tuple[Preflight, ValidatedModelPackage] | None = None
    if isinstance(body.source, HubInstallSourceBody):
        _check_hub_source(preview, body.source)
        hub = _hub_package(
            rt,
            body.source.preflight_id,
            idempotency_key=idempotency_key,
            instance_type=body.source.instance_type,
            instance_types=body.source.instance_types,
        )
        package, variant = hub[1], hub[0].binding.variant
    else:
        bound = _check_source(preview, body.source)
        package, variant = _resolve_package(
            rt, bound["model_id"], bound["version"], bound["variant"]
        )
    policy = preview.placement
    if policy is None or not policy.members:  # pragma: no cover - applicable ⇒ members
        raise PlacementError(ErrorCode.PLACEMENT_INVALID, "the preview placed no member")
    refs = {}
    for m in policy.members:
        found = _driver_ref(package, m.driver)
        if found is None:
            raise PreviewError(
                ErrorCode.PREVIEW_STALE, f"{_label(package)} no longer declares {m.driver}"
            )
        refs[m.driver] = found
    meta = package.package.metadata
    source_key = hub[0].binding.source_key if hub else package_source_key(meta.model_id, variant)
    source_repo = hub[0].binding.repo if hub else meta.model_id
    iid = new_id(at=now)
    rollout = _new_rollout(
        policy,
        iid,
        RolloutOperation.INSTALL,
        preview_id=preview.preview_id,
        to_version=meta.version,
        from_version=None,
        now=now,
    )
    model = Model(
        installation_id=iid,
        source_key=source_key,
        provider_model_id=provider_model_id(source_key),
        canonical_model_id=source_repo,
        source_repo=source_repo,
        variant=variant,
        display_slug=meta.model_id,
        desired_version=meta.version,
        placement=policy,
        aggregate_status=ModelStatus.INSTALLING,
        version_token=new_id(at=now),
        installed_by=actor,
        installed_at=now,
        updated_at=now,
    )
    # The Model part the Models Service and catalog sync read from the table.
    model = model.model_copy(
        update={
            "descriptor": build_model_descriptor(
                model,
                package.package,
                locations=sorted({m.location_id for m in policy.members}),
                **_descriptor_hub(hub),
            )
        }
    )
    # One Deployment per member, in member order.
    deployments = [
        Deployment(
            installation_id=iid,
            deployment_id=new_id(at=now),
            location_id=m.location_id,
            profile=m.profile,
            driver_id=m.driver,
            driver_version=refs[m.driver].entry.version,
            image_key=m.image_key,
            driver_config=dict(refs[m.driver].ref.config),
            desired_version=meta.version,
            role=m.role,
            priority=m.priority,
            weight=m.weight,
            wave=rollout.waves[0].name,
            status=DeploymentStatus.WAITING_FOR_ARTIFACTS,
            status_reason="waiting for the ArtifactSet build",
            deadline_at=now + ARTIFACT_WAIT,
            created_by_rollout_id=rollout.rollout_id,
            installed_by=actor,
            installed_at=now,
            updated_at=now,
        )
        for m in policy.members
    ]
    deployment = deployments[0]
    # One ArtifactSet per profile, with every image key its members need (one bundle).
    keys_by_profile: dict[str, set[str]] = {}
    for m in policy.members:
        keys_by_profile.setdefault(m.profile, set()).add(m.image_key)
    version = _version(iid, package, actor=actor, now=now)
    hub_package: HubPackage | None = None
    if hub is not None:
        preflight = hub[0]
        trust, evidence = _hub_trust(preflight)
        version = version.model_copy(update={"trust": trust, "trust_evidence": evidence})
        hub_package = _hub_package_item(preflight, package, source_key, actor=actor, now=now)
        # The installation that last installed this commit: its ArtifactSet is reused when it
        # still holds, so a reinstall does not stage the same weights again.
        earlier = rt.table.get_hub_package(source_key, meta.version)
        reuse_from = earlier.installation_id if earlier is not None else None
        hub_package = hub_package.model_copy(update={"installation_id": iid})
    else:
        reuse_from = None
    result = rt.table.install(
        InstallRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            model=model,
            version=version,
            artifact_sets=[
                _artifact_set(
                    iid, meta.version, profile, sorted(keys), package, reuse_from=reuse_from
                )
                for profile, keys in sorted(keys_by_profile.items())
            ],
            deployments=deployments,
            rollout=rollout,
            now=now,
            preview_id=preview.preview_id,
            preview_snapshot=preview.snapshot,
            preflight_id=hub[0].preflight_id if hub else None,
            hub_package=hub_package,
        )
    )
    hub_audit: dict[str, Any] = {}
    if hub is not None:
        b = hub[0].binding
        # An admin import is audited with the flag state that allowed it.
        hub_audit = {
            "preflight_id": hub[0].preflight_id,
            "repo": b.repo,
            "commit": b.revision,
            "profile": b.profile,
            "trust": version.trust,
            "admin_import": b.admin_import,
            "admin_import_enabled": bool(rt.hub and rt.hub.admin_import),
            "token_used": hub[0].token_used,
        }
    if not result.replayed:
        _emit(
            rt,
            AuditType.INSTALL_REQUESTED,
            actor=actor,
            installation_id=result.installation_id,
            resource_id=result.installation_id,
            deployment_id=deployment.deployment_id,
            driver_id=deployment.driver_id,
            driver_version=deployment.driver_version,
            extra={
                "deployment_ids": [d.deployment_id for d in deployments],
                "locations": sorted({d.location_id for d in deployments}),
                "source_key": source_key,
                "version": meta.version,
                "preview_id": preview.preview_id,
                "rollout_id": result.rollout_id,
                "idempotency_key": idempotency_key,
                **hub_audit,
            },
        )
    _start_builds(rt, result.installation_id, BuildOperation.INSTALL, idempotency_key)
    return result


def _install_result(record: Mapping[str, Any], *, replayed: bool) -> InstallResult:
    return InstallResult(
        installation_id=record["installation_id"],
        deployment_ids=tuple(record.get("deployment_ids", [])),
        rollout_id=record.get("rollout_id"),
        replayed=replayed,
    )


# ===========================================================================
# Add and remove a Deployment
# ===========================================================================


def _installed_package(rt: Runtime, model: Model) -> ValidatedModelPackage:
    """The package of the version the Model serves (shipped, or the stored Hub package)."""
    return load_for_source(rt.packages, rt.table, model.source_key, model.desired_version)


def _add_admission(
    rt: Runtime, package: ValidatedModelPackage, part: ModelPartition, model: Model
) -> MemberAdmission:
    """The install admission plus: the new member's image must already be built.

    The ArtifactSet of the served version and the member's profile must hold its image key
    (a satellite location gets a replica of it). A new profile or image key needs a build
    of the served version, which add-deployment does not start.
    """
    base = _admission(rt, package)
    existing = {m.member_key for m in model.placement.members}

    def admit(member: PlacementMember) -> None:
        base(member)
        if member.member_key in existing:
            return
        aset = next(
            (
                a
                for a in part.artifact_sets
                if a.version == model.desired_version and a.profile == member.profile
            ),
            None,
        )
        if aset is None or member.image_key not in aset.images:
            raise PlacementError(
                ErrorCode.PLACEMENT_UNSUPPORTED,
                f"{model.desired_version} has no {member.image_key} image for profile "
                f"{member.profile}; add-deployment reuses the images the model already built",
            )

    return admit


def _policy_change_roles(
    policy: PlacementPolicy, part: ModelPartition
) -> dict[str, tuple[str, int]]:
    by_key = {m.member_key: m for m in policy.members}
    return {
        d.deployment_id: (by_key[key].role.value, by_key[key].priority)
        for d in part.deployments
        if d.is_live and (key := (d.location_id, d.profile, d.driver_id)) in by_key
    }


def add_deployment(
    rt: Runtime, installation_id: str, body: AddDeploymentBody, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Confirm an add-deployment preview: the member, its Deployment and a one-wave Rollout."""
    payload = {"installationId": installation_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.ADD_DEPLOYMENT, payload)
    stored = replay(rt.table, idempotency_key, Operation.ADD_DEPLOYMENT, digest)
    if stored is not None:
        _hand_off(
            rt, _deploy_command(Action.INSTALL, installation_id, stored.result, idempotency_key)
        )
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = _live_model(part)
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.ADD_DEPLOYMENT,
        installation_id=installation_id,
        idempotency_key=idempotency_key,
        current=_snapshot_now(model, part, _home(rt), locations=_placeable(rt)),
        now=now,
    )
    preview = use.preview
    _require_budget_ack(preview, body.acknowledge_budget_breach)
    member = PlacementMember.model_validate(body.member.model_dump())
    if (preview.inputs.get("member") or {}) != member.model_dump(mode="json"):
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH, f"preview {preview.preview_id} adds another member"
        )
    frozen = preview.placement
    assert frozen is not None  # an applicable add-deployment preview froze the new policy
    policy = frozen.model_copy(update={"policy_version": model.placement.policy_version + 1})
    rollout = _new_rollout(
        policy.model_copy(
            update={
                "members": [member],
                "rollout": RolloutPolicy(
                    plan_deadline=policy.rollout.plan_deadline, abort=policy.rollout.abort
                ),
            }
        ),
        installation_id,
        RolloutOperation.ADD_DEPLOYMENT,
        preview_id=preview.preview_id,
        to_version=model.desired_version,
        from_version=None,
        now=now,
    )
    deployment = _member_deployment(rt, model, part, member, rollout, actor=actor, now=now)
    result = {
        "installation_id": installation_id,
        "deployment_id": deployment.deployment_id,
        "policy_version": policy.policy_version,
        "rollout_id": rollout.rollout_id,
    }
    record, replayed = rt.table.apply_policy_change(
        PolicyChangeRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            installation_id=installation_id,
            expected_version_token=model.version_token,
            placement=policy,
            roles={},
            result=result,
            now=now,
            preview_id=preview.preview_id,
            preview_snapshot=preview.snapshot,
            operation=PreviewOperation.ADD_DEPLOYMENT,
            deployments=[deployment],
            rollout=rollout,
            catalog_locations=_catalog_locations(model, policy),
        )
    )
    if not replayed:
        _emit(
            rt,
            AuditType.DEPLOYMENT_ADDED,
            actor=actor,
            installation_id=installation_id,
            resource_id=deployment.deployment_id,
            deployment_id=deployment.deployment_id,
            driver_id=deployment.driver_id,
            driver_version=deployment.driver_version,
            extra={
                "preview_id": preview.preview_id,
                "location_id": member.location_id,
                "policy_version": policy.policy_version,
                "rollout_id": rollout.rollout_id,
                "idempotency_key": idempotency_key,
            },
        )
    _hand_off(rt, _deploy_command(Action.INSTALL, installation_id, record.result, idempotency_key))
    return dict(record.result), replayed


def remove_deployment(
    rt: Runtime,
    installation_id: str,
    deployment_id: str,
    body: RemoveDeploymentBody,
    idempotency_key: str,
    *,
    actor: str,
) -> tuple[dict[str, Any], bool]:
    """Confirm a remove-deployment preview: the member leaves, then the worker drains it."""
    payload = {
        "installationId": installation_id,
        "deploymentId": deployment_id,
        **body.model_dump(mode="json", by_alias=True),
    }
    digest = payload_digest(Operation.REMOVE_DEPLOYMENT, payload)
    stored = replay(rt.table, idempotency_key, Operation.REMOVE_DEPLOYMENT, digest)
    if stored is not None:
        _hand_off(
            rt, _deploy_command(Action.REMOVE, installation_id, stored.result, idempotency_key)
        )
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = _live_model(part)
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.REMOVE_DEPLOYMENT,
        installation_id=installation_id,
        idempotency_key=idempotency_key,
        current=_snapshot_now(model, part, _home(rt), locations=_placeable(rt)),
        now=now,
    )
    preview = use.preview
    if preview.inputs.get("deployment_id") != deployment_id:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} removes {preview.inputs.get('deployment_id')}",
        )
    frozen = preview.placement
    assert frozen is not None  # an applicable remove-deployment preview froze what is left
    policy = frozen.model_copy(update={"policy_version": model.placement.policy_version + 1})
    target = next(d for d in part.deployments if d.deployment_id == deployment_id)
    result = {
        "installation_id": installation_id,
        "deployment_id": deployment_id,
        "policy_version": policy.policy_version,
    }
    record, replayed = rt.table.apply_policy_change(
        PolicyChangeRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            installation_id=installation_id,
            expected_version_token=model.version_token,
            placement=policy,
            roles=_policy_change_roles(policy, part),
            result=result,
            now=now,
            preview_id=preview.preview_id,
            preview_snapshot=preview.snapshot,
            operation=PreviewOperation.REMOVE_DEPLOYMENT,
            catalog_locations=_catalog_locations(model, policy),
        )
    )
    if not replayed:
        _emit(
            rt,
            AuditType.DEPLOYMENT_REMOVAL_REQUESTED,
            actor=actor,
            installation_id=installation_id,
            resource_id=deployment_id,
            deployment_id=deployment_id,
            driver_id=target.driver_id,
            driver_version=target.driver_version,
            extra={
                "preview_id": preview.preview_id,
                "location_id": target.location_id,
                "policy_version": policy.policy_version,
                "warnings": list(preview.warnings),
                "idempotency_key": idempotency_key,
            },
        )
    _hand_off(rt, _deploy_command(Action.REMOVE, installation_id, record.result, idempotency_key))
    return dict(record.result), replayed


def _catalog_locations(model: Model, policy: PlacementPolicy) -> list[str] | None:
    """The catalog's ``locations`` after a member change; None when there is no catalog."""
    if not model.descriptor or not isinstance(model.descriptor.get("catalog"), dict):
        return None
    return sorted({m.location_id for m in policy.members})


def _member_deployment(
    rt: Runtime,
    model: Model,
    part: ModelPartition,
    member: PlacementMember,
    rollout: Rollout,
    *,
    actor: str,
    now: datetime,
) -> Deployment:
    """A queued Deployment of the served version for ``member`` under ``rollout``."""
    package = _installed_package(rt, model)
    ref = _driver_ref(package, member.driver)
    if ref is None:
        raise PreviewError(
            ErrorCode.PREVIEW_STALE, f"{_label(package)} no longer declares {member.driver}"
        )
    version = next((v for v in part.versions if v.version == model.desired_version), None)
    config = dict((version.driver_configs if version else {}).get(member.driver) or ref.ref.config)
    wave = next((w.name for w in rollout.waves if member.location_id in w.members), None)
    return Deployment(
        installation_id=model.installation_id,
        deployment_id=new_id(at=now),
        location_id=member.location_id,
        profile=member.profile,
        driver_id=member.driver,
        driver_version=ref.entry.version,
        image_key=member.image_key,
        driver_config=config,
        desired_version=model.desired_version,
        role=member.role,
        priority=member.priority,
        weight=member.weight,
        wave=wave or rollout.waves[0].name,
        status=DeploymentStatus.QUEUED,
        created_by_rollout_id=rollout.rollout_id,
        installed_by=actor,
        installed_at=now,
        updated_at=now,
    )


def _placement_rollout_policy(
    policy: PlacementPolicy, adds: list[PlacementMember]
) -> PlacementPolicy:
    """The policy's waves restricted to the added locations (empty waves dropped)."""
    add_locs = {m.location_id for m in adds}
    left = set(add_locs)
    waves = []
    for w in policy.rollout.waves:
        named = left if w.members == "*" else (set(w.members) & left)
        if named:
            waves.append(
                w.model_copy(update={"members": sorted(named) if w.members != "*" else "*"})
            )
            left -= named
    rollout = (
        policy.rollout.model_copy(update={"waves": waves})
        if waves
        else RolloutPolicy(plan_deadline=policy.rollout.plan_deadline, abort=policy.rollout.abort)
    )
    return policy.model_copy(update={"members": adds, "rollout": rollout})


def placement_change(
    rt: Runtime,
    installation_id: str,
    body: PlacementChangeBody,
    idempotency_key: str,
    *,
    actor: str,
) -> tuple[dict[str, Any], bool]:
    """Confirm a placement-change preview: roles change at once, members by Rollout.

    Kept members take their new role, priority and weight in the transaction. Added members
    get queued Deployments under a ``placement`` Rollout in the policy's waves; the dropped
    members are removed when that Rollout completes, or at once when nothing is added. An
    aborted Rollout skips the removals and restores the old policy.
    """
    payload = {"installationId": installation_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.PLACEMENT_CHANGE, payload)
    stored = replay(rt.table, idempotency_key, Operation.PLACEMENT_CHANGE, digest)
    if stored is not None:
        _hand_off_placement(rt, installation_id, stored.result, idempotency_key)
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = _live_model(part)
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.PLACEMENT_CHANGE,
        installation_id=installation_id,
        idempotency_key=idempotency_key,
        current=_snapshot_now(model, part, _home(rt), locations=_placeable(rt)),
        now=now,
    )
    preview = use.preview
    _require_budget_ack(preview, body.acknowledge_budget_breach)
    if preview.inputs.get("placement") != body.placement.to_policy().model_dump(mode="json"):
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH, f"preview {preview.preview_id} proposes another placement"
        )
    frozen = preview.placement
    assert frozen is not None  # an applicable placement-change preview froze the policy
    return _apply_placement(
        rt,
        model,
        part,
        frozen,
        idempotency_key=idempotency_key,
        digest=digest,
        snapshot=preview.snapshot,
        actor=actor,
        now=now,
        preview_id=preview.preview_id,
    )


def _apply_placement(
    rt: Runtime,
    model: Model,
    part: ModelPartition,
    frozen: PlacementPolicy,
    *,
    idempotency_key: str,
    digest: str,
    snapshot: EvaluationSnapshot,
    actor: str,
    now: datetime,
    preview_id: str | None = None,
    plan_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Apply a frozen placement from a consumed preview or a confirmed plan."""
    installation_id = model.installation_id
    policy = frozen.model_copy(update={"policy_version": model.placement.policy_version + 1})
    live = [d for d in part.deployments if d.is_live]
    live_keys = {(d.location_id, d.profile, d.driver_id) for d in live}
    new_keys = {m.member_key for m in policy.members}
    adds = [m for m in policy.members if m.member_key not in live_keys]
    removes = [d for d in live if (d.location_id, d.profile, d.driver_id) not in new_keys]
    rollout: Rollout | None = None
    deployments: list[Deployment] = []
    if adds:
        rollout = _new_rollout(
            _placement_rollout_policy(policy, adds),
            installation_id,
            RolloutOperation.PLACEMENT,
            preview_id=preview_id,
            plan_id=plan_id,
            to_version=model.desired_version,
            from_version=None,
            now=now,
        ).model_copy(
            update={
                "remove_deployment_ids": [d.deployment_id for d in removes],
                "previous_placement": model.placement,
            }
        )
        deployments = [
            _member_deployment(rt, model, part, m, rollout, actor=actor, now=now) for m in adds
        ]
    result = {
        "installation_id": installation_id,
        "policy_version": policy.policy_version,
        "rollout_id": rollout.rollout_id if rollout else None,
        "added_deployment_ids": [d.deployment_id for d in deployments],
        "removed_deployment_ids": [d.deployment_id for d in removes],
        **({"plan_id": plan_id} if plan_id else {}),
    }
    operation = PreviewOperation.PLACEMENT_CHANGE
    record, replayed = rt.table.apply_policy_change(
        PolicyChangeRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            installation_id=installation_id,
            expected_version_token=model.version_token,
            placement=policy,
            roles=_policy_change_roles(policy, part),
            result=result,
            now=now,
            preview_id=preview_id or "",
            preview_snapshot=snapshot,
            operation=operation,
            deployments=deployments,
            rollout=rollout,
            catalog_locations=_catalog_locations(model, policy),
            plan_id=plan_id,
            request_operation=Operation.CONFIRM_PLAN if plan_id else None,
        )
    )
    if not replayed:
        _emit(
            rt,
            AuditType.PLAN_APPLIED if plan_id else AuditType.PLACEMENT_CHANGED,
            actor=actor,
            installation_id=installation_id,
            resource_id=plan_id or installation_id,
            driver_id=None,
            driver_version=None,
            extra={
                "preview_id": preview_id,
                "plan_id": plan_id,
                "from_policy_version": model.placement.policy_version,
                "policy_version": policy.policy_version,
                "added": [d.location_id for d in deployments],
                "removed": [d.location_id for d in removes],
                "rollout_id": result["rollout_id"],
                "idempotency_key": idempotency_key,
            },
        )
    _hand_off_placement(rt, installation_id, record.result, idempotency_key)
    return dict(record.result), replayed


def _hand_off_placement(
    rt: Runtime, installation_id: str, result: Mapping[str, Any], idempotency_key: str
) -> None:
    """Adds go to the worker as an install; without a Rollout the removes go at once."""
    if result.get("rollout_id"):
        _hand_off(
            rt,
            DeployCommand(
                action=Action.INSTALL,
                installation_id=installation_id,
                idempotency_key=idempotency_key,
            ),
        )
        return
    for did in result.get("removed_deployment_ids") or []:
        _hand_off(
            rt,
            _deploy_command(
                Action.REMOVE, installation_id, {"deployment_id": did}, idempotency_key
            ),
        )


def _deploy_command(
    action: Action, installation_id: str, result: Mapping[str, Any], idempotency_key: str
) -> DeployCommand:
    return DeployCommand(
        action=action,
        installation_id=installation_id,
        deployment_id=str(result["deployment_id"]),
        idempotency_key=idempotency_key,
    )


# ===========================================================================
# Plans and ``followLocationSet``
# ===========================================================================

PLAN_TTL = timedelta(days=7)
#: The location events whose change can move a selector's resolution.
REPLAN_TRIGGERS = frozenset(
    {
        "ModelLocationEnabled",
        "ModelLocationDegraded",
        "ModelLocationUpdated",
        "ModelLocationDecommissionRequested",
        "ModelLocationDecommissioned",
    }
)


def replan_following(rt: Runtime, *, reason: str, actor: str = "models.replan") -> list[str]:
    """Re-resolve every ``followLocationSet`` selector; a changed resolution is a new plan.

    The plan does nothing until confirmed. An earlier pending plan of the same Model is
    ``superseded``. A Model whose re-evaluation is refused (an open Rollout, a constraint) gets
    no plan; the next location change evaluates it again. Returns the new plan IDs.
    """
    now = rt.clock()
    created: list[str] = []
    for part in list_installations(rt):
        model = part.model
        if model is None or model.aggregate_status in (ModelStatus.REMOVING, ModelStatus.REMOVED):
            continue
        policy = model.placement
        if not policy.follow_location_set or policy.selector is None:
            continue
        try:
            plan = _evaluate_plan(rt, model, part, reason=reason, now=now)
        except Exception:  # noqa: BLE001 - one Model's failure must not stop the others
            logger.exception("replan failed", extra={"installation_id": model.installation_id})
            continue
        if plan is None:
            continue
        for old in part.plans:
            superseded = old.status == PlanStatus.PENDING and rt.table.set_plan_status(
                model.installation_id,
                old.plan_id,
                expected=PlanStatus.PENDING,
                to=PlanStatus.SUPERSEDED,
                now=now,
            )
            if superseded:
                _emit_plan(rt, AuditType.PLAN_SUPERSEDED, old, actor=actor)
        rt.table.put_new(plan)
        _emit_plan(rt, AuditType.PLAN_CREATED, plan, actor=actor)
        created.append(plan.plan_id)
    return created


def _evaluate_plan(
    rt: Runtime, model: Model, part: ModelPartition, *, reason: str, now: datetime
) -> Plan | None:
    proposal = model.placement.model_copy(update={"members": [], "resolved_at": None})
    package = _installed_package(rt, model)
    current = next((v for v in part.versions if v.version == model.desired_version), None)
    preview = evaluate_preview(
        PreviewRequest(
            operation=PreviewOperation.PLACEMENT_CHANGE,
            installation_id=model.installation_id,
            placement=proposal,
        ),
        now=now,
        locations=_placeable(rt),
        model=model,
        version=current,
        deployments=part.deployments,
        rollouts=part.rollouts,
        admit_member=_add_admission(rt, package, part, model),
        validate_member=_validator(
            rt,
            package,
            _home(rt),
            served=current,
            sizes=_built_sizes(rt, part, model.desired_version, package),
        ),
        platform_binding=package.package.spec.platform_binding,
        accepted_home_drivers=_home_drivers(rt),
    )
    evidence = dict(current.trust_evidence) if current else {}
    preview = apply_estimate_rules(
        preview, preview.placement, _estimate_inputs(rt, evidence, exclude=model.installation_id)
    )
    if preview.status != PreviewStatus.APPLICABLE or preview.placement is None:
        logger.info(
            "no plan: the re-resolved placement is refused",
            extra={"installation_id": model.installation_id, "code": preview.refusal_code},
        )
        return None
    resolved = preview.placement
    if {m.member_key for m in resolved.members} == {m.member_key for m in model.placement.members}:
        return None
    live = [d for d in part.deployments if d.is_live]
    live_keys = {(d.location_id, d.profile, d.driver_id) for d in live}
    keys = {m.member_key for m in resolved.members}
    return Plan(
        installation_id=model.installation_id,
        plan_id=new_id(at=now),
        add=[m for m in resolved.members if m.member_key not in live_keys],
        remove=[
            d.deployment_id for d in live if (d.location_id, d.profile, d.driver_id) not in keys
        ],
        cost={r.member.location_id: r.estimates for r in preview.member_results},
        residency={
            loc: (
                _placeable(rt)[loc].residency.model_dump(mode="json")
                if loc in _placeable(rt)
                else None
            )
            for loc in sorted({m.location_id for m in resolved.members})
        },
        evaluation_snapshot=preview.snapshot,
        created_at=now,
        expires_at=now + PLAN_TTL,
        placement=resolved,
        reason=reason,
    )


def _emit_plan(rt: Runtime, detail_type: str, plan: Plan, *, actor: str) -> None:
    _emit(
        rt,
        detail_type,
        actor=actor,
        installation_id=plan.installation_id,
        resource_id=plan.plan_id,
        driver_id=None,
        driver_version=None,
        extra={
            "plan_id": plan.plan_id,
            "add": [m.location_id for m in plan.add],
            "remove": list(plan.remove),
            "reason": plan.reason,
            "expires_at": format_instant(plan.expires_at),
        },
    )


def get_plan(rt: Runtime, installation_id: str, plan_id: str) -> Plan:
    plan = rt.table.get_plan(installation_id, plan_id) if is_ulid(plan_id) else None
    if plan is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no plan {plan_id}")
    return plan


def _snapshot_matches(plan: Plan, current: EvaluationSnapshot) -> bool:
    bound = plan.evaluation_snapshot
    if (bound.version_token, bound.policy_version) != (
        current.version_token,
        current.policy_version,
    ):
        return False
    return all(current.record_versions.get(k) == v for k, v in bound.record_versions.items())


def confirm_plan(
    rt: Runtime, installation_id: str, plan_id: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Apply a pending plan if nothing it evaluated changed; else ``PLAN_STALE``."""
    payload = {"installationId": installation_id, "planId": plan_id}
    digest = payload_digest(Operation.CONFIRM_PLAN, payload)
    stored = replay(rt.table, idempotency_key, Operation.CONFIRM_PLAN, digest)
    if stored is not None:
        _hand_off_placement(rt, installation_id, stored.result, idempotency_key)
        return dict(stored.result), True
    now = rt.clock()
    plan = get_plan(rt, installation_id, plan_id)
    status = plan.status_at(now)
    if status == PlanStatus.EXPIRED:
        raise StateError(ErrorCode.PLAN_EXPIRED, f"plan {plan_id} expired at {plan.expires_at}")
    if status != PlanStatus.PENDING:
        raise StateError(ErrorCode.STATE_CONFLICT, f"plan {plan_id} is {status.value}")
    part = _read(rt, installation_id)
    model = _live_model(part)
    rollout_open = open_rollout(part.rollouts)
    if rollout_open is not None:
        raise StateError(
            ErrorCode.ROLLOUT_IN_PROGRESS,
            f"Rollout {rollout_open.rollout_id} is {rollout_open.status.value}",
        )
    current = _snapshot_now(model, part, _home(rt), locations=_placeable(rt))
    try:
        if not _snapshot_matches(plan, current) or plan.placement is None:
            raise PlanStaleError(
                ErrorCode.PLAN_STALE, f"plan {plan_id}: a record it evaluated changed"
            )
        return _apply_placement(
            rt,
            model,
            part,
            plan.placement,
            idempotency_key=idempotency_key,
            digest=digest,
            snapshot=plan.evaluation_snapshot,
            actor=actor,
            now=now,
            plan_id=plan_id,
        )
    except PlanStaleError:
        if rt.table.set_plan_status(
            installation_id, plan_id, expected=PlanStatus.PENDING, to=PlanStatus.SUPERSEDED, now=now
        ):
            _emit_plan(rt, AuditType.PLAN_SUPERSEDED, plan, actor=actor)
        # A fresh evaluation replaces it.
        replan_following(rt, reason=f"plan {plan_id} was stale", actor=actor)
        raise


def reject_plan(
    rt: Runtime, installation_id: str, plan_id: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    payload = {"installationId": installation_id, "planId": plan_id}
    digest = payload_digest(Operation.REJECT_PLAN, payload)
    stored = replay(rt.table, idempotency_key, Operation.REJECT_PLAN, digest)
    if stored is not None:
        return dict(stored.result), True
    now = rt.clock()
    plan = get_plan(rt, installation_id, plan_id)
    status = plan.status_at(now)
    if status == PlanStatus.EXPIRED:
        raise StateError(ErrorCode.PLAN_EXPIRED, f"plan {plan_id} expired at {plan.expires_at}")
    if status != PlanStatus.PENDING or not rt.table.set_plan_status(
        installation_id, plan_id, expected=PlanStatus.PENDING, to=PlanStatus.REJECTED, now=now
    ):
        raise StateError(ErrorCode.STATE_CONFLICT, f"plan {plan_id} is {status.value}")
    result = _record(
        rt,
        idempotency_key,
        Operation.REJECT_PLAN,
        digest,
        {"installation_id": installation_id, "plan_id": plan_id, "status": "rejected"},
        now,
    )
    _emit_plan(rt, AuditType.PLAN_REJECTED, plan, actor=actor)
    return result, False


# ===========================================================================
# cleanup_abandoned break-glass and manual reconciliation
# ===========================================================================


def abandon_cleanup(
    rt: Runtime,
    installation_id: str,
    deployment_id: str,
    body: AbandonCleanupBody,
    idempotency_key: str,
    *,
    actor: str,
) -> tuple[dict[str, Any], bool]:
    """``cleanup_pending`` → ``cleanup_abandoned``: stop retrying, keep every guard.

    The Deployment keeps ``DEPLOYKEY`` (a re-add of the same member is refused), the source
    item, and its location's attachment (decommission stays refused) until a verified agent
    cleanup or :func:`reconcile_abandoned` proves nothing is left.
    """
    payload = {
        "installationId": installation_id,
        "deploymentId": deployment_id,
        **body.model_dump(mode="json", by_alias=True),
    }
    digest = payload_digest(Operation.ABANDON_CLEANUP, payload)
    stored = replay(rt.table, idempotency_key, Operation.ABANDON_CLEANUP, digest)
    if stored is not None:
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    target = next((d for d in part.deployments if d.deployment_id == deployment_id), None)
    if target is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no Deployment {deployment_id}")
    if target.status != DeploymentStatus.CLEANUP_PENDING:
        raise StateError(
            ErrorCode.STATE_CONFLICT,
            f"Deployment {deployment_id} is {target.status.value}; only cleanup_pending "
            "can be abandoned",
        )
    rt.table.abandon_cleanup(
        installation_id,
        deployment_id,
        now=now,
        reason=f"{body.reason} (evidence: {body.evidence}; by {actor})",
    )
    result = _record(
        rt,
        idempotency_key,
        Operation.ABANDON_CLEANUP,
        digest,
        {
            "installation_id": installation_id,
            "deployment_id": deployment_id,
            "status": DeploymentStatus.CLEANUP_ABANDONED.value,
        },
        now,
    )
    _emit(
        rt,
        AuditType.CLEANUP_ABANDONED,
        actor=actor,
        installation_id=installation_id,
        resource_id=deployment_id,
        deployment_id=deployment_id,
        driver_id=target.driver_id,
        driver_version=target.driver_version,
        extra={
            "location_id": target.location_id,
            "reason": body.reason,
            "evidence": body.evidence,
            "registry_refs": list(target.registry_refs),
            "idempotency_key": idempotency_key,
        },
    )
    return result, False


def reconcile_abandoned(
    rt: Runtime, installation_id: str, deployment_id: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Hand the manual reconciliation to the worker, which re-runs every existence probe."""
    payload = {"installationId": installation_id, "deploymentId": deployment_id}
    digest = payload_digest(Operation.RECONCILE_ABANDONED, payload)
    command = DeployCommand(
        action=Action.RECONCILE_ABANDONED,
        installation_id=installation_id,
        deployment_id=deployment_id,
        idempotency_key=idempotency_key,
        actor=actor,
    )
    stored = replay(rt.table, idempotency_key, Operation.RECONCILE_ABANDONED, digest)
    if stored is not None:
        _hand_off(rt, command)
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    target = next((d for d in part.deployments if d.deployment_id == deployment_id), None)
    if target is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no Deployment {deployment_id}")
    if target.status != DeploymentStatus.CLEANUP_ABANDONED:
        raise StateError(
            ErrorCode.STATE_CONFLICT,
            f"Deployment {deployment_id} is {target.status.value}; only cleanup_abandoned "
            "is reconciled by hand",
        )
    result = _record(
        rt,
        idempotency_key,
        Operation.RECONCILE_ABANDONED,
        digest,
        {
            "installation_id": installation_id,
            "deployment_id": deployment_id,
            "status": "reconciling",
        },
        now,
    )
    _emit(
        rt,
        AuditType.CLEANUP_RECONCILE_REQUESTED,
        actor=actor,
        installation_id=installation_id,
        resource_id=deployment_id,
        deployment_id=deployment_id,
        driver_id=target.driver_id,
        driver_version=target.driver_version,
        extra={"location_id": target.location_id, "idempotency_key": idempotency_key},
    )
    _hand_off(rt, command)
    return result, False


# ===========================================================================
# Rollout abort and rollback retry
# ===========================================================================


def rollout_action(
    rt: Runtime,
    installation_id: str,
    rollout_id: str,
    action: str,
    idempotency_key: str,
    *,
    actor: str,
) -> tuple[dict[str, Any], bool]:
    """``abort`` a ``running``/``baking`` Rollout, or ``retry`` a ``rollback_failed`` one.

    The state is checked here so the caller gets ``409`` at once; the deploy worker then
    applies the abort and rollback rules (it re-checks under the Model's lock).
    """
    operation = Operation.ABORT_ROLLOUT if action == "abort" else Operation.RETRY_ROLLBACK
    worker_action = Action.ABORT_ROLLOUT if action == "abort" else Action.RETRY_ROLLBACK
    payload = {"installationId": installation_id, "rolloutId": rollout_id}
    digest = payload_digest(operation, payload)
    command = DeployCommand(
        action=worker_action,
        installation_id=installation_id,
        rollout_id=rollout_id,
        idempotency_key=idempotency_key,
        actor=actor,
    )
    stored = replay(rt.table, idempotency_key, operation, digest)
    if stored is not None:
        _hand_off(rt, command)  # the worker ignores a Rollout already past this step
        return dict(stored.result), True
    part = _read(rt, installation_id)
    _live_model(part)
    rollout = next((r for r in part.rollouts if r.rollout_id == rollout_id), None)
    if rollout is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no Rollout {rollout_id}")
    allowed = (
        (RolloutStatus.RUNNING, RolloutStatus.BAKING)
        if action == "abort"
        else (RolloutStatus.ROLLBACK_FAILED,)
    )
    if rollout.status not in allowed:
        raise StateError(
            ErrorCode.STATE_CONFLICT,
            f"Rollout {rollout_id} is {rollout.status.value}; {action} needs "
            + " or ".join(s.value for s in allowed),
        )
    now = rt.clock()
    result = _record(
        rt,
        idempotency_key,
        operation,
        digest,
        {"installation_id": installation_id, "rollout_id": rollout_id, "action": action},
        now,
    )
    _emit(
        rt,
        AuditType.ROLLOUT_ABORT_REQUESTED if action == "abort" else AuditType.ROLLBACK_RETRIED,
        actor=actor,
        installation_id=installation_id,
        resource_id=rollout_id,
        driver_id=None,
        driver_version=None,
        extra={
            "rollout_id": rollout_id,
            "from_status": rollout.status.value,
            "operation": rollout.operation.value,
            "idempotency_key": idempotency_key,
        },
    )
    _hand_off(rt, command)
    return result, False


# ===========================================================================
# Manual failover
# ===========================================================================


def failover(
    rt: Runtime,
    installation_id: str,
    body: FailoverConfirmBody,
    idempotency_key: str,
    *,
    actor: str,
) -> tuple[dict[str, Any], bool]:
    """Confirm a failover preview: swap the active member in one transaction.

    No Deployment resource changes: the Model's placement (``policyVersion`` + 1) and each
    Deployment's role and priority are rewritten, and the next routing decision uses them.
    """
    payload = {"installationId": installation_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.FAILOVER, payload)
    stored = replay(rt.table, idempotency_key, Operation.FAILOVER, digest)
    if stored is not None:
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = _live_model(part)
    rollout_open = open_rollout(part.rollouts)
    if rollout_open is not None:
        raise StateError(
            ErrorCode.ROLLOUT_IN_PROGRESS,
            f"Rollout {rollout_open.rollout_id} is {rollout_open.status.value}",
        )
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.FAILOVER,
        installation_id=installation_id,
        idempotency_key=idempotency_key,
        current=_snapshot_now(model, part, _home(rt), locations=_placeable(rt)),
        now=now,
    )
    preview = use.preview
    if preview.inputs.get("promote_location_id") != body.promote_location_id:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} promotes {preview.inputs.get('promote_location_id')}",
        )
    policy = preview.placement
    assert policy is not None  # an applicable failover preview froze the swapped policy
    by_key = {m.member_key: m for m in policy.members}
    roles = {
        d.deployment_id: (by_key[key].role.value, by_key[key].priority)
        for d in part.deployments
        if d.is_live and (key := (d.location_id, d.profile, d.driver_id)) in by_key
    }
    result = {
        "installation_id": installation_id,
        "policy_version": policy.policy_version,
        "active_location_id": body.promote_location_id,
    }
    record, replayed = rt.table.apply_failover(
        FailoverRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            installation_id=installation_id,
            expected_version_token=model.version_token,
            placement=policy,
            roles=roles,
            result=result,
            now=now,
            preview_id=preview.preview_id,
            preview_snapshot=preview.snapshot,
        )
    )
    if not replayed:
        _emit(
            rt,
            AuditType.FAILOVER_APPLIED,
            actor=actor,
            installation_id=installation_id,
            resource_id=installation_id,
            driver_id=None,
            driver_version=None,
            extra={
                "preview_id": preview.preview_id,
                "from_policy_version": model.placement.policy_version,
                "policy_version": policy.policy_version,
                "active_location_id": body.promote_location_id,
                "idempotency_key": idempotency_key,
            },
        )
    return dict(record.result), replayed


# ===========================================================================
# Upgrade
# ===========================================================================


def _snapshot_now(
    model: Model,
    part: ModelPartition,
    home: Location | None,
    *,
    locations: Mapping[str, Location] | None = None,
) -> EvaluationSnapshot:
    versions = {version_record_key(v.version): v.record_version for v in part.versions}
    if home is not None:
        versions[location_record_key(HOME_LOCATION_ID)] = home.record_version
    for loc_id, loc in (locations or {}).items():
        versions[location_record_key(loc_id)] = loc.record_version
    return EvaluationSnapshot(
        version_token=model.version_token,
        policy_version=model.placement.policy_version,
        record_versions=versions,
    )


def upgrade(
    rt: Runtime, installation_id: str, body: UpgradeBody, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Confirm an upgrade preview: Version, ArtifactSets and Rollout in one transaction."""
    payload = {"installationId": installation_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.UPGRADE, payload)
    stored = replay(rt.table, idempotency_key, Operation.UPGRADE, digest)
    if stored is not None:
        _start_builds(
            rt,
            installation_id,
            BuildOperation.UPGRADE,
            idempotency_key,
            version=str(stored.result.get("target_version") or body.target_version),
        )
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = _live_model(part)
    hub = parse_source_key(model.source_key)[0] == SourceKind.HF
    if hub and body.preflight_id is None:
        # A Hub upgrade runs the vetting again for the new commit.
        raise PreflightError(
            ErrorCode.PREFLIGHT_REQUIRED,
            f"{model.source_key} is a Hub installation: run an upgrade preflight first",
        )
    rollout_open = open_rollout(part.rollouts)
    if rollout_open is not None:
        raise StateError(
            ErrorCode.ROLLOUT_IN_PROGRESS,
            f"Rollout {rollout_open.rollout_id} is {rollout_open.status.value}",
        )
    use = check_preview_use(
        rt.table.get_preview(body.preview_id) if is_ulid(body.preview_id) else None,
        preview_id=body.preview_id,
        operation=PreviewOperation.UPGRADE,
        installation_id=installation_id,
        idempotency_key=idempotency_key,
        current=_snapshot_now(model, part, _home(rt), locations=_placeable(rt)),
        now=now,
    )
    preview = use.preview
    _require_budget_ack(preview, body.acknowledge_budget_breach)
    if preview.inputs.get("target_version") != body.target_version:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} is for version {preview.inputs.get('target_version')}",
        )
    hub_preflight: Preflight | None = None
    if hub:
        bound = preview.inputs.get("source") or {}
        if bound.get("preflight_id") != body.preflight_id:
            raise PreviewError(
                ErrorCode.PREVIEW_MISMATCH,
                f"preview {preview.preview_id} is not for preflight {body.preflight_id}",
            )
        package, _ = _hub_upgrade_package(
            rt, model, body.preflight_id, body.target_version, idempotency_key=idempotency_key
        )
        hub_preflight = get_preflight(rt, body.preflight_id or "")
    else:
        model_id, variant = _package_identity(model)
        package, _ = _resolve_package(rt, model_id, body.target_version, variant)
    target = package.package.metadata.version
    existing = next((v for v in part.versions if v.version == target), None)
    if existing is not None and existing.status != VersionStatus.AVAILABLE:
        raise StateError(ErrorCode.STATE_CONFLICT, f"version {target} is {existing.status.value}")
    live = [d for d in part.deployments if d.is_live]
    keys_by_profile: dict[str, set[str]] = {}
    for d in live:
        keys_by_profile.setdefault(d.profile, set()).add(d.image_key)
    have = {(a.version, a.profile) for a in part.artifact_sets}
    artifact_sets = [
        _artifact_set(installation_id, target, profile, sorted(keys), package)
        for profile, keys in sorted(keys_by_profile.items())
        if (target, profile) not in have
    ]
    new_version = _version(installation_id, package, actor=actor, now=now)
    if hub_preflight is not None:
        trust, evidence = _hub_trust(hub_preflight)
        new_version = new_version.model_copy(update={"trust": trust, "trust_evidence": evidence})
    rollout = _new_rollout(
        model.placement,
        installation_id,
        RolloutOperation.UPGRADE,
        preview_id=preview.preview_id,
        to_version=target,
        from_version=model.desired_version,
        now=now,
    )
    result = {
        "installation_id": installation_id,
        "rollout_id": rollout.rollout_id,
        "target_version": target,
    }
    record, replayed = rt.table.begin_upgrade(
        UpgradeRequest(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            installation_id=installation_id,
            expected_version_token=preview.snapshot.version_token or model.version_token,
            rollout=rollout,
            result=result,
            now=now,
            preview_id=preview.preview_id,
            preview_snapshot=preview.snapshot,
            version=None if existing else new_version,
            artifact_sets=artifact_sets,
            preflight_id=hub_preflight.preflight_id if hub_preflight else None,
            hub_package=(
                _hub_package_item(hub_preflight, package, model.source_key, actor=actor, now=now)
                if hub_preflight
                else None
            ),
        )
    )
    if not replayed:
        first = live[0] if live else None
        _emit(
            rt,
            AuditType.UPGRADE_REQUESTED,
            actor=actor,
            installation_id=installation_id,
            resource_id=installation_id,
            deployment_id=first.deployment_id if first else None,
            driver_id=first.driver_id if first else None,
            driver_version=first.driver_version if first else None,
            extra={
                "from_version": model.desired_version,
                "to_version": target,
                "preview_id": preview.preview_id,
                "rollout_id": record.result.get("rollout_id"),
                "idempotency_key": idempotency_key,
            },
        )
    _start_builds(
        rt,
        installation_id,
        BuildOperation.UPGRADE,
        idempotency_key,
        version=str(record.result.get("target_version") or target),
    )
    return dict(record.result), replayed


# ===========================================================================
# Build hand-off: install and upgrade → modelctl-build
# ===========================================================================


def build_requests(
    part: ModelPartition, operation: BuildOperation, idempotency_key: str, *, version: str | None
) -> list[BuildRequest]:
    """One ``BuildRequest`` per ArtifactSet (Version × profile) the operation needs.

    Derived from the stored partition, never from the request body, so a fresh call and its
    exact replay start the same executions (same run IDs). An install builds for the
    Deployments still waiting for artifacts; an upgrade for every live Deployment, at the
    target version.
    """
    iid = part.model.installation_id if part.model else ""
    groups: dict[tuple[str, str], list[Deployment]] = {}
    for d in part.deployments:
        if not d.is_live:
            continue
        if operation == BuildOperation.INSTALL:
            if d.status not in (DeploymentStatus.QUEUED, DeploymentStatus.WAITING_FOR_ARTIFACTS):
                continue
            target = d.desired_version
        else:
            target = version or d.desired_version
        groups.setdefault((target, d.profile), []).append(d)
    out = []
    for (target, profile), deployments in sorted(groups.items()):
        out.append(
            BuildRequest(
                installationId=iid,
                version=target,
                profile=profile,
                imageKeys=sorted({d.image_key for d in deployments}),
                runId=build_run_id(operation.value, iid, target, profile, idempotency_key),
                deploymentIds=sorted(d.deployment_id for d in deployments),
                operation=operation,
            )
        )
    return out


def _start_builds(
    rt: Runtime,
    installation_id: str,
    operation: BuildOperation,
    idempotency_key: str,
    *,
    version: str | None = None,
) -> None:
    """Start ``modelctl-build`` for each ArtifactSet; ``503`` when one is not accepted."""
    part = rt.table.read_model(installation_id)
    for request in build_requests(part, operation, idempotency_key, version=version):
        try:
            rt.builds.start(request.as_input())
        except Exception as exc:  # noqa: BLE001 — any failure is the same 503 to the client
            logger.error(
                "modelctl-build hand-off failed",
                extra={"operation": operation.value, "installation_id": installation_id},
            )
            raise WorkerUnavailableError(
                "the change is recorded but the build did not start; "
                "retry with the same Idempotency-Key"
            ) from exc


# ===========================================================================
# Delete-version, uninstall, retry
# ===========================================================================


def _primary(part: ModelPartition) -> Deployment | None:
    live = sorted((d for d in part.deployments if d.is_live), key=lambda d: d.deployment_id)
    if live:
        return live[0]
    return min(part.deployments, key=lambda d: d.deployment_id, default=None)


def _record(
    rt: Runtime, key: str, operation: str, digest: str, result: dict[str, Any], now: datetime
) -> dict[str, Any]:
    stored = rt.table.record_request(rt.table.request_record(key, operation, digest, result, now))
    return dict(stored.result)


def delete_version(
    rt: Runtime, installation_id: str, version: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """``available`` → ``removing`` (``VERSION_IN_USE`` while used), then the worker."""
    payload = {"installationId": installation_id, "version": version}
    digest = payload_digest(Operation.DELETE_VERSION, payload)
    command = DeployCommand(
        action=Action.DELETE_VERSION,
        installation_id=installation_id,
        to_version=version,
        idempotency_key=idempotency_key,
    )
    stored = replay(rt.table, idempotency_key, Operation.DELETE_VERSION, digest)
    if stored is not None:
        _hand_off(rt, command)
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    _live_model(part)
    current = next((v for v in part.versions if v.version == version), None)
    if current is None:
        raise StateError(ErrorCode.NOT_FOUND, f"installation {installation_id} has no {version}")
    if current.status == VersionStatus.REMOVED:
        raise StateError(ErrorCode.STATE_CONFLICT, f"version {version} is already removed")
    if current.status == VersionStatus.AVAILABLE:
        rt.table.begin_delete_version(installation_id, version, now=now)
    result = _record(
        rt,
        idempotency_key,
        Operation.DELETE_VERSION,
        digest,
        {
            "installation_id": installation_id,
            "version": version,
            "status": VersionStatus.REMOVING.value,
        },
        now,
    )
    d = _primary(part)
    _emit(
        rt,
        AuditType.DELETE_VERSION_REQUESTED,
        actor=actor,
        installation_id=installation_id,
        resource_id=installation_id,
        deployment_id=d.deployment_id if d else None,
        driver_id=d.driver_id if d else None,
        driver_version=d.driver_version if d else None,
        extra={"version": version, "idempotency_key": idempotency_key},
    )
    _hand_off(rt, command)
    return result, False


def uninstall(
    rt: Runtime, installation_id: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """The Model ``removing`` under its version token, then the worker's removal."""
    digest = payload_digest(Operation.UNINSTALL, {"installationId": installation_id})
    command = DeployCommand(
        action=Action.UNINSTALL, installation_id=installation_id, idempotency_key=idempotency_key
    )
    stored = replay(rt.table, idempotency_key, Operation.UNINSTALL, digest)
    if stored is not None:
        _hand_off(rt, command)
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    model = part.model
    assert model is not None
    if model.aggregate_status == ModelStatus.REMOVED:
        raise StateError(ErrorCode.STATE_CONFLICT, f"installation {installation_id} is removed")
    if model.aggregate_status != ModelStatus.REMOVING:
        rt.table.begin_uninstall(
            installation_id, expected_version_token=model.version_token, now=now
        )
    result = _record(
        rt,
        idempotency_key,
        Operation.UNINSTALL,
        digest,
        {"installation_id": installation_id, "status": ModelStatus.REMOVING.value},
        now,
    )
    d = _primary(part)
    _emit(
        rt,
        AuditType.UNINSTALL_REQUESTED,
        actor=actor,
        installation_id=installation_id,
        resource_id=installation_id,
        deployment_id=d.deployment_id if d else None,
        driver_id=d.driver_id if d else None,
        driver_version=d.driver_version if d else None,
        extra={
            "source_key": model.source_key,
            "from_status": model.aggregate_status.value,
            "idempotency_key": idempotency_key,
        },
    )
    _hand_off(rt, command)
    return result, False


def retry(
    rt: Runtime, installation_id: str, body: RetryBody, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Re-run ``failed`` / ``waiting_for_capacity`` Deployments.

    Refused with ``ROLLOUT_IN_PROGRESS`` while a Rollout is ``rollback_failed`` (for now
    its only recovery is uninstall) or while an upgrade Rollout is open.
    """
    payload = {"installationId": installation_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.RETRY, payload)
    command = DeployCommand(
        action=Action.RETRY,
        installation_id=installation_id,
        deployment_id=body.deployment_id,
        idempotency_key=idempotency_key,
    )
    stored = replay(rt.table, idempotency_key, Operation.RETRY, digest)
    if stored is not None:
        # Re-send both hand-offs: a build start with the same run ID is a no-op once it
        # exists, and the worker's retry is idempotent, so a lost hand-off recovers here.
        _start_builds(rt, installation_id, BuildOperation.INSTALL, idempotency_key)
        _hand_off(rt, command)
        return dict(stored.result), True
    now = rt.clock()
    part = _read(rt, installation_id)
    _live_model(part)
    rollout = open_rollout(part.rollouts)
    if rollout is not None and (
        rollout.status == RolloutStatus.ROLLBACK_FAILED
        or rollout.operation != RolloutOperation.INSTALL
    ):
        raise StateError(
            ErrorCode.ROLLOUT_IN_PROGRESS,
            f"Rollout {rollout.rollout_id} is {rollout.status.value} ({rollout.operation.value}); "
            "only uninstall is allowed",
        )
    named = [d for d in part.deployments if body.deployment_id in (None, d.deployment_id)]
    if body.deployment_id is not None and not named:
        raise StateError(ErrorCode.NOT_FOUND, f"no Deployment {body.deployment_id}")
    targets = sorted((d for d in named if d.status in _RETRYABLE), key=lambda d: d.deployment_id)
    if not targets:
        raise StateError(
            ErrorCode.STATE_CONFLICT, "no failed or waiting_for_capacity Deployment to retry"
        )
    result = _record(
        rt,
        idempotency_key,
        Operation.RETRY,
        digest,
        {
            "installation_id": installation_id,
            "deployment_ids": [d.deployment_id for d in targets],
        },
        now,
    )
    rebuild = _reset_failed_builds(rt, part, targets, now=now)
    for d in targets:
        _emit(
            rt,
            AuditType.RETRY_REQUESTED,
            actor=actor,
            installation_id=installation_id,
            resource_id=d.deployment_id,
            deployment_id=d.deployment_id,
            driver_id=d.driver_id,
            driver_version=d.driver_version,
            extra={
                "from_status": d.status.value,
                "error_code": d.error_code,
                "idempotency_key": idempotency_key,
            },
        )
    if rebuild:
        # The build's finalizer hands these Deployments to deploy_model once the
        # ArtifactSet is ready again; the worker retries the rest.
        _start_builds(rt, installation_id, BuildOperation.INSTALL, idempotency_key)
    if len(rebuild) < len(targets):
        _hand_off(rt, command)
    return result, False


def _reset_failed_builds(
    rt: Runtime, part: ModelPartition, targets: list[Deployment], *, now: datetime
) -> set[str]:
    """Re-queue the failed ArtifactSet of each target whose build failed.

    A Deployment that failed because its artifacts failed cannot be fixed by the worker:
    the build has to run again. Its ArtifactSet goes ``failed`` → ``queued`` (with every
    failed image build re-queued) and the Deployment ``failed`` → ``waiting_for_artifacts``,
    so the next ``modelctl-build`` run stages it from scratch. Returns the Deployment IDs
    reset this way.
    """
    sets = {(a.version, a.profile): a for a in part.artifact_sets}
    reset: set[str] = set()
    requeued: set[tuple[str, str]] = set()
    for d in targets:
        if d.status != DeploymentStatus.FAILED:
            continue
        aset = sets.get((d.desired_version, d.profile))
        if aset is None or aset.status != ArtifactSetStatus.FAILED:
            continue
        key = (aset.version, aset.profile)
        if key not in requeued:
            rt.table.set_artifact_set_status(
                part.model.installation_id if part.model else d.installation_id,
                aset.version,
                aset.profile,
                expected=(ArtifactSetStatus.FAILED,),
                to=ArtifactSetStatus.QUEUED,
                now=now,
                deadline_at=now + ARTIFACT_WAIT,
                status_reason="retry: the build runs again",
                image_statuses={
                    k: ImageBuildStatus.QUEUED
                    for k, image in aset.images.items()
                    if image.status == ImageBuildStatus.FAILED
                },
            )
            requeued.add(key)
        rt.table.transition_deployment(
            d.installation_id,
            d.deployment_id,
            expected=(DeploymentStatus.FAILED,),
            to=DeploymentStatus.WAITING_FOR_ARTIFACTS,
            now=now,
            deadline_at=now + ARTIFACT_WAIT,
            status_reason="retry: waiting for the ArtifactSet build",
        )
        reset.add(d.deployment_id)
    return reset


# ===========================================================================
# Reads
# ===========================================================================


def list_installations(rt: Runtime, *, include_removed: bool = False) -> list[ModelPartition]:
    out = []
    for iid in rt.table.all_installation_ids():
        part = rt.table.read_model(iid)
        if part.model is None:
            continue
        if part.model.aggregate_status == ModelStatus.REMOVED and not include_removed:
            continue
        out.append(part)
    return out


def get_installation(rt: Runtime, installation_id: str) -> ModelPartition:
    return _read(rt, installation_id)


# ===========================================================================
# Audit and hand-off
# ===========================================================================


def _emit(
    rt: Runtime,
    detail_type: str,
    *,
    actor: str,
    installation_id: str | None,
    resource_id: str | None,
    driver_id: str | None,
    driver_version: str | None,
    deployment_id: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """One ``PLATFORM`` audit event; a publishing failure never fails the request."""
    detail: dict[str, Any] = {
        "actor_id": actor,
        "actor_type": "user",
        "performed_by": actor,
        "location_id": HOME_LOCATION_ID,
        "installation_id": installation_id,
        "deployment_id": deployment_id,
        "resource_id": resource_id,
        "driver_id": driver_id,
        "driver_version": driver_version,
        **(extra or {}),
    }
    try:
        rt.audit.emit(detail_type, detail)
    except Exception:  # noqa: BLE001 — bookkeeping; the change already committed
        logger.exception("runtime model audit event failed", extra={"detail_type": detail_type})


def _hand_off(rt: Runtime, command: DeployCommand) -> None:
    """Send ``command`` to ``deploy_model`` asynchronously; ``503`` when it is not accepted."""
    payload = command.model_dump(mode="json", by_alias=True, exclude_none=True)
    try:
        rt.invoker.invoke(payload)
    except Exception as exc:  # noqa: BLE001 — any failure is the same 503 to the client
        logger.error(
            "deploy_model hand-off failed",
            extra={"action": payload.get("action"), "installation_id": command.installation_id},
        )
        raise WorkerUnavailableError(
            "the change is recorded but the deploy worker did not accept it; "
            "retry with the same Idempotency-Key"
        ) from exc


# ===========================================================================
# Hub preflights and the Hub import token
# ===========================================================================

_HUB_TOKEN = re.compile(r"^hf_[A-Za-z0-9]{30,64}$")


def _hub_ports(rt: Runtime) -> deps.HubPorts:
    if rt.hub is None:  # pragma: no cover - runtime() always sets it
        raise StateError(ErrorCode.HUB_TOKEN_UNAVAILABLE, "Hub import is not configured here")
    return rt.hub


def _hub_binding(
    rt: Runtime,
    *,
    operation: str,
    installation_id: str | None,
    repo: str,
    variant: str,
    revision: str | None,
    profile: str | None,
) -> PreflightBinding:
    """The binding a Hub install or upgrade computes from its inputs and today's catalog.

    A reviewed catalog entry fixes the commit and profile; an admin import names them, and is
    allowed only when ``models.huggingface.admin_import`` is on.
    """
    entry = import_entry(repo, variant)
    if entry is not None:
        if revision is not None and revision != entry.revision:
            raise PreflightError(
                ErrorCode.PREFLIGHT_MISMATCH,
                f"{repo}#{variant} is reviewed at {entry.revision}, not {revision}",
            )
        if profile is not None and profile != entry.profile:
            raise PreflightError(
                ErrorCode.PREFLIGHT_MISMATCH, f"{repo}#{variant} is reviewed for {entry.profile}"
            )
        return PreflightBinding(
            operation=operation,
            installation_id=installation_id,
            source_key=hf_source_key(repo, variant),
            repo=repo,
            revision=entry.revision,
            profile=entry.profile,
            variant=variant,
            catalog_digest=entry_digest(entry),
            rules_version=HUB_RULES_VERSION,
        )
    if not _hub_ports(rt).admin_import:
        raise PreflightError(
            ErrorCode.HUB_IMPORT_NOT_ALLOWED,
            f"{repo}#{variant} is not in the reviewed catalog, and admin import is off",
        )
    if revision is None or profile is None:
        raise ValidationError("an admin import names its revision and profile")
    return PreflightBinding(
        operation=operation,
        installation_id=installation_id,
        source_key=hf_source_key(repo, variant),
        repo=repo,
        revision=revision,
        profile=profile,
        variant=variant,
        catalog_digest=ADMIN_IMPORT_DIGEST,
        rules_version=HUB_RULES_VERSION,
        admin_import=True,
    )


#: Profiles whose vetting picks one of several weight files, so it needs the entry's file list
#: (``hub_vetting.Profile.one_of``).
ALTERNATIVE_WEIGHT_PROFILES = frozenset({"seedvr-async"})


def _companion_decisions(c: Any) -> dict[str, Any]:
    """One companion repository and its reviewed decisions, for ``hub_preflight.py``."""
    out: dict[str, Any] = {
        "repo": c.repo,
        "revision": c.revision,
        "mount": c.mount,
        "spdx": c.license,
    }
    if c.license_override is not None:
        out["license_override"] = c.license_override.model_dump(mode="json")
    if c.scan_review is not None:
        out["scan_review"] = c.scan_review.model_dump(mode="json")
    return out


def create_preflight(rt: Runtime, body: PreflightCreateBody, *, actor: str) -> Preflight:
    """Start ``modelctl-preflight`` in ``VET_ONLY`` mode for one Hub source."""
    src = body.source
    if (body.operation == "upgrade") != (body.installation_id is not None):
        raise ValidationError("an upgrade preflight names installationId; an install does not")
    if body.installation_id is not None:
        model = _live_model(_read(rt, body.installation_id))
        if model.source_key != hf_source_key(src.repo, src.variant):
            raise PreflightError(
                ErrorCode.PREFLIGHT_MISMATCH,
                f"installation {body.installation_id} is {model.source_key}",
            )
    binding = _hub_binding(
        rt,
        operation=body.operation,
        installation_id=body.installation_id,
        repo=src.repo,
        variant=src.variant,
        revision=src.revision,
        profile=src.profile,
    )
    token = rt.table.get_hub_token()
    with_token = token is not None and token.status == HubTokenStatus.VALID
    now = rt.clock()
    pid = new_id(at=now)
    preflight = Preflight(
        preflight_id=pid,
        binding=binding,
        status=PreflightStatus.RUNNING,
        run_id=f"pf-{pid}",
        token_used=with_token,
        started_by=actor,
        created_at=now,
        expires_at=now + PREFLIGHT_TTL,
        ttl=int((now + PREFLIGHT_TTL + PREFLIGHT_RETENTION).timestamp()),
    )
    rt.table.put_preflight(preflight)
    entry = None if binding.admin_import else import_entry(src.repo, src.variant)
    # The entry's reviewed decisions, in one argument (``hub_preflight.py`` reads both).
    decisions: dict[str, Any] = {}
    if entry is not None and entry.license_override is not None:
        decisions.update({"spdx": entry.license, **entry.license_override.model_dump(mode="json")})
    if entry is not None and entry.scan_review is not None:
        decisions["scan_review"] = entry.scan_review.model_dump(mode="json")
    if entry is not None and entry.profile in ALTERNATIVE_WEIGHT_PROFILES:
        # Which of the profile's alternative weight files this entry installs.
        decisions["files"] = [f.file for f in entry.files]
    if entry is not None and entry.companions:
        decisions["companions"] = [_companion_decisions(c) for c in entry.companions]
    override = json.dumps(decisions) if decisions else ""
    try:
        _hub_ports(rt).preflights.start(
            {
                "mode": "vet-only",
                "preflightId": pid,
                "runId": preflight.run_id,
                "repo": binding.repo,
                "revision": binding.revision,
                "profile": binding.profile,
                "licenseOverride": override,
                "withToken": with_token,
            }
        )
    except Exception as exc:
        rt.table.finish_preflight(
            pid,
            run_id=preflight.run_id,
            status=PreflightStatus.FAILED,
            result={},
            error_code=ErrorCode.BUILD_FAILED.value,
            message="modelctl-preflight did not start",
            now=rt.clock(),
        )
        raise WorkerUnavailableError("the preflight could not start; run it again") from exc
    _emit(
        rt,
        AuditType.PREFLIGHT_STARTED,
        actor=actor,
        installation_id=body.installation_id,
        resource_id=pid,
        driver_id=None,
        driver_version=None,
        extra={
            "preflight_id": pid,
            "repo": binding.repo,
            "commit": binding.revision,
            "profile": binding.profile,
            "variant": binding.variant,
            "admin_import": binding.admin_import,
            "token_used": with_token,
        },
    )
    return preflight


def get_preflight(rt: Runtime, preflight_id: str) -> Preflight:
    preflight = rt.table.get_preflight(preflight_id) if is_ulid(preflight_id) else None
    if preflight is None:
        if is_ulid(preflight_id) and rt.clock() - ulid_created_at(preflight_id) > PREFLIGHT_TTL:
            raise PreflightError(
                ErrorCode.PREFLIGHT_EXPIRED, f"preflight {preflight_id} has expired"
            )
        raise PreflightError(ErrorCode.PREFLIGHT_NOT_FOUND, f"no preflight {preflight_id}")
    return preflight


def set_hub_token(rt: Runtime, body: HubTokenBody, *, actor: str) -> HubTokenRecord:
    """Write the token, mark it ``pending`` and start ``TOKEN_CHECK``.

    The value is written to the secret and dropped: it is never stored in the table,
    returned, logged or put in the audit event.
    """
    ports = _hub_ports(rt)
    if ports.token is None:
        raise StateError(
            ErrorCode.HUB_TOKEN_UNAVAILABLE, "this deployment has no Hub import secret"
        )
    if not _HUB_TOKEN.fullmatch(body.token):
        raise ValidationError("the value is not a Hugging Face access token (hf_…)")
    ports.token.write(body.token)
    now = rt.clock()
    check_id = new_id(at=now)
    run_id = f"tk-{check_id}"
    record = rt.table.put_hub_token_pending(run_id=run_id, actor=actor, now=now)
    try:
        # Every path modelctl-preflight reads is present; a token check vets nothing.
        ports.preflights.start(
            {
                "mode": "token-check",
                "preflightId": check_id,
                "runId": run_id,
                "repo": "",
                "revision": "",
                "profile": "",
                "licenseOverride": "",
                "withToken": True,
            }
        )
    except Exception as exc:
        rt.table.finish_hub_token(
            run_id=run_id,
            status=HubTokenStatus.INVALID,
            reason="the token check did not start; set the token again",
            facts={},
            now=rt.clock(),
        )
        raise WorkerUnavailableError(
            "the token check could not start; set the token again"
        ) from exc
    _emit(
        rt,
        AuditType.HUB_TOKEN_SET,
        actor=actor,
        installation_id=None,
        resource_id="hub-import-token",
        driver_id=None,
        driver_version=None,
        extra={"check_run_id": run_id},
    )
    return record


def get_hub_token(rt: Runtime) -> HubTokenRecord | None:
    return rt.table.get_hub_token()


def _hub_package(
    rt: Runtime,
    preflight_id: str,
    *,
    idempotency_key: str,
    operation: str = "install",
    installation_id: str | None = None,
    source_key: str | None = None,
    instance_type: str | None = None,
    instance_types: list[str] | None = None,
) -> tuple[Preflight, ValidatedModelPackage]:
    """A usable install preflight and the package generated from it.

    The binding is recomputed from today's catalog and flag, so a catalog change, a rules
    change or admin import being switched off since the preflight refuses the install.
    """
    preflight = get_preflight(rt, preflight_id)
    b = preflight.binding
    if source_key is not None and b.source_key != source_key:
        raise PreflightError(
            ErrorCode.PREFLIGHT_MISMATCH, f"preflight {preflight_id} is for {b.source_key}"
        )
    current = _hub_binding(
        rt,
        operation=operation,
        installation_id=installation_id,
        repo=b.repo,
        variant=b.variant,
        revision=b.revision,
        profile=b.profile,
    )
    check_preflight_use(
        preflight,
        preflight_id=preflight_id,
        current=current,
        idempotency_key=idempotency_key,
        now=rt.clock(),
    )
    manifest = generate_hub_package(
        repo=b.repo,
        revision=b.revision,
        variant=b.variant,
        profile=b.profile,
        vetting=preflight.result,
        instance_type=instance_type,
        instance_types=instance_types,
    )
    return preflight, load_model_package(manifest, rt.registry)


def _hub_source_input(
    preflight: Preflight,
    package: ValidatedModelPackage,
    instance_type: str | None = None,
    instance_types: list[str] | None = None,
) -> dict[str, Any]:
    b = preflight.binding
    extra: dict[str, Any] = {"instance_type": instance_type} if instance_type else {}
    if instance_types:
        extra["instance_types"] = list(instance_types)
    return {
        **extra,
        "type": SourceKind.HF.value,
        "preflight_id": preflight.preflight_id,
        "repo": b.repo,
        "model_id": package.package.metadata.model_id,
        "version": b.revision,
        "variant": b.variant,
    }


def _check_hub_source(preview: PlacementPreview, source: HubInstallSourceBody) -> None:
    bound = preview.inputs.get("source")
    if not isinstance(bound, dict) or bound.get("preflight_id") != source.preflight_id:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} is not for preflight {source.preflight_id}",
        )
    if bound.get("instance_type") != source.instance_type:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} was for instance {bound.get('instance_type')!r}",
        )
    wanted = list(source.instance_types) if source.instance_types else None
    if bound.get("instance_types") != wanted:
        raise PreviewError(
            ErrorCode.PREVIEW_MISMATCH,
            f"preview {preview.preview_id} was for instances {bound.get('instance_types')!r}",
        )


def _hub_trust(preflight: Preflight) -> tuple[str, dict[str, Any]]:
    """``unreviewed`` for an admin import; the catalog entry's trust and evidence otherwise."""
    b = preflight.binding
    if b.admin_import:
        return "unreviewed", {}
    entry = import_entry(b.repo, b.variant)
    if entry is None:  # pragma: no cover - _hub_binding refused this already
        return "unreviewed", {}
    evidence = entry.trust_evidence.model_dump(mode="json") if entry.trust_evidence else {}
    return entry.trust, evidence


def _hub_package_item(
    preflight: Preflight,
    package: ValidatedModelPackage,
    source_key: str,
    *,
    actor: str,
    now: datetime,
) -> HubPackage:
    # The stored package is the fitted one, whatever instance this install chose: it is
    # immutable per commit and the build reads it. A chosen larger instance lives on the
    # Version's driver config and the Deployment instead (instance_types is overridable).
    manifest = package.package.model_dump(mode="json", exclude_none=True)
    from ..hub_package import PROFILES  # noqa: PLC0415

    profile = PROFILES.get(preflight.binding.profile)
    fitted = (preflight.result.get("fit") or {}).get("instanceType") or (
        profile.fit_instance(int(preflight.result.get("weightBytes") or 0)) if profile else None
    )
    if fitted:
        for driver in manifest["spec"]["runtime"]["drivers"]:
            driver["config"]["instance_types"] = [fitted]
    return HubPackage(
        source_key=source_key,
        version=package.package.metadata.version,
        manifest=manifest,
        manifest_digest=manifest_digest(manifest),
        preflight_id=preflight.preflight_id,
        trust=_hub_trust(preflight)[0],
        admin_import=preflight.binding.admin_import,
        gated=bool(preflight.result.get("gated")),
        created_by=actor,
        created_at=now,
    )


def _hub_upgrade_package(
    rt: Runtime,
    model: Model,
    preflight_id: str | None,
    target_version: str,
    *,
    idempotency_key: str,
) -> tuple[ValidatedModelPackage, dict[str, Any]]:
    """The generated package a Hub installation upgrades to."""
    if preflight_id is None:
        raise PreflightError(
            ErrorCode.PREFLIGHT_REQUIRED,
            f"{model.source_key} is a Hub installation: run an upgrade preflight first",
        )
    preflight, package = _hub_package(
        rt,
        preflight_id,
        idempotency_key=idempotency_key,
        operation="upgrade",
        installation_id=model.installation_id,
        source_key=model.source_key,
    )
    if preflight.binding.revision != target_version:
        raise PreflightError(
            ErrorCode.PREFLIGHT_MISMATCH,
            f"preflight {preflight_id} vetted {preflight.binding.revision}, not {target_version}",
        )
    return package, _hub_source_input(preflight, package)


def _descriptor_hub(hub: tuple[Preflight, ValidatedModelPackage] | None) -> dict[str, Any]:
    """The Hub part of the Model descriptor: trust, evidence and the source block."""
    if hub is None:
        return {}
    preflight = hub[0]
    b = preflight.binding
    trust, evidence = _hub_trust(preflight)
    return {
        "trust": trust,
        "trust_evidence": evidence,
        "source": hub_source(
            repo=b.repo,
            revision=b.revision,
            variant=b.variant,
            profile=b.profile,
            admin_import=b.admin_import,
            gated=bool(preflight.result.get("gated")),
        ),
    }


def _offering_refusal(
    rt: Runtime, member: PlacementMember, config: dict[str, Any]
) -> MemberEvaluation | None:
    """Refuse a home SageMaker member whose instance type the region does not offer.

    Checked at preview, before anything builds: SageMaker otherwise refuses the endpoint
    config only after the image build and the weight staging (2026-11-12).
    """
    if rt.offering is None or member.driver != "sagemaker-async":
        return None
    types = [t for t in config.get("instance_types") or [] if isinstance(t, str)]
    if not types:
        return None
    if member.location_id != HOME_LOCATION_ID:
        return _satellite_quota_refusal(rt, member, types)
    offered = rt.offering.offered(types)
    missing = [t for t in types if offered.get(t) is False]
    if not missing:
        return None
    return MemberEvaluation(
        member=member,
        accepted=False,
        refusal_code=ErrorCode.INSTANCE_TYPE_UNAVAILABLE.value,
        message=(
            f"{', '.join(missing)} is not offered for SageMaker endpoints in "
            f"{rt.settings.region or 'this region'}"
        ),
    )


def _pool_headroom_check(
    rt: Runtime, member: PlacementMember, config: dict[str, Any]
) -> tuple[MemberEvaluation | None, list[str]]:
    """A home pooled member: the pool types whose endpoint quota is used up, or a refusal.

    SageMaker fails the whole InstancePools endpoint (ResourceLimitExceeded) when any listed
    type has no headroom, so the driver drops those types at create time; the preview names
    them here and refuses only when none is left. An unreadable quota drops nothing.
    """
    headroom_of = getattr(rt.offering, "headroom", None)
    types = [t for t in config.get("instance_types") or [] if isinstance(t, str)]
    if (
        headroom_of is None
        or member.driver != "sagemaker-async"
        or member.location_id != HOME_LOCATION_ID
        or len(types) < 2
    ):
        return None, []
    headroom = headroom_of(types)
    dropped = [t for t in types if headroom.get(t) == 0]
    if len(dropped) < len(types):
        return None, dropped
    return (
        MemberEvaluation(
            member=member,
            accepted=False,
            refusal_code=ErrorCode.QUOTA_EXCEEDED.value,
            message=(
                "no instance type in the pool has endpoint quota headroom: " + ", ".join(types)
            ),
        ),
        dropped,
    )


def _satellite_quota_refusal(
    rt: Runtime, member: PlacementMember, types: list[str]
) -> MemberEvaluation | None:
    """A satellite SageMaker member: offered in its region, and room in its endpoint quota.

    Read from the location's own account through its agent. An answer that cannot be had is
    unknown and refuses nothing; only a definite "not offered" or "no room" refuses.
    """
    if rt.location_quotas is None:
        return None
    report = rt.location_quotas.check(member.location_id, types)
    if not report:
        return None
    # A type the region does not offer makes SageMaker refuse the whole pool.
    for q in report:
        if q.get("offered") is False:
            return MemberEvaluation(
                member=member,
                accepted=False,
                refusal_code=ErrorCode.INSTANCE_TYPE_UNAVAILABLE.value,
                message=(
                    f"{q.get('instanceType') or types[0]} is not offered for SageMaker "
                    f"endpoints in {member.location_id}"
                ),
            )
    # A pool falls back across its types, so it is refused only when none has room.
    if all(q.get("ok") is False for q in report):
        q = report[0]
        names = ", ".join(types)
        return MemberEvaluation(
            member=member,
            accepted=False,
            refusal_code=ErrorCode.QUOTA_EXCEEDED.value,
            message=(
                f"{member.location_id}: no room in the endpoint-usage quota of {names} "
                f"(first: limit {q.get('limit')}, {q.get('available')} available)"
            ),
        )
    return None


def _cost_estimates(rt: Runtime, member: PlacementMember, config: dict[str, Any]) -> dict[str, Any]:
    """``instance_type``, ``runtime_per_hour_usd`` (when priced) and ``fixed_per_month_usd``.

    An endpoint scales to zero, so nothing is billed while it is idle; the hourly
    rate applies while an instance runs. ``sagemaker-async`` members are priced in their own
    location's region.
    """
    if member.driver != "sagemaker-async":
        return {}
    types = [t for t in config.get("instance_types") or [] if isinstance(t, str)]
    if not types:
        return {}
    region = _region_of(rt, member.location_id)
    out: dict[str, Any] = {"instance_type": types[0], "fixed_per_month_usd": 0.0}
    if region:
        out["region"] = region
    rate = rt.pricing.hourly_rate(types[0], region=region) if rt.pricing is not None else None
    if rate is not None:
        out["runtime_per_hour_usd"] = round(rate, 4)
    return out


@dataclass(frozen=True)
class ArtifactSizes:
    """What a Version's artifacts weigh, for storage estimates (None: unknown).

    ``bundle_bytes`` is the bundle's total; ``image_bytes`` is per image key. A Version
    not built yet has no image sizes.
    """

    bundle_bytes: int | None
    image_bytes: Mapping[str, int | None]


def _package_sizes(package: ValidatedModelPackage) -> ArtifactSizes:
    weights = package.package.spec.weights
    sized = all(w.size is not None for w in weights)
    return ArtifactSizes(
        bundle_bytes=sum(int(w.size or 0) for w in weights) if sized else None,
        image_bytes={},
    )


def _built_sizes(
    rt: Runtime, part: ModelPartition, version: str | None, package: ValidatedModelPackage
) -> ArtifactSizes:
    """The served Version's built ArtifactSets, falling back to the package's weights."""
    sets = [a for a in part.artifact_sets if version is not None and a.version == version]
    if not sets:
        return _package_sizes(package)
    bundle = next((a.bundle for a in sets if a.bundle is not None), None)
    bundle_bytes = sum(f.size for f in bundle.files) if bundle is not None else None
    images: dict[str, int | None] = {}
    for a in sets:
        for key, build in a.images.items():
            uri = build.image_uri
            images[key] = (
                rt.image_sizes.size_bytes(uri) if uri and rt.image_sizes is not None else None
            )
    return ArtifactSizes(bundle_bytes=bundle_bytes, image_bytes=images)


def _gb(n: int | None) -> float | None:
    return None if n is None else round(n / 1_000_000_000, 3)


def _storage_transfer_estimates(
    rt: Runtime, member: PlacementMember, sizes: ArtifactSizes | None
) -> dict[str, Any]:
    """Storage (bundle and image GB-month) and the transfer rate from home, per member.

    Rates come from the Price List for the member's region; an unknown size or rate is left
    out, and :func:`~..state.estimates.apply_estimate_rules` marks the part unpriced.
    """
    region = _region_of(rt, member.location_id)
    home_region = _region_of(rt, HOME_LOCATION_ID)
    out: dict[str, Any] = {}
    pricing = rt.pricing
    storage = getattr(pricing, "storage_rate", None)
    transfer = getattr(pricing, "transfer_rate", None)
    if sizes is not None:
        out["storage_bundle_gb"] = _gb(sizes.bundle_bytes)
        out["storage_image_gb"] = _gb(sizes.image_bytes.get(member.image_key))
    if storage is not None and region:
        out["storage_bundle_per_gb_month_usd"] = storage("bundle", region=region)
        out["storage_image_per_gb_month_usd"] = storage("image", region=region)
    if transfer is not None and region and home_region:
        out["transfer_per_gb_usd"] = transfer(home_region, region)
    return out


def _region_of(rt: Runtime, location_id: str) -> str | None:
    if location_id == HOME_LOCATION_ID:
        home = _home(rt)
        return (home.region if home and home.region else rt.settings.region) or None
    loc = rt.table.get_location(location_id)
    if loc is None:
        return None
    if loc.region:
        return loc.region
    if loc.satellite_ref is not None and rt.satellites is not None:
        sat = rt.satellites.get(loc.satellite_ref.satellite_id) or {}
        return sat.get("region")
    return None


def _estimate_inputs(
    rt: Runtime, evidence: Mapping[str, Any], *, exclude: str | None = None
) -> EstimateInputs:
    """The estimate inputs: regions, the Model's budget and, when one is set, the other spend."""
    home_region = _region_of(rt, HOME_LOCATION_ID) or ""
    regions = {HOME_LOCATION_ID: home_region}
    for loc in rt.table.list_locations():
        if loc.location_id != HOME_LOCATION_ID:
            region = _region_of(rt, loc.location_id)
            if region:
                regions[loc.location_id] = region
    budget = Budget(soft_usd=rt.settings.budget_soft_usd, hard_usd=rt.settings.budget_hard_usd)
    other = _platform_spend(rt, regions, exclude=exclude) if budget.configured else 0.0
    return EstimateInputs(
        trust_evidence=evidence,
        home_region=home_region,
        regions=regions,
        budget=budget,
        other_spend_usd=other,
    )


def _platform_spend(
    rt: Runtime, regions: Mapping[str, str], *, exclude: str | None
) -> float | None:
    """Every other live Deployment's one-instance month at its on-demand rate."""
    total = 0.0
    for part in list_installations(rt):
        if part.model is None or part.model.installation_id == exclude:
            continue
        for d in part.deployments:
            if not d.is_live or d.driver_id != "sagemaker-async":
                continue
            types = [t for t in d.driver_config.get("instance_types") or [] if isinstance(t, str)]
            rate = (
                rt.pricing.hourly_rate(types[0], region=regions.get(d.location_id))
                if types and rt.pricing is not None
                else None
            )
            if rate is None:
                return None
            total += rate * HOURS_PER_MONTH
    return round(total, 2)


@dataclass(frozen=True)
class MatrixCell:
    """One live Deployment of one Model in one location, with its cost basis."""

    deployment: Deployment
    region: str | None
    instance_type: str | None
    runtime_per_hour_usd: float | None
    one_instance_month_usd: float | None
    storage_per_month_usd: float | None


@dataclass(frozen=True)
class MatrixRow:
    model: Model
    cells: list[MatrixCell]


def model_location_matrix(rt: Runtime) -> tuple[list[Location], list[MatrixRow]]:
    """The model × location matrix: every live Deployment and its cost.

    The cost is what the preview estimates: the instance's on-demand rate in the
    Deployment's region (one instance for a month; the endpoint scales to zero, so this is
    the ceiling for one instance, not a bill) plus bundle and image storage at that
    region's rates. A part without a price or a size is ``None``, never a guess.
    """
    locations = rt.table.list_locations()
    regions = {loc.location_id: _region_of(rt, loc.location_id) for loc in locations}
    storage = getattr(rt.pricing, "storage_rate", None)
    rows: list[MatrixRow] = []
    for part in list_installations(rt):
        assert part.model is not None
        cells = []
        for d in part.deployments:
            if not d.is_live:
                continue
            if d.location_id not in regions:
                regions[d.location_id] = _region_of(rt, d.location_id)
            region = regions[d.location_id]
            types = [t for t in d.driver_config.get("instance_types") or [] if isinstance(t, str)]
            itype = types[0] if types else None
            rate = (
                rt.pricing.hourly_rate(itype, region=region)
                if itype and rt.pricing is not None and d.driver_id == "sagemaker-async"
                else None
            )
            cells.append(
                MatrixCell(
                    deployment=d,
                    region=region,
                    instance_type=itype,
                    runtime_per_hour_usd=round(rate, 4) if rate is not None else None,
                    one_instance_month_usd=(
                        round(rate * HOURS_PER_MONTH, 2) if rate is not None else None
                    ),
                    storage_per_month_usd=_matrix_storage(rt, part, d, region, storage),
                )
            )
        rows.append(MatrixRow(model=part.model, cells=cells))
    return locations, rows


def _matrix_storage(
    rt: Runtime,
    part: ModelPartition,
    d: Deployment,
    region: str | None,
    storage: Any,
) -> float | None:
    """Bundle plus image GB-month for the Deployment's Version in its region."""
    version = d.current_version or d.desired_version
    sets = [a for a in part.artifact_sets if a.version == version and a.profile == d.profile]
    if storage is None or not region or not sets:
        return None
    bundle = next((a.bundle for a in sets if a.bundle is not None), None)
    image = next((a.images.get(d.image_key) for a in sets if d.image_key in a.images), None)
    if bundle is None or image is None or not image.image_uri or rt.image_sizes is None:
        return None
    image_bytes = rt.image_sizes.size_bytes(image.image_uri)
    bundle_rate = storage("bundle", region=region)
    image_rate = storage("image", region=region)
    if image_bytes is None or bundle_rate is None or image_rate is None:
        return None
    bundle_bytes = sum(f.size for f in bundle.files)
    gb = 1_000_000_000
    return round(bundle_bytes / gb * bundle_rate + image_bytes / gb * image_rate, 4)


def _require_budget_ack(preview: PlacementPreview, acknowledged: bool) -> None:
    """A soft budget breach is confirmed only with ``acknowledgeBudgetBreach``."""
    if BUDGET_SOFT_BREACH in preview.warnings and not acknowledged:
        raise PreviewError(
            ErrorCode.BUDGET_ACK_REQUIRED,
            f"preview {preview.preview_id} breaches the soft budget: "
            "send acknowledgeBudgetBreach: true to confirm",
        )


# ===========================================================================
# Locations
# ===========================================================================


def create_location(
    rt: Runtime, body: Any, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Attach a runtime-model location to a ``PLATFORM`` satellite.

    Writes the satellite's ``model_runtime`` extension and the ``LOCATION#`` item in one
    transaction (``RuntimeTable.attach_location``). The location starts ``registering``: it
    installs nothing and serves nothing until its foundation exists and probes pass.
    """
    from ..state.entities import LocationDriver, Residency  # noqa: PLC0415
    from ..state.location_attach import AttachRequest, plan_attach  # noqa: PLC0415

    payload = body.model_dump(mode="json", by_alias=True)
    digest = payload_digest(Operation.CREATE_LOCATION, payload)
    stored = replay(rt.table, idempotency_key, Operation.CREATE_LOCATION, digest)
    if stored is not None:
        return dict(stored.result), True
    if rt.satellites is None:
        raise StateError(ErrorCode.LOCATION_NOT_READY, "no config table is wired for satellites")
    satellite = rt.satellites.get(body.satellite_id)
    if satellite is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no PLATFORM satellite {body.satellite_id}")
    now = rt.clock()
    plan = plan_attach(
        AttachRequest(
            location_id=body.location_id,
            satellite_id=body.satellite_id,
            drivers=tuple(
                LocationDriver(id=d.id, version_range=d.version_range) for d in body.drivers
            ),
            residency=Residency(
                jurisdictions=body.residency.jurisdictions, tags=body.residency.tags
            )
            if body.residency
            else None,
            cost_tier=body.cost_tier,
            network_profile=body.network_profile,
        ),
        satellite,
        actor=actor,
        now=now,
    )
    location = rt.table.attach_location(plan, satellite_table=rt.satellites.table_name)
    result = _record(
        rt,
        idempotency_key,
        Operation.CREATE_LOCATION,
        digest,
        {"location_id": location.location_id, "status": location.status.value},
        now,
    )
    _emit(
        rt,
        AuditType.LOCATION_ATTACHED,
        actor=actor,
        installation_id=None,
        resource_id=location.location_id,
        driver_id=None,
        driver_version=None,
        extra={
            "location_id": location.location_id,
            "satellite_id": body.satellite_id,
            "idempotency_key": idempotency_key,
        },
    )
    return result, False


# -- location mutations -----------------------------------------------


def _live_deployments(rt: Runtime, location_id: str) -> int:
    from ..state.enums import ItemKind  # noqa: PLC0415
    from ..state.location_rules import deployments_using  # noqa: PLC0415

    return deployments_using(rt.table.at_location(location_id, ItemKind.DEPLOYMENT))


def _location_or_404(rt: Runtime, location_id: str) -> Any:
    location = rt.table.get_location(location_id)
    if location is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no location {location_id}")
    return location


def update_location(
    rt: Runtime, location_id: str, body: Any, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Enable, disable, or change residency and cost tier, under ``recordVersion``.

    Enabling installs nothing. A satellite location that is enabled goes to
    ``probing`` and the location worker enables it once its probe passes; ``home`` is enabled
    directly. Disabling refuses a location any Deployment uses (``LOCATION_IN_USE``).
    """
    from ..state.entities import Residency  # noqa: PLC0415
    from ..state.enums import LocationKind, LocationStatus  # noqa: PLC0415
    from ..state.location_rules import check_location_status_change  # noqa: PLC0415

    payload = {"locationId": location_id, **body.model_dump(mode="json", by_alias=True)}
    digest = payload_digest(Operation.UPDATE_LOCATION, payload)
    stored = replay(rt.table, idempotency_key, Operation.UPDATE_LOCATION, digest)
    if stored is not None:
        return dict(stored.result), True
    location = _location_or_404(rt, location_id)
    if location.record_version != body.record_version:
        raise StateError(
            ErrorCode.RECORD_VERSION_CONFLICT,
            f"location {location_id} is at recordVersion {location.record_version}",
        )
    update: dict[str, Any] = {}
    if body.status is not None:
        current = location.status
        if body.status == "disabled":
            if current not in (
                LocationStatus.ENABLED,
                LocationStatus.DEGRADED,
                LocationStatus.PROBING,
            ):
                raise StateError(
                    ErrorCode.STATE_CONFLICT, f"a {current.value} location cannot be disabled"
                )
            live = _live_deployments(rt, location_id)
            check_location_status_change(location, LocationStatus.DISABLED, live_deployments=live)
            if live:
                raise StateError(
                    ErrorCode.LOCATION_IN_USE, f"{live} Deployment(s) use location {location_id}"
                )
            update["status"] = LocationStatus.DISABLED
        else:
            if current != LocationStatus.DISABLED:
                raise StateError(
                    ErrorCode.STATE_CONFLICT, f"a {current.value} location cannot be enabled"
                )
            home = location.kind == LocationKind.HOME
            update["status"] = LocationStatus.ENABLED if home else LocationStatus.PROBING
    if body.residency is not None:
        update["residency"] = Residency(
            jurisdictions=body.residency.jurisdictions, tags=body.residency.tags
        )
    if body.cost_tier is not None:
        update["cost_tier"] = body.cost_tier
    now = rt.clock()
    saved = rt.table.put_location(
        location.model_copy(update={**update, "updated_at": now}),
        expected_record_version=location.record_version,
    )
    result = _record(
        rt,
        idempotency_key,
        Operation.UPDATE_LOCATION,
        digest,
        {
            "location_id": location_id,
            "status": saved.status.value,
            "record_version": saved.record_version,
        },
        now,
    )
    _emit(
        rt,
        AuditType.LOCATION_UPDATED,
        actor=actor,
        installation_id=None,
        resource_id=location_id,
        driver_id=None,
        driver_version=None,
        extra={
            "location_id": location_id,
            "changes": sorted(update),
            "idempotency_key": idempotency_key,
        },
    )
    return result, False


def probe_location(
    rt: Runtime, location_id: str, idempotency_key: str, *, actor: str
) -> tuple[dict[str, Any], bool]:
    """Ask the location worker to probe now; the result lands in ``health``."""
    from ..state.enums import LocationKind  # noqa: PLC0415

    digest = payload_digest(Operation.PROBE_LOCATION, {"locationId": location_id})
    stored = replay(rt.table, idempotency_key, Operation.PROBE_LOCATION, digest)
    if stored is not None:
        return dict(stored.result), True
    location = _location_or_404(rt, location_id)
    if location.kind == LocationKind.HOME:
        raise StateError(
            ErrorCode.STATE_CONFLICT, "home is probed by the deployment, not on demand"
        )
    if rt.locations_worker is None:
        raise StateError(ErrorCode.LOCATION_NOT_READY, "the location worker is not wired")
    rt.locations_worker.invoke({"action": "probe", "locationId": location_id})
    now = rt.clock()
    result = _record(
        rt,
        idempotency_key,
        Operation.PROBE_LOCATION,
        digest,
        {"location_id": location_id, "status": location.status.value},
        now,
    )
    _emit(
        rt,
        AuditType.LOCATION_PROBE_REQUESTED,
        actor=actor,
        installation_id=None,
        resource_id=location_id,
        driver_id=None,
        driver_version=None,
        extra={"location_id": location_id, "idempotency_key": idempotency_key},
    )
    return result, False


def decommission_location(
    rt: Runtime, location_id: str, idempotency_key: str, *, actor: str, force: bool = False
) -> tuple[dict[str, Any], bool]:
    """Start a satellite location's decommission.

    Refused for ``home`` (``LOCATION_PROTECTED``) and while any Deployment uses the location
    (``LOCATION_IN_USE``). The location worker then verifies cleanup through the agent, removes
    the bus statement and pins, deletes the foundation and releases the satellite.

    ``force`` first removes every Deployment there: each Model's placement drops
    its member (``policyVersion`` + 1) and the worker drains, deletes and verifies it. The
    agent's registry must then be empty before the foundation goes, so nothing is claimed
    deleted that is not. Still refused while a Deployment there is ``cleanup_abandoned``, is
    its Model's only member (uninstall it), or belongs to a Model with an open Rollout.
    """
    from ..state.enums import LocationStatus  # noqa: PLC0415
    from ..state.location_rules import (  # noqa: PLC0415
        DECOMMISSION_STATUSES,
        check_location_status_change,
    )

    digest = payload_digest(
        Operation.DECOMMISSION_LOCATION, {"locationId": location_id, "force": force}
    )
    stored = replay(rt.table, idempotency_key, Operation.DECOMMISSION_LOCATION, digest)
    if stored is not None:
        for iid, did in stored.result.get("removing") or []:
            _hand_off(
                rt, _deploy_command(Action.REMOVE, iid, {"deployment_id": did}, idempotency_key)
            )
        return dict(stored.result), True
    location = _location_or_404(rt, location_id)
    live = _live_deployments(rt, location_id)
    check_location_status_change(location, LocationStatus.DECOMMISSIONING, live_deployments=live)
    removing: list[tuple[str, str]] = []
    if live and not force:
        raise StateError(
            ErrorCode.LOCATION_IN_USE,
            f"{live} Deployment(s) use location {location_id}; remove them first "
            "(or decommission with force=true)",
        )
    now = rt.clock()
    if live:
        removing = _force_remove_at(rt, location_id, now=now)
    saved = location
    if location.status not in DECOMMISSION_STATUSES:
        saved = rt.table.put_location(
            location.model_copy(
                update={
                    "status": LocationStatus.DECOMMISSIONING,
                    "foundation_progress": {
                        **(location.foundation_progress or {}),
                        "phase": "cleanup",
                        "reason": None,
                    },
                    "updated_at": now,
                }
            ),
            expected_record_version=location.record_version,
        )
    result = _record(
        rt,
        idempotency_key,
        Operation.DECOMMISSION_LOCATION,
        digest,
        {
            "location_id": location_id,
            "status": saved.status.value,
            **({"removing": [list(x) for x in removing]} if removing else {}),
        },
        now,
    )
    _emit(
        rt,
        AuditType.LOCATION_DECOMMISSION_REQUESTED,
        actor=actor,
        installation_id=None,
        resource_id=location_id,
        driver_id=None,
        driver_version=None,
        extra={
            "location_id": location_id,
            "force": force,
            "removing": [did for _, did in removing],
            "idempotency_key": idempotency_key,
        },
    )
    for iid, did in removing:
        _hand_off(rt, _deploy_command(Action.REMOVE, iid, {"deployment_id": did}, idempotency_key))
    return result, False


def _force_remove_at(rt: Runtime, location_id: str, *, now: datetime) -> list[tuple[str, str]]:
    """Drop every member at ``location_id`` from its Model's placement (forced decommission).

    Checks every Model first and changes nothing when any refuses, so a forced decommission
    never leaves half the Models updated. Returns the (installation, Deployment) pairs to
    remove.
    """
    from ..state.enums import ItemKind  # noqa: PLC0415
    from ..state.preview import remove_policy  # noqa: PLC0415

    rows = [
        r
        for r in rt.table.at_location(location_id, ItemKind.DEPLOYMENT)
        if r.get("status") != DeploymentStatus.REMOVED.value
    ]
    plans: list[tuple[Model, PlacementPolicy, list[str]]] = []
    for iid in sorted({str(r["installation_id"]) for r in rows}):
        part = _read(rt, iid)
        model = _live_model(part)
        here = [d for d in part.deployments if d.is_live and d.location_id == location_id]
        if any(d.status == DeploymentStatus.CLEANUP_ABANDONED for d in here):
            raise StateError(
                ErrorCode.LOCATION_IN_USE,
                f"installation {iid} has a cleanup_abandoned Deployment in {location_id}; "
                "reconcile it first",
            )
        rollout = open_rollout(part.rollouts)
        if rollout is not None:
            raise StateError(
                ErrorCode.ROLLOUT_IN_PROGRESS,
                f"installation {iid}: Rollout {rollout.rollout_id} is {rollout.status.value}",
            )
        policy = model.placement
        try:
            for d in here:
                policy = remove_policy(policy, d.deployment_id, part.deployments)
        except PlacementError as exc:
            raise StateError(
                ErrorCode.LOCATION_IN_USE,
                f"installation {iid} runs only in {location_id}; uninstall it first ({exc.message})",
            ) from exc
        plans.append((model, policy, [d.deployment_id for d in here]))
    out: list[tuple[str, str]] = []
    for model, policy, dids in plans:
        rt.table.restore_placement(
            model.installation_id,
            policy.model_copy(update={"policy_version": model.placement.policy_version + 1}),
            now,
        )
        out += [(model.installation_id, did) for did in dids]
    return out


def location_health(rt: Runtime, location_id: str) -> dict[str, Any]:
    """The last probe, the last verified signed health snapshot, and where provisioning is.

    Every ARN in the probe's checks (the gateway's admitted invoker) is redacted.
    """
    from ..state.location_attach import redact  # noqa: PLC0415

    location = _location_or_404(rt, location_id)
    stream = rt.table.get_stream(f"STREAM#{location_id}#LocationHealth#{location_id}")
    progress = location.foundation_progress or {}
    return {
        "location_id": location_id,
        "status": location.status.value,
        "probe": redact(location.health) if location.health else None,
        "signed": (
            {
                "seq": stream.get("seq"),
                "observed_at": stream.get("observed_at"),
                "snapshot": redact(stream.get("snapshot")),
            }
            if stream
            else None
        ),
        "foundation": {
            "version": location.foundation_version,
            "phase": progress.get("phase"),
            "reason": progress.get("reason"),
        },
    }
