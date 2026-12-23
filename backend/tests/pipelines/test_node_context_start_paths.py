"""Every ``$.context.X`` a compiled node reads exists in what each start path writes.

A JSONPath to a missing key fails the state with ``States.Runtime``, so a key the node
block reads must be written by every path that starts a pipeline run: the trigger worker
(top-level runs, child runs of ``invoke-pipeline`` and ``requeue-self``, run groups,
re-runs and retries, which all go through it) and the deploy worker's test run.

The end-to-end case runs the real node block against the real trigger input and the real
middleware context builder: a child run's node sees the root run of its chain.
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from infra.sfn_generator import SfnDefinitionGenerator

from shared_utilities.trigger_envelope import OriginKind, build_envelope

_LAYER = Path(__file__).resolve().parents[3] / "layers" / "node-middleware-python" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

pytestmark = pytest.mark.real_run_root

_H = "pipelines.workers.trigger.handler"
#: ``$.context.X`` but not ``$$.Execution...`` (the context object).
_CONTEXT_PATH = re.compile(r"(?<!\$)\$\.context\.([A-Za-z_]+)")


def _definition() -> dict[str, Any]:
    node = NodeConfig(
        instance_id="n_gen",
        node_type="generate-audio",
        alias="gen",
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        retry_policy=None,
        configuration={},
    )
    return SfnDefinitionGenerator().generate([node], [], PipelineSettings(), lambda_arns={})


def _read_keys(definition: dict[str, Any]) -> set[str]:
    return set(_CONTEXT_PATH.findall(json.dumps(definition)))


def _node_context_block(definition: dict[str, Any]) -> dict[str, Any]:
    for state in definition["States"].values():
        payload = (state.get("Parameters") or {}).get("Payload") or {}
        if "context" in payload:
            return payload["context"]
    raise AssertionError("no node task state with a context block")


_SET = re.compile(r"(#\w+) = (?:if_not_exists\(\1, (:\w+)\)|(:\w+))")


class _Table:
    """The executions table as the trigger worker reads and writes it: one row per run.

    ``update_item`` applies the worker's real ``SET`` clauses (``if_not_exists`` keeps a
    value already there), so a later start reads what an earlier one wrote.
    """

    def __init__(self, rows: dict[str, dict[str, Any]]):
        self.rows = rows

    def get_item(self, Key, **_kwargs):  # noqa: N803 - boto3 spelling
        item = self.rows.get(Key["SK"])
        return {"Item": dict(item)} if item is not None else {}

    def update_item(
        self,
        Key,
        UpdateExpression,
        ExpressionAttributeNames,  # noqa: N803
        ExpressionAttributeValues=None,
        **_kwargs,
    ):
        row = self.rows.setdefault(Key["SK"], {})
        values = ExpressionAttributeValues or {}
        for name, keep, plain in _SET.findall(UpdateExpression.split(" REMOVE ")[0]):
            attr = ExpressionAttributeNames[name]
            if keep and attr in row:
                continue
            value = values.get(keep or plain)
            if value is not None:
                row[attr] = value
        return {}

    def __getattr__(self, _name):
        return MagicMock()


def _start(detail: dict[str, Any], rows: dict[str, dict[str, Any]] | None = None) -> dict:
    """Run one trigger message through the worker; the StartExecution input back."""
    from pipelines.workers.trigger.handler import _process_record

    sfn = MagicMock()
    sfn.list_executions.return_value = {"executions": []}
    sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
    dynamo = MagicMock()
    dynamo.Table.return_value = _Table({} if rows is None else rows)
    event = {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {
            "execution_name": f"run-{uuid.uuid4().hex[:6]}",
            "envelope": build_envelope(origin=OriginKind.SPAWNED, subject_asset_ids=["a-1"]),
            **detail,
        },
    }
    with (
        patch(f"{_H}._get_s3_client", return_value=MagicMock()),
        patch(f"{_H}._get_sfn_client", return_value=sfn),
        patch(f"{_H}._get_dynamodb_resource", return_value=dynamo),
        patch(f"{_H}.EXECUTIONS_TABLE", "executions"),
        patch(f"{_H}.STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test"),
        patch(f"{_H}.PIPELINE_ID", "pipe-abc"),
        patch(f"{_H}.TENANT_ID", "tenant-xyz"),
        patch(f"{_H}.DATA_BUCKET", "runtime-data"),
        patch(f"{_H}.ENTRY_INSTANCE_IDS", ["n_00001"]),
        patch(f"{_H}.MAX_CONCURRENT_EXECUTIONS", 40),
    ):
        _process_record({"body": json.dumps(event), "messageId": "m-1"})
    return json.loads(sfn.start_execution.call_args.kwargs["input"])


_CHILD = {
    "parent_execution_id": "e-parent",
    "parent_node_run_id": "nr-1",
    "parent_pipeline_id": "p1",
}


def test_the_node_block_carries_the_run_lineage() -> None:
    block = _node_context_block(_definition())
    assert block["root_execution_id.$"] == "$.context.root_execution_id"
    assert block["parent_execution_id.$"] == "$.context.parent_execution_id"
    assert block["parent_pipeline_id.$"] == "$.context.parent_pipeline_id"


@pytest.mark.parametrize("detail", [{}, _CHILD], ids=["top-level", "child"])
def test_the_trigger_worker_writes_every_key_the_node_block_reads(detail) -> None:
    written = set(_start(detail, {"EXEC#e-parent": {"root_execution_id": "e-root"}})["context"])
    missing = _read_keys(_definition()) - written
    assert not missing, f"trigger worker start omits {sorted(missing)}"


def test_a_top_level_run_is_its_own_root_and_has_no_parents() -> None:
    rows: dict[str, dict[str, Any]] = {}
    context = _start({"execution_name": "top-0"}, rows)["context"]
    assert context["root_execution_id"] == "top-0"
    assert context["parent_execution_id"] == ""
    assert context["parent_pipeline_id"] == ""
    # Written on its row before the start, so its children can read it.
    assert rows["EXEC#top-0"]["root_execution_id"] == "top-0"


def test_the_deploy_workers_test_run_writes_every_key_its_definition_reads() -> None:
    moto = pytest.importorskip("moto")
    from tests.pipelines._deploy_env import (
        build_deploy_env,
        make_action_node,
        make_edge,
        make_pipeline,
        make_trigger_node,
    )

    with moto.mock_aws():
        from pipelines.workers.deploy_pipeline.handler import deploy_pipeline, test_pipeline

        env = build_deploy_env(["send-email"])
        token = uuid.uuid4().hex
        env.repo.create(
            "tenant-a",
            make_pipeline(
                "pipe-ctx",
                "tenant-a",
                status="initializing",
                version_token=token,
                nodes=[
                    make_trigger_node("n_t"),
                    make_action_node("n_a", alias="send", node_type="send-email"),
                ],
                edges=[make_edge("e1", "n_t", "n_a")],
            ),
        )
        common = {"pipeline_id": "pipe-ctx", "tenant_id": "tenant-a"}
        deploy_pipeline(
            {"action": "deploy", "version_token": token, **common},
            repo=env.repo,
            provisioner=env.provisioner,
            sfn_gen=env.sfn_gen,
            events_client=env.events_client,
            node_definitions=env.node_definitions,
        )
        sfn = env.provisioner._sfn  # noqa: SLF001
        with (
            patch.object(sfn, "create_state_machine", wraps=sfn.create_state_machine) as made,
            patch.object(sfn, "start_execution", wraps=sfn.start_execution) as started,
        ):
            test_pipeline(
                {"action": "test", "test_payload": {}, "timeout_seconds": 300, **common},
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )
        definition = json.loads(made.call_args.kwargs["definition"])
        written = set(json.loads(started.call_args.kwargs["input"])["context"])
    missing = _read_keys(definition) - written
    assert not missing, f"test run start omits {sorted(missing)}"


# ---------------------------------------------------------------------------
# Server-derived root, end to end
# ---------------------------------------------------------------------------


def _node_ctx(execution_input: dict[str, Any], execution_name: str):
    """Resolve the real node block against a run input, then build the real NodeContext."""
    from node_middleware.decorator import _build_node_context

    block = _node_context_block(_definition())
    ctx_dict: dict[str, Any] = {}
    for key, value in block.items():
        if not key.endswith(".$"):
            ctx_dict[key] = value
            continue
        if value.startswith("$$."):
            ctx_dict[key[:-2]] = execution_name if value == "$$.Execution.Name" else 0
            continue
        field = value.removeprefix("$.context.")
        assert field in execution_input["context"], f"States.Runtime: no {value}"
        ctx_dict[key[:-2]] = execution_input["context"][field]
    return _build_node_context(
        ctx_dict,
        correlation_id="c-1",
        node_run_id="nr-x",
        content_bucket=None,
        event_bus_name="bus",
        secrets_client=MagicMock(),
        s3_client=MagicMock(),
        events_client=MagicMock(),
    )


def test_a_child_node_sees_the_parents_root() -> None:
    rows = {"EXEC#e-parent": {"root_execution_id": "e-root"}}
    run = _start({**_CHILD, "execution_name": "child-1"}, rows)
    ctx = _node_ctx(run, "child-1")
    assert ctx.root_execution_id == "e-root"
    assert ctx.parent_execution_id == "e-parent"
    assert ctx.parent_pipeline_id == "p1"


def test_a_grandchild_counts_against_the_top_run_through_the_rows_the_worker_wrote() -> None:
    # Every row here is written by the worker itself: a top run, its child, its grandchild.
    rows: dict[str, dict[str, Any]] = {}
    _start({"execution_name": "top-1"}, rows)
    child = {"parent_node_run_id": "nr-1", "parent_pipeline_id": "p1"}
    _start({**child, "execution_name": "child-1", "parent_execution_id": "top-1"}, rows)
    run = _start({**child, "execution_name": "grand-1", "parent_execution_id": "child-1"}, rows)
    assert rows["EXEC#child-1"]["root_execution_id"] == "top-1"
    assert _node_ctx(run, "grand-1").root_execution_id == "top-1"


@pytest.mark.parametrize(
    "rows", [{}, {"EXEC#e-parent": {"pipeline_id": "p1"}}], ids=["no-row", "no-root"]
)
def test_a_child_whose_parent_has_no_recorded_root_is_refused(rows) -> None:
    with pytest.raises(RuntimeError, match="no recorded root"):
        _start(_CHILD, rows)


def test_no_executions_table_refuses_a_child() -> None:
    from pipelines.workers.trigger import handler as h

    with patch(f"{_H}.EXECUTIONS_TABLE", ""), pytest.raises(RuntimeError, match="EXECUTIONS_TABLE"):
        h._root_execution_id("tenant-xyz", "e-parent")


def test_a_root_named_in_the_message_is_ignored() -> None:
    rows = {"EXEC#e-parent": {"root_execution_id": "e-root"}}
    run = _start({**_CHILD, "root_execution_id": "e-forged"}, rows)
    assert run["context"]["root_execution_id"] == "e-root"


def test_a_top_level_node_sees_itself_as_root_and_no_parents() -> None:
    run = _start({"execution_name": "top-1"})
    ctx = _node_ctx(run, "top-1")
    assert ctx.root_execution_id == "top-1"
    assert ctx.parent_execution_id is None
    assert ctx.parent_pipeline_id is None
