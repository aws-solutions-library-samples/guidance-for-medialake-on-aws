"""The decomposed news-persona bodies compile through the REAL deploy validators.

The producer (native-diarization-pipeline) and its consumers (the news-interview,
scene-extraction and news-persona async pipelines). The templates suite asserts each body's contract (what it writes, DAG ordering, pinned
versions). This one runs the bodies through the code the deploy worker runs —
``validate_graph``, ``validate_connections`` against the shipped node manifests, the
trigger self-loop check, and ``SfnDefinitionGenerator.generate`` — so a body that no
deploy could accept is red here rather than in an account. Reads the CANONICAL
sources under ``extensions/templates``, not the synth-generated seeder bundle.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.trigger_loops import validate_no_self_loop
from domain.validation import validate_connections, validate_graph
from infra.catalog_client import CatalogNodeDefinition
from infra.sfn_generator import SfnDefinitionGenerator

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions/templates/resources/pipelines"
_NODES = _REPO / "extensions/nodes"

#: (resource, version, alias of the node whose event means "done" for a consumer)
DECOMPOSED = [
    ("native-diarization-pipeline", "1.0.0", "diarization_meta"),
    ("native-diarization-pipeline", "1.0.1", "diarization_meta"),
    ("news-interview-extraction-pipeline", "1.0.0", None),
    ("news-interview-lower-third-pipeline", "1.0.0", None),
    ("news-interview-lower-third-routed-pipeline", "1.0.0", None),
    ("episodic-scene-extraction-pipeline", "1.0.0", None),
    ("scene-extraction-router-pipeline", "1.0.0", None),
    ("news-persona-native-diarization-async-pipeline", "1.0.0", None),
]


def _substitute(value, defaults: dict[str, object]):
    """Apply manifest defaults the same way hydration does, preserving whole-value types."""
    if isinstance(value, str):
        if value.startswith("${") and value.endswith("}") and value.count("${") == 1:
            name = value[2:-1]
            if name in defaults:
                return defaults[name]
        rendered = value
        for name, default in defaults.items():
            rendered = rendered.replace(f"${{{name}}}", str(default))
        return rendered
    if isinstance(value, list):
        return [_substitute(item, defaults) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, defaults) for key, item in value.items()}
    return value


def _load(
    resource: str, version: str
) -> tuple[list[NodeConfig], list[EdgeConfig], dict[str, CatalogNodeDefinition], PipelineSettings]:
    root = _PIPELINES / resource / version
    body = json.loads((root / "body.json").read_text())
    manifest = yaml.safe_load((root / "manifest.yaml").read_text())
    defaults = {
        decl["name"]: decl.get("default")
        for decl in manifest["spec"].get("variables", [])
        if decl.get("substitute_into", "body") == "body" and "default" in decl
    }
    body = _substitute(body, defaults)
    nodes: list[NodeConfig] = []
    definitions: dict[str, CatalogNodeDefinition] = {}
    for raw in body["nodes"]:
        manifest = json.loads(
            (_NODES / raw["nodeType"] / raw["version"] / "node-manifest.json").read_text()
        )
        definitions[raw["nodeType"]] = CatalogNodeDefinition(manifest)
        # The deploy worker overlays the catalog's classification onto each node
        # (the canvas persists every node as flow/lambda); do the same here.
        nodes.append(
            NodeConfig(
                instance_id=raw["instanceId"],
                node_type=raw["nodeType"],
                alias=raw["alias"],
                category=NodeCategory(manifest["category"]),
                execution_pattern=ExecutionPattern(manifest["execution_pattern"]),
                configuration=raw.get("configuration") or {},
                version=raw["version"],
            )
        )
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e["sourceHandle"],
            target=e["target"],
            target_handle=e["targetHandle"],
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", True),
        )
        for e in body["edges"]
    ]
    settings = PipelineSettings(
        parallel_branches=bool((body.get("settings") or {}).get("parallelBranches"))
    )
    return nodes, edges, definitions, settings


@pytest.fixture(scope="module", params=DECOMPOSED, ids=lambda p: f"{p[0]}@{p[1]}")
def loaded(request):
    resource, version, terminal_alias = request.param
    nodes, edges, definitions, settings = _load(resource, version)
    return nodes, edges, definitions, terminal_alias, settings


def test_the_graph_validates(loaded):
    nodes, edges, _, _, settings = loaded
    # The deploy validates with the body's own settings: a branching body that opts into
    # parallel regions is checked the way it will compile.
    result = validate_graph(nodes, edges, parallel_branches=settings.parallel_branches)
    assert result.is_valid, [(e.code, e.message) for e in result.errors]


def test_every_connection_validates_against_the_shipped_manifests(loaded):
    nodes, edges, definitions, _, _ = loaded
    result = validate_connections(nodes, edges, definitions)
    assert result.is_valid, [(e.code, e.message) for e in result.errors]


def test_no_body_triggers_on_what_it_writes(loaded):
    """The producer writes speech.diarization / audio.speaker-turns and registers
    analysis/speech off a connector-ingest trigger; the consumers trigger on
    speech.diarization + proxy/viewing and write editorial.interviews. No self-loop
    (PIPE_SELF_LOOP) anywhere — the deploy would refuse it."""
    nodes, _, _, _, _ = loaded
    triggers = [n for n in nodes if n.category is NodeCategory.TRIGGER]
    body = [n for n in nodes if n.category is not NodeCategory.TRIGGER]
    result = validate_no_self_loop(triggers, body)
    assert result.is_valid, [e.message for e in result.errors]


def test_it_compiles_to_asl_with_the_namespace_write_last(loaded):
    nodes, edges, _, terminal_alias, settings = loaded
    body_nodes = [n for n in nodes if n.category is not NodeCategory.TRIGGER]
    body_edges = [e for e in edges if {e.source, e.target} <= {n.instance_id for n in body_nodes}]
    # lambda_arns is keyed by ALIAS (the map processor lookup reads it that way).
    arns = {
        n.alias: f"arn:aws:lambda:us-east-1:123456789012:function:{n.alias}" for n in body_nodes
    }
    asl = SfnDefinitionGenerator().generate(body_nodes, body_edges, settings, lambda_arns=arns)
    assert asl["StartAt"]
    states = asl["States"]

    def _find(name_fragment: str, tree: dict) -> list[tuple[str, dict]]:
        found = []
        for name, state in tree.items():
            if name_fragment in name:
                found.append((name, state))
            for branch in state.get("Branches", []) or []:
                found.extend(_find(name_fragment, branch.get("States", {})))
        return found

    # The namespace write must sit in a TERMINAL position — its own End state or a
    # branch of the final Parallel wave (it shares the last wave with voice_match,
    # the other leaf) — so nothing this pipeline does runs after its event fires.
    if terminal_alias is None:
        return  # the consumers have no single "done" event a further consumer pins
    hits = _find(terminal_alias, states)
    assert hits, "the namespace write did not compile to a state"
    terminal_names = {name for name, state in states.items() if state.get("End")}
    assert any(
        name in terminal_names
        or any(
            name in branch.get("States", {})
            for tname in terminal_names
            for branch in states[tname].get("Branches", []) or []
        )
        for name, _ in hits
    ), (hits, terminal_names)


#: The three places a file with no speech used to fail the producer, the step that now
#: reports it, and the step it routes to instead. Each ends the run as a success.
NO_SPEECH_ROUTES = [
    ("align_plan", "route_transcript", "no_transcript"),
    ("align", "route_alignment", "no_alignment"),
    ("embed", "route_voices", "no_voices"),
]


@pytest.mark.parametrize(("reporter", "router", "ending"), NO_SPEECH_ROUTES)
def test_a_file_with_no_speech_ends_the_producer_as_a_success(reporter, router, ending):
    nodes, edges, _, settings = _load("native-diarization-pipeline", "1.0.1")
    by_alias = {n.alias: n for n in nodes}
    by_id = {n.instance_id: n for n in nodes}
    route = by_alias[router]
    (rule,) = route.configuration["branches"]
    assert (rule["field"], rule["operator"], rule["value"]) == ("no_speech", "eq", True)
    inbound = [e for e in edges if e.target == route.instance_id]
    assert [by_id[e.source].alias for e in inbound] == [reporter]
    taken = [e for e in edges if e.source == route.instance_id and e.source_handle != "default"]
    assert [by_id[e.target].alias for e in taken] == [ending]
    end = by_alias[ending]
    assert end.node_type == "transform" and "note" in end.configuration["expression"]
    # nothing follows the ending: no lane, no namespace and no representation is written
    assert not [e for e in edges if e.source == end.instance_id]

    body_nodes = [n for n in nodes if n.category is not NodeCategory.TRIGGER]
    ids = {n.instance_id for n in body_nodes}
    body_edges = [e for e in edges if {e.source, e.target} <= ids]
    arns = {
        n.alias: f"arn:aws:lambda:us-east-1:123456789012:function:{n.alias}" for n in body_nodes
    }
    states = SfnDefinitionGenerator().generate(body_nodes, body_edges, settings, lambda_arns=arns)[
        "States"
    ]
    # the ending's Task state ends the run (its own error handler is a separate Fail state)
    tasks = [st for name, st in states.items() if ending in name and st["Type"] == "Task"]
    assert len(tasks) == 1 and tasks[0].get("End") is True, tasks
