"""``sagemaker-async`` refinements of the driver value types.

Each subclass IS the base type (the conformance suite and the worker read the base
fields), and adds what this driver knows that the shared shape has no field for:

* :class:`SageMakerObserved` — the endpoint's status and ``EndpointConfigName``, the
  capacity classification of a failure (``waiting_for_capacity`` vs ``failed``),
  and which planned resources exist, so ``plan`` emits only what is missing.
* :class:`SageMakerProvisionResult` — steps deferred until the endpoint is
  ``InService`` and the provisioning deadline (timeout + 30 min).
* :class:`SageMakerUpgradeResult` — the upgrade state (``pending``, ``applied``,
  ``rolled_back`` with ``UPGRADE_ROLLED_BACK``, ``failed``) and the old (or abandoned)
  model and endpoint config rows to delete after the drain window.
* :class:`SageMakerDrainResult` — the in-flight bound the worker waits out.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..base import DrainResult, Observed, ProvisionResult, RegistryRow, UpgradeResult
from .classify import FailureKind

__all__ = [
    "SageMakerDrainResult",
    "SageMakerObserved",
    "SageMakerProvisionResult",
    "SageMakerUpgradeResult",
    "UpgradeState",
]

UpgradeState = Literal["pending", "applied", "rolled_back", "failed"]


class SageMakerObserved(Observed):
    endpoint_status: str | None = None
    endpoint_config_name: str | None = None
    failure_kind: FailureKind | None = None
    #: A ``Creating`` endpoint that started no instance within its launch deadline: a
    #: ``waiting_for_capacity`` failure the dispatcher also deletes the endpoint for.
    capacity_stall: bool = False
    #: Physical names of planned resources that exist (a ``Failed`` endpoint does not count).
    present: list[str] = Field(default_factory=list)
    #: Every scaling policy of the plan exists.
    policies_present: bool = False


class SageMakerProvisionResult(ProvisionResult):
    #: Step physical names not run yet because the endpoint is not ``InService``.
    deferred: list[str] = Field(default_factory=list)
    provisioning_deadline_seconds: int | None = Field(default=None, gt=0)


class SageMakerUpgradeResult(UpgradeResult):
    state: UpgradeState
    error_code: str | None = None
    reason: str | None = None
    #: Rows to delete through the cleanup adapter after the drain window.
    deferred_cleanup: list[RegistryRow] = Field(default_factory=list)


class SageMakerDrainResult(DrainResult):
    in_flight_bound_seconds: int = Field(ge=0)
    #: TTL + in-flight bound: the earliest time ``delete`` may run after drain started.
    drain_bound_seconds: int = Field(ge=0)
