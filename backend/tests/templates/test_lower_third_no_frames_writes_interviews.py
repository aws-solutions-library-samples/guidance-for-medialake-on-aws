"""An asset with no lower-third frames still gets its interviews written.

news-interview-lower-third-pipeline and its content-routed twin read name cards through a
``map_read`` fan-out (map-items 1.0.0) over the frames ``extract_frames`` produced, and
``read_lower_thirds`` re-attaches the readings through
``mapManifestUri: {{nodes.map_read.output.manifest_uri}}``. With no frames the fan-out
succeeds EMPTY, and map-items 1.0.0's finalize then returns
``{"empty": True, "item_count": 0, "outcome": "complete"}`` with no ``manifest_uri``
(``extensions/nodes/map-items/1.0.0/src/handler.py``, the zero-item branch of finalize).
The node middleware resolves a config before the handler runs and raises
UnresolvedReferenceError on any reference without a value, so a bare reference makes
``read_lower_thirds`` fail and the run writes no interviews.

Both bodies therefore default the reference to null; read-lower-thirds reads an
empty ``mapManifestUri`` as "no fan-out" and an empty frame list as an empty output, and
the rest of the chain (partition, materialise, interview lane) is a straight line from
``read_lower_thirds``, so the interviews are written without on-screen names.

These tests run the REAL resolver (``medialake_node_core.node_variable_resolver``, loaded
by path as the guardrail suites do) against the shipped bodies.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_CORE = _REPO_ROOT / "layers" / "node-middleware-python" / "python" / "medialake_node_core"

VOD = "news-interview-lower-third-pipeline"
ROUTED = "news-interview-lower-third-routed-pipeline"

#: The releases that must survive an empty fan-out.
FIXED = [(VOD, "1.0.0"), (ROUTED, "1.0.0")]

#: map-items 1.0.0 finalize on a zero-item fan-out: no ``manifest_uri``.
EMPTY_FAN_OUT = {"empty": True, "item_count": 0, "outcome": "complete"}

#: The steps that write what the pipeline produces: the fan-out whose processor
#: materialises the interview graph, and the interview lane.
WRITERS = {"map_items", "interview_segments"}


def _load(name: str, path: Path):
    """Import a stdlib-only layer module by path (the layer is not on this suite's path)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_resolver = _load("_no_frames_node_variable_resolver", _CORE / "node_variable_resolver.py")


class _FakeS3:
    """Serves each upstream node's ``output.json`` the way the middleware wrote it."""

    def __init__(self, outputs: dict[str, dict[str, Any]]) -> None:
        self._outputs = outputs

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://data/executions/t-1/pipe-1/e-1/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> Any:
        for instance_id, data in self._outputs.items():
            if uri.endswith(f"/nodes/{instance_id}/output.json"):
                return {"data": data, "source_instance_id": instance_id}
        raise FileNotFoundError(uri)


def _body(resource: str, version: str) -> dict[str, Any]:
    return json.loads((_PIPELINES / resource / version / "body.json").read_text())


def _by_alias(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _resolve_read_lower_thirds(body: dict[str, Any]) -> dict[str, Any]:
    """Resolve ``read_lower_thirds``'s config as the middleware would after an empty fan-out."""
    nodes = _by_alias(body)
    aliases = {alias: node["instanceId"] for alias, node in nodes.items()}
    outputs = {
        nodes["map_read"]["instanceId"]: EMPTY_FAN_OUT,
        nodes["extract_frames"]["instanceId"]: {"frames": [], "frame_count": 0},
    }
    return _resolver.resolve_node_variables(
        nodes["read_lower_thirds"]["configuration"],
        aliases=aliases,
        execution_prefix="executions/t-1/pipe-1/e-1/",
        s3_helpers=_FakeS3(outputs),
    )


@pytest.mark.parametrize(("resource", "version"), FIXED, ids=lambda v: str(v))
def test_an_empty_fan_out_resolves_to_no_manifest(resource: str, version: str) -> None:
    resolved = _resolve_read_lower_thirds(_body(resource, version))
    # None is what read-lower-thirds reads as "no fan-out": it reads the (empty)
    # frame list inline instead of fetching a manifest that does not exist.
    assert resolved["mapManifestUri"] is None
    assert "{{nodes." not in json.dumps(resolved)


def _without_default(body: dict[str, Any]) -> dict[str, Any]:
    """The same body with the fan-out reference written bare, as an unfixed release had it."""
    raw = json.dumps(body).replace(
        "{{nodes.map_read.output.manifest_uri ?? null}}", "{{nodes.map_read.output.manifest_uri}}"
    )
    return json.loads(raw)


@pytest.mark.parametrize(("resource", "version"), FIXED, ids=lambda v: str(v))
def test_a_bare_reference_fails_on_the_same_output(resource: str, version: str) -> None:
    """The defect the default removes, so this suite cannot pass against an unfixed body."""
    with pytest.raises(_resolver.UnresolvedReferenceError, match="manifest_uri"):
        _resolve_read_lower_thirds(_without_default(_body(resource, version)))


@pytest.mark.parametrize(("resource", "version"), FIXED, ids=lambda v: str(v))
def test_nothing_else_reads_the_fan_out_without_a_default(resource: str, version: str) -> None:
    """Every reference into ``map_read`` must survive its empty output, not only this one."""
    body = _body(resource, version)
    raw = json.dumps([n["configuration"] for n in body["nodes"]])
    assert raw.count("{{nodes.map_read.output.") == raw.count(
        "{{nodes.map_read.output.manifest_uri ?? null}}"
    )
    assert raw.count("{{nodes.map_read.output.") >= 1


@pytest.mark.parametrize(("resource", "version"), FIXED, ids=lambda v: str(v))
def test_read_lower_thirds_leads_to_the_writers_without_a_branch(
    resource: str, version: str
) -> None:
    """Once ``read_lower_thirds`` runs, the interviews are written: every writer is
    downstream of it and no conditional step on the way can route an empty read away."""
    body = _body(resource, version)
    nodes = {n["instanceId"]: n for n in body["nodes"]}
    alias = {iid: n["alias"] for iid, n in nodes.items()}
    out: dict[str, set[str]] = {}
    for edge in body["edges"]:
        out.setdefault(alias[edge["source"]], set()).add(alias[edge["target"]])

    seen: set[str] = set()
    stack = ["read_lower_thirds"]
    while stack:
        current = stack.pop()
        for nxt in out.get(current, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)

    assert seen >= WRITERS, WRITERS - seen
    by_alias = _by_alias(body)
    processor = by_alias["map_items"]["configuration"]["processor"]["node_instance_id"]
    assert nodes[processor]["alias"] == "materialize_graph"
    branching = {
        n["alias"]
        for n in body["nodes"]
        if n["alias"] in seen and n["nodeType"] == "conditional-branch"
    }
    assert not branching, branching
