"""``fake-local`` — the test-only runtime driver, against an in-memory fake cloud.

Registered ONLY in ``fixtures/registry.yaml``; ``test_registry_ci.py`` fails if it ever
appears in ``extensions/model-runtime-drivers/registry.yaml``. It exists so the driver
interface, and the routing / placement / location tests that should not depend on
SageMaker or Lambda, have a real implementation to run against.

The fake cloud enforces the property AGENTS.md backend rule 17 makes mandatory for every
real driver: a resource can only be created once its registry row exists
(:class:`RegistryBeforeCreateViolation` otherwise), so a driver that creates first and
registers after fails loudly instead of leaking.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, ClassVar

from models.runtime.capability_policy import PolicyDecision, ProfileClass
from models.runtime.driver_registry import DriverRegistry, load_registry
from models.runtime.drivers.base import (
    Capacity,
    CleanupAdapter,
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    DrainResult,
    ImageKey,
    InvocationAdapter,
    InvocationHandle,
    InvocationOutput,
    InvocationRequest,
    InvocationStatus,
    Location,
    Observed,
    Plan,
    PlanStep,
    Preflight,
    ProbeResult,
    ProvisionResult,
    QuotaCheck,
    QuotaCostAdapter,
    RegistryRow,
    RuntimeDriver,
    SubmitResult,
    TargetDescriptor,
    UpgradeResult,
    check_driver_use,
    endpoint_base_name,
)

from .driver_sdk.fake_cloud import (  # noqa: F401 - the two errors are re-exported
    FakeCloudBase,
    RegistryBeforeCreateViolation,
    SimulatedCrash,
)
from .paths import TEST_REGISTRY

FAKE_DRIVER_ID = "fake-local"
TEST_IMAGE_CONTRACT = "test-local-v1"
FAKE_MODEL = "fake_model"
FAKE_ENDPOINT = "fake_endpoint"


class FakeCloudError(RuntimeError):
    pass


@dataclass(kw_only=True)
class FakeCloud(FakeCloudBase):
    """Resources by physical name, and the runtime-resource registry rows.

    The bookkeeping and failure injection come from the driver SDK's
    :class:`~.driver_sdk.fake_cloud.FakeCloudBase`.
    """

    resources: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: physical names whose next create fails (capacity)
    fail_create: set[str] = field(default_factory=set)
    route_ttl_seconds: int = 30

    def resource_names(self) -> set[str]:
        return set(self.resources)

    def register(self, row: RegistryRow) -> None:
        self._mutate()
        self.calls.append(("register", row.physical_id))
        self.registry[(row.resource_type, row.physical_id)] = row

    def deregister(self, resource_type: str, physical_id: str) -> None:
        self._mutate()
        self.calls.append(("deregister", physical_id))
        self.registry.pop((resource_type, physical_id), None)

    def create(self, resource_type: str, name: str, params: dict[str, Any]) -> None:
        self._mutate()
        self._require_row(resource_type, name)
        if self.fail_all_creates:
            raise FakeCloudError(f"insufficient capacity for {name}")
        if name in self.fail_create:
            self.fail_create.discard(name)
            raise FakeCloudError(f"insufficient capacity for {name}")
        if name in self.resources:
            raise FakeCloudError(f"{name} already exists")
        self.calls.append(("create", name))
        self.resources[name] = {"type": resource_type, **params}

    def update(self, name: str, **params: Any) -> None:
        self._mutate()
        self.calls.append(("update", name))
        self.resources[name].update(params)

    def delete(self, name: str) -> None:
        self._mutate()
        if name in self.fail_delete:
            raise FakeCloudError(f"delete of {name} failed")
        self.calls.append(("delete", name))
        if name in self.stall_delete:
            return  # accepted, but the resource stays
        self.resources.pop(name, None)

    def exists(self, name: str) -> bool:
        return name in self.resources


def _content_hash(spec: DeploymentSpec) -> str:
    material = json.dumps(
        {"version": spec.version, "image": spec.image_uri, "config": spec.config}, sort_keys=True
    )
    return hashlib.sha256(material.encode()).hexdigest()[:8]


class _Cleanup(CleanupAdapter):
    resource_types: ClassVar[tuple[str, ...]] = (FAKE_ENDPOINT, FAKE_MODEL)

    def __init__(self, cloud: FakeCloud) -> None:
        self._cloud = cloud

    def delete(self, row: RegistryRow) -> None:
        self._cloud.delete(row.physical_id)

    def exists(self, row: RegistryRow) -> bool:
        return self._cloud.exists(row.physical_id)


class _Invocation(InvocationAdapter):
    def __init__(self, cloud: FakeCloud) -> None:
        self._cloud = cloud
        self.jobs: dict[str, tuple[InvocationHandle, InvocationRequest]] = {}
        #: the next submit reaches the platform but its answer is lost
        self.lose_next_answer = False

    def submit(
        self, deployment: DeploymentRecord, request: InvocationRequest, idempotency_key: str
    ) -> SubmitResult:
        if idempotency_key in self.jobs:
            return SubmitResult(outcome="accepted", handle=self.jobs[idempotency_key][0])
        endpoint = self._cloud.resources.get(deployment.physical_names["endpoint"])
        if endpoint is None:
            return SubmitResult(outcome="not_accepted", handle=None, reason="endpoint absent")
        if endpoint.get("routing") == "stopped":
            return SubmitResult(outcome="not_accepted", handle=None, reason="endpoint draining")
        handle = InvocationHandle(
            idempotency_key=idempotency_key,
            driver_id=FAKE_DRIVER_ID,
            deployment_id=deployment.deployment_id,
            token=hashlib.sha256(idempotency_key.encode()).hexdigest()[:16],
        )
        self.jobs[idempotency_key] = (handle, request)
        if self.lose_next_answer:
            self.lose_next_answer = False
            return SubmitResult(outcome="ambiguous", handle=handle, reason="response lost")
        return SubmitResult(outcome="accepted", handle=handle)

    def check(self, handle: InvocationHandle) -> InvocationStatus:
        if handle.idempotency_key not in self.jobs:
            return InvocationStatus(state="unknown", reason="no such job")
        return InvocationStatus(state="succeeded")

    def fetch(self, handle: InvocationHandle) -> InvocationOutput:
        _, request = self.jobs[handle.idempotency_key]
        return InvocationOutput(output_location=f"{request.output_prefix}/{handle.token}.json")


class _QuotaCost(QuotaCostAdapter):
    def __init__(self, cloud: FakeCloud) -> None:
        self._cloud = cloud

    def preflight(self, location: Location, plan: Plan) -> Preflight:
        required = sum(
            1 for s in plan.steps if s.action == "create" and s.resource_type == FAKE_ENDPOINT
        )
        in_use = sum(1 for r in self._cloud.resources.values() if r["type"] == FAKE_ENDPOINT)
        available = self._cloud.endpoint_quota - in_use
        return Preflight(
            quota_checks=[
                QuotaCheck(
                    service="fake",
                    quota="endpoints",
                    required=required,
                    available=available,
                    ok=required <= available,
                )
            ],
            cost="unpriced",
            latency="unknown",
        )


class FakeLocalDriver(RuntimeDriver):
    driver_id = FAKE_DRIVER_ID

    def __init__(
        self,
        cloud: FakeCloud | None = None,
        *,
        registry: DriverRegistry | None = None,
        environment: str = "dev",
        experimental_drivers: tuple[str, ...] = (),
    ) -> None:
        self.cloud = cloud or FakeCloud()
        self._registry = registry or load_registry(TEST_REGISTRY)
        self._environment = environment
        self._experimental = experimental_drivers
        self._cleanup = _Cleanup(self.cloud)
        self._invocation = _Invocation(self.cloud)
        self._quota_cost = _QuotaCost(self.cloud)
        #: deployment id → the location it was planned for (a real driver reads the record)
        self._locations: dict[str, Location] = {}

    # -- validate / plan -------------------------------------------------------------

    def validate(
        self, config: dict[str, Any], location: Location, profile: ProfileClass, image_key: ImageKey
    ) -> PolicyDecision:
        entry = self._registry.resolve(FAKE_DRIVER_ID, ">=1.0.0 <2.0.0")
        return check_driver_use(
            self._registry,
            entry,
            config=config,
            image_key=image_key,
            profile=profile,
            environment=location.environment,
            experimental_drivers=self._experimental,
            accelerator=config.get("accelerator"),
        )

    def _names(self, desired: DeploymentSpec, location: Location) -> dict[str, str]:
        common = {
            "resource_prefix": location.resource_prefix,
            "environment": location.environment,
            "display_slug": desired.display_slug,
            "installation_id": desired.installation_id,
            "source_key": desired.source_key,
            "deployment_id": desired.deployment_id,
        }
        return {
            "endpoint": endpoint_base_name(**common),
            "model": endpoint_base_name(**common, content_hash=_content_hash(desired)),
        }

    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan:
        self._locations[desired.deployment_id] = location
        names = self._names(desired, location)
        steps: list[PlanStep] = []
        if not (observed.phase == "ready" and desired.version in observed.versions):
            steps = [
                PlanStep(
                    order=0,
                    action="create",
                    resource_type=FAKE_MODEL,
                    physical_name=names["model"],
                    registry_type=FAKE_MODEL,
                    params={"version": desired.version, "image": desired.image_uri},
                ),
                PlanStep(
                    order=1,
                    action="create",
                    resource_type=FAKE_ENDPOINT,
                    physical_name=names["endpoint"],
                    registry_type=FAKE_ENDPOINT,
                    params={"model": names["model"], "routing": "open"},
                ),
            ]
        return Plan(
            deployment_id=desired.deployment_id,
            driver_id=FAKE_DRIVER_ID,
            driver_version=desired.driver_version,
            steps=steps,
            physical_names=names,
        )

    # -- provision / observe ---------------------------------------------------------

    def _register_and_create(self, deployment_id: str, step: PlanStep) -> RegistryRow | None:
        if self.cloud.exists(step.physical_name):
            return None
        row = RegistryRow(
            resource_type=step.registry_type or step.resource_type,
            physical_id=step.physical_name,
            parent_entity_id=deployment_id,
        )
        self.cloud.register(row)
        self.cloud.create(step.resource_type, step.physical_name, dict(step.params))
        return row

    def provision(self, plan: Plan) -> ProvisionResult:
        created: list[str] = []
        present: list[str] = []
        registered: list[RegistryRow] = []
        for step in sorted(plan.steps, key=lambda s: s.order):
            row = self._register_and_create(plan.deployment_id, step)
            if row is None:
                present.append(step.physical_name)
            else:
                created.append(step.physical_name)
                registered.append(row)
        return ProvisionResult(created=created, already_present=present, registered=registered)

    def observe(self, deployment: DeploymentRecord) -> Observed:
        endpoint = self.cloud.resources.get(deployment.physical_names["endpoint"])
        if endpoint is None:
            return Observed(phase="absent")
        model = self.cloud.resources.get(endpoint["model"])
        if model is None:
            return Observed(phase="failed", reason="endpoint has no model")
        phase = "draining" if endpoint.get("routing") == "stopped" else "ready"
        return Observed(
            phase=phase, versions=[model["version"]], capacity=Capacity(desired=1, current=1)
        )

    def build_descriptor(
        self, deployment: DeploymentRecord, observed: Observed
    ) -> TargetDescriptor:
        return TargetDescriptor(
            deployment_id=deployment.deployment_id,
            location_id=deployment.location_id,
            driver_id=FAKE_DRIVER_ID,
            driver_version=deployment.driver_version,
            profile=deployment.profile_class,
            version=observed.versions[0] if observed.versions else deployment.version,
            mode="sync",
            image_key=deployment.image_key,
            endpoint_name=deployment.physical_names["endpoint"],
            function_alias_arn=None,
            gateway=None,
            io=None,
            invocation_timeout_seconds=int(deployment.config.get("timeout_seconds", 60)),
            billing={"basis": "invocation_duration"},
        )

    # -- change ----------------------------------------------------------------------

    def upgrade(self, deployment: DeploymentRecord, to_version: DeploymentSpec) -> UpgradeResult:
        names = self._names(to_version, self._locations[deployment.deployment_id])
        step = PlanStep(
            order=0,
            action="create",
            resource_type=FAKE_MODEL,
            physical_name=names["model"],
            registry_type=FAKE_MODEL,
            params={"version": to_version.version, "image": to_version.image_uri},
        )
        plan = Plan(
            deployment_id=deployment.deployment_id,
            driver_id=FAKE_DRIVER_ID,
            driver_version=to_version.driver_version,
            steps=[step],
            physical_names={**deployment.physical_names, "model": names["model"]},
        )
        endpoint = deployment.physical_names["endpoint"]
        old_model = self.cloud.resources[endpoint]["model"]
        try:
            self._register_and_create(deployment.deployment_id, step)
        except FakeCloudError:
            # Blue/green: the endpoint never left the old model, so it still serves.
            self.cloud.deregister(FAKE_MODEL, names["model"])
            return UpgradeResult(plan=plan, succeeded=False, previous_version_preserved=True)
        self.cloud.update(endpoint, model=names["model"])
        if old_model != names["model"]:
            self.cloud.delete(old_model)
            self.cloud.deregister(FAKE_MODEL, old_model)
        return UpgradeResult(plan=plan, succeeded=True, previous_version_preserved=False)

    def drain(self, deployment: DeploymentRecord) -> DrainResult:
        endpoint = deployment.physical_names["endpoint"]
        if not self.cloud.exists(endpoint):
            return DrainResult(drained=True, waited_seconds=0)
        self.cloud.update(endpoint, routing="stopped")
        # Stop new routes first, then wait out the routing TTL.
        ttl = self.cloud.route_ttl_seconds
        self.cloud.sleep(ttl)
        return DrainResult(drained=True, waited_seconds=ttl)

    def delete(self, deployment: DeploymentRecord) -> DeleteResult:
        deleted: list[str] = []
        names = set(deployment.physical_names.values())
        if self.cloud.exists(deployment.physical_names["endpoint"]):
            names.add(self.cloud.resources[deployment.physical_names["endpoint"]]["model"])
        for resource_type in self._cleanup.resource_types:
            for (rtype, physical_id), row in list(self.cloud.registry.items()):
                if rtype != resource_type or physical_id not in names:
                    continue
                try:
                    self._cleanup.delete(row)
                except FakeCloudError:
                    continue  # stays registered: cleanup_pending
                if not self._cleanup.exists(row):
                    self.cloud.deregister(rtype, physical_id)
                    deleted.append(physical_id)
        remaining = [
            r
            for r in self.cloud.registry.values()
            if r.parent_entity_id == deployment.deployment_id
        ]
        return DeleteResult(deleted=deleted, remaining_registry_rows=remaining)

    def probe(self, deployment: DeploymentRecord) -> ProbeResult:
        observed = self.observe(deployment)
        health = {"ready": "healthy", "absent": "absent", "draining": "degraded"}.get(
            observed.phase, "unhealthy"
        )
        return ProbeResult(health=health, reason=observed.reason)

    # -- adapters --------------------------------------------------------------------

    @property
    def invocation(self) -> _Invocation:
        return self._invocation

    @property
    def cleanup(self) -> CleanupAdapter:
        return self._cleanup

    @property
    def quota_cost(self) -> QuotaCostAdapter:
        return self._quota_cost
