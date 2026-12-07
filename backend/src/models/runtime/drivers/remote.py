"""Running a driver in a location from home.

Home stays the authority: the deploy worker's state machine is unchanged, and for a Deployment
outside home it is handed a :class:`RemoteDriver`. Each platform operation (``plan``,
``provision``, ``observe``, ...) is sent, through the home location worker and the location
role, to the location agent, which runs **the same driver code from the same registry version**
with the location's own settings (its execution role, subnets, topics, buckets and registry
table) and returns the result. The checks that need no platform call (``validate``) run in home
on a local instance of the same driver.

Arguments and results are the driver's own pydantic values, sent as
``{"type": <class name>, "json": <model_dump_json>}`` and read back with
``model_validate_json``, so a ``SageMakerObserved`` stays one through ``plan``. Only the types in
:data:`TYPES` and the methods in :data:`METHODS` cross the boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

from ..capability_policy import PolicyDecision, ProfileClass
from ..errors import DriverError, ErrorCode, RuntimeModelError
from .base import (
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    DrainResult,
    ImageKey,
    Location,
    Observed,
    Plan,
    ProbeResult,
    ProvisionResult,
    RegistryRow,
    RuntimeDriver,
    TargetDescriptor,
    UpgradeResult,
)
from .sagemaker_async.results import (
    SageMakerDrainResult,
    SageMakerObserved,
    SageMakerProvisionResult,
    SageMakerUpgradeResult,
)

__all__ = [
    "METHODS",
    "TYPES",
    "RemoteDriver",
    "RemoteDriverError",
    "decode",
    "encode",
    "run_request",
]

TYPES: dict[str, type[BaseModel]] = {
    cls.__name__: cls
    for cls in (
        Location,
        DeploymentSpec,
        DeploymentRecord,
        Observed,
        Plan,
        RegistryRow,
        ProvisionResult,
        TargetDescriptor,
        UpgradeResult,
        DrainResult,
        DeleteResult,
        ProbeResult,
        SageMakerObserved,
        SageMakerProvisionResult,
        SageMakerUpgradeResult,
        SageMakerDrainResult,
    )
}
#: method → its positional argument names, in order.
METHODS: dict[str, tuple[str, ...]] = {
    "plan": ("desired", "observed", "location"),
    "provision": ("plan",),
    "observe": ("deployment",),
    "build_descriptor": ("deployment", "observed"),
    "upgrade": ("deployment", "to_version"),
    "upgrade_outcome": ("deployment", "to_version"),
    "drain": ("deployment",),
    "delete": ("deployment",),
    "probe": ("deployment",),
    "delete_rows": ("rows",),
}
#: The agent's endpoint wait must end inside its own 300 s timeout.
AGENT_ENDPOINT_DELETE_TIMEOUT_SECONDS = 240


class RemoteDriverError(RuntimeError):
    """The location could not run the operation (transport, unknown type, refused request)."""


def encode(value: Any) -> Any:
    if isinstance(value, BaseModel):
        name = type(value).__name__
        if name not in TYPES:
            raise RemoteDriverError(f"{name} does not cross the location boundary")
        return {"type": name, "json": value.model_dump_json()}
    if isinstance(value, (list, tuple)):
        return {"list": [encode(v) for v in value]}
    raise RemoteDriverError(f"cannot send a {type(value).__name__}")


def decode(raw: Any) -> Any:
    if not isinstance(raw, Mapping):
        raise RemoteDriverError("malformed value")
    if "list" in raw:
        return [decode(v) for v in raw["list"]]
    cls = TYPES.get(str(raw.get("type")))
    if cls is None or not isinstance(raw.get("json"), str):
        raise RemoteDriverError(f"unknown type {raw.get('type')!r}")
    return cls.model_validate_json(raw["json"])


# ── location side ─────────────────────────────────────────────────────────────


def _location_driver(
    driver_id: str, driver_version: str, location_id: str, environ: Mapping[str, str]
):
    """The registry's driver for ``(id, version)``, configured from the agent's environment."""
    from ..driver_registry import load_registry  # noqa: PLC0415 - agent-only path
    from .registry_dispatch import import_control_adapter  # noqa: PLC0415

    entry = load_registry().resolve(driver_id, driver_version)
    cls = import_control_adapter(entry)
    if driver_id != "sagemaker-async":
        raise DriverError(
            ErrorCode.DRIVER_NOT_ACCEPTED, f"{driver_id} does not run outside home yet"
        )
    from .sagemaker_async.settings import SageMakerAsyncSettings  # noqa: PLC0415

    settings = replace(
        SageMakerAsyncSettings.from_env(environ),
        location_id=location_id,
        io_root=environ.get("MODELCTL_IO_ROOT") or "models-io",
    )
    return cls(
        settings=settings,
        environ=environ,
        endpoint_delete_timeout_seconds=AGENT_ENDPOINT_DELETE_TIMEOUT_SECONDS,
    )


def run_request(
    request: Mapping[str, Any],
    *,
    location_id: str,
    environ: Mapping[str, str],
    driver_factory: Callable[[str, str, str, Mapping[str, str]], Any] = _location_driver,
) -> dict[str, Any]:
    """Run one driver method for home; ``{"value": ...}`` or ``{"error": {code, message}}``."""
    method = request.get("method")
    if method not in METHODS:
        return {"error": {"code": "METHOD_NOT_ALLOWED", "message": str(method)}}
    try:
        args = request.get("args") or {}
        values = [decode(args[name]) for name in METHODS[str(method)]]
        location_arg = values[METHODS[str(method)].index("location")] if method == "plan" else None
        if location_arg is not None and location_arg.location_id != location_id:
            raise DriverError(
                ErrorCode.PLACEMENT_INVALID,
                f"this agent runs {location_id!r}, not {location_arg.location_id!r}",
            )
        driver = driver_factory(
            str(request.get("driverId")), str(request.get("driverVersion")), location_id, environ
        )
        return {"value": encode(getattr(driver, str(method))(*values))}
    except RuntimeModelError as exc:
        return {"error": {"code": exc.code.value, "message": exc.message, "driver": True}}
    except (RemoteDriverError, KeyError, ValueError) as exc:
        return {"error": {"code": "INVALID_REQUEST", "message": str(exc)[:1000]}}
    except Exception as exc:  # noqa: BLE001 - reported to home, which classifies it
        return {
            "error": {"code": "DRIVER_RAISED", "message": f"{type(exc).__name__}: {exc}"[:2000]}
        }


# ── home side ─────────────────────────────────────────────────────────────────


class RemoteDriver(RuntimeDriver):
    """A driver whose platform operations run in a location's agent.

    ``local`` is a home instance of the same driver class, used only for the pure ``validate``;
    ``call`` sends one request to the location (through the home location worker) and returns
    the agent's ``{"value"}`` or ``{"error"}``.
    """

    def __init__(
        self,
        *,
        local: RuntimeDriver,
        driver_version: str,
        location: Location,
        call: Callable[[dict[str, Any]], Mapping[str, Any]],
        gateway: Mapping[str, str] | None = None,
    ) -> None:
        self._local = local
        self.driver_id = local.driver_id  # type: ignore[misc]
        self._version = driver_version
        self._location = location
        self._call = call
        self._gateway = dict(gateway) if gateway else None

    def _remote(self, method: str, *values: Any) -> Any:
        names = METHODS[method]
        out = self._call(
            {
                "driverId": self.driver_id,
                "driverVersion": self._version,
                "method": method,
                "args": {name: encode(v) for name, v in zip(names, values, strict=True)},
            }
        )
        error = out.get("error")
        if error:
            code, message = str(error.get("code")), str(error.get("message"))
            if error.get("driver") and code in {c.value for c in ErrorCode}:
                raise DriverError(ErrorCode(code), f"[{self._location.location_id}] {message}")
            raise RemoteDriverError(f"[{self._location.location_id}] {code}: {message}")
        return decode(out["value"])

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        return self._local.validate(config, location, profile, image_key)

    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan:
        return self._remote("plan", desired, observed, location)

    def provision(self, plan: Plan) -> ProvisionResult:
        return self._remote("provision", plan)

    def observe(self, deployment: DeploymentRecord) -> Observed:
        return self._remote("observe", deployment)

    def build_descriptor(
        self, deployment: DeploymentRecord, observed: Observed
    ) -> TargetDescriptor:
        """The location's descriptor, plus the gateway home invokes it through."""
        descriptor = self._remote("build_descriptor", deployment, observed)
        if self._gateway:
            descriptor = descriptor.model_copy(update={"gateway": dict(self._gateway)})
        return descriptor

    def upgrade(self, deployment: DeploymentRecord, to_version: DeploymentSpec) -> UpgradeResult:
        return self._remote("upgrade", deployment, to_version)

    def upgrade_outcome(
        self, deployment: DeploymentRecord, to_version: DeploymentSpec
    ) -> UpgradeResult:
        return self._remote("upgrade_outcome", deployment, to_version)

    def drain(self, deployment: DeploymentRecord) -> DrainResult:
        return self._remote("drain", deployment)

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        return self._remote("delete", deployment)

    def probe(self, deployment: DeploymentRecord) -> ProbeResult:
        return self._remote("probe", deployment)

    def delete_rows(self, rows: Sequence[RegistryRow]) -> list[RegistryRow]:
        return self._remote("delete_rows", list(rows))

    @property
    def invocation(self):  # noqa: ANN201 - invocation runs through the location gateway
        raise RemoteDriverError("remote invocation goes through the location gateway")

    @property
    def cleanup(self):  # noqa: ANN201
        raise RemoteDriverError("cleanup listing runs in the location agent")

    @property
    def quota_cost(self):  # noqa: ANN201
        raise RemoteDriverError("quota and cost run in the location agent")
