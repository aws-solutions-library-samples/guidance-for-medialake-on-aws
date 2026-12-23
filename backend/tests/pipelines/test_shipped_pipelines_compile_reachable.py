"""Every state in a shipped pipeline's compiled ASL must be reachable.

CreateStateMachine refuses an unreachable state outright:
``MISSING_TRANSITION_TARGET: State "store_centroids" is not reachable``. So an orphaned
state is not a cosmetic graph flaw — the pipeline cannot be provisioned at all, and the only
way to find out was to deploy it.

**The trap this guards.** A node with TWO outbound edges compiles fine under wave batching:
a multi-node wave becomes a synthetic ``Parallel``. But ANY ``map-items`` node forces the
generator down the *sequential* path (``has_branching``), and sequential emission gives each
state a single ``Next`` — so the second successor is silently orphaned. The same fan-out is
therefore valid in one pipeline and fatal in another, and the thing that decides it is the
presence of a Map somewhere else in the graph.

``shot-detection-pipeline`` had exactly that shape in all three shipped versions:
``shot_detect`` fanned to ``write_shots`` and ``store_centroids``, and because the pipeline
also fans extraction and embedding over ``map-items``, ``store_centroids`` was unreachable
and no version could ever deploy. Fixed by chaining them
(``shot_detect → store_centroids → write_shots``), which is sound because ``write_shots``
reads its items from a ``{{nodes.shot_detect.output.shots.uri}}`` variable — its inbound edge
only orders it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from domain.models import EdgeConfig, NodeConfig, PipelineSettings
from infra.sfn_generator import SfnDefinitionGenerator

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"

#: Numeric template variables need a number substituted, not a string, or the generator
#: rejects the config while parsing (e.g. ``max_concurrency``). Values are irrelevant to
#: reachability; only the TYPE matters.
_NUMERIC_VARIABLES = re.compile(
    r'"\$\{('
    r"coarse_fps|extract_window_seconds|extract_concurrency|max_concurrency|"
    r"review_concurrency|max_reviews_per_run|review_timeout_hours|frame_interval_sec|"
    r"expected_speakers|chunk_minutes|max_words|model_temperature|"
    # episodic-scene-extraction-pipeline. Absent from this list a numeric variable is
    # substituted with the string `"substituted"`, and the test then passes without ever
    # exercising the config it was pointed at — which is a green result for the wrong
    # reason, the failure mode this whole module exists to catch.
    r"window_shot_target|window_image_budget|window_concurrency|entity_concurrency|"
    r"scene_person_min_overlap|"
    # The face branch 1.1.0 splices in. `face_concurrency` is a map-items
    # `max_concurrency` and `face_frame_fps` is the extraction rate, so both reach config
    # parsers that care about the type.
    r"face_frame_fps|face_concurrency|"
    # native-diarization-pipeline 1.0.0: the map_align node's `max_concurrency`. Missing
    # from this list it became the string "substituted", the generator refused the body
    # (ASL_MAP_CONFIG) and the test skipped instead of checking reachability.
    r"alignment_max_concurrency"
    r')\}"'
)
_ANY_VARIABLE = re.compile(r'"\$\{[a-zA-Z_][a-zA-Z0-9_]*\}"')


def _substituted_body(body_path: Path) -> dict:
    raw = body_path.read_text(encoding="utf-8")
    raw = _NUMERIC_VARIABLES.sub("4", raw)
    raw = _ANY_VARIABLE.sub('"substituted"', raw)
    return json.loads(raw)


def _graph(body: dict) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    nodes = [
        NodeConfig(
            id=n["instanceId"],
            instance_id=n["instanceId"],
            node_id=n["nodeType"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n["executionPattern"],
            configuration=n.get("configuration") or {},
            version=n["version"],
        )
        for n in body.get("nodes", [])
    ]
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e.get("sourceHandle", "") or "",
            target=e["target"],
            target_handle=e.get("targetHandle", "") or "",
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", False),
        )
        for e in body.get("edges", [])
    ]
    return nodes, edges


def _unreachable_states(definition: dict) -> list[str]:
    """State names nothing transitions to — what CreateStateMachine rejects."""
    states = definition.get("States", {})
    reachable_targets: set[str] = set()
    for state in states.values():
        for key in ("Next", "Default"):
            if key in state:
                reachable_targets.add(state[key])
        for choice in state.get("Choices") or []:
            if "Next" in choice:
                reachable_targets.add(choice["Next"])
        for catch in state.get("Catch") or []:
            if "Next" in catch:
                reachable_targets.add(catch["Next"])
        # A Parallel/Map branch's states are entered by the branch itself.
        for branch in state.get("Branches") or []:
            reachable_targets.update(branch.get("States", {}).keys())
        if "Iterator" in state:
            reachable_targets.update(state["Iterator"].get("States", {}).keys())
        if "ItemProcessor" in state:
            reachable_targets.update(state["ItemProcessor"].get("States", {}).keys())
    start = definition.get("StartAt")
    return sorted(n for n in states if n != start and n not in reachable_targets)


def _pipeline_bodies() -> list[Path]:
    return sorted(_PIPELINES.rglob("body.json"))


def _is_v2_body(body: dict) -> bool:
    """Whether this body uses the v2 node shape the compiler understands.

    ``sports-review-main-pipeline/1.5.9`` is a LEGACY body — its nodes carry ``id``/``type``
    rather than ``instanceId``/``nodeType`` — so it cannot be compiled by this generator at
    all and reachability is not the interesting thing about it. Skipped rather than coerced,
    because coercing it would invent a graph and then assert on the invention. It is
    superseded by the 2.x versions of the same pipeline.
    """
    nodes = body.get("nodes") or []
    return bool(nodes) and all("instanceId" in n and "nodeType" in n for n in nodes)


@pytest.mark.parametrize(
    "body_path", _pipeline_bodies(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_every_compiled_state_is_reachable(body_path: Path) -> None:
    body = _substituted_body(body_path)
    if not _is_v2_body(body):
        pytest.skip("legacy body shape (id/type), not compilable by this generator")
    nodes, edges = _graph(body)
    if not nodes:
        pytest.skip("no nodes to compile")

    # Every node gets an ARN: a map-items processor without one is a different, already
    # covered failure (ASL_MAP_PROCESSOR) and would mask the reachability question.
    lambda_arns = {
        n.alias: f"arn:aws:lambda:us-east-1:000000000000:function:{n.alias}" for n in nodes
    }

    # Compile with the body's own switch, as a deploy does. Without it a body that sets
    # ``parallelBranches`` (live-hour-interviews-incremental) is refused with ASL_005: its
    # fan-outs are legal only when the branches run in parallel.
    settings = PipelineSettings(
        parallel_branches=bool((body.get("settings") or {}).get("parallelBranches", False))
    )
    definition = SfnDefinitionGenerator().generate(nodes, edges, settings, lambda_arns=lambda_arns)

    orphaned = _unreachable_states(definition)
    assert not orphaned, (
        f"{body_path.relative_to(_PIPELINES)} compiles with unreachable state(s) "
        f"{orphaned}. CreateStateMachine refuses this with MISSING_TRANSITION_TARGET, so "
        "the pipeline cannot be provisioned. A node with two outbound edges is the usual "
        "cause: any map-items node forces sequential emission, which gives each state one "
        "Next and orphans the second successor."
    )
