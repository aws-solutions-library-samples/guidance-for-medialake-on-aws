"""``lambda-container`` refinements of the driver value types.

* :class:`LambdaObserved` — the function's ``State`` and ``LastUpdateStatus``, the version
  and description the ``live`` alias serves, its reserved concurrency and which planned
  resources exist, so ``plan`` emits only what is missing.
* :class:`LambdaProvisionResult` — steps deferred until the function is ``Active`` and the
  provisioning deadline the worker waits to.
* :class:`LambdaUpgradeResult` — the same upgrade states the deploy worker reads from
  ``sagemaker-async`` (``pending``, ``applied``, ``rolled_back``, ``failed``).
* :class:`LambdaDrainResult` — the in-flight bound (the function timeout).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..base import DrainResult, Observed, ProvisionResult, RegistryRow, UpgradeResult

__all__ = [
    "LambdaDrainResult",
    "LambdaObserved",
    "LambdaProvisionResult",
    "LambdaUpgradeResult",
    "UpgradeState",
]

UpgradeState = Literal["pending", "applied", "rolled_back", "failed"]


class LambdaObserved(Observed):
    state: str | None = None
    last_update_status: str | None = None
    #: The version number and description the ``live`` alias points at.
    live_version: str | None = None
    live_description: str | None = None
    reserved_concurrency: int | None = None
    present: list[str] = Field(default_factory=list)


class LambdaProvisionResult(ProvisionResult):
    deferred: list[str] = Field(default_factory=list)
    provisioning_deadline_seconds: int | None = Field(default=None, gt=0)


class LambdaUpgradeResult(UpgradeResult):
    state: UpgradeState
    error_code: str | None = None
    reason: str | None = None
    deferred_cleanup: list[RegistryRow] = Field(default_factory=list)


class LambdaDrainResult(DrainResult):
    in_flight_bound_seconds: int = Field(ge=0)
    drain_bound_seconds: int = Field(ge=0)
