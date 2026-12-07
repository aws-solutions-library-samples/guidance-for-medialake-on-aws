"""Deliberately broken ``fake-local`` drivers: one per conformance check.

Each subclass breaks exactly the property its check exists for, in the way a real driver
plausibly would. ``test_conformance.py`` runs each check against its broken fake and
requires a :class:`ConformanceFailure`, so a check that stops checking fails CI.
"""

from __future__ import annotations

from typing import Any

from models.runtime.capability_policy import PolicyDecision, ProfileClass
from models.runtime.capability_policy import check as check_capabilities
from models.runtime.drivers.base import (
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    DrainResult,
    ImageKey,
    InvocationRequest,
    Location,
    Plan,
    PlanStep,
    Preflight,
    ProbeResult,
    QuotaCheck,
    QuotaCostAdapter,
    RegistryRow,
    RuntimeDriver,
    SubmitResult,
    TargetDescriptor,
    UpgradeResult,
)
from models.runtime.errors import DriverError, ErrorCode

from ..fake_local_driver import FAKE_DRIVER_ID, FakeLocalDriver, _Invocation

__all__ = ["BROKEN"]


class NondeterministicPlan(FakeLocalDriver):
    """Names carry a per-call counter: the same Deployment plans differently each time."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._calls = 0

    def _names(self, desired: DeploymentSpec, location: Location) -> dict[str, str]:
        self._calls += 1
        slug = f"{desired.display_slug}{self._calls}"
        return super()._names(desired.model_copy(update={"display_slug": slug}), location)


class CreatesBlindly(FakeLocalDriver):
    """Never checks whether a resource exists: a repeated provision creates again."""

    def _register_and_create(self, deployment_id: str, step: PlanStep) -> RegistryRow | None:
        row = RegistryRow(
            resource_type=step.registry_type or step.resource_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
        )
        self.cloud.register(row)
        self.cloud.create(step.resource_type, step.physical_name, dict(step.params))
        return row


class InMemoryProgress(FakeLocalDriver):
    """Idempotent only within one process: progress lives in memory, not in the cloud.

    A repeated provision on the same instance is fine; a new worker after a crash
    re-creates what the dead one already made.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._done: set[str] = set()

    def _register_and_create(self, deployment_id: str, step: PlanStep) -> RegistryRow | None:
        if step.physical_name in self._done:
            return None
        row = RegistryRow(
            resource_type=step.registry_type or step.resource_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
        )
        self.cloud.register(row)
        self.cloud.create(step.resource_type, step.physical_name, dict(step.params))
        self._done.add(step.physical_name)
        return row


class CreatesThenRegisters(FakeLocalDriver):
    """Creates first and registers after: a crash in between leaks an unregistered resource."""

    def _register_and_create(self, deployment_id: str, step: PlanStep) -> RegistryRow | None:
        if self.cloud.exists(step.physical_name):
            return None
        self.cloud.create(step.resource_type, step.physical_name, dict(step.params))
        row = RegistryRow(
            resource_type=step.registry_type or step.resource_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
        )
        self.cloud.register(row)
        return row


class DerivesAnArn(FakeLocalDriver):
    """Hands consumers a derived ARN instead of the recorded physical name."""

    def build_descriptor(self, deployment: DeploymentRecord, observed: Any) -> TargetDescriptor:
        d = super().build_descriptor(deployment, observed)
        arn = f"arn:aws:sagemaker:local:000000000000:endpoint/{d.endpoint_name}"
        return d.model_copy(update={"endpoint_name": arn})


class InPlaceUpgrade(FakeLocalDriver):
    """Points the endpoint at the new model before it exists, then reports it preserved."""

    def upgrade(self, deployment: DeploymentRecord, to_version: DeploymentSpec) -> UpgradeResult:
        names = self._names(to_version, self._locations[deployment.deployment_id])
        self.cloud.update(deployment.physical_names["endpoint"], model=names["model"])
        return super().upgrade(deployment, to_version)


class DrainsWithoutWaiting(FakeLocalDriver):
    """Stops routing and returns at once, cutting off requests still inside the TTL."""

    def drain(self, deployment: DeploymentRecord) -> DrainResult:
        endpoint = deployment.physical_names["endpoint"]
        if self.cloud.exists(endpoint):
            self.cloud.update(endpoint, routing="stopped")
        return DrainResult(drained=True, waited_seconds=0)


class NeverDeregisters(FakeLocalDriver):
    """Deletes the resources but leaves every registry row for the sweeper to chase."""

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        rows = [
            r
            for r in self.cloud.registry.values()
            if r.parent_entity_id == deployment.deployment_id
        ]
        for resource_type in self.cleanup.resource_types:
            for row in rows:
                if row.resource_type == resource_type:
                    self.cleanup.delete(row)
        return DeleteResult(deleted=[r.physical_id for r in rows], remaining_registry_rows=rows)


class ForgetsFailedDeletes(FakeLocalDriver):
    """Deregisters a resource whose delete failed: the partial delete reads as complete."""

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        result = super().delete(deployment)
        for row in result.remaining_registry_rows:
            self.cloud.deregister(row.resource_type, row.physical_id)
        return DeleteResult(deleted=result.deleted, remaining_registry_rows=[])


class AlwaysHealthy(FakeLocalDriver):
    """Probes healthy whatever the platform says, so routing never sheds a dead target."""

    def probe(self, deployment: DeploymentRecord) -> ProbeResult:
        return ProbeResult(health="healthy")


class _ReissuingInvocation(_Invocation):
    """A retried submit gets a new handle: the caller cannot tell it is the same job."""

    def __init__(self, cloud: Any) -> None:
        super().__init__(cloud)
        self._issued = 0

    def submit(
        self, deployment: DeploymentRecord, request: InvocationRequest, idempotency_key: str
    ) -> SubmitResult:
        result = super().submit(deployment, request, idempotency_key)
        if result.handle is None:
            return result
        self._issued += 1
        handle = result.handle.model_copy(update={"token": f"{result.handle.token}-{self._issued}"})
        return result.model_copy(update={"handle": handle})


class NonIdempotentSubmit(FakeLocalDriver):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._invocation = _ReissuingInvocation(self.cloud)


class _BlindQuota(QuotaCostAdapter):
    """Reports every quota as fine without reading it."""

    def preflight(self, location: Location, plan: Plan) -> Preflight:
        return Preflight(
            quota_checks=[
                QuotaCheck(service="fake", quota="endpoints", required=1, available=10, ok=True)
            ],
            cost="unpriced",
            latency="unknown",
        )


class IgnoresQuota(FakeLocalDriver):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._quota_cost = _BlindQuota()


class IgnoresAccelerator(FakeLocalDriver):
    """Never tells the capability policy which accelerator the config asks for."""

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        trimmed = {k: v for k, v in config.items() if k != "accelerator"}
        return super().validate(trimmed, location, profile, image_key)


class SkipsImageContract(FakeLocalDriver):
    """Validates the schema and capabilities but never the image contract."""

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        entry = self._registry.resolve(FAKE_DRIVER_ID, ">=1.0.0 <2.0.0")
        problems = self._registry.validate_config(entry, config)
        if problems:
            raise DriverError(ErrorCode.DRIVER_CONFIG_INVALID, "; ".join(problems))
        return check_capabilities(entry, profile, accelerator=config.get("accelerator"))


class OrphansOnCapacityFailure(FakeLocalDriver):
    """Creates first and registers only on success: a capacity failure leaves nothing
    registered, but the resource it reserved before failing is left behind."""

    def _register_and_create(self, deployment_id: str, step: PlanStep) -> RegistryRow | None:
        if self.cloud.exists(step.physical_name):
            return None
        if self.cloud.fail_all_creates:
            # The platform kept a half-made resource; this driver never registered it.
            self.cloud.resources[step.physical_name] = {"type": step.resource_type}
            raise RuntimeError(f"insufficient capacity for {step.physical_name}")
        return super()._register_and_create(deployment_id, step)


class TrustsTheDeleteCall(FakeLocalDriver):
    """Treats an accepted delete call as done: never checks the resource is gone."""

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        deleted: list[str] = []
        for (rtype, physical_id), row in list(self.cloud.registry.items()):
            if row.parent_entity_id != deployment.deployment_id:
                continue
            self._cleanup.delete(row)
            self.cloud.deregister(rtype, physical_id)
            deleted.append(physical_id)
        return DeleteResult(deleted=deleted, remaining_registry_rows=[])


#: check name → the broken fake that check must fail.
BROKEN: dict[str, type[RuntimeDriver]] = {
    "plan_determinism": NondeterministicPlan,
    "idempotent_provision": CreatesBlindly,
    "crash_resume": InMemoryProgress,
    "registry_before_create": CreatesThenRegisters,
    "descriptor_shape": DerivesAnArn,
    "upgrade_failure_keeps_previous": InPlaceUpgrade,
    "drain_respects_ttl": DrainsWithoutWaiting,
    "delete_leaves_no_registry_row": NeverDeregisters,
    "partial_delete_keeps_deploykey": ForgetsFailedDeletes,
    "probe_classification": AlwaysHealthy,
    "invocation_outcomes": NonIdempotentSubmit,
    "quota_refusal": IgnoresQuota,
    "capability_refusal": IgnoresAccelerator,
    "image_contract_refusal": SkipsImageContract,
    "capacity_failure_recovers": OrphansOnCapacityFailure,
    "stalled_delete_is_bounded": TrustsTheDeleteCall,
}
