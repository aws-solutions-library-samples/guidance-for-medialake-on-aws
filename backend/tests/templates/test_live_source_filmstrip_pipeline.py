"""live-source-filmstrip-pipeline 1.0.0.

One run per video window of a derived hour: stage the window, append its frames to the
hour's managed ``still/filmstrip``. What these tests hold the body to:

* a window can stage no picture (``stage-media-range`` 2.0.0 returns ``video: null``), so
  the three clip references end in ``?? null`` and the node ends ``skipped: no_video``
  instead of the middleware failing the step on an unresolved path;
* every ``{{nodes.<alias>.output...}}`` names a step the body declares;
* the import variables carry the decided bounds and defaults, and whole-value substitution
  gives the node and ``settings.maxConcurrentExecutions`` real numbers and a real list.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from domain.manifests import StandaloneResourceSource, parse_source_manifest
from domain.substitution import substitute

from tests.shipped_templates import resource_dir

RESOURCE = "live-source-filmstrip-pipeline"
VERSION = "1.0.0"

_NODE_REF = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.[^}]*\}\}")


def _body() -> dict[str, Any]:
    return json.loads((resource_dir(RESOURCE, VERSION) / "body.json").read_text())


def _manifest() -> dict[str, Any]:
    return yaml.safe_load((resource_dir(RESOURCE, VERSION) / "manifest.yaml").read_text())


def _variables() -> dict[str, dict[str, Any]]:
    return {v["name"]: v for v in _manifest()["spec"]["variables"]}


def _node(body: dict[str, Any], alias: str) -> dict[str, Any]:
    (node,) = [n for n in body["nodes"] if n["alias"] == alias]
    return node


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _substituted() -> dict[str, Any]:
    defaults = {
        name: decl["default"]
        for name, decl in _variables().items()
        if decl.get("substitute_into", "body") == "body"
    }
    return substitute(_body(), defaults)


def test_the_manifest_parses_as_a_standalone_pipeline() -> None:
    parsed = parse_source_manifest(_manifest())
    assert isinstance(parsed, StandaloneResourceSource)
    assert parsed.metadata.standalone_resource_id == RESOURCE
    assert parsed.spec.declared_version == VERSION


def test_it_starts_on_video_windows_of_derived_hours_only() -> None:
    trigger = _node(_body(), "window")
    assert trigger["nodeType"] == "service-event-trigger"
    cfg = trigger["configuration"]
    assert cfg["service"] == "media-lake.assets"
    assert cfg["event_types"] == ["MediaWindowReady"]
    assert cfg["detail_filter"] == {"media_type": ["video"], "derived": [True]}


def test_the_steps_and_their_pins() -> None:
    pins = {n["alias"]: (n["nodeType"], n["version"]) for n in _body()["nodes"]}
    assert pins == {
        "window": ("service-event-trigger", "1.0.0"),
        "fetch": ("stage-media-range", "1.0.0"),
        "filmstrip": ("append-window-filmstrip", "1.0.0"),
    }
    assert _node(_body(), "fetch")["configuration"]["stage"] == "video"
    assert _node(_body(), "filmstrip")["configuration"]["mode"] == "window"


def test_the_clip_references_default_to_null() -> None:
    """A window with no picture must reach the handler as clipUri null (skipped: no_video)."""
    cfg = _node(_body(), "filmstrip")["configuration"]
    for field in ("clipUri", "clipOffsetSeconds", "clipDurationSeconds"):
        assert re.fullmatch(
            r"\{\{nodes\.fetch\.output\.video\.[a-z_]+ \?\? null\}\}", cfg[field]
        ), (
            field,
            cfg[field],
        )
    # The slice and the asset id are always in stage-media-range's output: no default.
    assert cfg["sliceStartSeconds"] == "{{nodes.fetch.output.slice.start_seconds}}"
    assert cfg["sliceEndSeconds"] == "{{nodes.fetch.output.slice.end_seconds}}"
    assert cfg["assetId"] == "{{nodes.fetch.output.asset_id}}"


def test_every_node_reference_names_a_declared_step() -> None:
    body = _body()
    aliases = {n["alias"] for n in body["nodes"]}
    referenced = {match for text in _strings(body["nodes"]) for match in _NODE_REF.findall(text)}
    assert referenced, "the body references no step: the check would prove nothing"
    assert referenced <= aliases, referenced - aliases


def test_every_body_variable_is_referenced() -> None:
    raw = (resource_dir(RESOURCE, VERSION) / "body.json").read_text()
    for name, decl in _variables().items():
        if decl.get("substitute_into", "body") == "body":
            assert f'"${{{name}}}"' in raw, name


def test_substitution_keeps_the_values_types() -> None:
    body = _substituted()
    settings = body["settings"]
    assert settings["maxConcurrentExecutions"] == 10
    assert isinstance(settings["maxConcurrentExecutions"], int)
    # The run deadline must cover staging (900 s, two retries) plus the capture.
    assert settings["timeout"] == 3600
    assert settings["retryAttempts"] == 1

    cfg = _node(body, "filmstrip")["configuration"]
    assert cfg["intervalSeconds"] == 2
    assert isinstance(cfg["intervalSeconds"], int)
    assert isinstance(cfg["frameSizes"], list)
    assert [s["name"] for s in cfg["frameSizes"]] == ["scrub", "ocr"]


def test_the_steps_are_chained_trigger_fetch_filmstrip() -> None:
    edges = {
        (e["source"], e["sourceHandle"], e["target"], e["targetHandle"]) for e in _body()["edges"]
    }
    assert edges == {
        ("n_trigger", "trigger", "n_fetch", "trigger"),
        ("n_fetch", "staged", "n_filmstrip", "window"),
    }
