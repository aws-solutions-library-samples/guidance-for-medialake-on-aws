"""The fake-cloud base every driver's conformance fake builds on.

A driver's fake cloud models its platform's API: SageMaker for ``sagemaker-async``, Lambda
for ``lambda-container``, an in-memory resource map for ``fake-local``. What the suite needs
from all of them is the same bookkeeping and the same failure injection, so it lives here:

* ``calls``: the ``(op, name)`` event log. The checks read ``register``, ``create``,
  ``update``, ``delete``, ``deregister`` and ``sleep`` from it.
* ``mutations`` and ``crash_before``: call :meth:`_mutate` before every mutating API call.
  The suite crashes the worker before mutation *n* with :class:`SimulatedCrash`.
* ``enforce_registration``: :meth:`_require_row` refuses a create with no registry row
  (AGENTS.md backend rule 17). The suite turns it off to prove its own ordering check.
* ``fail_all_creates`` (capacity everywhere), ``fail_delete`` (named deletes fail),
  ``stall_delete`` (the platform accepts the delete but the resource never goes) and
  ``endpoint_quota``.
* :meth:`sleep` and ``clock_seconds``: the only clock a driver may wait on. A driver that
  keeps waiting past ``max_wait_seconds`` is stopped with :class:`SimulatedHang`.

A fake subclasses :class:`FakeCloudBase` as a dataclass and reads these fields in its API
methods. Nothing here talks to AWS.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from models.runtime.drivers.base import RegistryRow

__all__ = [
    "MAX_WAIT_SECONDS",
    "FakeCloudBase",
    "RegistryBeforeCreateViolation",
    "SimulatedCrash",
    "SimulatedHang",
]

#: How long a driver may wait in one call before the fake treats it as hung. A real worker
#: is a Lambda with a 15-minute ceiling; six hours is far past any bound a driver should use.
MAX_WAIT_SECONDS = 6 * 3600


class RegistryBeforeCreateViolation(AssertionError):
    """A resource was created without a registry row (AGENTS.md backend rule 17)."""


class SimulatedCrash(BaseException):  # noqa: N818 - a process death, not an error
    """The worker died before a cloud mutation ("crash between every step").

    A ``BaseException`` so no driver ``except Exception`` can swallow it: a real crash is
    not an error the driver gets to handle.
    """


class SimulatedHang(BaseException):  # noqa: N818 - the worker's own timeout, not an error
    """The driver waited past :data:`MAX_WAIT_SECONDS`: a real worker would time out."""


@dataclass(kw_only=True)
class FakeCloudBase:
    """Bookkeeping and failure injection shared by every driver's fake cloud."""

    registry: dict[tuple[str, str], RegistryRow] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    #: refuse a create that has no registry row
    enforce_registration: bool = True
    #: every create fails, as when the platform has no capacity anywhere
    fail_all_creates: bool = False
    #: physical names whose delete fails
    fail_delete: set[str] = field(default_factory=set)
    #: physical names whose delete is accepted but never completes
    stall_delete: set[str] = field(default_factory=set)
    endpoint_quota: int = 10
    #: routing TTL a drain must wait out after it stops new routes
    route_ttl_seconds: int = 60
    #: fake wall clock, advanced only by :meth:`sleep`
    clock_seconds: int = 0
    max_wait_seconds: int = MAX_WAIT_SECONDS
    #: mutations performed so far, and the mutation index before which to crash
    mutations: int = 0
    crash_before: int | None = None

    def _mutate(self) -> None:
        """Count one mutating call, or crash before it."""
        if self.crash_before is not None and self.mutations >= self.crash_before:
            self.crash_before = None
            raise SimulatedCrash(f"crashed before mutation {self.mutations}")
        self.mutations += 1

    def sleep(self, seconds: int) -> None:
        """The driver's only way to wait: advances the fake clock, never real time."""
        self.calls.append(("sleep", str(seconds)))
        self.clock_seconds += int(seconds)
        if self.clock_seconds > self.max_wait_seconds:
            raise SimulatedHang(f"still waiting after {self.clock_seconds} s")

    def _require_row(self, resource_type: str, name: str) -> None:
        if self.enforce_registration and (resource_type, name) not in self.registry:
            raise RegistryBeforeCreateViolation(
                f"{resource_type} {name} created before registration"
            )

    def resource_names(self) -> set[str]:
        """Every resource the fake holds, by physical name. Each fake overrides it."""
        raise NotImplementedError
