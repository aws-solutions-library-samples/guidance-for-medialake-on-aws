"""Request bodies for ``modelctl-api`` (camelCase on the wire, AGENTS.md rules 5 and 12).

Every body is a :class:`BaseRequest` (``extra="forbid"``), so a client typo is a ``400``
and never a silently dropped field. The placement body mirrors the placement policy schema
field by field and converts to the domain :class:`PlacementPolicy` with
:meth:`PlacementBody.to_policy`. Values the phase refuses (``active-active``, a second
member, a ``planDeadline`` above ``PT24H``…) parse here and are refused by the preview,
which records the refusal; only a malformed value is a ``400``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from pydantic import Field, model_validator
from pydantic import ValidationError as PydanticValidationError

from shared_utilities.exceptions import ValidationError
from shared_utilities.models import BaseRequest

from ..state.enums import (
    DeploymentRole,
    FailoverMode,
    OnPartialFailure,
    PlacementStrategy,
    PreviewOperation,
)
from ..state.placement import PlacementPolicy

__all__ = [
    "InstallBody",
    "PackageSourceBody",
    "PlacementBody",
    "PreviewCreateBody",
    "RequirementBody",
    "RequirementsBody",
    "RetryBody",
    "UpgradeBody",
    "parse_body",
]

_ID = {"min_length": 1, "max_length": 128}


class PackageSourceBody(BaseRequest):
    """``{type: package, modelId, version, variant?}`` — a built-in package release."""

    type: Literal["package"]
    model_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    #: One of the package's declared variants; its default when omitted.
    variant: str | None = Field(default=None, min_length=1, max_length=64)


class HubSourceBody(BaseRequest):
    """``{type: huggingface, repo, revision?, variant?, profile?}`` — a Hub repository.

    For a reviewed catalog entry, ``revision`` and ``profile`` default to the entry's and must
    equal them when given. An admin import (``models.huggingface.admin_import``) names both.
    """

    type: Literal["huggingface"]
    repo: str = Field(
        min_length=3,
        max_length=193,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    variant: str = Field(default="default", pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")
    profile: str | None = Field(default=None, min_length=1, max_length=64)


class HubInstallSourceBody(BaseRequest):
    """``{type: huggingface, preflightId}`` — install what a passing preflight vetted.

    The repo, commit, profile and variant all come from the preflight, so an install cannot name
    anything the vetting did not see.
    """

    type: Literal["huggingface"]
    preflight_id: str = Field(**_ID)
    #: A larger instance than the fitted one (``instanceChoices`` in the Hub catalog); the
    #: preview and the install must name the same one.
    instance_type: str | None = Field(default=None, pattern=r"^ml\.[a-z0-9]+\.[a-z0-9]+$")
    #: Several instances in priority order (first is tried first): SageMaker InstancePools
    #: falls back to the next on InsufficientInstanceCapacity. Exclusive with ``instanceType``;
    #: the preview and the install must name the same list in the same order.
    instance_types: list[Annotated[str, Field(pattern=r"^ml\.[a-z0-9]+\.[a-z0-9]+$")]] | None = (
        Field(default=None, min_length=1, max_length=5)
    )

    @model_validator(mode="after")
    def _one_instance_form(self) -> HubInstallSourceBody:
        if self.instance_types is not None:
            if self.instance_type is not None:
                raise ValueError("name instanceType or instanceTypes, not both")
            if len(set(self.instance_types)) != len(self.instance_types):
                raise ValueError("instanceTypes must not repeat an instance type")
        return self


InstallSource = Annotated[PackageSourceBody | HubInstallSourceBody, Field(discriminator="type")]


class PreflightCreateBody(BaseRequest):
    """``POST /models/runtime/preflights``."""

    operation: Literal["install", "upgrade"]
    installation_id: str | None = Field(default=None, **_ID)
    source: HubSourceBody


class HubTokenBody(BaseRequest):
    """``PUT /models/runtime/hub-token``: write-only; the value is never returned or logged."""

    token: str = Field(min_length=1, max_length=256, repr=False)


class PlacementMemberBody(BaseRequest):
    location_id: str = Field(min_length=1, max_length=128)
    profile: str = Field(min_length=1, max_length=64)
    driver: str = Field(min_length=1, max_length=64)
    image_key: str = Field(min_length=1, max_length=128)
    role: DeploymentRole = DeploymentRole.ACTIVE
    priority: int = Field(default=0, ge=0)
    weight: int = Field(default=1, ge=0)


class PlacementSelectorBody(BaseRequest):
    profile: str = Field(min_length=1, max_length=64)
    image_key: str = Field(min_length=1, max_length=128)
    drivers: list[str] = Field(min_length=1)
    residency: list[str] = Field(default_factory=list)
    jurisdictions: list[str] = Field(default_factory=list)
    cost_tier: list[str] = Field(default_factory=list)
    role: DeploymentRole = DeploymentRole.ACTIVE


class RolloutWaveBody(BaseRequest):
    name: str = Field(min_length=1, max_length=64)
    members: list[str] | Literal["*"]
    bake: str | None = None
    deadline: str


class AbortBody(BaseRequest):
    max_failed_deployments: int | None = Field(default=None, ge=0)
    max_error_rate_pct: float | None = Field(default=None, ge=0, le=100)
    window: str | None = None


class RolloutBody(BaseRequest):
    waves: list[RolloutWaveBody] | None = Field(default=None, min_length=1)
    #: Default ``PT8H``; above ``PT24H`` the preview is ``refused``.
    plan_deadline: str | None = None
    abort: AbortBody | None = None


class FailoverBody(BaseRequest):
    mode: FailoverMode = FailoverMode.NONE
    unhealthy_for: str | None = None


class ConstraintsBody(BaseRequest):
    allowed_jurisdictions: list[str] | None = None
    allowed_residency_tags: list[str] | None = None
    max_cross_region_transfer_gb_per_day: float | None = Field(
        default=None, ge=0, alias="maxCrossRegionTransferGBPerDay"
    )
    max_added_latency_ms: int | None = Field(default=None, ge=0)
    max_monthly_cost_usd: float | None = Field(default=None, ge=0)


class PlacementBody(BaseRequest):
    """The placement policy as a client proposes it (``policyVersion`` is the server's)."""

    strategy: PlacementStrategy = PlacementStrategy.SINGLE
    members: list[PlacementMemberBody] = Field(default_factory=list, max_length=64)
    selector: PlacementSelectorBody | None = None
    min_ready: int = Field(default=1, ge=0)
    rollout: RolloutBody | None = None
    failover: FailoverBody | None = None
    constraints: ConstraintsBody | None = None
    on_partial_failure: OnPartialFailure = OnPartialFailure.KEEP_SUCCESSFUL
    follow_location_set: bool = False

    def to_policy(self) -> PlacementPolicy:
        """The domain policy; a malformed value (an unparsable duration) is a ``400``."""
        data: dict[str, Any] = self.model_dump(mode="json", exclude_none=True)
        try:
            return PlacementPolicy.model_validate(data)
        except PydanticValidationError as exc:
            raise _validation_error(exc, prefix="placement") from None


class PreviewCreateBody(BaseRequest):
    """``POST /models/runtime/placement-previews``.

    Currently this evaluates ``install`` (``source`` + ``placement``) and ``upgrade``
    (``installationId`` + ``targetVersion``); every other operation is refused
    ``PLACEMENT_UNSUPPORTED`` for now.
    """

    operation: PreviewOperation
    installation_id: str | None = Field(default=None, **_ID)
    source: InstallSource | None = None
    target_version: str | None = Field(default=None, min_length=1, max_length=64)
    placement: PlacementBody | None = None
    #: A Hub installation's upgrade: the passing upgrade preflight for ``targetVersion``.
    preflight_id: str | None = Field(default=None, **_ID)
    #: ``failover``: the passive member's location to make active.
    promote_location_id: str | None = Field(default=None, min_length=1, max_length=64)
    #: ``add-deployment``: the member to add.
    member: PlacementMemberBody | None = None
    #: ``remove-deployment``: the Deployment to remove.
    deployment_id: str | None = Field(default=None, **_ID)


class InstallBody(BaseRequest):
    """``POST /models/runtime/install``: the confirmation of an ``install`` preview."""

    preview_id: str = Field(**_ID)
    source: InstallSource
    #: Only when the preview shows a soft budget breach; none exists yet.
    acknowledge_budget_breach: bool = False


class RequirementBody(BaseRequest):
    """One model an import needs: ``modelId`` and the ``versionRange`` it must satisfy.

    The newest shipped release of ``modelId`` inside ``versionRange`` is installed (or an
    installation outside it upgraded) unless one in range exists or is on its way.
    """

    model_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    version_range: str = Field(min_length=1, max_length=64)


#: Requirements in one call: one import's models, merged one per model.
MAX_REQUIREMENTS_PER_CALL = 50


class RequirementsBody(BaseRequest):
    """``POST /models/runtime/requirements``: every model one import needs.

    Answered in the same order, one outcome each. ``dryRun`` reports what would be done
    and writes nothing; the import's preview and its wait use it.
    """

    requirements: list[RequirementBody] = Field(min_length=1, max_length=MAX_REQUIREMENTS_PER_CALL)
    dry_run: bool = False


class UpgradeBody(BaseRequest):
    """``POST /models/runtime/{installationId}/upgrade``: the confirmation of an ``upgrade`` preview."""

    preview_id: str = Field(**_ID)
    target_version: str = Field(min_length=1, max_length=64)
    #: Required for a Hub installation: a new, passing upgrade preflight.
    preflight_id: str | None = Field(default=None, **_ID)
    acknowledge_budget_breach: bool = False


class PlacementChangeBody(BaseRequest):
    """``PUT /models/runtime/{installationId}/placement``: confirm a placement-change preview."""

    preview_id: str = Field(**_ID)
    placement: PlacementBody
    acknowledge_budget_breach: bool = False


class AddDeploymentBody(BaseRequest):
    """``POST /models/runtime/{installationId}/deployments``: confirm an add-deployment preview."""

    preview_id: str = Field(**_ID)
    member: PlacementMemberBody
    acknowledge_budget_breach: bool = False


class RemoveDeploymentBody(BaseRequest):
    """``DELETE …/deployments/{deploymentId}``: confirm a remove-deployment preview."""

    preview_id: str = Field(**_ID)


class AbandonCleanupBody(BaseRequest):
    """``POST …/deployments/{deploymentId}/abandon``: the audited break-glass."""

    #: Why the leftover resources cannot be removed now; recorded on the Deployment.
    reason: str = Field(min_length=20, max_length=1000)
    #: Where the evidence is: a ticket, a console link or a runbook record.
    evidence: str = Field(min_length=3, max_length=500)


class FailoverConfirmBody(BaseRequest):
    """``POST /models/runtime/{installationId}/failover``: confirm a ``failover`` preview."""

    preview_id: str = Field(**_ID)
    promote_location_id: str = Field(min_length=1, max_length=64)


class RetryBody(BaseRequest):
    """``POST /models/runtime/{installationId}/retry``; every eligible Deployment when omitted."""

    deployment_id: str | None = Field(default=None, **_ID)


def _validation_error(exc: PydanticValidationError, *, prefix: str = "") -> ValidationError:
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(p) for p in first.get("loc", ()))
    field = ".".join(p for p in (prefix, loc) if p) or None
    message = str(first.get("msg", "invalid request body"))
    return ValidationError(f"{field}: {message}" if field else message, field=field)


def parse_body[M: BaseRequest](app: APIGatewayRestResolver, model: type[M]) -> M:
    """Validate the JSON body as ``model``; ``400 VALIDATION_ERROR`` naming the first field."""
    try:
        body = app.current_event.json_body
    except ValueError:
        raise ValidationError("the request body is not valid JSON") from None
    try:
        return model.model_validate(body if body is not None else {})
    except PydanticValidationError as exc:
        raise _validation_error(exc) from None


class LocationDriverBody(BaseRequest):
    id: str = Field(min_length=1, max_length=64)
    version_range: str = Field(min_length=1, max_length=64)


class LocationResidencyBody(BaseRequest):
    jurisdictions: list[str] = Field(default_factory=list, max_length=16)
    tags: list[str] = Field(default_factory=list, max_length=32)


class UpdateLocationBody(BaseRequest):
    """``PATCH /models/runtime/locations/<id>``: enable, disable, residency, cost tier."""

    record_version: int = Field(ge=1)
    status: Literal["enabled", "disabled"] | None = None
    residency: LocationResidencyBody | None = None
    cost_tier: str | None = Field(default=None, min_length=1, max_length=32)


class CreateLocationBody(BaseRequest):
    """``POST /models/runtime/locations``: attach to a PLATFORM satellite."""

    location_id: str = Field(min_length=5, max_length=64, pattern=r"^loc-[a-z0-9][a-z0-9-]{1,60}$")
    satellite_id: str = Field(min_length=1, max_length=128)
    drivers: list[LocationDriverBody] = Field(default_factory=list, max_length=8)
    residency: LocationResidencyBody | None = None
    cost_tier: str = Field(default="standard", min_length=1, max_length=32)
    network_profile: str | None = Field(default=None, min_length=1, max_length=64)
