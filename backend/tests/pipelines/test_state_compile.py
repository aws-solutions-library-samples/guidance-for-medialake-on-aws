"""Compiling pipeline state into node contexts, and the test path."""

from __future__ import annotations

import json
import uuid

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.state_settings import (
    compile_node_state,
    compile_state_context,
    node_block_keeps_state,
    parse_state_settings,
)
from infra.sfn_generator import SfnDefinitionGenerator

STATE_DECL = {
    "pipeline": [{"slot": "hour", "access": "read_write"}, {"slot": "names", "access": "read"}],
    "step": {"access": "read_write", "schema_version": 2, "sensitive": True},
    "trigger": {"access": "read"},
}


def _state(**raw):
    state, problems = parse_state_settings(
        {
            "partitions": 8,
            "groupKey": "{{trigger.subject.assetId}}",
            "scopes": {"pipeline": {}, "step": {}, "execution": {}},
            **raw,
        }
    )
    assert problems == []
    return state


def _context(state, *, test=False, timeout=None):
    return compile_state_context(
        state,
        table="mlake-dev-pipeline-trigger-state",
        tenant_id="t-1",
        pipeline_id="p-1",
        overflow_bucket="mlake-dev-pipeline-data",
        timeout_seconds=timeout,
        test=test,
    )


class TestCompileContext:
    def test_deployed_context(self):
        ctx = _context(_state())
        assert ctx["ns"] == "e1"
        assert ctx["partitions"] == 8
        assert ctx["grouped"] is True
        assert ctx["tenant_id"] == "t-1" and ctx["pipeline_id"] == "p-1"
        assert ctx["overflow_prefix"] == "pipeline-state/t-1/p-1/"
        assert ctx["scopes"]["pipeline"] == {"ttl_days": 30, "max_bytes": 4 * 1024 * 1024}

    def test_execution_scope_outlives_the_run(self):
        ctx = _context(_state(), timeout=5 * 86_400)
        assert ctx["scopes"]["execution"]["ttl_days"] == 6

    def test_test_runs_use_their_own_namespace_and_one_day(self):
        ctx = _context(_state(epoch=3), test=True)
        assert ctx["ns"] == "t3"
        assert {s["ttl_days"] for s in ctx["scopes"].values()} == {1}

    def test_node_block_maps_slots_through_state_documents(self):
        block = compile_node_state(_context(_state()), STATE_DECL, {"hour": "hour-v2"})
        assert block["slots"]["hour"] == {
            "name": "hour-v2",
            "access": "read_write",
            "sensitive": False,
        }
        assert block["slots"]["names"]["name"] == "names"
        assert block["step"] == {"access": "read_write", "schema_version": 2, "sensitive": True}
        assert block["trigger"] == {"access": "read"}
        assert "execution" not in block

    def test_optional_slot_is_compiled_when_the_pipeline_scope_is_on(self):
        decl = {"pipeline": [{"slot": "names", "access": "read_write", "optional": True}]}
        block = compile_node_state(_context(_state()), decl)
        assert block["slots"]["names"]["access"] == "read_write"
        assert node_block_keeps_state(block)

    def test_optional_slot_is_left_out_without_the_pipeline_scope(self):
        decl = {
            "pipeline": [
                {"slot": "names", "access": "read_write", "optional": True},
                {"slot": "hour", "access": "read"},
            ]
        }
        block = compile_node_state(_context(_state(scopes={"step": {}})), decl)
        assert list(block["slots"]) == ["hour"], "a required slot is never dropped"
        only_optional = {"pipeline": decl["pipeline"][:1]}
        block = compile_node_state(_context(_state(scopes={"step": {}})), only_optional)
        assert block["slots"] == {}
        assert not node_block_keeps_state(block)


def _node(iid: str, node_type: str, alias: str) -> NodeConfig:
    return NodeConfig(
        instance_id=iid,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.0.0",
    )


def _tasks(asl: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}

    def walk(states: dict) -> None:
        for name, st in states.items():
            if st.get("Type") == "Task":
                out[name] = st
            for branch in st.get("Branches", []) or []:
                walk(branch.get("States", {}))

    walk(asl["States"])
    return out


class TestGenerator:
    def _generate(self, *, reuse: bool):
        nodes = [_node("n_state1", "stateful", "advance"), _node("n_plain1", "plain", "plain")]
        edges = [
            EdgeConfig(
                id="e1",
                source="n_state1",
                source_handle="out",
                target="n_plain1",
                target_handle="in",
                data_type="any",
            )
        ]
        reuse_meta = {"allow_reuse": True, "code_package_digest": "sha256:" + "a" * 64}
        return SfnDefinitionGenerator().generate(
            nodes,
            edges,
            PipelineSettings(state=_state()),
            node_state={"stateful@1.0.0": STATE_DECL},
            state_context=_context(_state()),
            node_reuse={"stateful@1.0.0": reuse_meta, "plain@1.0.0": reuse_meta} if reuse else {},
        )

    def test_state_node_gets_the_block_and_the_group_path(self):
        tasks = _tasks(self._generate(reuse=False))
        payloads = {t["Parameters"]["Payload"]["context"]["instance_id"]: t for t in tasks.values()}
        stateful = payloads["n_state1"]["Parameters"]["Payload"]["context"]
        assert stateful["state_group.$"] == "$.context.state_group"
        assert stateful["state"]["slots"]["hour"]["access"] == "read_write"
        assert stateful["state"]["table"] == "mlake-dev-pipeline-trigger-state"
        plain = payloads["n_plain1"]["Parameters"]["Payload"]["context"]
        assert "state" not in plain and "state_group.$" not in plain

    def test_optional_only_node_gets_no_block_without_state(self):
        decl = {"pipeline": [{"slot": "names", "access": "read_write", "optional": True}]}
        nodes = [_node("n_opt1", "optional", "collect")]
        for settings, context in (
            (PipelineSettings(), None),
            (
                PipelineSettings(state=_state(scopes={"step": {}})),
                _context(_state(scopes={"step": {}})),
            ),
        ):
            asl = SfnDefinitionGenerator().generate(
                nodes,
                [],
                settings,
                node_state={"optional@1.0.0": decl},
                state_context=context,
            )
            (task,) = _tasks(asl).values()
            node_ctx = task["Parameters"]["Payload"]["context"]
            assert "state" not in node_ctx and "state_group.$" not in node_ctx

    def test_optional_node_gets_the_block_when_the_pipeline_keeps_state(self):
        decl = {"pipeline": [{"slot": "names", "access": "read_write", "optional": True}]}
        asl = SfnDefinitionGenerator().generate(
            [_node("n_opt1", "optional", "collect")],
            [],
            PipelineSettings(state=_state()),
            node_state={"optional@1.0.0": decl},
            state_context=_context(_state()),
        )
        (task,) = _tasks(asl).values()
        node_ctx = task["Parameters"]["Payload"]["context"]
        assert node_ctx["state"]["slots"]["names"]["access"] == "read_write"
        assert node_ctx["state_group.$"] == "$.context.state_group"

    def test_state_node_never_gets_a_replay_block(self):
        tasks = _tasks(self._generate(reuse=True))
        payloads = {
            t["Parameters"]["Payload"]["context"]["instance_id"]: t["Parameters"]["Payload"]
            for t in tasks.values()
        }
        assert "replay" not in payloads["n_state1"]
        assert "replay" in payloads["n_plain1"]


class TestDeployHelpers:
    def test_trigger_env_carries_group_key_and_hold_budget(self):
        from pipelines.workers.deploy_pipeline.handler import _pipeline_state_env

        env = json.loads(
            _pipeline_state_env(
                _state(singleFlight=True, groupKeyByOrigin={"schedule": None}),
                {"TimeoutSeconds": 1800},
            )
        )
        assert env == {
            "group_key": "{{trigger.subject.assetId}}",
            "group_key_by_origin": {"schedule": None},
            "single_flight": True,
            "coalesce_event_types": [],
            "hold_budget_seconds": 2100,
        }
        assert json.loads(_pipeline_state_env(_state(), {}))["hold_budget_seconds"] == 3900
        assert _pipeline_state_env(None, {}) == ""

    def test_trigger_env_carries_coalesce_event_types(self):
        from pipelines.workers.deploy_pipeline.handler import _pipeline_state_env

        env = json.loads(
            _pipeline_state_env(
                _state(singleFlight=True, coalesce={"eventTypes": ["AssetMetadataUpdated"]}),
                {"TimeoutSeconds": 1800},
            )
        )
        assert env["coalesce_event_types"] == ["AssetMetadataUpdated"]

    def test_test_group_resolves_from_the_test_payload(self):
        from pipelines.workers.deploy_pipeline.handler import _test_state_group

        settings = PipelineSettings(state=_state())
        payload = {"subject": {"kind": "asset", "assetId": "a-1"}}
        assert _test_state_group(settings, payload) == "a-1"
        assert _test_state_group(PipelineSettings(), payload) == ""

    def test_unresolved_test_group_is_refused_with_pipe_036(self):
        from pipelines.workers.deploy_pipeline.handler import DeployError, _test_state_group

        with pytest.raises(DeployError) as exc:
            _test_state_group(PipelineSettings(state=_state()), {"hello": "world"})
        assert exc.value.code == "PIPE_049"
        assert "trigger.subject.assetId" in str(exc.value)

    def test_state_hash_changes_with_the_settings(self):
        from pipelines.workers.deploy_pipeline.handler import _state_hash

        assert _state_hash(PipelineSettings()) == ""
        a = _state_hash(PipelineSettings(state=_state()))
        b = _state_hash(PipelineSettings(state=_state(singleFlight=True)))
        assert a and b and a != b


def test_deployed_role_without_the_state_grant_refuses_the_test():
    """A draft that turned state on cannot borrow a deployed role that lacks the grant."""
    from unittest.mock import MagicMock

    from domain.models import DeploymentStatus

    from pipelines.workers.deploy_pipeline.handler import DeployError, test_pipeline
    from tests.pipelines._deploy_env import make_action_node, make_pipeline, make_trigger_node

    pipeline = make_pipeline(
        "p-1",
        "t-1",
        status=DeploymentStatus.DEPLOYED.value,
        version_token=uuid.uuid4().hex,
        nodes=[make_trigger_node("n_trigger1"), make_action_node("n_a1", alias="a")],
        edges=[],
        settings=PipelineSettings(state=_state()),
    )
    pipeline.resource_manifest = {"iam_role_arn": "arn:aws:iam::1:role/r", "state_partitions": 0}
    repo = MagicMock()
    repo.get.return_value = pipeline
    node_type = pipeline.configuration.nodes[1].node_type
    with pytest.raises(DeployError) as exc:
        test_pipeline(
            {
                "tenant_id": "t-1",
                "pipeline_id": "p-1",
                "test_payload": {"subject": {"kind": "asset", "assetId": "a-1"}},
            },
            repo=repo,
            execution_repo=MagicMock(),
            provisioner=MagicMock(),
            sfn_gen=MagicMock(),
            node_definitions={node_type: {"execution_pattern": "lambda"}},
        )
    assert exc.value.code == "PIPE_TEST_STATE_UNGRANTED"
