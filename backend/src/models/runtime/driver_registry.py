"""The trusted runtime driver registry.

``extensions/model-runtime-drivers/registry.yaml`` is the only place a runtime driver is
declared. It is changed only by pull request, and nothing a package, catalog entry,
admin import or API request carries can add to it: those name a driver by
``{driver, driver_version, image_contract, architectures, config}`` and this module
resolves the reference against the registry.

Acceptance states and what each allows (the CI side of the table lives in
``backend/tests/models/runtime/test_registry_ci.py``):

============  ==============================================================
``future``    nothing: any reference is ``DRIVER_NOT_ACCEPTED``
``planned``   manifests and profiles may reference it; nothing installs on it
``experimental``  install only in a nonprod deployment that names it in
              ``models.runtime.experimental_drivers``
``accepted``  install in any deployment on a location that enables it
============  ==============================================================

The loader takes an injectable path. With none, it uses a copy bundled next to this
module (``_registry/registry.yaml``, written by a worker bundle build) when present,
otherwise the repository file — so the same code runs from a checkout, in CI and in a
Lambda bundle. No copy is checked in beside the module; the repository file is the
source of truth.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ConfigDict, Field, ValidationError, model_validator

from shared_utilities.models import SourceManifestModel

from .errors import DriverError, ErrorCode, RegistryError
from .semver import parse_range, parse_version

__all__ = [
    "ACCEPTANCE_STATES",
    "PROD_ENVIRONMENTS",
    "REGISTRY_API_VERSION",
    "REGISTRY_RELATIVE_PATH",
    "Acceptance",
    "Architecture",
    "DriverCapabilities",
    "DriverEntry",
    "DriverRegistry",
    "ImageContractDecl",
    "can_install",
    "can_reference",
    "default_registry_path",
    "is_nonprod",
    "load_registry",
    "require_install",
    "require_reference",
]

REGISTRY_API_VERSION = "medialake.model-runtime-drivers/v1"
REGISTRY_RELATIVE_PATH = Path("extensions/model-runtime-drivers/registry.yaml")

Acceptance = Literal["future", "planned", "experimental", "accepted"]
ACCEPTANCE_STATES: tuple[Acceptance, ...] = ("future", "planned", "experimental", "accepted")
Architecture = Literal["amd64", "arm64"]

#: ``environment`` values that are production, compared case-insensitively.
PROD_ENVIRONMENTS = frozenset({"prod", "production"})

_SLUG = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
_ADAPTER = re.compile(
    r"^\.?[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$"
)


class _Strict(SourceManifestModel):
    model_config = ConfigDict(strict=True, frozen=True)


# ---------------------------------------------------------------------------
# Capability declaration — the driver's declared ceilings, read by the policy
# ---------------------------------------------------------------------------


class InvocationCapabilities(_Strict):
    sync: bool
    async_: bool = Field(alias="async")
    max_request_bytes: int | None = Field(default=None, alias="maxRequestBytes", gt=0)
    max_runtime_seconds: int | None = Field(default=None, alias="maxRuntimeSeconds", gt=0)


class NetworkCapabilities(_Strict):
    modes: list[str] = Field(min_length=1)
    network_isolation: bool = Field(alias="networkIsolation")


class ArtifactCapabilities(_Strict):
    image: str
    bundle: str


class DriverCapabilities(_Strict):
    """What a driver can do. Keys are camelCase as written in the registry."""

    invocation: InvocationCapabilities
    accelerators: list[str] = Field(min_length=1)
    network: NetworkCapabilities
    scale_to_zero: bool | None = Field(default=None, alias="scaleToZero")
    architectures: list[Architecture] | None = None
    partitions: list[str] | None = None
    regions: str | list[str] | None = None
    cross_account: bool | None = Field(default=None, alias="crossAccount")
    artifacts: ArtifactCapabilities | None = None
    storage: dict[str, int | str] | None = None


class ImageContractDecl(_Strict):
    contract: str = Field(pattern=_SLUG)
    architectures: list[Architecture] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------


class DriverEntry(_Strict):
    """One driver version in the registry."""

    id: str = Field(pattern=_SLUG)
    version: str
    acceptance: Acceptance
    config_schema: str | None = None
    image_contracts: list[ImageContractDecl] = Field(default_factory=list)
    capabilities: DriverCapabilities
    #: ``module:Class``. A leading ``.`` is relative to the ``runtime`` package, which is
    #: how the production registry names ``drivers/<id>/``.
    control_adapter: str | None = None
    #: Repository path of the Models Service invocation adapter. Optional here;
    #: the registry CI check decides when it must exist.
    invocation_adapter: str | None = None

    @model_validator(mode="after")
    def _state_rules(self) -> DriverEntry:
        parse_version(self.version)
        if self.acceptance == "future":
            wired = [
                name
                for name in ("config_schema", "control_adapter", "invocation_adapter")
                if getattr(self, name) is not None
            ]
            if wired or self.image_contracts:
                raise ValueError(
                    f"{self.id}: a future driver is metadata only; it cannot declare "
                    f"{wired + (['image_contracts'] if self.image_contracts else [])}"
                )
            return self
        if self.config_schema is None:
            raise ValueError(f"{self.id}: a {self.acceptance} driver needs config_schema")
        if not self.image_contracts:
            raise ValueError(f"{self.id}: a {self.acceptance} driver needs image_contracts")
        major = parse_version(self.version)[0]
        expected = f"{self.id}/{major}.schema.json"
        if self.config_schema != expected:
            raise ValueError(f"{self.id}: config_schema must be {expected!r}")
        if self.acceptance in ("experimental", "accepted") and self.control_adapter is None:
            raise ValueError(f"{self.id}: a {self.acceptance} driver needs control_adapter")
        if self.control_adapter is not None and not _ADAPTER.match(self.control_adapter):
            raise ValueError(f"{self.id}: control_adapter must be 'module:Class'")
        declared = self.capabilities.architectures
        contracts = [c.contract for c in self.image_contracts]
        if len(set(contracts)) != len(contracts):
            raise ValueError(f"{self.id}: an image contract is declared twice")
        for decl in self.image_contracts:
            if declared is not None and not set(decl.architectures) <= set(declared):
                raise ValueError(
                    f"{self.id}: image contract {decl.contract} names architectures "
                    f"outside capabilities.architectures {list(declared)}"
                )
        return self

    def contract(self, name: str) -> ImageContractDecl | None:
        return next((c for c in self.image_contracts if c.contract == name), None)

    @property
    def label(self) -> str:
        return f"{self.id}@{self.version}"


class _RegistryFile(_Strict):
    api_version: Literal["medialake.model-runtime-drivers/v1"]
    drivers: list[DriverEntry] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Acceptance checks
# ---------------------------------------------------------------------------


def is_nonprod(environment: str) -> bool:
    return environment.strip().lower() not in PROD_ENVIRONMENTS


def can_reference(entry: DriverEntry) -> bool:
    """Manifests, profiles and requests may name ``planned`` drivers and above."""
    return entry.acceptance != "future"


def can_install(
    entry: DriverEntry, environment: str, experimental_drivers: Collection[str] = ()
) -> bool:
    """Whether a Deployment may be installed on ``entry`` in this deployment.

    ``experimental_drivers`` is ``models.runtime.experimental_drivers``: the driver IDs a
    nonprod deployment has opted into.
    """
    if entry.acceptance == "accepted":
        return True
    if entry.acceptance == "experimental":
        return is_nonprod(environment) and entry.id in set(experimental_drivers)
    return False


def require_reference(entry: DriverEntry) -> None:
    if not can_reference(entry):
        raise DriverError(
            ErrorCode.DRIVER_NOT_ACCEPTED,
            f"driver {entry.label} is {entry.acceptance}; it cannot be referenced",
        )


def require_install(
    entry: DriverEntry, environment: str, experimental_drivers: Collection[str] = ()
) -> None:
    if can_install(entry, environment, experimental_drivers):
        return
    if entry.acceptance == "experimental":
        why = (
            f"experimental drivers install only in a nonprod deployment that names "
            f"{entry.id!r} in models.runtime.experimental_drivers (environment "
            f"{environment!r})"
        )
    else:
        why = f"a {entry.acceptance} driver cannot be installed"
    raise DriverError(ErrorCode.DRIVER_NOT_ACCEPTED, f"driver {entry.label}: {why}")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class DriverRegistry:
    """A loaded registry. ``root`` is the directory config schema paths resolve against."""

    def __init__(self, entries: tuple[DriverEntry, ...], root: Path) -> None:
        seen: set[tuple[str, str]] = set()
        for e in entries:
            key = (e.id, e.version)
            if key in seen:
                raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{e.label} is declared twice")
            seen.add(key)
        self.entries = entries
        self.root = root
        self._schemas: dict[str, dict[str, Any]] = {}

    @property
    def driver_ids(self) -> frozenset[str]:
        return frozenset(e.id for e in self.entries)

    def versions(self, driver_id: str) -> list[DriverEntry]:
        return sorted(
            (e for e in self.entries if e.id == driver_id), key=lambda e: parse_version(e.version)
        )

    def resolve(self, driver_id: str, version_range: str) -> DriverEntry:
        """The highest registered version of ``driver_id`` inside ``version_range``."""
        candidates = self.versions(driver_id)
        if not candidates:
            raise DriverError(ErrorCode.DRIVER_UNKNOWN, f"no driver {driver_id!r} in the registry")
        try:
            rng = parse_range(version_range)
        except ValueError as exc:
            raise DriverError(ErrorCode.DRIVER_VERSION_UNSATISFIED, str(exc)) from exc
        inside = [e for e in candidates if rng.contains(e.version)]
        if not inside:
            raise DriverError(
                ErrorCode.DRIVER_VERSION_UNSATISFIED,
                f"no registered {driver_id} version satisfies {version_range!r} "
                f"(registered: {[e.version for e in candidates]})",
            )
        return inside[-1]

    def config_schema(self, entry: DriverEntry) -> dict[str, Any]:
        """The driver's config JSON schema, checked against the 2020-12 meta-schema."""
        if entry.config_schema is None:
            raise DriverError(
                ErrorCode.DRIVER_NOT_ACCEPTED, f"driver {entry.label} declares no config schema"
            )
        cached = self._schemas.get(entry.config_schema)
        if cached is not None:
            return cached
        path = self.root / entry.config_schema
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RegistryError(
                ErrorCode.REGISTRY_INVALID, f"{entry.label}: cannot read {path.name}: {exc}"
            ) from exc
        from jsonschema import Draft202012Validator  # noqa: PLC0415 — optional at import
        from jsonschema.exceptions import SchemaError  # noqa: PLC0415

        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise RegistryError(
                ErrorCode.REGISTRY_INVALID,
                f"{entry.label}: {entry.config_schema} is not a valid JSON schema: {exc.message}",
            ) from exc
        self._schemas[entry.config_schema] = schema
        return schema

    def validate_config(self, entry: DriverEntry, config: dict[str, Any]) -> list[str]:
        """Every way ``config`` fails the driver's schema, as ``path: message`` strings."""
        from jsonschema import Draft202012Validator  # noqa: PLC0415

        validator = Draft202012Validator(self.config_schema(entry))
        errors = sorted(validator.iter_errors(config), key=lambda e: list(e.absolute_path))
        return [
            f"{'.'.join(str(p) for p in err.absolute_path) or '<config>'}: {err.message}"
            for err in errors
        ]


def default_registry_path() -> Path:
    bundled = Path(__file__).resolve().parent / "_registry" / "registry.yaml"
    if bundled.is_file():
        return bundled
    for parent in Path(__file__).resolve().parents:
        candidate = parent / REGISTRY_RELATIVE_PATH
        if candidate.is_file():
            return candidate
    raise RegistryError(
        ErrorCode.REGISTRY_INVALID,
        f"no driver registry: neither a bundled copy nor {REGISTRY_RELATIVE_PATH} was found",
    )


@lru_cache(maxsize=8)
def _load(path: str) -> DriverRegistry:
    p = Path(path)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"cannot read {p}: {exc}") from exc
    try:
        parsed = _RegistryFile.model_validate(data)
    except ValidationError as exc:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{p}: {exc}") from exc
    return DriverRegistry(tuple(parsed.drivers), p.parent)


def load_registry(path: Path | str | None = None) -> DriverRegistry:
    """Load (and cache per path) a driver registry. ``None`` uses :func:`default_registry_path`."""
    resolved = Path(path) if path is not None else default_registry_path()
    return _load(str(resolved.resolve()))
