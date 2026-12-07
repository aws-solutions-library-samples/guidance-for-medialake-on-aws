"""Shared fixtures for the ``deploy_model`` worker tests (tasks 1.3, 1.4).

The runtime table is moto, created from the shipped ``TABLE_DEFINITION``. Two drivers:

* :class:`ScriptedFakeDriver` — ``fake-local`` (the test registry's driver) with knobs
  for the states the in-memory fake never reaches by itself (a provisioning or failed
  endpoint, a probe that finds nothing) and an orphan-listing hook;
* the real ``sagemaker-async`` driver against :class:`SageMakerFakeCloud`, where the
  behaviour is SageMaker-specific (capacity classification, ``upgrade_outcome``).

Audit events, metrics and artifact-prefix deletions are recorded in memory.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from models.runtime.driver_registry import DriverRegistry, load_registry
from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    Location,
    Observed,
    Plan,
    RegistryRow,
)
from models.runtime.infra.runtime_table import InstallRequest, RuntimeTable
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.entities import Deployment, LocationDriver, Model, Rollout
from models.runtime.state.enums import DeploymentStatus, RolloutOperation
from models.runtime.workers.deploy_model.dispatcher import Dispatcher
from models.runtime.workers.deploy_model.reconcile import Reconciler

from .. import state_builders as b
from ..driver_conformance.sagemaker_async_harness import SM_CONFIG, SageMakerAsyncHarness
from ..fake_local_driver import FAKE_ENDPOINT, FakeLocalDriver, _Cleanup
from ..paths import TEST_REGISTRY

TABLE = "ml-dev-models-runtime"
FAKE_CONFIG: dict[str, Any] = {"timeout_seconds": 60}
LOCATION = Location(location_id="home", region="eu-west-1", resource_prefix="ml", environment="dev")


# ---------------------------------------------------------------------------
# Recorders
# ---------------------------------------------------------------------------


@dataclass
class RecordingAudit:
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def emit(self, detail_type: str, detail: Mapping[str, Any]) -> None:
        self.events.append((detail_type, dict(detail)))

    def of(self, detail_type: str) -> list[dict[str, Any]]:
        return [d for t, d in self.events if t == detail_type]

    def transitions(self) -> list[tuple[str | None, str]]:
        return [(d["from_status"], d["to_status"]) for d in self.of("ModelDeploymentStatusChanged")]


@dataclass
class RecordingMetrics:
    points: list[tuple[str, float, dict[str, str]]] = field(default_factory=list)
    flushes: int = 0

    def put(self, name: str, value: float, *, dimensions: Mapping[str, str] | None = None) -> None:
        self.points.append((name, value, dict(dimensions or {})))

    def flush(self) -> None:
        self.flushes += 1

    def last(self, name: str, **dimensions: str) -> float | None:
        values = [v for n, v, d in self.points if n == name and d == dimensions]
        return values[-1] if values else None


@dataclass
class RecordingArtifactStore:
    deleted: list[str] = field(default_factory=list)

    def delete_prefix(self, prefix: str) -> None:
        self.deleted.append(prefix)


@dataclass
class Clock:
    now: datetime = b.NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> datetime:
        self.now = self.now + timedelta(**delta)
        return self.now


# ---------------------------------------------------------------------------
# The scripted fake-local driver
# ---------------------------------------------------------------------------


class _ListingCleanup(_Cleanup):
    def list_names(self, prefix: str) -> list[str]:
        return sorted(
            n
            for n, r in self._cloud.resources.items()
            if r["type"] == FAKE_ENDPOINT and n.startswith(prefix)
        )


class ScriptedFakeDriver(FakeLocalDriver):
    """``fake-local`` plus the knobs the worker tests need.

    * ``endpointName`` is added to the plan's names so ``endpoint-index`` maps it;
    * ``observe_override[deploymentId]`` replaces ``observe`` (a still-``provisioning``
      or a ``failed`` endpoint), ``probe_override`` likewise for ``probe``.
    """

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self._cleanup = _ListingCleanup(self.cloud)
        self.observe_override: dict[str, Observed] = {}
        self.probe_override: dict[str, Any] = {}
        self.calls: list[tuple[str, str]] = []

    def plan(self, desired: DeploymentSpec, observed: Observed, location: Location) -> Plan:
        plan = super().plan(desired, observed, location)
        names = {**plan.physical_names, "endpointName": plan.physical_names["endpoint"]}
        return plan.model_copy(update={"physical_names": names})

    def provision(self, plan: Plan) -> Any:
        self.calls.append(("provision", plan.deployment_id))
        return super().provision(plan)

    def observe(self, deployment: DeploymentRecord) -> Observed:
        forced = self.observe_override.get(deployment.deployment_id)
        return forced if forced is not None else super().observe(deployment)

    def probe(self, deployment: DeploymentRecord) -> Any:
        forced = self.probe_override.get(deployment.deployment_id)
        return forced if forced is not None else super().probe(deployment)

    def delete(self, deployment: DeploymentRecord) -> Any:
        self.calls.append(("delete", deployment.deployment_id))
        return super().delete(deployment)

    def delete_rows(self, rows: list[RegistryRow]) -> list[RegistryRow]:
        remaining = super().delete_rows(rows)
        for row in rows:
            if row not in remaining:
                self.cloud.registry.pop((row.resource_type, row.physical_id), None)
        return remaining


# ---------------------------------------------------------------------------
# World
# ---------------------------------------------------------------------------


@dataclass
class World:
    table: RuntimeTable
    clock: Clock
    audit: RecordingAudit
    metrics: RecordingMetrics
    store: RecordingArtifactStore
    registry: DriverRegistry
    driver: Any
    dispatcher: Dispatcher
    reconciler: Reconciler

    def deployment(self, d: Deployment | str, iid: str | None = None) -> Deployment:
        if isinstance(d, Deployment):
            iid, did = d.installation_id, d.deployment_id
        else:
            did = d
        got = self.table.get_deployment(iid or "", did)
        assert got is not None
        return got

    def rollout(self, r: Rollout) -> Rollout:
        got = self.table.get_rollout(r.installation_id, r.rollout_id)
        assert got is not None
        return got


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture()
def moto_table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        client.update_time_to_live(
            TableName=TABLE, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        repo = RuntimeTable(TABLE, client=client)
        repo.put_location(
            b.home(
                drivers=[
                    LocationDriver(id=b.SM_DRIVER, version_range=">=1 <2"),
                    LocationDriver(id="fake-local", version_range=">=1 <2"),
                ]
            ),
            expected_record_version=None,
        )
        yield repo


def make_world(table: RuntimeTable, *, sagemaker: bool = False, cloud: Any = None) -> World:
    clock, audit, metrics, store = (
        Clock(),
        RecordingAudit(),
        RecordingMetrics(),
        RecordingArtifactStore(),
    )
    if sagemaker:
        harness = SageMakerAsyncHarness()
        registry = harness.registry
        driver = harness.driver(cloud or harness.new_cloud())
        experimental: tuple[str, ...] = (b.SM_DRIVER,)
    else:
        registry = load_registry(TEST_REGISTRY)
        driver = ScriptedFakeDriver(registry=registry)
        experimental = ()

    def resolve(driver_id: str, driver_version: str) -> tuple[Any, Any]:
        return registry.resolve(driver_id, driver_version), driver

    dispatcher = Dispatcher(
        table=table,
        resolve_driver=resolve,
        location=LOCATION,
        audit=audit,
        metrics=metrics,
        artifact_store=store,
        clock=clock,
        experimental_drivers=experimental,
    )
    reconciler = Reconciler(
        dispatcher,
        orphan_drivers=lambda: [(registry.resolve(driver.driver_id, ">=1.0.0 <2.0.0"), driver)],
    )
    return World(table, clock, audit, metrics, store, registry, driver, dispatcher, reconciler)


def sm_artifact_set(iid: str, version: str = b.VERSION) -> Any:
    aset = b.artifact_set(iid, b.SM_IMAGE_KEY, v=version)
    bundle = aset.bundle.model_copy(
        update={
            "bundle_prefix": (
                f"s3://ml-dev-modelctl-artifacts/models/{iid}/{version}"
                f"/bundles/sha256/{_sha('bundle-' + version)}/"
            )
        }
    )
    image = aset.images[b.SM_IMAGE_KEY].model_copy(
        update={
            "image_uri": (
                "123456789012.dkr.ecr.eu-west-1.amazonaws.com/ml-dev-modelctl-images"
                f"@sha256:{_sha('image-' + version)}"
            )
        }
    )
    return aset.model_copy(update={"bundle": bundle, "images": {b.SM_IMAGE_KEY: image}})


def install(
    world: World,
    *,
    sagemaker: bool = False,
    status: DeploymentStatus = DeploymentStatus.QUEUED,
    artifact_sets: list[Any] | None = None,
    with_rollout: bool = True,
    model: Model | None = None,
    rollout: Rollout | None = None,
    **deployment_update: Any,
) -> tuple[Model, Deployment, Rollout | None]:
    """Write a confirmed install (what the API's 1.5 transaction writes)."""
    m = model or b.model()
    if rollout is None and with_rollout:
        rollout = b.rollout(m)
    if sagemaker:
        d = b.deployment(m, status=status, driver_config=dict(SM_CONFIG), **deployment_update)
        sets = artifact_sets if artifact_sets is not None else [sm_artifact_set(m.installation_id)]
    else:
        image_key = deployment_update.pop("image_key", b.FAKE_IMAGE_KEY)
        d = b.deployment(
            m,
            driver_id="fake-local",
            image_key=image_key,
            status=status,
            driver_config=dict(FAKE_CONFIG),
            **deployment_update,
        )
        sets = (
            artifact_sets
            if artifact_sets is not None
            else [b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY)]
        )
    if rollout is not None and "created_by_rollout_id" not in deployment_update:
        d = d.model_copy(update={"created_by_rollout_id": rollout.rollout_id})
    world.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest=_digest(m.source_key),
            model=m,
            version=b.version(m.installation_id),
            artifact_sets=sets,
            deployments=[d],
            rollout=rollout,
            now=b.NOW,
        )
    )
    return m, d, rollout


def add_version(
    world: World,
    m: Model,
    version: str,
    *,
    sagemaker: bool = False,
    driver_configs: dict[str, dict[str, Any]] | None = None,
) -> None:
    item = b.version(m.installation_id, version)
    if driver_configs is not None:
        item = item.model_copy(update={"driver_configs": driver_configs})
    world.table.put_new(item)
    aset = (
        sm_artifact_set(m.installation_id, version)
        if sagemaker
        else b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY, v=version)
    )
    world.table.put_new(aset)


def upgrade_rollout(m: Model, *, to_version: str, from_version: str = b.VERSION) -> Rollout:
    return b.rollout(
        m, operation=RolloutOperation.UPGRADE, from_version=from_version, to_version=to_version
    )
