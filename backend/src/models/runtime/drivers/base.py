"""The runtime driver interface and deterministic physical names.

A driver is the only code that turns a Deployment into platform resources. Every
driver implements :class:`RuntimeDriver` and exposes three adapters:

* :class:`InvocationAdapter` — ``submit`` (``accepted`` | ``not_accepted`` |
  ``ambiguous`` with a durable handle), ``check`` and ``fetch``, all keyed by an
  idempotency key;
* :class:`CleanupAdapter` — the ``ResourceType`` values it registers, in delete order,
  with delete and existence-probe functions (plugged into ``resource_sweeper``);
* :class:`QuotaCostAdapter` — ``preflight(location, plan)``: quota checks, cost
  estimates or ``unpriced``, latency estimates or ``unknown``.

The value types are frozen, strict Pydantic models so a plan or descriptor compares by
value (determinism is a conformance property). This module is pure: no AWS,
no I/O. :func:`check_driver_use` is the shared, side-effect-free part of ``validate``.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..capability_policy import PolicyDecision, ProfileClass
from ..capability_policy import check as check_capabilities
from ..driver_registry import Architecture, DriverEntry, DriverRegistry, require_install
from ..errors import DriverError, ErrorCode, NamingError

__all__ = [
    "LAMBDA_NAME_MAX",
    "SAGEMAKER_NAME_MAX",
    "Capacity",
    "CleanupAdapter",
    "CostEstimate",
    "DeleteResult",
    "DeploymentRecord",
    "DeploymentSpec",
    "DrainResult",
    "ImageKey",
    "InvocationAdapter",
    "InvocationHandle",
    "InvocationOutput",
    "InvocationRequest",
    "InvocationStatus",
    "LatencyEstimate",
    "Location",
    "Observed",
    "Plan",
    "PlanStep",
    "Preflight",
    "ProbeResult",
    "ProvisionResult",
    "QuotaCheck",
    "QuotaCostAdapter",
    "QuotaRequest",
    "RegistryRow",
    "RuntimeDriver",
    "SubmitResult",
    "TargetDescriptor",
    "UpgradeResult",
    "check_driver_use",
    "endpoint_base_name",
    "platform_binding_name",
]


class _Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class ImageKey(_Value):
    """``(imageContract, architecture)`` — which of an ArtifactSet's images a Deployment uses."""

    contract: str
    architecture: Architecture


class Location(_Value):
    location_id: str
    region: str
    resource_prefix: str
    environment: str


class DeploymentSpec(_Value):
    """What a Deployment should be: the desired state ``plan`` works towards."""

    installation_id: str
    deployment_id: str
    source_key: str
    display_slug: str
    model_id: str
    version: str
    profile_class: ProfileClass
    driver_id: str
    driver_version: str
    image_key: ImageKey
    image_uri: str
    bundle_uri: str | None = None
    config: dict[str, Any]
    #: A closed ``platform_binding``: the driver names the serving resource
    #: ``{prefix}-{env}-model-{binding}`` instead of the per-Deployment name.
    platform_binding: str | None = None
    #: The package's ``spec.embedding`` graph contract, for images that read it.
    model_contract: dict[str, Any] | None = None
    #: ``spec.limits.max_input_duration_seconds``: the runner refuses a longer input.
    max_input_seconds: int | None = None


class DeploymentRecord(DeploymentSpec):
    """A recorded Deployment: the spec plus the physical names written before creation."""

    location_id: str
    physical_names: dict[str, str]


# ---------------------------------------------------------------------------
# Plan and results
# ---------------------------------------------------------------------------


class QuotaRequest(_Value):
    service: str
    quota: str
    amount: int = Field(ge=0)


class PlanStep(_Value):
    order: int = Field(ge=0)
    action: Literal["create", "update", "delete"]
    resource_type: str
    physical_name: str
    #: ``ResourceType`` value the step registers before (or atomically with) creation.
    registry_type: str | None
    params: dict[str, Any] = Field(default_factory=dict)


class Plan(_Value):
    deployment_id: str
    driver_id: str
    driver_version: str
    steps: list[PlanStep]
    physical_names: dict[str, str]
    quota_requests: list[QuotaRequest] = Field(default_factory=list)


class RegistryRow(_Value):
    resource_type: str
    physical_id: str
    parent_entity_id: str
    extra: dict[str, str] = Field(default_factory=dict)


class ProvisionResult(_Value):
    created: list[str]
    already_present: list[str]
    registered: list[RegistryRow]


class Capacity(_Value):
    desired: int = Field(ge=0)
    current: int = Field(ge=0)


class Observed(_Value):
    """Platform state normalized for reconcile."""

    phase: Literal["absent", "provisioning", "ready", "updating", "draining", "failed", "deleting"]
    reason: str | None = None
    versions: list[str] = Field(default_factory=list)
    capacity: Capacity | None = None


class TargetDescriptor(_Value):
    """One Deployment's target descriptor. Consumers never derive an ARN."""

    deployment_id: str
    location_id: str
    driver_id: str
    driver_version: str
    profile: ProfileClass
    version: str
    mode: Literal["async", "sync"]
    image_key: ImageKey
    endpoint_name: str | None
    function_alias_arn: str | None
    gateway: dict[str, str] | None
    io: dict[str, str] | None
    invocation_timeout_seconds: int = Field(gt=0)
    billing: dict[str, str]


class UpgradeResult(_Value):
    plan: Plan
    succeeded: bool
    #: True when a failed upgrade left the previous version serving.
    previous_version_preserved: bool


class DrainResult(_Value):
    drained: bool
    waited_seconds: int = Field(ge=0)


class DeleteResult(_Value):
    deleted: list[str]
    #: Registry rows still present; non-empty means ``cleanup_pending``.
    remaining_registry_rows: list[RegistryRow]


class ProbeResult(_Value):
    health: Literal["healthy", "degraded", "unhealthy", "absent"]
    reason: str | None = None


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


class InvocationRequest(_Value):
    input_location: str
    output_prefix: str
    content_type: str = "application/json"
    payload: dict[str, Any] = Field(default_factory=dict)


class InvocationHandle(_Value):
    """Durable: persisted by the caller and enough to ``check``/``fetch`` after a crash."""

    idempotency_key: str
    driver_id: str
    deployment_id: str
    token: str


class SubmitResult(_Value):
    outcome: Literal["accepted", "not_accepted", "ambiguous"]
    #: Present for ``accepted`` and ``ambiguous`` (an ambiguous submit is resolved by ``check``).
    handle: InvocationHandle | None
    reason: str | None = None


class InvocationStatus(_Value):
    state: Literal["pending", "running", "succeeded", "failed", "unknown"]
    reason: str | None = None


class InvocationOutput(_Value):
    output_location: str | None
    inline: dict[str, Any] | None = None


class InvocationAdapter(ABC):
    @abstractmethod
    def submit(
        self, deployment: DeploymentRecord, request: InvocationRequest, idempotency_key: str
    ) -> SubmitResult: ...

    @abstractmethod
    def check(self, handle: InvocationHandle) -> InvocationStatus: ...

    @abstractmethod
    def fetch(self, handle: InvocationHandle) -> InvocationOutput: ...


class CleanupAdapter(ABC):
    #: ``ResourceType`` values this driver registers, in the order they must be deleted.
    resource_types: ClassVar[tuple[str, ...]]

    @abstractmethod
    def delete(self, row: RegistryRow) -> None:
        """Delete the physical resource; deleting one that is already gone is success."""

    @abstractmethod
    def exists(self, row: RegistryRow) -> bool:
        """Existence probe used to confirm a delete before deregistering."""

    def list_names(self, prefix: str) -> list[str] | None:
        """Names of this driver's serving resources (endpoints, functions) under ``prefix``.

        The reconcile job's orphan report compares them with the table. ``None``
        means the driver cannot list, so no orphan report is made for it; a list error
        raises, and the report for that run is skipped (fail closed).
        """
        del prefix
        return None


class QuotaCheck(_Value):
    service: str
    quota: str
    required: int = Field(ge=0)
    available: int | None
    ok: bool | None  # None: the quota could not be read


class CostEstimate(_Value):
    currency: Literal["USD"] = "USD"
    fixed_per_month: float | None = None
    runtime_per_hour: float | None = None
    storage_per_month: float | None = None
    transfer_per_gb: float | None = None


class LatencyEstimate(_Value):
    warm_p50_ms: int | None = None
    warm_p95_ms: int | None = None
    cold_start_p50_ms: int | None = None
    cold_start_p95_ms: int | None = None
    transfer_p50_ms: int | None = None
    transfer_p95_ms: int | None = None


class Preflight(_Value):
    quota_checks: list[QuotaCheck]
    cost: CostEstimate | Literal["unpriced"]
    latency: LatencyEstimate | Literal["unknown"]


class QuotaCostAdapter(ABC):
    @abstractmethod
    def preflight(self, location: Location, plan: Plan) -> Preflight: ...


# ---------------------------------------------------------------------------
# The driver
# ---------------------------------------------------------------------------


class RuntimeDriver(ABC):
    """One registry driver ID. ``driver_id`` must equal the registry entry's ``id``."""

    driver_id: ClassVar[str]

    @abstractmethod
    def validate(
        self,
        config: dict[str, Any],
        location: Location,
        profile: ProfileClass,
        image_key: ImageKey,
    ) -> PolicyDecision:
        """Acceptance, environment, schema, image contract and capability checks; no side effects."""

    @abstractmethod
    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan: ...

    @abstractmethod
    def provision(self, plan: Plan) -> ProvisionResult: ...

    @abstractmethod
    def observe(self, deployment: DeploymentRecord) -> Observed: ...

    @abstractmethod
    def build_descriptor(
        self, deployment: DeploymentRecord, observed: Observed
    ) -> TargetDescriptor: ...

    @abstractmethod
    def upgrade(
        self, deployment: DeploymentRecord, to_version: DeploymentSpec
    ) -> UpgradeResult: ...

    @abstractmethod
    def drain(self, deployment: DeploymentRecord) -> DrainResult: ...

    @abstractmethod
    def delete(self, deployment: DeploymentRecord) -> DeleteResult: ...

    @abstractmethod
    def probe(self, deployment: DeploymentRecord) -> ProbeResult: ...

    def delete_rows(self, rows: Sequence[RegistryRow]) -> list[RegistryRow]:
        """Delete specific rows through :attr:`cleanup`; return the ones still present.

        The deploy worker uses it for the rows an upgrade left behind (the old or
        abandoned model and config) once the drain window has passed. A
        driver that writes registry rows overrides it to deregister what it verified gone.
        """
        remaining: list[RegistryRow] = []
        for row in rows:
            try:
                self.cleanup.delete(row)
                gone = not self.cleanup.exists(row)
            except Exception:  # noqa: BLE001 — an unverified delete stays pending
                gone = False
            if not gone:
                remaining.append(row)
        return remaining

    @property
    @abstractmethod
    def invocation(self) -> InvocationAdapter: ...

    @property
    @abstractmethod
    def cleanup(self) -> CleanupAdapter: ...

    @property
    @abstractmethod
    def quota_cost(self) -> QuotaCostAdapter: ...


def check_driver_use(
    registry: DriverRegistry,
    entry: DriverEntry,
    *,
    config: dict[str, Any],
    image_key: ImageKey,
    profile: ProfileClass,
    environment: str,
    experimental_drivers: Collection[str] = (),
    accelerator: str | None = None,
    exception_ids: Iterable[str] = (),
    exceptions_dir: Path | None = None,
) -> PolicyDecision:
    """The shared body of ``validate``: pure, ordered, first refusal wins."""
    require_install(entry, environment, experimental_drivers)
    problems = registry.validate_config(entry, config)
    if problems:
        raise DriverError(ErrorCode.DRIVER_CONFIG_INVALID, f"{entry.label}: " + "; ".join(problems))
    decl = entry.contract(image_key.contract)
    if decl is None or image_key.architecture not in decl.architectures:
        raise DriverError(
            ErrorCode.IMAGE_CONTRACT_MISMATCH,
            f"{entry.label} does not declare ({image_key.contract}, {image_key.architecture})",
        )
    return check_capabilities(
        entry,
        profile,
        accelerator=accelerator,
        exception_ids=exception_ids,
        exceptions_dir=exceptions_dir,
    )


# ---------------------------------------------------------------------------
# Deterministic physical names
# ---------------------------------------------------------------------------

#: SageMaker model, endpoint config and endpoint names.
SAGEMAKER_NAME_MAX = 63
#: Lambda function names.
LAMBDA_NAME_MAX = 64
#: Readable slug characters kept from the model display slug.
SLUG_MAX = 22
#: Hex characters of SHA-256 over ``(installationId, sourceKey, deploymentId)``.
DIGEST_LEN = 10

_NAME_PART = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
_SUFFIX = re.compile(r"^[a-z0-9]{1,16}$")


def _sanitize_slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def _deployment_digest(installation_id: str, source_key: str, deployment_id: str) -> str:
    # A JSON array is an unambiguous encoding of the triple (no delimiter collisions).
    material = json.dumps([installation_id, source_key, deployment_id], separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:DIGEST_LEN]


def endpoint_base_name(
    *,
    resource_prefix: str,
    environment: str,
    display_slug: str,
    installation_id: str,
    source_key: str,
    deployment_id: str,
    content_hash: str | None = None,
    max_length: int = SAGEMAKER_NAME_MAX,
) -> str:
    """``{prefix}-{env}-model-<slug≤22>-<sha256(installationId, sourceKey, deploymentId)[:10]>``.

    The stable endpoint name belongs to the Deployment and carries no version. A
    SageMaker model or endpoint config passes ``content_hash`` (its version/config
    hash), appended last. The readable slug is truncated first, so the result is at
    most ``max_length`` characters from ``[a-zA-Z0-9-]``; when even an empty slug
    cannot fit, :class:`NamingError` (``NAME_TOO_LONG``) — never a silent cut of the
    prefix or digest, which the sweeper's IAM and uniqueness depend on.
    """
    for label, part in (("resource_prefix", resource_prefix), ("environment", environment)):
        if not _NAME_PART.match(part):
            raise NamingError(ErrorCode.NAME_INVALID, f"{label} {part!r} is not [a-zA-Z0-9-]")
    if content_hash is not None and not _SUFFIX.match(content_hash):
        raise NamingError(ErrorCode.NAME_INVALID, f"content_hash {content_hash!r} is not [a-z0-9]")
    head = f"{resource_prefix}-{environment}-model-"
    digest = _deployment_digest(installation_id, source_key, deployment_id)
    tail = digest + (f"-{content_hash}" if content_hash else "")
    if len(head) + len(tail) > max_length:
        raise NamingError(
            ErrorCode.NAME_TOO_LONG,
            f"{head}{tail} exceeds {max_length} characters even without a readable slug",
        )
    budget = min(SLUG_MAX, max_length - len(head) - len(tail) - 1)  # 1 for the joining '-'
    slug = _sanitize_slug(display_slug)[: max(budget, 0)].rstrip("-")
    return f"{head}{slug}-{tail}" if slug else f"{head}{tail}"


def platform_binding_name(*, resource_prefix: str, environment: str, binding: str) -> str:
    """The singleton name a closed ``platform_binding`` reserves, e.g. the intent router."""
    for label, part in (
        ("resource_prefix", resource_prefix),
        ("environment", environment),
        ("binding", binding),
    ):
        if not _NAME_PART.match(part):
            raise NamingError(ErrorCode.NAME_INVALID, f"{label} {part!r} is not [a-zA-Z0-9-]")
    return f"{resource_prefix}-{environment}-model-{binding}"
