"""The live-hour pipelines pass the deploy validator and compile to the intended ASL.

``live-source-filmstrip-pipeline`` 1.0.0 and ``news-interview-lower-third-live-pipeline``
1.0.0. Their body contracts are tested in
``backend/tests/templates``; this file runs the bodies, with their manifest defaults
substituted, through the code a deploy runs:

* ``validate_pipeline_configuration`` with the shipped node manifests, so a
  ``conditional-branch`` without a connected ``default`` (PIPE_012) is red here;
* ``SfnDefinitionGenerator.generate``: ``has_speech``'s Choice defaults to the terminal
  ``no_speech`` Wait, its speech branch reaches ``load_output``, and the run deadline is
  ``settings.timeout`` (7200 s) because ``wait_analysis`` waits at most 5400 s.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from domain.models import EdgeConfig, NodeConfig, PipelineSettings
from domain.validation import validate_pipeline_configuration
from infra.sfn_generator import SfnDefinitionGenerator

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO_ROOT / "extensions" / "nodes"

FILMSTRIP = "live-source-filmstrip-pipeline"
LIVE = "news-interview-lower-third-live-pipeline"
INCREMENTAL = "live-hour-interviews-incremental"
TEMPLATES = [
    (FILMSTRIP, "1.0.0"),
    (LIVE, "1.0.0"),
    (INCREMENTAL, "1.0.0"),
]


def _substitute(value: Any, defaults: dict[str, Any]) -> Any:
    """Manifest defaults applied as an import does: a whole-value reference keeps its type."""
    if isinstance(value, str):
        if value.startswith("${") and value.endswith("}") and value.count("${") == 1:
            name = value[2:-1]
            if name in defaults:
                return defaults[name]
        for name, default in defaults.items():
            value = value.replace(f"${{{name}}}", str(default))
        return value
    if isinstance(value, list):
        return [_substitute(item, defaults) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, defaults) for key, item in value.items()}
    return value


def _body(template_id: str, version: str) -> dict[str, Any]:
    root = _PIPELINES / template_id / version
    body = json.loads((root / "body.json").read_text())
    manifest = yaml.safe_load((root / "manifest.yaml").read_text())
    defaults = {
        decl["name"]: decl["default"]
        for decl in manifest["spec"].get("variables") or []
        if decl.get("substitute_into", "body") == "body" and "default" in decl
    }
    return _substitute(body, defaults)


def _node_manifest(node_type: str, version: str) -> dict[str, Any]:
    return json.loads((_NODES / node_type / version / "node-manifest.json").read_text())


def _catalog_node_ids() -> set[str]:
    return {
        str(json.loads(p.read_text()).get("node_id"))
        for p in _NODES.rglob("node-manifest.json")
        if json.loads(p.read_text()).get("node_id")
    }


def _connection(entry: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        name=entry["name"],
        # The catalog derives a handle's types from its kinds and shape
        # (nodes.domain.handles.derived_types); a manifest declares only those.
        types=list(
            entry.get("types")
            or [*(entry.get("kinds") or []), *([entry["shape"]] if entry.get("shape") else [])]
            or ["any"]
        ),
        required=bool(entry.get("required", True)),
        max_connections=int(entry.get("max_connections", -1)),
    )


def _dynamic(spec: dict[str, Any] | None) -> SimpleNamespace | None:
    if not spec:
        return None
    template = spec.get("output_template") or {}
    return SimpleNamespace(
        enabled=bool(spec.get("enabled")),
        static_outputs=list(spec.get("static_outputs") or []),
        output_template=SimpleNamespace(
            name_prefix=template.get("name_prefix"), types=list(template.get("types") or ["any"])
        ),
    )


class _Definition(SimpleNamespace):
    """A catalog definition: connections as attributes, and the manifest's ``state``
    block through ``get``, the way ``validation.node_state_declaration`` reads it."""

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _node_definitions(body: dict[str, Any]) -> dict[str, SimpleNamespace]:
    definitions: dict[str, SimpleNamespace] = {}
    for node in body["nodes"]:
        manifest = _node_manifest(node["nodeType"], node["version"])
        connections = manifest.get("connections") or {}
        definitions[node["nodeType"]] = _Definition(
            state=manifest.get("state"),
            connections=SimpleNamespace(
                inputs=[_connection(i) for i in connections.get("inputs") or []],
                outputs=[_connection(o) for o in connections.get("outputs") or []],
                dynamic_outputs=_dynamic(connections.get("dynamic_outputs")),
            ),
        )
    return definitions


def _configs(body: dict[str, Any]) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    nodes = [
        NodeConfig(
            instance_id=n["instanceId"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n.get("executionPattern", "lambda"),
            position=n.get("position", {}),
            configuration=n.get("configuration", {}),
            retry_policy=None,
            version=n.get("version"),
        )
        for n in body["nodes"]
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
        for e in body["edges"]
    ]
    return nodes, edges


def _settings(body: dict[str, Any]) -> PipelineSettings:
    raw = body["settings"]
    return PipelineSettings(
        retry_attempts=raw.get("retryAttempts"),
        timeout=raw["timeout"],
        max_concurrent_executions=raw["maxConcurrentExecutions"],
        parallel_branches=bool(raw.get("parallelBranches", False)),
    )


def _compile(body: dict[str, Any]) -> dict[str, Any]:
    nodes, edges = _configs(body)
    arns = {n.alias: f"arn:aws:lambda:us-east-1:123456789012:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator().generate(nodes, edges, _settings(body), lambda_arns=arns)


@pytest.mark.parametrize(("template_id", "version"), TEMPLATES)
def test_the_graph_passes_the_deploy_validator(template_id: str, version: str) -> None:
    body = _body(template_id, version)
    nodes, edges = _configs(body)
    result = validate_pipeline_configuration(
        nodes,
        edges,
        template_id,
        node_definitions=_node_definitions(body),
        known_node_types=_catalog_node_ids(),
        # The state checks (PIPE_049 to PIPE_038) need the pipeline's own block.
        state_settings=body["settings"].get("state"),
        parallel_branches=bool(body["settings"].get("parallelBranches", False)),
    )
    codes = [e.code for e in result.errors]
    assert "PIPE_012" not in codes
    assert result.is_valid, [f"{e.code}: {e.message}" for e in result.errors]


@pytest.mark.parametrize(("template_id", "version"), TEMPLATES)
def test_the_substituted_settings_are_numbers(template_id: str, version: str) -> None:
    settings = _settings(_body(template_id, version))
    assert isinstance(settings.max_concurrent_executions, int)


def test_the_filmstrip_pipeline_compiles_with_its_own_deadline() -> None:
    asl = _compile(_body(FILMSTRIP, "1.0.0"))
    assert asl["TimeoutSeconds"] == 3600


@pytest.fixture(scope="module")
def live_asl() -> dict[str, Any]:
    return _compile(_body(LIVE, "1.0.0"))


def _reaches(states: dict[str, Any], start: str, goal: str) -> bool:
    """Whether following ``Next`` from ``start`` arrives at ``goal``."""
    seen: set[str] = set()
    name: str | None = start
    while name and name not in seen:
        if name == goal:
            return True
        seen.add(name)
        name = (states.get(name) or {}).get("Next")
    return False


def test_has_speech_defaults_to_the_terminal_no_speech_wait(live_asl: dict[str, Any]) -> None:
    states = live_asl["States"]
    choice = states["has_speech__choice"]
    assert choice["Type"] == "Choice"
    assert choice["Default"] == "no_speech"
    no_speech = states["no_speech"]
    assert no_speech["Type"] == "Wait"
    assert no_speech.get("End") is True
    assert "Next" not in no_speech


def test_the_speech_branch_reaches_load_output(live_asl: dict[str, Any]) -> None:
    states = live_asl["States"]
    targets = [c["Next"] for c in states["has_speech__choice"]["Choices"] if "Next" in c]
    assert targets
    assert any(_reaches(states, target, "load_output") for target in targets), targets


def test_the_run_deadline_is_settings_timeout(live_asl: dict[str, Any]) -> None:
    # max(settings.timeout 7200, wait_analysis 5400, no_speech 1): 7200.
    assert live_asl["TimeoutSeconds"] == 7200


def test_the_partition_guard_runs_between_the_collect_step_and_normalize(
    live_asl: dict[str, Any],
) -> None:
    states = live_asl["States"]
    assert _reaches(states, "analyze_collect", "partition_guard")
    assert _reaches(states, "partition_guard", "normalize_partition")
    assert not _reaches(states, "normalize_partition", "partition_guard")


def test_the_incremental_pipeline_routes_its_exclusive_steps() -> None:
    """classify, prepare, decide and ack route on one outcome; an unwired one ends the run."""
    asl = _compile(_body(INCREMENTAL, "1.0.0"))
    states = asl["States"]
    choices = [s for s in states.values() if s.get("Type") == "Choice"]
    routed = {
        rule["Variable"].split(".")[2]
        for state in choices
        for rule in state.get("Choices", [])
        if str(rule.get("Variable", "")).endswith(".routed_to")
    }
    assert {"n_classify", "n_prepare", "n_decide", "n_ack"} <= routed
    assert any(s.get("Type") == "Succeed" for s in states.values())


def _choice_targets(states: dict[str, Any], instance_id: str) -> dict[str, str]:
    """``{handle: next state}`` of the Choice that routes ``instance_id``'s outcome."""
    for state in states.values():
        if state.get("Type") != "Choice":
            continue
        rules = {
            rule["StringEquals"]: rule["Next"]
            for rule in state.get("Choices", [])
            if rule.get("Variable") == f"$.nodes.{instance_id}.routed_to"
        }
        if rules:
            return rules
    return {}


# ---------------------------------------------------------------- 1.8.0


@pytest.fixture(scope="module")
def parallel_asl() -> dict[str, Any]:
    return _compile(_body(INCREMENTAL, "1.0.0"))


def _flat(asl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    scopes = [asl]
    while scopes:
        scope = scopes.pop()
        for name, state in scope["States"].items():
            out[name] = state
            scopes.extend(state.get("Branches", []))
    return out


def test_every_catch_stays_in_its_scope(parallel_asl: dict[str, Any]) -> None:
    scopes = [parallel_asl]
    while scopes:
        scope = scopes.pop()
        names = set(scope["States"])
        for name, state in scope["States"].items():
            for target in [c.get("Next") for c in state.get("Catch", []) or []]:
                assert target in names, f"{name} catches to {target} outside its scope"
            scopes.extend(state.get("Branches", []))


def test_the_close_runs_off_the_window_path(parallel_asl: dict[str, Any]) -> None:
    states = parallel_asl["States"]
    ack = _choice_targets(states, "n_ack")
    assert ack["finalized"] == "seal" and ack["closed"] == "seal"
    assert ack["apply"] == "story_summarize"
    assert _choice_targets(states, "n_classify")["post_close"] == "faces_seal"
    assert states["faces_seal"]["Next"] == "post_ack"
    assert _choice_targets(states, "n_post_ack")["finalized"] == "validate"


# ---------------------------------------------------------------- 1.8.1


def _first_sources(asl: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """Each step's first input source (what it reads as inputs.data) and its config."""
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for state in _flat(asl).values():
        context = ((state.get("Parameters") or {}).get("Payload") or {}).get("context")
        if not isinstance(context, dict) or "instance_id" not in context:
            continue
        alias = {i: a for a, i in (context.get("aliases") or {}).items()}[context["instance_id"]]
        sources = context.get("input_sources") or [{}]
        out[alias] = (sources[0].get("alias", ""), context.get("config") or {})
    return out


def test_every_lane_write_runs_one_version() -> None:
    """One range per node type per pipeline, or the deploy refuses mixed versions."""
    body = _body(INCREMENTAL, "1.0.0")
    lanes = {n["alias"]: n for n in body["nodes"] if n["nodeType"] == "update-asset-metadata"}
    assert {n["version"] for n in lanes.values()} == {"1.0.0"}
    assert [a for a, n in lanes.items() if n["configuration"].get("passThroughInput")] == [
        "lane",
        "story_lane",
    ]


# ---------------------------------------------------------------- 1.8.2


# ---------------------------------------------------------------- 1.8.3


def test_the_apply_run_is_grouped_apart_and_addresses_the_hour() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    state = body["settings"]["state"]
    assert state["groupKeyByOrigin"] == {"schedule": None, "spawned": "{{trigger.params.group}}"}
    nodes = {n["alias"]: n for n in body["nodes"]}
    assert nodes["pending"]["configuration"]["claim"] is False
    assert "applied" not in nodes["ack"]["configuration"]
    for alias in ("apply_pending", "apply_ack"):
        assert nodes[alias]["configuration"]["hourAssetId"] == (
            "{{nodes.classify.output.hour_asset_id}}"
        )
    sweep = nodes["apply_sweep"]["configuration"]
    assert sweep["cron_expression"] == "cron(* * * * ? *)"
    assert sweep["payload_override"] == {"sweep": "apply"}
    assert nodes["partition_guard"]["version"] == "1.0.0"


# ---------------------------------------------------------------- 1.8.4


def test_the_partition_tail_is_bounded_and_validate_retries_at_one_effort() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    nodes = {n["alias"]: n for n in body["nodes"]}
    # live_partition_max_tail_seconds, substituted at its default.
    assert nodes["prepare"]["configuration"]["maxTailSeconds"] == 300
    assert nodes["decide"]["configuration"]["tailCutMs"] == (
        "{{nodes.prepare.output.tail_cut_ms ?? null}}"
    )
    # validate-hour accepts one effort; the guard's medium,high failed every post-close run.
    assert nodes["validate"]["configuration"]["retryReasoningEffort"] == "high"
    assert {n["version"] for n in body["nodes"] if n["nodeType"] == "reconcile-live-partition"} == {
        "1.0.0"
    }
    assert {
        n["version"] for n in body["nodes"] if n["nodeType"] == "live-hour-advance-prepare"
    } == {"1.0.0"}


# ---------------------------------------------------------------- 1.8.5


def test_a_window_run_skips_the_coverage_step_and_the_lanes_fan_out_together() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    nodes = {n["alias"]: n for n in body["nodes"]}
    assert nodes["classify"]["configuration"]["windowRoute"] == "window"
    assert nodes["prepare"]["configuration"]["coverageReady"] == (
        "{{nodes.coverage.output.ready ?? null}}"
    )
    assert nodes["prepare"]["configuration"]["maxTailSeconds"] == 300
    assert nodes["story_lane"]["configuration"]["passThroughInput"] is True
    states = _compile(body)["States"]
    classify = _choice_targets(states, "n_classify")
    assert classify["window"] == "prepare" and classify["go"] == "coverage"
    decide = _choice_targets(states, "n_decide")
    assert {decide[h] for h in ("live", "shadow", "done", "skip")} == {"story_lane"}
    assert states["story_lane"]["Next"] == "Wave_2"
    assert sorted(b["StartAt"] for b in states["Wave_2"]["Branches"]) == [
        "faces_appearances",
        "lane",
        "turns",
        "voice_store",
    ]


def test_the_summaries_are_titled_and_the_acks_record_the_titles() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    nodes = {n["alias"]: n for n in body["nodes"]}
    for alias in ("summarize", "story_summarize"):
        assert nodes[alias]["configuration"]["prompt"]["promptId"] == (
            "{{ref:prompt.interview.summary_titled_live}}"
        )
    assert nodes["apply_ack"]["configuration"]["summarizedActions"] == (
        "{{nodes.summarize.output.pending_actions ?? null}}"
    )
    assert nodes["story_ack"]["configuration"]["summarizedActions"] == (
        "{{nodes.story_summarize.output.pending_actions ?? null}}"
    )
    versions = {n["nodeType"]: n["version"] for n in body["nodes"]}
    assert versions["reconcile-live-partition"] == "1.0.0"
    assert versions["live-hour-advance-prepare"] == "1.0.0"
    assert versions["summarize-live-interview"] == "1.0.0"
    assert versions["materialize-entity-graph"] == "1.0.0"
    assert versions["assign-hour-faces"] == "1.0.0"


# ---------------------------------------------------------------- 1.8.6


def test_the_guard_reads_the_partition_job_with_no_wait_between() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    nodes = {n["alias"]: n for n in body["nodes"]}
    assert "partition_wait" not in nodes and "partition_collect" not in nodes
    into_guard = [e for e in body["edges"] if e["target"] == nodes["partition_guard"]["instanceId"]]
    assert [(e["source"], e["sourceHandle"]) for e in into_guard] == [
        (nodes["partition"]["instanceId"], "job_handle")
    ]
    assert nodes["partition"]["configuration"]["async"] is True
    versions = {n["nodeType"]: n["version"] for n in body["nodes"]}
    assert versions["guard-partition-output"] == "1.0.0"
    assert versions["reconcile-live-partition"] == "1.0.0"
    states = _compile(body)["States"]
    compiled = repr(states)
    assert "partition_wait" not in compiled and "partition_collect" not in compiled


# ---------------------------------------------------------------- 1.8.7


def test_every_reconcile_step_runs_the_1_8_0_story_rules() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    reconcile = {
        n["instanceId"]: n["version"]
        for n in body["nodes"]
        if n["nodeType"] == "reconcile-live-partition"
    }
    assert reconcile == dict.fromkeys(
        (
            "n_decide",
            "n_ack",
            "n_story_ack",
            "n_pending",
            "n_post_ack",
            "n_apply_pending",
            "n_apply_ack",
        ),
        "1.0.0",
    )
    # Nothing else moved from 1.8.6.
    before = {
        n["instanceId"]: n["version"]
        for n in _body(INCREMENTAL, "1.0.0")["nodes"]
        if n["nodeType"] != "reconcile-live-partition"
    }
    after = {
        n["instanceId"]: n["version"]
        for n in body["nodes"]
        if n["nodeType"] != "reconcile-live-partition"
    }
    assert after == before


# ---------------------------------------------------------------- 1.8.8


def test_every_reconcile_step_runs_1_8_1() -> None:
    body = _body(INCREMENTAL, "1.0.0")
    reconcile = {
        n["instanceId"]: n["version"]
        for n in body["nodes"]
        if n["nodeType"] == "reconcile-live-partition"
    }
    assert reconcile == dict.fromkeys(
        (
            "n_decide",
            "n_ack",
            "n_story_ack",
            "n_pending",
            "n_post_ack",
            "n_apply_pending",
            "n_apply_ack",
        ),
        "1.0.0",
    )
    # Nothing else moved from 1.8.7.
    before = {
        n["instanceId"]: n["version"]
        for n in _body(INCREMENTAL, "1.0.0")["nodes"]
        if n["nodeType"] != "reconcile-live-partition"
    }
    after = {
        n["instanceId"]: n["version"]
        for n in body["nodes"]
        if n["nodeType"] != "reconcile-live-partition"
    }
    assert after == before
