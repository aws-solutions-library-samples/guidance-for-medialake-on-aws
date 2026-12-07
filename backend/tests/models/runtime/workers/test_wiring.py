"""Production wiring of ``deploy_model``: registry resolution, ports, Rollout writes."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from models.runtime.driver_registry import load_registry
from models.runtime.drivers.sagemaker_async import SageMakerAsyncDriver
from models.runtime.errors import ErrorCode, StateError
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.state.enums import ItemKind, RolloutStatus
from models.runtime.workers.deploy_model import handler as worker
from models.runtime.workers.deploy_model.ports import (
    METRICS_NAMESPACE,
    NoopArtifactStore,
    PowertoolsMetricsSink,
)

from .. import state_builders as b
from ..paths import REAL_REGISTRY
from .support import World, install

RS = RolloutStatus


def test_the_registry_resolver_imports_the_control_adapter_once() -> None:
    registry = load_registry(REAL_REGISTRY)
    resolve = worker.registry_resolver(registry, experimental=("sagemaker-async",))
    entry, driver = resolve("sagemaker-async", "1.0.0")
    assert (entry.id, entry.version) == ("sagemaker-async", "1.0.0")
    assert isinstance(driver, SageMakerAsyncDriver)
    assert resolve("sagemaker-async", "1.0.0")[1] is driver


@pytest.mark.parametrize(
    ("environment", "flags", "expected"),
    [
        # Both accepted at gate reviews: installable everywhere, flag or not.
        ("dev", ("sagemaker-async",), ["lambda-container", "sagemaker-async"]),
        ("dev", (), ["lambda-container", "sagemaker-async"]),
        ("prod", (), ["lambda-container", "sagemaker-async"]),
    ],
)
def test_orphan_listing_uses_only_drivers_installable_here(environment, flags, expected) -> None:
    registry = load_registry(REAL_REGISTRY)
    resolve = worker.registry_resolver(registry, experimental=flags)
    found = worker.installable_drivers(
        registry, resolve, environment=environment, experimental=flags
    )
    assert [entry.id for entry, _ in found] == expected


def test_build_runtime_reads_the_worker_environment() -> None:
    dispatcher, reconciler = worker.build_runtime(
        {
            "MODELS_RUNTIME_TABLE_NAME": "ml-dev-models-runtime",
            "MODELS_RUNTIME_EXPERIMENTAL_DRIVERS": "sagemaker-async, ",
            "MODELCTL_ARTIFACTS_BUCKET": "ml-dev-modelctl-artifacts",
            "RESOURCE_PREFIX": "ml",
            "ENVIRONMENT": "dev",
            "AWS_REGION": "eu-west-1",
        }
    )
    assert dispatcher.table.table_name == "ml-dev-models-runtime"
    assert dispatcher.location.model_dump() == {
        "location_id": "home",
        "region": "eu-west-1",
        "resource_prefix": "ml",
        "environment": "dev",
    }
    assert reconciler.orphan_prefix == "ml-dev-model-"


def test_the_powertools_metrics_sink_writes_emf_in_the_runtime_namespace(capsys) -> None:
    sink = PowertoolsMetricsSink()
    sink.put("RollbackFailed", 1)
    sink.put("Deployments", 2, dimensions={"status": "ready"})
    sink.flush()
    docs = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    namespaces = {m["Namespace"] for d in docs for m in d["_aws"]["CloudWatchMetrics"]}
    assert namespaces == {METRICS_NAMESPACE}
    assert all(d.get("service") == "models-runtime" for d in docs)
    assert any(d.get("status") == "ready" and d.get("Deployments") in (2, [2.0]) for d in docs)


def test_the_noop_artifact_store_deletes_nothing() -> None:
    NoopArtifactStore().delete_prefix("models/x/1.0.0/")


def test_transition_rollout_follows_the_deadline_rule_and_its_condition(
    moto_table: RuntimeTable, world: World
) -> None:
    m, _, r = install(world)
    assert r is not None
    with pytest.raises(ValueError):
        moto_table.transition_rollout(
            m.installation_id, r.rollout_id, expected=(RS.RUNNING,), to=RS.ABORTING, now=b.NOW
        )
    with pytest.raises(ValueError):
        moto_table.transition_rollout(
            m.installation_id,
            r.rollout_id,
            expected=(RS.RUNNING,),
            to=RS.COMPLETED,
            now=b.NOW,
            deadline_at=b.NOW,
        )
    done = moto_table.transition_rollout(
        m.installation_id, r.rollout_id, expected=(RS.RUNNING,), to=RS.COMPLETED, now=b.NOW
    )
    assert done.status == RS.COMPLETED and done.deadline_at is None
    with pytest.raises(StateError) as exc:
        moto_table.transition_rollout(
            m.installation_id,
            r.rollout_id,
            expected=(RS.RUNNING,),
            to=RS.ABORTING,
            now=b.NOW,
            deadline_at=b.NOW + timedelta(hours=1),
        )
    assert exc.value.code == ErrorCode.STATE_CONFLICT
    # A closed Rollout carries no deadline, so status-index never returns it.
    assert moto_table.due(ItemKind.ROLLOUT, "completed", now=b.NOW + timedelta(days=9)) == []
