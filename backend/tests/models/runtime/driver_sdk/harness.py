"""What the conformance suite needs from a driver under test.

A harness pairs one registered driver with a **fake cloud** it can observe and break.
The checks never reach into a cloud directly: they read registry rows, resource names,
the mutation event log and a fake clock through the harness, and inject failures (crash
before the n-th mutation, capacity, failed and stalled deletes, exhausted quota, a broken
resource, a lost invocation answer) through it.

When the fake cloud is a :class:`~.fake_cloud.FakeCloudBase`, every observation and most
injection methods have working defaults here. A new driver's harness then writes only
what is specific to it: :meth:`new_cloud`, :meth:`driver`, :meth:`spec`,
:meth:`break_deployment`, :meth:`lose_next_submit_answer` and
:meth:`capability_refused_config` (see ``extensions/model-runtime-drivers/CONTRIBUTING.md``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, ClassVar

from models.runtime.capability_policy import ProfileClass
from models.runtime.driver_registry import DriverEntry
from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
    Location,
    Plan,
    RegistryRow,
    RuntimeDriver,
)

from .fake_cloud import SimulatedCrash

__all__ = [
    "ARCHITECTURES",
    "ConformanceFailure",
    "ConformanceHarness",
    "expect",
    "guard",
]

ARCHITECTURES: tuple[str, ...] = ("amd64", "arm64")


class ConformanceFailure(AssertionError):
    """A driver violated a conformance property."""


def expect(condition: object, message: str) -> None:
    """Fail the current check with ``message`` unless ``condition`` holds."""
    if not condition:
        raise ConformanceFailure(message)


@contextmanager
def guard(what: str) -> Iterator[None]:
    """Turn an unexpected driver exception into a conformance failure naming the step.

    A simulated crash is a ``BaseException`` and passes through untouched.
    """
    try:
        yield
    except ConformanceFailure:
        raise
    except Exception as exc:  # noqa: BLE001 — any driver error here is a conformance failure
        raise ConformanceFailure(f"{what} raised {type(exc).__name__}: {exc}") from exc


class ConformanceHarness(ABC):
    """One driver ID under test, with its fake cloud."""

    driver_id: ClassVar[str]
    #: The registry entry under test (capability ceilings are read from it).
    entry: DriverEntry
    location: Location
    profile: ProfileClass = "package"
    image_key: ImageKey
    #: A config the driver's schema and the capability policy accept.
    config: dict[str, Any]
    #: The exception the fake cloud raises to simulate a crash.
    crash_type: ClassVar[type[BaseException]] = SimulatedCrash

    # -- driver -------------------------------------------------------------------

    @abstractmethod
    def new_cloud(self, *, enforce_registration: bool = True) -> Any:
        """A fresh, empty fake cloud.

        ``enforce_registration=False`` lets a create without a registry row through, so
        the suite's own ordering check (not the cloud) is what catches the driver.
        """

    @abstractmethod
    def driver(self, cloud: Any) -> RuntimeDriver:
        """A NEW driver instance over ``cloud`` (a fresh worker, as after a crash)."""

    @abstractmethod
    def spec(self, version: str = "1.0.0", **overrides: Any) -> DeploymentSpec: ...

    def record(self, spec: DeploymentSpec, plan: Plan) -> DeploymentRecord:
        """The Deployment record, with the physical names written before creation."""
        return DeploymentRecord(
            **spec.model_dump(),
            location_id=self.location.location_id,
            physical_names=dict(plan.physical_names),
        )

    # -- observation (defaults read a FakeCloudBase) ----------------------------------

    def registry_rows(self, cloud: Any) -> list[RegistryRow]:
        return list(cloud.registry.values())

    def resource_names(self, cloud: Any) -> set[str]:
        return set(cloud.resource_names())

    def events(self, cloud: Any) -> list[tuple[str, str]]:
        """``(op, name)`` in order; ops include ``register``, ``create``, ``update``,
        ``delete``, ``deregister`` and ``sleep`` (whose name is the seconds slept)."""
        return list(cloud.calls)

    def mutations(self, cloud: Any) -> int:
        """How many mutating cloud calls have been made (the crash-point counter)."""
        return int(cloud.mutations)

    def clock_seconds(self, cloud: Any) -> int:
        return int(cloud.clock_seconds)

    def route_ttl_seconds(self, cloud: Any) -> int:
        return int(cloud.route_ttl_seconds)

    # -- failure injection (defaults set FakeCloudBase knobs) --------------------------

    def crash_before_mutation(self, cloud: Any, index: int) -> None:
        """Raise :attr:`crash_type` instead of performing mutation number ``index``."""
        cloud.crash_before = index

    def fail_all_creates(self, cloud: Any, on: bool) -> None:
        cloud.fail_all_creates = on

    def fail_delete(self, cloud: Any, physical_id: str) -> None:
        cloud.fail_delete.add(physical_id)

    def stall_delete(self, cloud: Any, physical_id: str) -> None:
        """The platform accepts the delete of ``physical_id`` but the resource never goes."""
        cloud.stall_delete.add(physical_id)

    def clear_delete_failures(self, cloud: Any) -> None:
        cloud.fail_delete.clear()
        cloud.stall_delete.clear()

    def exhaust_quota(self, cloud: Any) -> None:
        cloud.endpoint_quota = 0

    @abstractmethod
    def break_deployment(self, cloud: Any, record: DeploymentRecord) -> None:
        """Damage a ready Deployment out of band so ``observe`` sees it ``failed``."""

    @abstractmethod
    def lose_next_submit_answer(self, driver: RuntimeDriver) -> None:
        """The next submit reaches the platform but its answer is lost (``ambiguous``)."""

    # -- refusal cases ---------------------------------------------------------------

    @abstractmethod
    def capability_refused_config(self) -> dict[str, Any]:
        """A schema-valid config that the capability policy must refuse."""

    def capability_refused_case(self) -> tuple[dict[str, Any], ProfileClass]:
        """The config and profile class ``check_capability_refusal`` validates.

        Defaults to :meth:`capability_refused_config` on the harness profile. A driver whose
        every schema-valid config meets the baseline (``lambda-container``) is refused by a
        stricter profile class instead.
        """
        return self.capability_refused_config(), self.profile

    def undeclared_image_keys(self) -> list[ImageKey]:
        """Every ``(contract, architecture)`` the registry entry does NOT declare."""
        declared = {(c.contract, a) for c in self.entry.image_contracts for a in c.architectures}
        contracts = {c.contract for c in self.entry.image_contracts} | {"not-a-contract-v1"}
        return [
            ImageKey(contract=c, architecture=a)
            for c in sorted(contracts)
            for a in ARCHITECTURES
            if (c, a) not in declared
        ]
