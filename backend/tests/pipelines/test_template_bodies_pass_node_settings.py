"""Every shipped pipeline template body passes the save checks, every version.

PIPE_035 and PIPE_039 run on every create and update, and template
hydration creates pipelines through ``POST /pipelines`` at a caller-chosen version
(``HydrateRequest.version``), so every version must pass against the node versions it pins.

Two fixes made the superseded versions pass (greenfield, 2026-11-30): extract-lower-third-
frames 1.0.0 to 2.0.0 declare ``maxFrames`` up to 1600, as 2.0.1 does (their handlers never
enforced the old 500, and the long-form bodies have always run with 1500); and the
content-routing bodies 1.2.0 to 3.0.5 name the contact-sheet step on the node, since that
node's own ``label`` setting is the boolean "burn captions" switch.

Bodies carry ``${variable}`` placeholders substituted at import; the check treats them
as run-time values, as it does ``{{nodes.…}}`` references.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from domain.derived_params import apply_derived
from domain.node_settings import validate_node_settings
from domain.port_firing import validate_port_firing

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO / "extensions" / "nodes"
_BODIES = sorted(_PIPELINES.glob("*/*/body.json"))


def _definition(node_type: str, version: str) -> dict | None:
    """The catalog definition of one node version, as the seeder would store it."""
    path = _NODES / node_type / version / "node-manifest.json"
    if not path.is_file():
        return None
    src = str(_REPO / "backend" / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from nodes.domain.models import NodeVersionDefinition  # noqa: PLC0415

    definition = NodeVersionDefinition.model_validate(json.loads(path.read_text()))
    raw = json.loads(path.read_text())
    return {
        "config_schema": definition.config_schema,
        "parameters": [p.model_dump(mode="json", exclude_none=True) for p in definition.parameters],
        "connections": raw.get("connections") or {},
    }


def _nodes(body: dict) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            instance_id=n.get("instanceId", n.get("instance_id")),
            node_type=n.get("nodeType", n.get("node_type")),
            alias=n.get("alias", ""),
            version=n.get("version"),
            configuration=n.get("configuration") or {},
        )
        for n in body.get("nodes") or []
    ]


#: Releases the save checks refuse, each superseded by a newer release of the same
#: template that passes. Every template ships one release, so there are none; the ledger
#: may only stay empty, and an entry that starts passing fails the test.
_REFUSED_SUPERSEDED: frozenset[str] = frozenset()


def _newest(template: str) -> str:
    versions = [p.parent.name for p in _PIPELINES.glob(f"{template}/*/body.json")]
    return max(versions, key=lambda v: tuple(int(x) for x in v.split(".")))


def test_there_are_bodies_to_check() -> None:
    # One body per shipped pipeline (65); a floor, so the sweep cannot go quietly empty.
    assert len(_BODIES) >= 60


@pytest.mark.parametrize(
    "body_path", _BODIES, ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_the_body_passes_the_save_checks(body_path: Path) -> None:
    """What a create runs on an imported body: derived values, then PIPE_035 and PIPE_039."""
    body = json.loads(body_path.read_text(encoding="utf-8"))
    nodes = [n for n in _nodes(body) if n.version and _definition(n.node_type, n.version)]
    definitions: dict = {}
    for node in nodes:
        definitions.setdefault(node.node_type, _definition(node.node_type, node.version))
    apply_derived(nodes, definitions)
    edges = [
        SimpleNamespace(
            source=e.get("source"), source_handle=e.get("sourceHandle", e.get("source_handle"))
        )
        for e in body.get("edges") or []
    ]
    problems = [
        f"{e.code} {e.message}"
        for e in [
            *validate_node_settings(nodes, definitions),
            *validate_port_firing(nodes, edges, definitions),
        ]
    ]
    release = f"{body_path.parent.parent.name}/{body_path.parent.name}"
    if release in _REFUSED_SUPERSEDED:
        assert problems, f"{release} passes now: remove it from _REFUSED_SUPERSEDED"
        newest = _newest(body_path.parent.parent.name)
        assert f"{body_path.parent.parent.name}/{newest}" not in _REFUSED_SUPERSEDED
        return
    assert not problems, "\n".join(problems)
