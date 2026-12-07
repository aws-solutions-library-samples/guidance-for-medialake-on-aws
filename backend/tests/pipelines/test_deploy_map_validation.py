"""Deploy-time map-items eligibility gate.

Pins the STEP 3 ``PIPE_MAP_VALIDATION`` fail-closed behavior:

* a map-items processor whose catalog entry lacks an EXPLICIT safe
  ``write_scope`` is rejected (undeclared defaults to shared_resource);
* ``map_compatible: false`` is rejected;
* a processor instance that is not a node in the pipeline is rejected;
* an invalid map configuration is rejected before any provisioning;
* a fully eligible processor deploys end-to-end.
"""

from __future__ import annotations

import uuid

import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TENANT = "tenant-a"
PIPELINE = "pipe-map-001"


def _map_config(**overrides) -> dict:
    config = {
        "items_path": "items",
        "chunking": {"strategy": "count", "chunk_count": 10},
        "max_concurrency": 5,
        "max_iterations": 100,
        "processor": {"node_instance_id": "n_proc"},
        "failure_policy": {"mode": "fail_fast"},
        "reduce": {"strategy": "manifest"},
    }
    config.update(overrides)
    return config


def _seed_map_pipeline(repo, *, map_config: dict | None = None) -> str:
    """trigger → map-items → sink, with the processor on the canvas."""
    from domain.models import NodeCategory

    token = uuid.uuid4().hex
    map_node = make_action_node("n_map", alias="fan_out", node_type="map-items").model_copy(
        update={
            "category": NodeCategory.FLOW,
            "configuration": map_config or _map_config(),
        }
    )
    nodes = [
        make_trigger_node("n_trigger1"),
        map_node,
        make_action_node("n_proc", alias="process_chunk", node_type="send-email"),
        make_action_node("n_sink", alias="collect", node_type="image-generation"),
    ]
    edges = [
        make_edge("e1", "n_trigger1", "n_map"),
        make_edge("e2", "n_map", "n_sink"),
    ]
    pipeline = make_pipeline(
        PIPELINE,
        TENANT,
        status="initializing",
        version_token=token,
        nodes=nodes,
        edges=edges,
    )
    repo.create(TENANT, pipeline)
    return token


def _deploy(env, token):
    from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

    return deploy_pipeline(
        {
            "action": "deploy",
            "pipeline_id": PIPELINE,
            "tenant_id": TENANT,
            "version_token": token,
            "user_id": "user-1",
        },
        repo=env.repo,
        provisioner=env.provisioner,
        sfn_gen=env.sfn_gen,
        events_client=env.events_client,
        node_definitions=env.node_definitions,
    )


def _build_env():
    env = build_deploy_env(["map-items", "send-email", "image-generation"])
    # The deploy-env definitions carry only provisioning metadata; the map
    # eligibility gate additionally reads execution_pattern + write_scope.
    for node_type in ("map-items", "send-email", "image-generation"):
        env.node_definitions[node_type]["execution_pattern"] = "lambda"
    return env


def _assert_map_validation_failure(env, token, *, fragment: str) -> None:
    from pipelines.workers.deploy_pipeline.handler import DeployError

    with pytest.raises(DeployError) as exc_info:
        _deploy(env, token)

    assert exc_info.value.code == "PIPE_MAP_VALIDATION"
    assert fragment in str(exc_info.value)
    row = env.repo.get(TENANT, PIPELINE)
    assert row.status.value == "failed"
    assert row.deployment_error is not None
    assert row.deployment_error["code"] == "PIPE_MAP_VALIDATION"


def _assert_map_validation_succeeds(env, token) -> None:
    """The gate passes and the deploy lands."""
    result = _deploy(env, token)
    assert result["status"] == "deployed"
    row = env.repo.get(TENANT, PIPELINE)
    assert row.status.value == "deployed"


class TestMapProcessorEligibilityGate:
    def test_undeclared_write_scope_is_rejected(self) -> None:
        """write_scope undeclared → shared_resource → deploy fails CLOSED."""
        with mock_aws():
            env = _build_env()
            # send-email (the processor) deliberately has NO write_scope.
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="write_scope")

    def test_unsafe_write_scope_is_rejected(self) -> None:
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "shared_resource"
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="write_scope")

    def test_map_compatible_false_is_rejected(self) -> None:
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            env.node_definitions["send-email"]["map_compatible"] = False
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="map_compatible")

    def test_a_non_python_processor_is_rejected(self) -> None:
        """Only the Python middleware implements chunk I/O; a JS processor would read
        the shared input and overwrite the shared output from every iteration."""
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            env.node_definitions["send-email"]["runtime"] = "nodejs24.x"
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="Python node")

    def test_an_ineligible_execution_pattern_is_rejected(self) -> None:
        """Agent, container and event-driven processors stay excluded.

        `task_token` and `human_approval` used to fail here too, which is what made a
        blocking review one-per-run. They are now eligible — an inline Map supports
        `.waitForTaskToken` — so the exclusion is asserted with a pattern whose
        completion the Map genuinely cannot observe per item.
        """
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            env.node_definitions["send-email"]["execution_pattern"] = "ecs_fargate"
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="execution_pattern")

    def test_a_blocking_processor_is_eligible(self) -> None:
        """The point of the change: a review can be fanned out over candidates.

        `human_approval` with a safe write scope now passes the gate, so an identity
        pipeline reviews every candidate cluster in ONE run instead of needing one run
        per face.
        """
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "read_only"
            env.node_definitions["send-email"]["execution_pattern"] = "human_approval"
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_succeeds(env, token)

    def test_a_blocking_processor_still_needs_a_safe_write_scope(self) -> None:
        """Eligibility relaxed the PATTERN check, not the isolation guarantee."""
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["execution_pattern"] = "human_approval"
            env.node_definitions["send-email"].pop("write_scope", None)
            token = _seed_map_pipeline(env.repo)
            _assert_map_validation_failure(env, token, fragment="write_scope")

    def test_a_blocking_processor_is_charged_the_higher_history_cost(self) -> None:
        """A blocking iteration costs ~12 history events, a Lambda one ~7.

        So an iteration count a Lambda fan-out passes can exhaust the 25,000-event
        quota when every iteration holds a task token open. 1,700 x 12 + 1,000 base
        exceeds the 20,000 ceiling; the same count on Lambda does not.
        """
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "read_only"
            env.node_definitions["send-email"]["execution_pattern"] = "human_approval"
            token = _seed_map_pipeline(env.repo, map_config=_map_config(max_iterations=1_700))
            _assert_map_validation_failure(env, token, fragment="history events")

    def test_processor_not_in_pipeline_is_rejected(self) -> None:
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            token = _seed_map_pipeline(
                env.repo,
                map_config=_map_config(processor={"node_instance_id": "n_ghost"}),
            )
            _assert_map_validation_failure(env, token, fragment="n_ghost")

    def test_invalid_map_config_is_rejected(self) -> None:
        """Config errors surface under the same deploy gate, pre-provisioning."""
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            token = _seed_map_pipeline(env.repo, map_config=_map_config(items_path=""))
            _assert_map_validation_failure(env, token, fragment="items_path")

    def test_eligible_processor_deploys_end_to_end(self) -> None:
        """An explicitly safe processor passes the gate and the deploy lands."""
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            token = _seed_map_pipeline(env.repo)

            result = _deploy(env, token)

            assert result["status"] == "deployed"
            row = env.repo.get(TENANT, PIPELINE)
            assert row.status.value == "deployed"


class TestVideoEmbeddingFlowDeploys:
    """The video-embedding chain deploys end-to-end: trigger → prepare-video-embedding-
    segments → map-items(chunk_size 1, eligible processor) →
    finalize-embedding-set. Pins that the four node types compose through
    catalog gating, compilation, and provisioning together — the wiring a
    template would ship."""

    def test_section7_flow_deploys(self) -> None:
        with mock_aws():
            from domain.models import NodeCategory

            env = build_deploy_env(
                [
                    "prepare-video-embedding-segments",
                    "map-items",
                    "send-email",
                    "finalize-embedding-set",
                ]
            )
            for node_type in env.node_definitions:
                env.node_definitions[node_type]["execution_pattern"] = "lambda"
            # The chunk processor must declare Map-safe writes.
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"

            token = uuid.uuid4().hex
            map_node = make_action_node("n_map", alias="fan_out", node_type="map-items").model_copy(
                update={
                    "category": NodeCategory.FLOW,
                    # Pairing: chunk_size 1 → one range descriptor per
                    # chunk, so expected chunks == planned segments.
                    "configuration": _map_config(chunking={"strategy": "size", "chunk_size": 1}),
                }
            )
            nodes = [
                make_trigger_node("n_trigger1"),
                make_action_node(
                    "n_prepare",
                    alias="plan_segments",
                    node_type="prepare-video-embedding-segments",
                ).model_copy(
                    update={
                        "configuration": {
                            "model_id": "titan-embed",
                            "model_version": "2.0",
                            "max_segment_seconds": 10_800,
                        }
                    }
                ),
                map_node,
                make_action_node("n_proc", alias="embed_range", node_type="send-email"),
                make_action_node(
                    "n_finalize",
                    alias="finalize_set",
                    node_type="finalize-embedding-set",
                ).model_copy(
                    update={
                        "configuration": {
                            "asset_id": "{{nodes.plan_segments.output.asset_id}}",
                            "embedding_set_id": ("{{nodes.plan_segments.output.embedding_set_id}}"),
                        }
                    }
                ),
            ]
            edges = [
                make_edge("e1", "n_trigger1", "n_prepare"),
                make_edge("e2", "n_prepare", "n_map"),
                make_edge("e3", "n_map", "n_finalize"),
            ]
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            result = _deploy(env, token)

            assert result["status"] == "deployed"
            row = env.repo.get(TENANT, PIPELINE)
            assert row.status.value == "deployed"
            # Every chain node provisioned; the map processor is chunk-invoked,
            # not a top-level state, but its Lambda exists.
            for alias in ("plan_segments", "fan_out", "embed_range", "finalize_set"):
                assert alias in row.lambda_arns


class TestMapGateCannotStrandThePipeline:
    """The gate runs AFTER the optimistic lock has moved the row to

    ``provisioning`` and BEFORE the STEP 5 try/except that nets stray failures, so
    anything escaping it left the row stuck mid-deploy: no ``deployment_error``, no
    failure event, and unrecoverable, because the next deploy's lock expects
    ``initializing`` and exits as a lock conflict.

    ``except MapConfigError`` alone did not hold that line. ``MapConfigError``
    subclasses ``ValueError`` — not the reverse — so a plain ``ValueError`` from
    malformed author JSON walked straight past it.
    """

    def test_a_non_numeric_map_config_value_fails_the_deploy_visibly(self) -> None:
        # Reachable from ordinary API input: `configuration` carries no schema.
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            token = _seed_map_pipeline(env.repo, map_config=_map_config(max_concurrency="five"))
            # Fails as a normal validation failure, and the row is FAILED — the
            # old behaviour raised ValueError out of the Lambda with the row left
            # in `provisioning`.
            _assert_map_validation_failure(env, token, fragment="max_concurrency")

    def test_an_unexpected_fault_in_the_gate_still_marks_the_row_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The belt to map_config's braces: any fault is reported, not swallowed

        and not escaped. Simulated at the eligibility check, which is the part of
        the gate that reads catalog data this test can control.
        """
        with mock_aws():
            env = _build_env()
            env.node_definitions["send-email"]["write_scope"] = "item_isolated"
            token = _seed_map_pipeline(env.repo)

            import domain.map_config as map_config_module

            def _boom(*_args, **_kwargs):
                raise RuntimeError("catalog read failed")

            monkeypatch.setattr(map_config_module, "validate_processor_eligibility", _boom)

            _assert_map_validation_failure(env, token, fragment="unexpected error")
