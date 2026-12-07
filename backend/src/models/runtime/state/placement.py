"""The placement policy schema.

The full schema exists from the start so the API never changes shape later; what is
currently *accepted* is narrowed by :mod:`.placement_rules` (``single`` on ``home`` only).

Field names are snake_case (storage and domain); the API layer maps them to camelCase
(``policyVersion``, ``minReady``, ``onPartialFailure``…). This is a domain model, so it
inherits :class:`InternalModel`; unknown keys a newer writer added are ignored on read.
Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from shared_utilities.models import InternalModel

from .clock import DEFAULT_PLAN_DEADLINE, Duration, UtcDateTime
from .enums import DeploymentRole, FailoverMode, OnPartialFailure, PlacementStrategy

__all__ = [
    "ALL_MEMBERS",
    "ImageKeyStr",
    "AbortThresholds",
    "FailoverPolicy",
    "PlacementConstraints",
    "PlacementMember",
    "PlacementPolicy",
    "PlacementSelector",
    "RolloutPolicy",
    "RolloutWaveSpec",
    "parse_image_key",
]

#: A wave whose ``members`` is ``"*"`` takes every member not named by an earlier wave.
ALL_MEMBERS = "*"


def parse_image_key(image_key: str) -> tuple[str, str]:
    """Split ``<imageContract>#<architecture>``; :class:`ValueError` otherwise."""
    contract, sep, arch = image_key.partition("#")
    if not sep or not contract or arch not in ("amd64", "arm64"):
        raise ValueError(f"imageKey {image_key!r} is not <imageContract>#<amd64|arm64>")
    return contract, arch


def _check_image_key(value: str) -> str:
    parse_image_key(value)
    return value


#: ``<imageContract>#<architecture>``, validated on parse.
ImageKeyStr = Annotated[str, AfterValidator(_check_image_key)]


class PlacementMember(InternalModel):
    """One location × profile × driver × imageKey the policy places the Model on."""

    location_id: str = Field(min_length=1)
    profile: str = Field(min_length=1)
    driver: str = Field(min_length=1)
    image_key: ImageKeyStr
    role: DeploymentRole = DeploymentRole.ACTIVE
    priority: int = Field(default=0, ge=0)
    weight: int = Field(default=1, ge=0)

    @property
    def member_key(self) -> tuple[str, str, str]:
        """The Deployment-uniqueness tuple below the installation (``DEPLOYKEY``)."""
        return (self.location_id, self.profile, self.driver)


class PlacementSelector(InternalModel):
    """Members named by location attributes; resolved once, at preview time.

    ``profile`` and ``image_key`` say what each resolved member serves; ``drivers`` is an
    ordered preference and each matched location gets one member, on the first listed
    driver it enables.
    """

    profile: str = Field(min_length=1)
    image_key: ImageKeyStr
    drivers: list[str] = Field(min_length=1)
    residency: list[str] = Field(default_factory=list)
    jurisdictions: list[str] = Field(default_factory=list)
    cost_tier: list[str] = Field(default_factory=list)
    role: DeploymentRole = DeploymentRole.ACTIVE


class RolloutWaveSpec(InternalModel):
    name: str = Field(min_length=1)
    #: Location IDs, or ``"*"`` for every member no earlier wave named.
    members: list[str] | Literal["*"]
    bake: Duration | None = None
    deadline: Duration


class AbortThresholds(InternalModel):
    max_failed_deployments: int = Field(default=1, ge=0)
    max_error_rate_pct: float = Field(default=5, ge=0, le=100)
    window: Duration = "PT15M"


class RolloutPolicy(InternalModel):
    waves: list[RolloutWaveSpec] = Field(
        default_factory=lambda: [RolloutWaveSpec(name="all", members="*", deadline="PT8H")],
        min_length=1,
    )
    #: Default ``PT8H``; above ``PT24H`` is refused by validation, not by parsing, so a
    #: preview can record the refusal.
    plan_deadline: Duration = DEFAULT_PLAN_DEADLINE
    abort: AbortThresholds = Field(default_factory=AbortThresholds)


class FailoverPolicy(InternalModel):
    #: ``before-acceptance`` is the design's ``beforeAcceptanceFailover``.
    mode: FailoverMode = FailoverMode.NONE
    unhealthy_for: Duration | None = None


class PlacementConstraints(InternalModel):
    """Placement constraints. ``None`` means unconstrained."""

    allowed_jurisdictions: list[str] | None = None
    allowed_residency_tags: list[str] | None = None
    max_cross_region_transfer_gb_per_day: float | None = Field(default=None, ge=0)
    max_added_latency_ms: int | None = Field(default=None, ge=0)
    max_monthly_cost_usd: float | None = Field(default=None, ge=0)


class PlacementPolicy(InternalModel):
    """A Model's placement policy. ``members`` holds the frozen resolution."""

    policy_version: int = Field(default=1, ge=1)
    strategy: PlacementStrategy = PlacementStrategy.SINGLE
    members: list[PlacementMember] = Field(default_factory=list)
    selector: PlacementSelector | None = None
    resolved_at: UtcDateTime | None = None
    min_ready: int = Field(default=1, ge=0)
    rollout: RolloutPolicy = Field(default_factory=RolloutPolicy)
    failover: FailoverPolicy = Field(default_factory=FailoverPolicy)
    constraints: PlacementConstraints = Field(default_factory=PlacementConstraints)
    on_partial_failure: OnPartialFailure = OnPartialFailure.KEEP_SUCCESSFUL
    follow_location_set: bool = False

    @model_validator(mode="after")
    def _members_or_selector(self) -> PlacementPolicy:
        if not self.members and self.selector is None:
            raise ValueError("a placement names explicit members or a selector")
        keys = [m.member_key for m in self.members]
        if len(keys) != len(set(keys)):
            raise ValueError("two members share one (location, profile, driver)")
        return self
