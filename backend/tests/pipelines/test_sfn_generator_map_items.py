"""map-items compilation tests.

Pins the three-state chain (prepare → Inline Map → finalize), the bare-index
state contract, fail-closed config/processor validation, and the delay node's
Wait completion.
"""

from __future__ import annotations

import pytest
from domain.map_config import MapConfigError, parse_map_items_config
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import AslGenerationError, SfnDefinitionGenerator


def _node(
    instance_id,
    alias,
    node_type="test-node",
    category=NodeCategory.MEDIA_PROCESSING,
    configuration=None,
):
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration or {},
    )


def _edge(source, target):
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


def _map_config(**overrides) -> dict:
    config = {
        "items_path": "items",
        "chunking": {"strategy": "size", "chunk_size": 100},
        "max_concurrency": 5,
        "max_iterations": 1000,
        "processor": {"node_instance_id": "n_proc"},
        "failure_policy": {"mode": "fail_fast"},
        "reduce": {"strategy": "manifest"},
    }
    config.update(overrides)
    return config


def _pipeline(map_config=None):
    """producer → map-items(processor=n_proc) → sink; processor on canvas."""
    nodes = [
        _node("n_src", "produce_items"),
        _node(
            "n_map",
            "fan_out",
            node_type="map-items",
            category=NodeCategory.FLOW,
            configuration=map_config or _map_config(),
        ),
        _node("n_proc", "process_chunk"),
        _node("n_sink", "collect"),
    ]
    edges = [_edge("n_src", "n_map"), _edge("n_map", "n_sink")]
    arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}
    return nodes, edges, arns


class TestMapItemsCompilation:
    def _compile(self, map_config=None):
        nodes, edges, arns = _pipeline(map_config)
        gen = SfnDefinitionGenerator()
        return gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)

    def test_three_state_chain(self):
        asl = self._compile()
        states = asl["States"]
        assert states["fan_out"]["Type"] == "Task"
        assert states["fan_out"]["Next"] == "fan_out__map"
        assert states["fan_out__map"]["Type"] == "Map"
        assert states["fan_out__map"]["Next"] == "fan_out__finalize"
        assert states["fan_out__finalize"]["Type"] == "Task"
        assert states["fan_out__finalize"]["Next"] == "collect"

    def test_the_chain_has_no_catch_so_resume_restarts_the_failed_state(self):
        """No state of the chain catches into a Fail state, and no Catch target dangles.

        The chain used to catch into ``Handle_{id}_Error`` (a missing handler once made
        CreateStateMachine reject the definition). A redrive restarts at the state that
        failed last, so that ``Fail`` state also made every Resume fail again. A failure
        now ends the run at the chain's own prepare, Map or finalize state.
        """
        states = self._compile()["States"]
        assert not [n for n, s in states.items() if s["Type"] == "Fail"]
        for state in states.values():
            for catch in state.get("Catch", []):
                assert catch["Next"] in states
                assert states[catch["Next"]]["Type"] != "Fail"
        assert "Catch" not in states["fan_out"]

    def test_prepare_lifts_only_the_bounded_control_block(self):
        asl = self._compile()
        prepare = asl["States"]["fan_out"]
        assert prepare["Parameters"]["Payload"]["phase"] == "prepare"
        selector = prepare["ResultSelector"]
        assert selector["chunk_indexes.$"] == "$.Payload.chunk_indexes"
        assert selector["map_run_id.$"] == "$.Payload.map_run_id"
        assert selector["manifest_uri.$"] == "$.Payload.manifest_uri"

    def test_map_iterates_bare_indexes_with_processor_lambda(self):
        asl = self._compile()
        map_state = asl["States"]["fan_out__map"]
        # SFN state carries a bare index array — nothing more.
        assert map_state["ItemsPath"] == "$.nodes.n_map.chunk_indexes"
        assert map_state["MaxConcurrency"] == 5
        assert map_state["ResultPath"] is None  # iteration acks discarded
        selector = map_state["ItemSelector"]
        assert selector["chunk_index.$"] == "$$.Map.Item.Value"
        processor = map_state["ItemProcessor"]
        assert processor["ProcessorConfig"]["Mode"] == "INLINE"
        chunk = processor["States"]["fan_out__chunk"]
        assert chunk["Parameters"]["FunctionName"].endswith("process_chunk")
        # The processor receives its FULL baked node context (config +
        # identity); dynamic refs resolve against the iteration input.
        baked = chunk["Parameters"]["Payload"]["context"]
        assert baked["instance_id"] == "n_proc"
        assert baked["pipeline_id.$"] == "$.context.pipeline_id"
        assert chunk["Parameters"]["Payload"]["chunk_index.$"] == "$.chunk_index"
        assert chunk["ResultPath"] is None
        assert chunk["Retry"]  # transient/throttle retry always present

    def test_processor_never_emits_a_top_level_state(self):
        """The referenced processor runs ONLY inside the Map."""
        asl = self._compile()
        assert "process_chunk" not in asl["States"]
        nodes, edges, _ = _pipeline()
        gen = SfnDefinitionGenerator()
        state_names, _c, _a = gen.naming_plan(nodes, edges)
        assert "n_proc" not in state_names

    def test_finalize_receives_map_identity(self):
        asl = self._compile()
        finalize = asl["States"]["fan_out__finalize"]
        assert finalize["Parameters"]["Payload"]["phase"] == "finalize"
        assert finalize["Parameters"]["Payload"]["map.$"] == "$.nodes.n_map"

    def test_fail_fast_has_no_iteration_catch(self):
        asl = self._compile()
        chunk = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]
        assert "Catch" not in chunk

    def test_tolerate_mode_catches_chunk_failures(self):
        asl = self._compile(
            _map_config(failure_policy={"mode": "tolerate", "tolerate_percent": 10})
        )
        processor = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]
        chunk = processor["fan_out__chunk"]
        assert chunk["Catch"][0]["Next"] == "fan_out__chunk_failed"
        assert processor["fan_out__chunk_failed"]["Type"] == "Pass"

    def test_map_items_forces_sequential_emission(self):
        """No synthetic waves when a map-items node is present."""
        nodes, edges, _ = _pipeline()
        gen = SfnDefinitionGenerator()
        assert gen.wave_membership(nodes, edges) == {}

    def test_invalid_config_fails_the_compile(self):
        with pytest.raises(AslGenerationError, match="ASL_MAP_CONFIG"):
            self._compile(_map_config(chunking={"strategy": "size"}))  # no chunk_size

    def test_unresolvable_processor_fails_the_compile(self):
        with pytest.raises(AslGenerationError, match="ASL_MAP_PROCESSOR"):
            self._compile(_map_config(processor={"node_instance_id": "n_ghost"}))

    def test_compiler_manifest_covers_the_whole_chain(self):
        """Every shipped state — incl. the nested chunk task — resolves."""
        from domain.compiler_manifest import build_compiler_manifest, walk_asl_states

        nodes, edges, arns = _pipeline()
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        state_names, choice_names, approval_names = gen.naming_plan(nodes, edges)
        manifest = build_compiler_manifest(
            asl,
            state_names=state_names,
            choice_state_names=choice_names,
            approval_choice_names=approval_names,
            nodes_by_id={
                n.instance_id: {"node_type": n.node_type, "node_version": None, "alias": n.alias}
                for n in nodes
                if n.category != NodeCategory.TRIGGER
            },
            pipeline_id="p",
            pipeline_version=1,
            sfn_definition_hash="h",
            generated_at="t",
        )
        for name in walk_asl_states(asl):
            assert name in manifest["states"], name
        # The synthetic map/finalize states attribute to the map node.
        assert manifest["states"]["fan_out__map"]["node_instance_id"] == "n_map"
        assert manifest["states"]["fan_out__finalize"]["node_instance_id"] == "n_map"


class TestMapConfigValidation:
    def test_inline_only(self):
        with pytest.raises(MapConfigError, match="reserved"):
            parse_map_items_config(_map_config(execution_mode="distributed"))

    def test_chunking_strategies_are_mutually_exclusive(self):
        with pytest.raises(MapConfigError, match="exclusive"):
            parse_map_items_config(
                _map_config(chunking={"strategy": "size", "chunk_size": 10, "chunk_count": 2})
            )

    def test_count_strategy_requires_chunk_count(self):
        config = parse_map_items_config(
            _map_config(chunking={"strategy": "count", "chunk_count": 8})
        )
        assert config.chunk_count == 8
        assert config.chunk_size is None

    def test_inline_concurrency_ceiling(self):
        with pytest.raises(MapConfigError, match="between 1 and 40"):
            parse_map_items_config(_map_config(max_concurrency=41))

    def test_iterations_hard_ceiling(self):
        with pytest.raises(MapConfigError, match="between 1 and 5000"):
            parse_map_items_config(_map_config(max_iterations=5001))

    def test_above_cap_requires_history_budget(self):
        """1,001–5,000 chunks: permitted only when the history budget fits
        with the reserved margin. 5,000 × 7 events = 35,000 > the
        20,000-event validated ceiling → rejected."""
        with pytest.raises(MapConfigError, match="history events"):
            parse_map_items_config(_map_config(max_iterations=5000))
        # Within budget: 2,000 × 7 + 1,000 base = 15,000 ≤ 20,000 → allowed.
        config = parse_map_items_config(_map_config(max_iterations=2000))
        assert config.max_iterations == 2000

    def test_spacing_ms_is_removed(self):
        with pytest.raises(MapConfigError, match="spacing_ms"):
            parse_map_items_config(_map_config(spacing_ms=100))

    def test_processor_eligibility_fails_closed(self):
        from domain.map_config import validate_processor_eligibility

        # Undeclared write_scope → shared_resource → rejected.
        with pytest.raises(MapConfigError, match="shared_resource"):
            validate_processor_eligibility({"execution_pattern": "lambda"}, node_type="some-node")
        # Patterns whose per-item completion the Map cannot observe stay excluded.
        for pattern in ("ecs_fargate", "agentcore", "eventbridge"):
            with pytest.raises(MapConfigError, match="execution_pattern"):
                validate_processor_eligibility(
                    {"execution_pattern": pattern, "write_scope": "read_only"},
                    node_type=f"{pattern}-node",
                )
        # map_compatible=false is an explicit opt-out.
        with pytest.raises(MapConfigError, match="map_compatible"):
            validate_processor_eligibility(
                {
                    "execution_pattern": "lambda",
                    "map_compatible": False,
                    "write_scope": "read_only",
                },
                node_type="opt-out",
            )
        # Explicitly safe scope passes.
        validate_processor_eligibility(
            {"execution_pattern": "lambda", "write_scope": "item_isolated"},
            node_type="safe-node",
        )

    def test_a_blocking_processor_is_eligible_because_inline_map_supports_task_tokens(self):
        """`human_approval` / `task_token` were excluded, which made a review one-per-run.

        An INLINE Map does support `.waitForTaskToken`, and this module is inline-only by
        construction, so the exclusion cost a real capability without buying safety. The
        properties that matter — write isolation and a bounded history budget — are
        enforced separately.
        """
        from domain.map_config import validate_processor_eligibility

        for pattern in ("human_approval", "task_token"):
            validate_processor_eligibility(
                {"execution_pattern": pattern, "write_scope": "read_only"},
                node_type="identity-review",
            )

    def test_a_blocking_processor_still_needs_a_safe_write_scope(self):
        from domain.map_config import validate_processor_eligibility

        with pytest.raises(MapConfigError, match="shared_resource"):
            validate_processor_eligibility(
                {"execution_pattern": "human_approval"}, node_type="identity-review"
            )

    def test_a_blocking_iteration_is_charged_more_history_than_a_lambda_one(self):
        """Otherwise the quota check understates a fan-out of open task tokens."""
        from domain.map_config import history_budget_events

        assert history_budget_events(100, blocking=True) > history_budget_events(100)
        # The default stays the Lambda rate, so no existing caller's arithmetic moves.
        assert history_budget_events(100) == history_budget_events(100, blocking=False)

    def test_the_budget_gate_rejects_a_blocking_fan_out_that_would_exhaust_history(self):
        from domain.map_config import validate_history_budget

        # Fine on Lambda, over the ceiling once every iteration holds a token open.
        validate_history_budget(1_700)
        with pytest.raises(MapConfigError, match="history events"):
            validate_history_budget(1_700, blocking=True)

    def test_is_blocking_processor_reads_the_pattern(self):
        from domain.map_config import is_blocking_processor

        assert is_blocking_processor({"execution_pattern": "human_approval"}) is True
        assert is_blocking_processor({"execution_pattern": "task_token"}) is True
        assert is_blocking_processor({"execution_pattern": "lambda"}) is False
        assert is_blocking_processor({}) is False


class TestDelayWaitCompletion:
    def _wait_state(self, configuration):
        nodes = [
            _node("n_1", "before"),
            _node(
                "n_2",
                "pause",
                node_type="delay",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "wait", **configuration},
            ),
            _node("n_3", "after"),
        ]
        edges = [_edge("n_1", "n_2"), _edge("n_2", "n_3")]
        arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        return asl["States"]["pause"]

    def test_delay_seconds_config(self):
        state = self._wait_state({"seconds": 30})
        assert state == {"Type": "Wait", "Seconds": 30, "Next": "after"}

    def test_seconds_clamped_to_contract(self):
        assert self._wait_state({"seconds": 5000})["Seconds"] == 900
        assert self._wait_state({"seconds": 0})["Seconds"] == 1

    def test_legacy_wait_seconds_still_resolves(self):
        assert self._wait_state({"wait_seconds": 42})["Seconds"] == 42


def _approval_node(instance_id, alias, configuration=None):
    """A HUMAN_APPROVAL processor, as `identity-review` is authored."""
    return NodeConfig(
        instance_id=instance_id,
        node_type="identity-review",
        alias=alias,
        category=NodeCategory.REVIEW,
        execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
        configuration=configuration if configuration is not None else {},
    )


def _pipeline_with_approval_processor(processor_config=None):
    """producer → map-items(processor=n_review) → sink, processor is an approval."""
    nodes = [
        _node("n_src", "produce_items"),
        _node(
            "n_map",
            "fan_out",
            node_type="map-items",
            category=NodeCategory.FLOW,
            configuration=_map_config(processor={"node_instance_id": "n_review"}),
        ),
        _approval_node("n_review", "ask_who_this_is", processor_config),
        _node("n_sink", "collect"),
    ]
    edges = [_edge("n_src", "n_map"), _edge("n_map", "n_sink")]
    arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}
    return nodes, edges, arns


class TestAnApprovalProcessorGetsTheCallbackShape:
    """A review fanned out under map-items must still pause on its task token.

    The chunk Task was hard-coded to ``lambda:invoke``, so an approval processor was
    compiled into the fire-and-forget shape and received no token. On a deployment every
    iteration of ``person-identity-review-pipeline`` raised the node's own guard —
    "waitForCompletion is true but no Step Functions task token was injected" — 32 times,
    once per candidate cluster. One review per cluster under ``map-items`` is the only way
    that pipeline is authored, so the entire review-gated path was unreachable.
    """

    def _chunk_state(self, processor_config=None):
        nodes, edges, arns = _pipeline_with_approval_processor(processor_config)
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        item_states = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]
        return item_states["fan_out__chunk"]

    def test_the_resource_is_the_callback_variant(self):
        chunk = self._chunk_state()
        assert chunk["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"

    def test_the_iterations_own_task_token_is_passed(self):
        """`$$.Task.Token` is the Context Object. Inside a Map it is the ITERATION's
        token, which is what makes one decision resume one iteration rather than the
        whole Map."""
        chunk = self._chunk_state()
        assert chunk["Parameters"]["Payload"]["taskToken.$"] == "$$.Task.Token"

    def test_the_chunk_references_are_still_S3_only(self):
        """The callback shape must not disturb the reference rule: iterations carry references, never
        item payloads."""
        payload = self._chunk_state()["Parameters"]["Payload"]
        assert payload["chunk_index.$"] == "$.chunk_index"
        assert payload["map.$"] == "$.map"
        assert "context" in payload

    def test_an_sla_becomes_a_heartbeat(self):
        """The review callback's safety net. Without it a lost callback hangs the iteration until the
        execution's own limit, which for a review-gated pipeline is effectively forever."""
        chunk = self._chunk_state({"timeoutHours": 48})
        assert chunk["HeartbeatSeconds"] == (48 + 1) * 3600

    def test_no_sla_means_no_heartbeat(self):
        chunk = self._chunk_state()
        assert "HeartbeatSeconds" not in chunk

    def test_wait_for_completion_false_keeps_the_plain_invoke(self):
        """`waitForCompletion: false` means create the review and carry on, so the plain
        Task is correct — a token there would pause on a callback nobody will send."""
        chunk = self._chunk_state({"waitForCompletion": False})
        assert chunk["Resource"] == "arn:aws:states:::lambda:invoke"
        assert "taskToken.$" not in chunk["Parameters"]["Payload"]
        assert "HeartbeatSeconds" not in chunk

    def test_a_plain_lambda_processor_is_unchanged(self):
        """The common case: detection windows must not acquire a token they never
        complete."""
        nodes, edges, arns = _pipeline()
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        chunk = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]
        assert chunk["Resource"] == "arn:aws:states:::lambda:invoke"
        assert "taskToken.$" not in chunk["Parameters"]["Payload"]


def _task_token_node(instance_id, alias, configuration=None):
    """A `task_token` processor, as `transcribe-window-submit` is authored."""
    return NodeConfig(
        instance_id=instance_id,
        node_type="transcribe-window-submit",
        alias=alias,
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        configuration=configuration if configuration is not None else {},
    )


def _pipeline_with_task_token_processor(processor_config=None):
    """producer → map-items(processor=n_submit) → sink, processor parks on a job."""
    nodes = [
        _node("n_src", "plan_windows"),
        _node(
            "n_map",
            "fan_out",
            node_type="map-items",
            category=NodeCategory.FLOW,
            configuration=_map_config(processor={"node_instance_id": "n_submit"}),
        ),
        _task_token_node("n_submit", "submit_window", processor_config),
        _node("n_sink", "collect"),
    ]
    edges = [_edge("n_src", "n_map"), _edge("n_map", "n_sink")]
    arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}
    return nodes, edges, arns


class TestATaskTokenProcessorGetsTheCallbackShape:
    """A per-item ASYNC JOB fanned out under map-items parks on its iteration's token.

    This is what lets a submit node queue one Models job per window and suspend with no
    Lambda holding the clock: the job may sit in a backlog for an hour and the only cost
    is wall time. `transcribe-window@1` polled inside one Lambda instead, and on a bulk
    ingest 41 of 42 diarizations failed at its 840 s budget while the model fleet sat
    idle behind a twenty-deep admission queue.
    """

    def _chunk_state(self, processor_config=None):
        nodes, edges, arns = _pipeline_with_task_token_processor(processor_config)
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        return asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]

    def test_the_resource_is_the_callback_variant(self):
        chunk = self._chunk_state()
        assert chunk["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
        assert chunk["Parameters"]["Payload"]["taskToken.$"] == "$$.Task.Token"

    def test_the_wait_is_bounded_by_timeout_seconds_with_the_task_token_default(self):
        """Same policy as a top-level task_token state: 6 h unless the node says."""
        assert self._chunk_state()["TimeoutSeconds"] == 21600
        assert self._chunk_state({"timeout_seconds": 10800})["TimeoutSeconds"] == 10800

    def test_no_heartbeat_unless_asked(self):
        """A defaulted heartbeat is how the default video pipeline died at 35 minutes."""
        chunk = self._chunk_state({"timeout_seconds": 10800})
        assert "HeartbeatSeconds" not in chunk

    def test_an_explicit_heartbeat_is_kept_when_it_fits_under_the_timeout(self):
        chunk = self._chunk_state({"timeout_seconds": 10800, "heartbeat_seconds": 3600})
        assert chunk["HeartbeatSeconds"] == 3600

    def test_a_heartbeat_at_or_above_the_timeout_is_dropped(self):
        """ASL rejects HeartbeatSeconds >= TimeoutSeconds; drop it rather than fail the deploy."""
        chunk = self._chunk_state({"timeout_seconds": 1800, "heartbeat_seconds": 1800})
        assert "HeartbeatSeconds" not in chunk

    def test_the_callbacks_land_where_finalize_reads_them(self):
        nodes, edges, arns = _pipeline_with_task_token_processor()
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        assert asl["States"]["fan_out__map"]["ResultPath"] == "$.nodes.n_map.callbacks"


class TestABlockingProcessorsCallbacksSurvive:
    """A `.waitForTaskToken` iteration's result is the ONLY place its work exists.

    A Lambda processor writes `output.json` and then returns, so discarding the
    iteration ack loses nothing. A blocking processor writes `output.json` *before
    it suspends* — that document holds the handle it needed to hand out, not the
    outcome — and the outcome arrives later as the SendTaskSuccess payload, which
    Step Functions makes the Task result. Discarding it there is silent: the
    review-gated identity pipeline ran to SUCCEEDED on a deployment with
    `skipped_count: 33, overlay_row_count: 0` and no error anywhere, because
    every decision had been thrown away and `identity-apply` correctly treats a
    chunk with no decision as a deferral.
    """

    def _compile(self, *, waits=True, failure_policy=None):
        nodes, edges, arns = _pipeline(
            _map_config(**({"failure_policy": failure_policy} if failure_policy else {}))
        )
        processor = next(n for n in nodes if n.instance_id == "n_proc")
        blocking = NodeConfig(
            instance_id=processor.instance_id,
            node_type="identity-review",
            alias=processor.alias,
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
            configuration={"waitForCompletion": waits},
        )
        nodes = [blocking if n.instance_id == "n_proc" else n for n in nodes]
        gen = SfnDefinitionGenerator()
        return gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)

    def test_the_iteration_result_is_not_discarded(self):
        asl = self._compile()
        chunk = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]
        assert chunk["Resource"].endswith(".waitForTaskToken")
        # No ResultPath at all → the callback payload IS the iteration output.
        assert "ResultPath" not in chunk

    def test_the_callbacks_land_where_finalize_reads_them(self):
        """`finalize` is handed `$.nodes.n_map`, so that is the only place it can
        find them — and the key must not clobber prepare's control block."""
        asl = self._compile()
        assert asl["States"]["fan_out__map"]["ResultPath"] == "$.nodes.n_map.callbacks"
        assert asl["States"]["fan_out__finalize"]["Parameters"]["Payload"]["map.$"] == (
            "$.nodes.n_map"
        )

    def test_a_lambda_processor_still_discards_its_ack(self):
        """The S3-is-the-channel contract is unchanged for the ordinary case; only
        a processor whose output cannot reach S3 in time is exempted."""
        nodes, edges, arns = _pipeline()
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        chunk = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]
        assert chunk["ResultPath"] is None
        assert asl["States"]["fan_out__map"]["ResultPath"] is None

    def test_a_create_and_continue_approval_discards_its_ack(self):
        """`waitForCompletion: false` compiles to a plain invoke, so its return
        value went to S3 like any Lambda's and there is nothing to carry."""
        asl = self._compile(waits=False)
        chunk = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]["fan_out__chunk"]
        assert chunk["Resource"] == "arn:aws:states:::lambda:invoke"
        assert chunk["ResultPath"] is None
        assert asl["States"]["fan_out__map"]["ResultPath"] is None

    def test_tolerate_mode_keeps_one_result_slot_per_item(self):
        """Positional pairing is what finalize uses, so a tolerated failure must
        still occupy its slot rather than shortening the array."""
        asl = self._compile(
            failure_policy={"mode": "tolerate", "tolerate_percent": 10},
        )
        processor = asl["States"]["fan_out__map"]["ItemProcessor"]["States"]
        assert processor["fan_out__chunk"]["Catch"][0]["Next"] == "fan_out__chunk_failed"
        assert processor["fan_out__chunk_failed"]["Type"] == "Pass"


class TestARedeployCanHashAMapPipeline:
    """The incremental diff hashes the ASL, so it must be able to GENERATE it.

    `compute_resource_diff` built its ARN symbol table keyed by instance_id while
    the generator looks ARNs up by alias. Every lookup missed. An ordinary Task
    quietly fell back to the generator's default ARN — so "has the ASL changed?"
    was answered against an ASL in which no node had its own Lambda — but a
    `map-items` node refuses to compile a processor with no ARN, and raised
    ASL_MAP_PROCESSOR from inside the deploy worker's diff step.

    That aborted the worker while it held the deploy lock, so `POST
    /pipelines/{id}/deploy` on any pipeline containing a Map — which is every
    person/face pipeline — left the pipeline pinned in `provisioning` until the
    stale detector reaped it 20 minutes later. Asserted with the REAL generator,
    because a stub hash function cannot fail this way and is what let the
    property tests pass while encoding the wrong key.
    """

    def _diff(self):
        import hashlib
        import json as _json

        from domain.incremental import compute_config_hash, compute_resource_diff
        from domain.resource_manifest import LambdaResourceEntry, ResourceManifest

        nodes, edges, arns = _pipeline()
        gen = SfnDefinitionGenerator()
        settings = PipelineSettings()

        def sfn_hash(hash_nodes, hash_edges, lambda_arns):
            asl = gen.generate(hash_nodes, hash_edges, settings, lambda_arns=lambda_arns)
            canonical = _json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str)
            return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        manifest = ResourceManifest(
            iam_role_arn="arn:aws:iam::1:role/pipe",
            sfn_arn="arn:aws:states:us-east-1:1:stateMachine/pipe",
        )
        for node in nodes:
            manifest.lambdas[node.instance_id] = LambdaResourceEntry(
                arn=arns[node.alias],
                node_instance_id=node.instance_id,
                node_type=node.node_type,
                version="1.0.0",
                code_sha256="sha-1",
                config_hash=compute_config_hash(node.configuration),
            )
        manifest.sfn_definition_hash = sfn_hash(nodes, edges, arns)

        return compute_resource_diff(
            manifest,
            nodes,
            edges,
            artifact_resolver=lambda _t: ("s3://b/k", "sha-1"),
            env_builder=lambda node: {"NODE_INSTANCE_ID": node.instance_id},
            sfn_hash=sfn_hash,
            trigger_pattern_hash=lambda node: "pat",
        )

    def test_the_diff_does_not_raise_on_a_map_pipeline(self):
        assert self._diff() is not None

    def test_an_unchanged_map_pipeline_needs_no_state_machine_update(self):
        """The point of the symbol table: the diff must reproduce the ASL the
        provisioner hashed. Keyed wrong it could not, so a no-op redeploy of a
        Map pipeline rewrote the state machine even when it did get that far."""
        assert self._diff().sfn_needs_update is False
