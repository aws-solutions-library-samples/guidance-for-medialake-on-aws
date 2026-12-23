"""news-interview-lower-third-live-pipeline, latest release.

The VoD consumer ``news-interview-lower-third-pipeline`` 2.1.2 run once per completed live
hour. The body is a copy from ``load_output`` on, and a copy drifts, so the strongest test
here is the equality one: VoD's edges from ``load_output`` are reproduced exactly, and each
copied step's configuration equals VoD's except the cells the design marks bold and the
``asset_ready`` rewrite. Node pins are compared against 2.1.3, which is 2.1.2 with
``extract-lower-third-frames`` 1.4.0 (design Build notes B3).

1.1.0 (design FU1, FU3) inserts ``partition_guard`` between ``analyze_collect`` and
``normalize_partition``, the one edge that differs from VoD, and reads frames with the
live-only lower-third prompt, the one reference that differs.

1.2.0 moves the guard to guard-partition-output 1.1.0, whose retries run at
``live_partition_retry_reasoning_effort``, and numbers the transcript cues (load-output 1.5.0
``cueIds``): one more bold cell and one more pin that differ from VoD.

The compiled checks (validator, PIPE_012, the Choice's ``Default``, ``TimeoutSeconds``) need
the pipelines domain and live in ``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from domain.substitution import substitute

from tests.shipped_templates import resource_dir

LIVE = "news-interview-lower-third-live-pipeline"
#: The release under test: the newest, which is the one live-source-interviews installs.
LIVE_VERSION = "1.0.0"
VOD = "news-interview-lower-third-pipeline"

OLD_ASSET = "{{nodes.asset_ready.output.assetId}}"
HOUR_ASSET = "{{nodes.hour_complete.output.params.asset_id}}"

#: The steps VoD's ``asset_ready`` rewrite applies to.
REWRITTEN = {
    "load_output": "assetId",
    "collect_entities": "assetId",
    "materialize_graph": "assetId",
    "extract_frames": "asset_id",
    "analyze_frame": "assetId",
    "interview_segments": "assetId",
}

#: The bold cells table, as (alias, key) -> live value. ``None`` means the
#: live body removes the key.
BOLD = {
    ("load_output", "sourceUri"): "{{nodes.export.output.uri}}",
    ("wait_analysis", "timeout_seconds"): 5400,
    ("extract_frames", "frameSource"): "filmstrip",
    ("extract_frames", "frameSelection"): "${live_lower_third_frame_selection}",
    ("extract_frames", "selectionEveryN"): "${live_lower_third_every_n}",
    ("extract_frames", "selectionEverySeconds"): "${live_lower_third_every_seconds}",
    ("extract_frames", "capStrategy"): "even",
    ("extract_frames", "maxFrames"): "${live_lower_third_max_frames}",
    ("extract_frames", "sourceRepresentationId"): None,
    ("extract_frames", "sourceVersion"): None,
    # The step's label: VoD's says "pinned proxy", which this step no longer reads.
    ("extract_frames", "label"): "Frames From The Hour's Filmstrip",
    ("map_read", "max_concurrency"): 20,
    ("map_read", "max_iterations"): 400,
    # 1.0.1: an hour with no filmstrip frames gives an empty fan-out, which has no
    # manifest_uri; without the default the unresolved reference failed the step.
    ("read_lower_thirds", "mapManifestUri"): "{{nodes.map_read.output.manifest_uri ?? null}}",
    # 1.2.0: the cues carry ids, which the partition prompt's evidence fields name.
    ("load_output", "cueIds"): True,
}

#: The VoD release whose node pins the live body's copied steps are compared with.
#: Main published its own 2.1.2-2.1.4 before the live-source line's, so main's 2.1.3 is
#: not the release the live body was cut against (that one is now part of 2.1.7).
VOD_PINS = "1.0.0"

#: Node pins where the live body differs from main's VoD 2.1.3 (alias -> version): it
#: moves past load-output, takes the live-source line's extract-lower-third-frames 1.4.0
#: and interview-segments 3.1.0, and stays on normalize-partition 1.2.0, which main moved
#: its VoD pipeline past (1.4.0 runs without cues). It holds that one on purpose: it is the
#: shadow phases' reference (see 1.2.1's pin_reason).
LIVE_PINS = {
    "load_output": "1.0.0",
    "extract_frames": "1.0.0",
    "interview_segments": "1.0.0",
    "normalize_partition": "1.0.0",
}

#: The lower-third prompt reference: VoD's, and the live-only prompt 1.1.0 reads frames with.
VOD_FRAME_PROMPT = "{{ref:prompt.lower_third.extraction}}"
LIVE_FRAME_PROMPT = "{{ref:prompt.lower_third.extraction_live}}"

#: The step 1.1.0 inserts after ``analyze_collect``, and the VoD edge it splits.
GUARD = "partition_guard"
SPLIT_EDGE = ("n_analyze_collect", "analysis", "n_normalize_partition", "analysis")
GUARD_EDGES = {
    ("n_analyze_collect", "analysis", "n_partition_guard", "analysis"),
    ("n_partition_guard", "analysis", "n_normalize_partition", "analysis"),
}

#: Steps the live body adds before ``load_output``.
PRELUDE = {
    "hour_complete",
    "transcript_ready",
    "seal_filmstrip",
    "export",
    "has_speech",
    "no_speech",
}

_NODE_REF = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_]+)([^}]*)\}\}")


def _body(resource: str, version: str) -> dict[str, Any]:
    return json.loads((resource_dir(resource, version) / "body.json").read_text())


def _live() -> dict[str, Any]:
    return _body(LIVE, LIVE_VERSION)


def _variables() -> dict[str, dict[str, Any]]:
    manifest = yaml.safe_load((resource_dir(LIVE, LIVE_VERSION) / "manifest.yaml").read_text())
    return {v["name"]: v for v in manifest["spec"]["variables"]}


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _node_manifest(node: dict[str, Any]) -> dict[str, Any]:
    root = resource_dir(LIVE, LIVE_VERSION).parents[4] / "nodes"
    return json.loads(
        (root / node["nodeType"] / node["version"] / "node-manifest.json").read_text()
    )


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _edge_keys(body: dict[str, Any], instances: set[str]) -> set[tuple[str, str, str, str]]:
    return {
        (e["source"], e["sourceHandle"], e["target"], e["targetHandle"])
        for e in body["edges"]
        if e["source"] in instances and e["target"] in instances
    }


def test_every_node_reference_names_a_step_and_an_output_it_produces() -> None:
    body = _live()
    nodes = _nodes(body)
    checked = 0
    for node in body["nodes"]:
        for text in _strings(node["configuration"]):
            for alias, first, rest in _NODE_REF.findall(text):
                assert alias in nodes, f"{node['alias']} references undeclared step {alias}"
                target = nodes[alias]
                if target["category"] == "trigger":
                    assert first == "params", (node["alias"], text)
                    param = re.split(r"[.\[\s?]", rest.lstrip("."))[0]
                    assert param in target["eventParams"], (node["alias"], text)
                else:
                    declared = {
                        re.split(r"[.\[]", field["path"])[0]
                        for output in (_node_manifest(target).get("connections") or {}).get(
                            "outputs"
                        )
                        or []
                        for field in output.get("output_schema") or []
                    }
                    # A node that declares no output schema (map-items) is not checkable here.
                    if declared:
                        assert first in declared, (node["alias"], text, sorted(declared))
                checked += 1
    assert checked > 20


def test_no_asset_ready_reference_survives() -> None:
    raw = (resource_dir(LIVE, LIVE_VERSION) / "body.json").read_text()
    assert "asset_ready" not in raw
    assert "resolve_transcript" not in raw


def test_the_trigger_is_the_hour_completing() -> None:
    trigger = _nodes(_live())["hour_complete"]
    assert (trigger["nodeType"], trigger["version"]) == ("service-event-trigger", "1.0.0")
    cfg = trigger["configuration"]
    assert cfg["service"] == "media-lake.assets"
    assert cfg["event_types"] == ["AssetMediaTimelineChanged"]
    assert cfg["detail_filter"] == {"state": ["complete"], "derived": [True]}
    assert set(trigger["eventParams"]) == {
        "asset_id",
        "source_asset_id",
        "connector_id",
        "start",
        "end",
        "derived",
        "state",
    }
    assert [n["alias"] for n in _live()["nodes"] if n["category"] == "trigger"] == ["hour_complete"]


def test_the_prelude_runs_in_order_with_no_blind_delay() -> None:
    body = _live()
    nodes = _nodes(body)
    by_id = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    into: dict[str, list[str]] = {}
    for e in body["edges"]:
        into.setdefault(by_id[e["target"]], []).append(by_id[e["source"]])
    assert into["transcript_ready"] == ["hour_complete"]
    assert into["seal_filmstrip"] == ["transcript_ready"]
    assert into["export"] == ["seal_filmstrip"]
    assert into["has_speech"] == ["export"]
    assert into["load_output"] == ["has_speech"]
    # The only delay is the terminal no-speech step: nothing waits blindly before the lane.
    delays = [a for a, n in nodes.items() if n["nodeType"] == "delay"]
    assert delays == ["no_speech"]

    ready = nodes["transcript_ready"]
    assert (ready["nodeType"], ready["version"]) == ("await-lane-coverage", "1.0.0")
    assert ready["configuration"]["namespace"] == "audio.transcript"
    assert ready["configuration"]["maxWaitSeconds"] == "${live_hour_max_wait_seconds}"
    assert ready["configuration"]["onTimeout"] == "proceed"

    seal = nodes["seal_filmstrip"]
    assert (seal["nodeType"], seal["version"]) == ("append-window-filmstrip", "1.0.0")
    assert seal["configuration"]["mode"] == "seal"

    export = nodes["export"]
    assert (export["nodeType"], export["version"]) == ("export-segment-transcript", "1.0.0")
    assert export["configuration"]["speakerScope"] == "window"
    assert export["configuration"]["failOnEmpty"] is False


def test_has_speech_has_a_labelled_branch_and_a_connected_default() -> None:
    body = _live()
    nodes = _nodes(body)
    gate = nodes["has_speech"]
    assert (gate["nodeType"], gate["version"]) == ("conditional-branch", "1.0.0")
    (branch,) = gate["configuration"]["branches"]
    assert branch == {
        "id": "speech",
        "label": "Has speech",
        "field": "sentence_count",
        "operator": "gte",
        "value": "${min_sentences}",
        "value_type": "number",
    }
    out = {
        e["sourceHandle"]: e["target"] for e in body["edges"] if e["source"] == gate["instanceId"]
    }
    assert out == {"branch_speech": "n_load_output", "default": "n_no_speech"}

    no_speech = nodes["no_speech"]
    assert (no_speech["nodeType"], no_speech["version"]) == ("delay", "1.0.0")
    assert no_speech["configuration"]["mode"] == "duration"
    assert no_speech["configuration"]["seconds"] == 1
    assert not [e for e in body["edges"] if e["source"] == no_speech["instanceId"]]


def test_the_variables_carry_the_decided_bounds_and_defaults() -> None:
    variables = _variables()
    expected_numbers = {
        "live_hour_max_wait_seconds": (600, 0, 840),
        "live_hour_max_concurrent_executions": (12, 1, 100),
        "live_lower_third_every_n": (5, 1, 100),
        "live_lower_third_every_seconds": (10, 1, 600),
        "live_lower_third_max_frames": (300, 1, 400),
        "min_sentences": (10, 1, 1000),
        "live_partition_max_retries": (2, 0, 3),
    }
    for name, (default, low, high) in expected_numbers.items():
        decl = variables[name]
        assert decl["type"] == "number", name
        assert decl["default"] == default, name
        assert decl["validation"] == {"minimum": low, "maximum": high}, name
    retry = variables["live_partition_retry_enabled"]
    assert retry["type"] == "boolean" and retry["default"] is True
    effort = variables["live_partition_retry_reasoning_effort"]
    assert effort["type"] == "string" and effort["default"] == "high"
    assert effort["enum"] == ["same", "none", "low", "medium", "high"]
    selection = variables["live_lower_third_frame_selection"]
    assert selection["default"] == "nearest_turn"
    assert selection["enum"] == ["nearest_turn", "every", "every_nth", "every_seconds"]
    name = variables["live_lower_third_pipeline_name"]
    assert name["substitute_into"] == "display_name"
    assert name["default"] == "News-Interview-Lower-Third-Live"
    assert "lower_third_pipeline_name" not in variables

    vod = yaml.safe_load((resource_dir(VOD, "1.0.0") / "manifest.yaml").read_text())
    vod_vars = {v["name"]: v for v in vod["spec"]["variables"]}
    for shared in (
        "lower_third_interview_lane",
        "lower_third_publish_mode",
        "lower_third_producer_label",
    ):
        assert variables[shared] == vod_vars[shared], shared
    # The model id is the VoD consumer's in every field but its description, which also
    # names the live-only partition guard among the nodes carrying reasoning settings.
    live_model = dict(variables["lower_third_model_id"])
    vod_model = dict(vod_vars["lower_third_model_id"])
    assert "n_partition_guard" in live_model.pop("description")
    vod_model.pop("description")
    assert live_model == vod_model


def test_the_frame_cap_fits_the_frame_fan_out() -> None:
    cap = _variables()["live_lower_third_max_frames"]["validation"]["maximum"]
    map_read = _nodes(_live())["map_read"]["configuration"]
    assert cap <= map_read["max_iterations"]


def test_substitution_gives_numbers_where_numbers_are_read() -> None:
    defaults = {
        name: decl["default"]
        for name, decl in _variables().items()
        if decl.get("substitute_into", "body") == "body"
    }
    body = substitute(_live(), defaults)
    assert body["settings"]["maxConcurrentExecutions"] == 12
    assert isinstance(body["settings"]["maxConcurrentExecutions"], int)
    nodes = _nodes(body)
    assert nodes["transcript_ready"]["configuration"]["maxWaitSeconds"] == 600
    assert nodes["extract_frames"]["configuration"]["maxFrames"] == 300
    assert nodes["has_speech"]["configuration"]["branches"][0]["value"] == 10
    guard = nodes[GUARD]["configuration"]
    assert guard["retryOnDegenerate"] is True
    assert guard["maxRetries"] == 2 and isinstance(guard["maxRetries"], int)


def test_the_manifest_depends_on_the_filmstrip_pipeline() -> None:
    manifest = yaml.safe_load((resource_dir(LIVE, LIVE_VERSION) / "manifest.yaml").read_text())
    deps = manifest["spec"]["dependencies"]
    assert {"type": "depends_on", "target": "live-source-filmstrip-pipeline"} in deps
    assert not [d for d in deps if d["target"] == "native-diarization-pipeline"]
    assert {
        "type": "references",
        "target": "lower-third-extraction-live-prompt",
        "ref": "prompt.lower_third.extraction_live",
    } in deps
    assert not [d for d in deps if d["target"] == "lower-third-extraction-prompt"]


def test_frames_are_read_with_the_live_prompt_only() -> None:
    raw = (resource_dir(LIVE, LIVE_VERSION) / "body.json").read_text()
    assert VOD_FRAME_PROMPT not in raw
    nodes = _nodes(_live())
    for alias in ("analyze_frame", "read_lower_thirds"):
        assert nodes[alias]["configuration"]["prompt"]["promptId"] == LIVE_FRAME_PROMPT, alias


def test_the_guard_sits_between_the_collect_step_and_normalize_partition() -> None:
    body = _live()
    nodes = _nodes(body)
    guard = nodes[GUARD]
    assert (guard["nodeType"], guard["version"]) == ("guard-partition-output", "1.0.0")
    by_id = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    into: dict[str, list[str]] = {}
    for e in body["edges"]:
        into.setdefault(by_id[e["target"]], []).append(by_id[e["source"]])
    assert into[GUARD] == ["analyze_collect"]
    assert into["normalize_partition"] == [GUARD]
    assert not [
        e
        for e in body["edges"]
        if e["source"] == "n_analyze_collect" and e["target"] != "n_partition_guard"
    ]


def test_the_guard_retries_with_the_partition_request() -> None:
    nodes = _nodes(_live())
    guard = nodes[GUARD]["configuration"]
    submit = nodes["analyze_text"]["configuration"]
    for key in ("prompt", "model", "variables", "maxTokens", "reasoningEffort"):
        assert guard[key] == submit[key], key
    assert guard["cues"] == nodes["normalize_partition"]["configuration"]["cues"]
    assert guard["retryOnDegenerate"] == "${live_partition_retry_enabled}"
    assert guard["maxRetries"] == "${live_partition_max_retries}"
    assert guard["retryReasoningEffort"] == "${live_partition_retry_reasoning_effort}"


def test_the_retry_ceiling_fits_the_guard_node() -> None:
    declared = {p["name"]: p for p in _node_manifest(_nodes(_live())[GUARD])["parameters"]}
    variable = _variables()["live_partition_max_retries"]
    assert variable["validation"]["maximum"] <= declared["maxRetries"]["max"]
    assert variable["validation"]["minimum"] >= declared["maxRetries"]["min"]
    assert variable["default"] == declared["maxRetries"]["default"]


def test_the_transcript_cues_are_numbered() -> None:
    load = _nodes(_live())["load_output"]
    assert (load["nodeType"], load["version"]) == ("load-output", "1.0.0")
    assert load["configuration"]["cueIds"] is True
