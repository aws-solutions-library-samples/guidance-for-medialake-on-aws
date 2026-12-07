"""Step reuse in the compiled ASL: the ``replay`` block.

A reuse-eligible node — its pinned catalog version says ``allow_reuse`` and has a
code digest — gets a ``replay`` block in its Task payload. The node middleware
decides inside the invocation: identity from resolved config + declared inputs +
the subject's content hash, pointer lookup, and on a hit it completes the step by
reference without running the handler.

Deciding inside the invocation needs no states, so it is identical at the top
level, inside a wave's Parallel branch and on a conditional path.
"""

from __future__ import annotations

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from infra.sfn_generator import SfnDefinitionGenerator

_REUSE = {
    "plan-time-windows@1.0.0": {
        "allow_reuse": True,
        "code_package_digest": "sha256:" + "9" * 64,
        "runtime": "python3.13",
        "handler_identity": "",
    }
}


def _node(
    instance_id,
    alias,
    node_type="test-node",
    version="1.0.0",
    *,
    category=NodeCategory.MEDIA_PROCESSING,
    pattern=ExecutionPattern.LAMBDA,
    configuration=None,
):
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=pattern,
        configuration=configuration or {},
        version=version,
    )


def _edge(source, target, handle="out"):
    return EdgeConfig(
        id=f"{source}->{target}:{handle}",
        source=source,
        source_handle=handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def _tasks(states, out=None):
    """Every Lambda Task state, recursing into Parallel branches: name -> state."""
    out = {} if out is None else out
    for name, state in states.items():
        if state.get("Type") == "Task" and state.get("Resource", "").startswith(
            "arn:aws:states:::lambda:invoke"
        ):
            out[name] = state
        for branch in state.get("Branches", []) or []:
            _tasks(branch["States"], out)
    return out


def _replay(asl, state):
    return _tasks(asl["States"])[state]["Parameters"]["Payload"].get("replay")


class TestReplayBlock:
    def test_eligible_top_level_task_gets_the_replay_block(self):
        nodes = [_node("n_a", "a", "plan-time-windows"), _node("n_b", "b")]
        asl = SfnDefinitionGenerator().generate(
            nodes, [_edge("n_a", "n_b")], PipelineSettings(), node_reuse=_REUSE
        )
        assert _replay(asl, "a") == {
            "allow_reuse": True,
            "code_package_digest": "sha256:" + "9" * 64,
            "runtime": "python3.13",
            "handler_identity": "",
        }
        assert _replay(asl, "b") is None

    def test_a_node_that_routes_on_its_outcome_gets_none(self):
        """A reused response carries no ``routed_to``, so the Choice after an
        outcome-routing node (http-request success / client_error / server_error)
        would have nothing to route on. Such a node always runs."""
        from domain.exclusive_outputs import exclusive_handles

        assert exclusive_handles("http-request"), "http-request routes on its outcome"
        reuse = {"http-request@1.0.0": dict(_REUSE["plan-time-windows@1.0.0"])}
        nodes = [_node("n_h", "h", "http-request", version="1.3.1"), _node("n_ok", "ok")]
        asl = SfnDefinitionGenerator().generate(
            nodes, [_edge("n_h", "n_ok", "success")], PipelineSettings(), node_reuse=reuse
        )
        assert _replay(asl, "h") is None

    def test_a_map_orchestrator_gets_none(self):
        """The map's prepare Task lifts chunk_indexes and manifest_uri from the
        live response. A reused response carries only payload_uri, so a reused
        prepare failed "The JSONPath '$.Payload.chunk_indexes' ... could not be
        found" (test deployment). map-items always runs; its processor may still be reused."""
        reuse = {
            "map-items@1.0.0": dict(_REUSE["plan-time-windows@1.0.0"]),
            "plan-time-windows@1.0.0": dict(_REUSE["plan-time-windows@1.0.0"]),
        }
        nodes = [
            _node(
                "n_m",
                "m",
                "map-items",
                category=NodeCategory.FLOW,
                configuration={
                    "items_path": "items",
                    "chunking": {"strategy": "size", "chunk_size": 1},
                    "processor": {"node_instance_id": "n_p"},
                },
            ),
            _node("n_p", "p", "plan-time-windows"),
        ]
        arns = {a: f"arn:aws:lambda:us-east-1:123456789012:function:{a}" for a in ("m", "p")}
        asl = SfnDefinitionGenerator().generate(
            nodes, [], PipelineSettings(), lambda_arns=arns, node_reuse=reuse
        )
        prepare = _tasks(asl["States"])["m"]
        assert prepare["Parameters"]["Payload"]["phase"] == "prepare"
        assert "replay" not in prepare["Parameters"]["Payload"]

    def test_eligible_task_inside_a_wave_branch_gets_it_too(self):
        nodes = [_node("n_root", "root"), _node("n_a", "a", "plan-time-windows"), _node("n_b", "b")]
        edges = [_edge("n_root", "n_a"), _edge("n_root", "n_b")]
        asl = SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings(), node_reuse=_REUSE)
        assert any(s.get("Type") == "Parallel" for s in asl["States"].values()), "expected a wave"
        assert _replay(asl, "a") is not None
        assert _replay(asl, "b") is None

    def test_version_is_part_of_the_key(self):
        nodes = [_node("n_a", "a", "plan-time-windows", version="2.0.0")]
        asl = SfnDefinitionGenerator().generate(nodes, [], PipelineSettings(), node_reuse=_REUSE)
        assert _replay(asl, "a") is None

    def test_no_code_digest_or_not_allowed_means_no_block(self):
        for meta in (
            {"allow_reuse": True, "code_package_digest": ""},
            {"allow_reuse": False, "code_package_digest": "sha256:x"},
        ):
            asl = SfnDefinitionGenerator().generate(
                [_node("n_a", "a", "plan-time-windows")],
                [],
                PipelineSettings(),
                node_reuse={"plan-time-windows@1.0.0": meta},
            )
            assert _replay(asl, "a") is None

    def test_without_node_reuse_the_asl_is_unchanged(self):
        nodes = [_node("n_a", "a", "plan-time-windows"), _node("n_b", "b")]
        edges = [_edge("n_a", "n_b")]
        assert SfnDefinitionGenerator().generate(
            nodes, edges, PipelineSettings()
        ) == SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings(), node_reuse={})

    def test_eligible_task_on_a_conditional_path_gets_it(self):
        nodes = [
            _node(
                "n_cb",
                "branch",
                "conditional-branch",
                category=NodeCategory.FLOW,
                configuration={
                    "branches": [
                        {
                            "id": "yes",
                            "label": "yes",
                            "condition": {"field": "x", "operator": "eq", "value": 1},
                        }
                    ]
                },
            ),
            _node("n_a", "a", "plan-time-windows"),
            _node("n_b", "b"),
        ]
        edges = [_edge("n_cb", "n_a", "yes"), _edge("n_cb", "n_b", "default")]
        asl = SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings(), node_reuse=_REUSE)
        assert _replay(asl, "a") is not None

    def test_only_plain_lambda_tasks_get_a_replay_block(self):
        """Task-token / approval / condition results are not reproducible by reference."""
        reuse = {
            f"{t}@1.0.0": dict(_REUSE["plan-time-windows@1.0.0"])
            for t in ("wait-for-async-job", "conditional-branch")
        }
        nodes = [
            _node("n_w", "wait", "wait-for-async-job", pattern=ExecutionPattern.TASK_TOKEN),
            _node("n_a", "a"),
        ]
        asl = SfnDefinitionGenerator().generate(
            nodes, [_edge("n_w", "n_a")], PipelineSettings(), node_reuse=reuse
        )
        for state in _tasks(asl["States"]).values():
            assert "replay" not in state["Parameters"]["Payload"]
