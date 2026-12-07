"""Pipeline run lifecycle → PipelineRun status and PipelineRun -PROCESSED-> Asset.

NodeRun events only name an asset through explicit ``{{assets.*}}`` config refs, so a
triggered run (an upload starting the default image pipeline) left no edge between the
run and the asset it processed. Observed on a test deployment: two
Default-Image-Pipeline runs in Neptune, zero PROCESSED edges. The pipelines service's
ExecutionStarted/Completed/Failed events carry the subject as ``asset_ids``.
"""

from __future__ import annotations

from unittest.mock import patch

from workers.lineage_projector import handler as handler_module
from workers.lineage_projector.projector import (
    project_execution_completed,
    project_execution_failed,
    project_execution_started,
)

from tests.entities.workers.test_lineage_projector import _envelope, _sqs_event

_TENANT = "tenant-abc"
_RUN = "58f37bf9-b177-40f2-83e0-be2e9fbd96a2-d87e0add9080722f"


def _detail(**overrides) -> dict:
    return {
        "execution_id": _RUN,
        "pipeline_id": "58f37bf9-b177-40f2-83e0-be2e9fbd96a2",
        "tenant_id": _TENANT,
        "asset_ids": ["asset-1"],
        **overrides,
    }


def _joined(queries: list[str]) -> str:
    return "\n---\n".join(queries)


class TestProcessedEdges:
    def test_started_links_the_run_to_its_subject(self):
        q = _joined(project_execution_started(_detail()))
        assert f"'pipelinerun:{_RUN}'" in q
        assert "[r:PROCESSED]" in q
        assert "'asset-1'" in q

    def test_the_run_vertex_is_the_one_node_runs_hang_off(self):
        """execution_id is the NodeRuns' pipeline_run_id, so both converge on one vertex."""
        q = _joined(project_execution_started(_detail()))
        assert f"'pipelinerun:{_RUN}'" in q and f"'{_RUN}'" in q

    def test_every_subject_gets_one_edge_and_duplicates_collapse(self):
        q = project_execution_completed(_detail(asset_ids=["b", "a", "b", ""]))
        assert sum("[r:PROCESSED]" in s for s in q) == 2

    def test_no_subjects_still_records_the_run(self):
        q = project_execution_completed(_detail(asset_ids=[]))
        assert len(q) == 1 and "PipelineRun" in q[0]

    def test_no_execution_id_projects_nothing(self):
        assert project_execution_started(_detail(execution_id="")) == []

    def test_asset_stub_does_not_overwrite_the_asset_name(self):
        """The Asset MERGE carries only its id, so graph sync's name survives."""
        (asset_q,) = [s for s in project_execution_started(_detail()) if ":Asset" in s]
        assert "name" not in asset_q


class TestStatus:
    def test_started_sets_no_status(self):
        """A late Started must not overwrite a terminal status already written."""
        (run_q,) = [s for s in project_execution_started(_detail()) if ":PipelineRun" in s]
        assert "status" not in run_q

    def test_completed_is_succeeded_with_duration(self):
        (run_q,) = [
            s
            for s in project_execution_completed(_detail(duration_seconds=42))
            if ":PipelineRun" in s
        ]
        assert "'succeeded'" in run_q and "42" in run_q

    def test_failed_records_the_error(self):
        (run_q,) = [
            s
            for s in project_execution_failed(
                _detail(error_type="States.TaskFailed", failed_state_name="image-proxy")
            )
            if ":PipelineRun" in s
        ]
        assert "'failed'" in run_q and "States.TaskFailed" in run_q and "image-proxy" in run_q


class TestRouting:
    def test_execution_events_are_registered(self):
        for dt in ("ExecutionStarted", "ExecutionCompleted", "ExecutionFailed"):
            assert dt in handler_module.LINEAGE_EVENT_TYPES
            assert dt in handler_module.EVENT_PROJECTORS

    @patch.object(handler_module, "_run_queries")
    def test_handler_projects_an_execution_envelope(self, mock_run, lambda_context):
        result = handler_module.handler(
            _sqs_event([_envelope("ExecutionCompleted", _detail(duration_seconds=3))]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        queries, tenant = mock_run.call_args.args
        assert tenant == _TENANT
        assert any("[r:PROCESSED]" in q for q in queries)
