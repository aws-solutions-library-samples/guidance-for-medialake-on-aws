"""Pipeline-state lifecycle in the deploy worker (T-A12)."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from domain.models import PipelineSettings
from domain.resource_manifest import LambdaResourceEntry, ResourceManifest
from domain.state_settings import parse_state_settings
from infra.pipeline_state_repository import SweepResult

T, P = "t-1", "p-1"


@dataclass
class _FakeRepo:
    complete: bool = True
    calls: list[tuple] = field(default_factory=list)

    def erase_pipeline(self, tenant_id, pipeline_id, **_kw):
        self.calls.append(("erase", tenant_id, pipeline_id))
        return SweepResult(rows=3, complete=self.complete)

    def sweep_namespace(self, tenant_id, pipeline_id, ns, *, deadline):
        self.calls.append(("ns", ns))
        return SweepResult(complete=self.complete)

    def sweep_step_instances(self, tenant_id, pipeline_id, ns, instance_ids, *, deadline):
        self.calls.append(("steps", ns, tuple(instance_ids)))
        return SweepResult(complete=self.complete)


def _pipeline(state_raw: dict | None, instance_ids: list[str]):
    state = parse_state_settings(state_raw)[0] if state_raw is not None else None
    return SimpleNamespace(
        configuration=SimpleNamespace(
            settings=PipelineSettings(state=state),
            nodes=[SimpleNamespace(instance_id=i) for i in instance_ids],
        )
    )


def _manifest(epoch: int, instance_ids: list[str]) -> ResourceManifest:
    return ResourceManifest(
        state_epoch=epoch,
        state_partitions=1 if epoch else 0,
        lambdas={
            i: LambdaResourceEntry(
                arn=f"arn:{i}",
                node_instance_id=i,
                node_type="x",
                version="1.0.0",
                code_sha256="",
                config_hash="",
            )
            for i in instance_ids
        },
    )


def _sweep(previous, pipeline, repo):
    from pipelines.workers.deploy_pipeline.handler import _sweep_state_after_deploy

    _sweep_state_after_deploy(previous, pipeline, tenant_id=T, pipeline_id=P, state_repo=repo)


def test_epoch_raise_sweeps_the_previous_namespace():
    repo = _FakeRepo()
    _sweep(_manifest(1, ["n_a"]), _pipeline({"epoch": 2, "scopes": {"step": {}}}, ["n_a"]), repo)
    assert repo.calls == [("ns", "e1")]


def test_same_epoch_sweeps_nothing():
    repo = _FakeRepo()
    _sweep(_manifest(2, ["n_a"]), _pipeline({"epoch": 2}, ["n_a"]), repo)
    assert repo.calls == []


def test_removed_instances_lose_their_step_rows_in_the_current_namespace():
    repo = _FakeRepo()
    _sweep(_manifest(1, ["n_a", "n_b"]), _pipeline({"scopes": {"step": {}}}, ["n_a"]), repo)
    assert repo.calls == [("steps", "e1", ("n_b",))]


def test_first_deploy_and_stateless_pipelines_sweep_nothing():
    repo = _FakeRepo()
    _sweep(None, _pipeline({"epoch": 2}, ["n_a"]), repo)
    _sweep(_manifest(0, ["n_a", "n_b"]), _pipeline(None, ["n_a"]), repo)
    assert repo.calls == []


def test_an_incomplete_sweep_is_reported_not_raised():
    import pipelines.workers.deploy_pipeline.handler as h

    repo = _FakeRepo(complete=False)
    with patch.object(h.metrics, "add_metric") as metric:
        _sweep(_manifest(1, ["n_a"]), _pipeline({"epoch": 2}, ["n_a"]), repo)
    metric.assert_called_once_with(name="PipelineStateTeardownIncomplete", unit="Count", value=1)


def test_a_failing_sweep_never_fails_the_deploy():
    import pipelines.workers.deploy_pipeline.handler as h

    repo = MagicMock()
    repo.sweep_namespace.side_effect = RuntimeError("boom")
    with patch.object(h.metrics, "add_metric") as metric:
        _sweep(_manifest(1, ["n_a"]), _pipeline({"epoch": 2}, ["n_a"]), repo)
    metric.assert_called_once()


@pytest.mark.parametrize(("final_status", "erased"), [("deleted", True), ("draft", False)])
def test_undeploy_erases_state_only_when_the_pipeline_is_deleted(final_status, erased):
    import pipelines.workers.deploy_pipeline.handler as h

    repo = MagicMock()
    repo.get.return_value = SimpleNamespace(resource_manifest=None)
    with (
        patch.object(h, "_erase_pipeline_state") as erase,
        patch.object(h, "_deregister_runtime_resources"),
        patch.object(h, "_publish_event"),
    ):
        h.undeploy_pipeline(
            {"tenant_id": T, "pipeline_id": P, "final_status": final_status},
            repo=repo,
            provisioner=MagicMock(),
            events_client=MagicMock(),
        )
    assert erase.called is erased
    if erased:
        erase.assert_called_once_with(T, P)


def test_erase_failure_is_reported_and_swallowed():
    import pipelines.workers.deploy_pipeline.handler as h

    repo = MagicMock()
    repo.erase_pipeline.side_effect = RuntimeError("throttled")
    with patch.object(h.metrics, "add_metric") as metric:
        h._erase_pipeline_state(T, P, state_repo=repo)
    metric.assert_called_once_with(name="PipelineStateTeardownIncomplete", unit="Count", value=1)
