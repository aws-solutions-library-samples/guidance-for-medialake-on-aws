"""Adapter factories for the ``modelctl-api`` routes.

Routes call ``deps.runtime_table()`` / ``deps.registry()`` / ``deps.packages()`` /
``deps.invoker()`` / ``deps.build_starter()`` / ``deps.audit()`` / ``deps.clock()`` / ``deps.settings()`` at request
time, never at import time, so a cold start opens no client and tests swap one seam. Every
adapter creates its boto3 client lazily on first use.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from ..audit import AuditSink, EventBridgeAuditSink
from ..driver_registry import DriverEntry, DriverRegistry, load_registry
from ..drivers.base import RuntimeDriver
from ..drivers.registry_dispatch import import_control_adapter
from ..infra.build_aws import BUILD_STATE_MACHINE_ENV, StepFunctionsBuildStarter
from ..infra.runtime_table import RuntimeTable
from ..infra.worker_invoker import DEPLOY_MODEL_FUNCTION_ENV, LambdaWorkerInvoker
from ..packages import DirectoryPackageCatalog, PackageCatalog, default_packages_root

__all__ = [
    "BUILD_STATE_MACHINE_ENV",
    "BuildStarter",
    "DEPLOY_MODEL_FUNCTION_ENV",
    "EXPERIMENTAL_DRIVERS_ENV",
    "TABLE_ENV",
    "DriverFactory",
    "RuntimeSettings",
    "WorkerInvoker",
    "audit",
    "build_starter",
    "clock",
    "driver_factory",
    "invoker",
    "packages",
    "registry",
    "runtime_table",
    "settings",
]

#: The runtime table's name (set on the function).
TABLE_ENV = "MODELS_RUNTIME_TABLE_NAME"
#: ``models.runtime.experimental_drivers``, comma-separated; empty in production.
EXPERIMENTAL_DRIVERS_ENV = "MODELS_RUNTIME_EXPERIMENTAL_DRIVERS"

#: A registry entry → one instance of its control adapter (only ``validate`` is used here).
DriverFactory = Callable[[DriverEntry], RuntimeDriver]


class WorkerInvoker(Protocol):
    """Hands one ``DeployCommand`` (camelCase dict) to ``deploy_model`` asynchronously.

    Used by delete-version, uninstall and retry, which build nothing.
    """

    def invoke(self, command: Mapping[str, Any]) -> None: ...


class BuildStarter(Protocol):
    """Starts one ``modelctl-build`` execution for a ``BuildRequest`` (camelCase dict).

    Install and upgrade hand off here (API → state machine → worker); the
    finalizer sends the Deployments on to ``deploy_model`` once the ArtifactSet is ready.
    """

    def start(self, request: Mapping[str, Any]) -> None: ...


#: ``modelctl-preflight``: the API may only start it.
PREFLIGHT_STATE_MACHINE_ENV = "MODELCTL_PREFLIGHT_STATE_MACHINE_ARN"
#: The deployment Hub import token secret; the API may only write it.
HUB_TOKEN_SECRET_ENV = "MODELCTL_HUB_TOKEN_SECRET_ARN"
#: ``models.huggingface.admin_import``; off unless the deployment enables it.
ADMIN_IMPORT_ENV = "MODELS_HUGGINGFACE_ADMIN_IMPORT"


class TokenWriter(Protocol):
    def write(self, value: str) -> None: ...


@dataclass(frozen=True)
class HubPorts:
    """What the Hub preflight and token routes need, and nothing that reads the token."""

    preflights: BuildStarter
    token: TokenWriter | None
    admin_import: bool


class InstanceOffering(Protocol):
    """Which SageMaker endpoint instance types the home region offers (None: unknown)."""

    def offered(self, instance_types: list[str]) -> dict[str, bool | None]: ...

    def headroom(self, instance_types: list[str]) -> dict[str, int | None]: ...


@dataclass(frozen=True)
class RuntimeSettings:
    """The deployment facts a preview needs to run a driver's ``validate``."""

    environment: str
    resource_prefix: str
    region: str
    experimental_drivers: tuple[str, ...]
    #: The ML-007 monthly budget for runtime models (USD); unset means not configured.
    budget_soft_usd: float | None = None
    budget_hard_usd: float | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> RuntimeSettings:
        env = os.environ if environ is None else environ
        return cls(
            environment=env.get("ENVIRONMENT", ""),
            resource_prefix=env.get("RESOURCE_PREFIX", ""),
            region=env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION", ""),
            experimental_drivers=tuple(
                d.strip() for d in env.get(EXPERIMENTAL_DRIVERS_ENV, "").split(",") if d.strip()
            ),
            budget_soft_usd=_usd(env.get(BUDGET_SOFT_ENV)),
            budget_hard_usd=_usd(env.get(BUDGET_HARD_ENV)),
        )


BUDGET_SOFT_ENV = "MODELS_RUNTIME_BUDGET_SOFT_USD"
BUDGET_HARD_ENV = "MODELS_RUNTIME_BUDGET_HARD_USD"


def _usd(raw: str | None) -> float | None:
    try:
        return float(raw) if raw not in (None, "") else None
    except ValueError:
        return None


_table: RuntimeTable | None = None
_invoker: WorkerInvoker | None = None
_builds: BuildStarter | None = None
_audit: AuditSink | None = None


def runtime_table() -> RuntimeTable:
    """The ``models-runtime`` table adapter bound to ``MODELS_RUNTIME_TABLE_NAME``."""
    global _table
    if _table is None:
        _table = RuntimeTable(os.environ[TABLE_ENV])
    return _table


def registry() -> DriverRegistry:
    """The trusted driver registry bundled with this function; cached per path."""
    return load_registry()


def packages() -> PackageCatalog:
    """Built-in packages: the bundled ``_packages`` copy, or a checkout's ``extensions/models``."""
    return DirectoryPackageCatalog(default_packages_root(), registry())


def settings() -> RuntimeSettings:
    return RuntimeSettings.from_env()


def driver_factory() -> DriverFactory:
    """Registry entry → its control adapter, constructed like the worker constructs it."""
    experimental = settings().experimental_drivers

    def build(entry: DriverEntry) -> RuntimeDriver:
        cls = import_control_adapter(entry)
        return cls(experimental_drivers=experimental)  # type: ignore[call-arg]

    return build


def invoker() -> WorkerInvoker:
    """``deploy_model`` by ``MODELCTL_DEPLOY_MODEL_FUNCTION_NAME``, invoked asynchronously."""
    global _invoker
    if _invoker is None:
        _invoker = LambdaWorkerInvoker(os.environ.get(DEPLOY_MODEL_FUNCTION_ENV, ""))
    return _invoker


LOCATIONS_FUNCTION_ENV = "MODELCTL_LOCATIONS_FUNCTION_NAME"
_locations_worker: WorkerInvoker | None = None


class LocationQuotas(Protocol):
    """A satellite's SageMaker endpoint quotas, per instance type."""

    def check(self, location_id: str, instance_types: list[str]) -> list[dict[str, Any]] | None: ...


_location_quotas: LocationQuotas | None = None


def location_quotas() -> LocationQuotas | None:
    global _location_quotas
    name = os.environ.get(LOCATIONS_FUNCTION_ENV, "")
    if not name:
        return None
    if _location_quotas is None:
        from ..infra.worker_invoker import LambdaLocationQuotas  # noqa: PLC0415

        _location_quotas = LambdaLocationQuotas(name)
    return _location_quotas


def locations_worker() -> WorkerInvoker | None:
    """The home location worker by ``MODELCTL_LOCATIONS_FUNCTION_NAME`` (async), or ``None``."""
    global _locations_worker
    name = os.environ.get(LOCATIONS_FUNCTION_ENV, "")
    if not name:
        return None
    if _locations_worker is None:
        _locations_worker = LambdaWorkerInvoker(name)
    return _locations_worker


def build_starter() -> BuildStarter:
    """``modelctl-build`` by ``MODELCTL_BUILD_STATE_MACHINE_ARN`` (``StartExecution``)."""
    global _builds
    if _builds is None:
        _builds = StepFunctionsBuildStarter(os.environ.get(BUILD_STATE_MACHINE_ENV, ""))
    return _builds


def audit() -> AuditSink:
    """The ``PLATFORM`` audit sink on the platform bus (``EVENT_BUS_NAME``)."""
    global _audit
    if _audit is None:
        _audit = EventBridgeAuditSink()
    return _audit


def clock() -> datetime:
    return datetime.now(UTC)


_hub: HubPorts | None = None


class InstancePricing(Protocol):
    """Price List rates (None: unpriced): endpoint hours, storage and transfer.

    ``storage_rate`` and ``transfer_rate`` are optional: an implementation without them
    leaves storage and transfer unpriced.
    """

    def hourly_rate(self, instance_type: str, *, region: str | None = None) -> float | None: ...


class ImageSizes(Protocol):
    """An image's compressed size in home's repository, by ``repo@digest`` (None: unknown)."""

    def size_bytes(self, image_uri: str) -> int | None: ...


class SatelliteReader(Protocol):
    """``PLATFORM`` satellite records from the config table."""

    table_name: str

    def get(self, satellite_id: str) -> dict[str, Any] | None: ...


CONFIG_TABLE_ENV = "CONFIG_TABLE_NAME"
_satellites: SatelliteReader | None = None


def satellites() -> SatelliteReader | None:
    """The config table reader, or ``None`` where no config table is wired."""
    global _satellites
    name = os.environ.get(CONFIG_TABLE_ENV, "")
    if _satellites is None and name:
        from ..infra.satellite_directory import SatelliteDirectory  # noqa: PLC0415

        _satellites = SatelliteDirectory(name)
    return _satellites


_offering: InstanceOffering | None = None
_pricing: InstancePricing | None = None
_image_sizes: ImageSizes | None = None


def image_sizes() -> ImageSizes:
    global _image_sizes
    if _image_sizes is None:
        from ..infra.instance_offering import EcrImageSizes  # noqa: PLC0415

        _image_sizes = EcrImageSizes()
    return _image_sizes


def instance_pricing() -> InstancePricing:
    global _pricing
    if _pricing is None:
        from ..infra.instance_offering import PriceListPricing  # noqa: PLC0415

        _pricing = PriceListPricing(settings().region)
    return _pricing


def instance_offering() -> InstanceOffering:
    global _offering
    if _offering is None:
        from ..infra.instance_offering import ServiceQuotaOffering  # noqa: PLC0415

        _offering = ServiceQuotaOffering()
    return _offering


def hub() -> HubPorts:
    """``modelctl-preflight`` and the Hub import token secret, from the environment."""
    global _hub
    if _hub is None:
        from ..infra.build_aws import HubTokenWriter, StepFunctionsBuildStarter  # noqa: PLC0415

        secret = os.environ.get(HUB_TOKEN_SECRET_ENV, "")
        _hub = HubPorts(
            preflights=StepFunctionsBuildStarter(os.environ.get(PREFLIGHT_STATE_MACHINE_ENV, "")),
            token=HubTokenWriter(secret) if secret else None,
            admin_import=os.environ.get(ADMIN_IMPORT_ENV, "").lower() == "true",
        )
    return _hub
