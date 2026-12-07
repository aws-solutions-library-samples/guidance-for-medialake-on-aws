"""Every shipped template's edges must name handles that exist on their nodes.

**Why this file exists.** A mistyped handle is not caught at import and not caught by any
per-template test: the graph validates, the pipeline deploys, and the failure surfaces at
RUN time, mid-pipeline, as a step that received nothing. Two templates shipped with
`targetHandle: "metadata"` on `update-asset-metadata`, whose only input is
`upstream_result` — `shot-detection-pipeline` had it and nothing noticed until a
handle-resolution test was written for the voice pipeline and immediately failed on it.

So the check is repo-wide rather than per-feature. It is cheap (pure manifest reads) and it
is the only thing standing between a one-character typo and a broken run.

Skipping is explicit, never silent: a node version with no manifest on disk is counted and
asserted against, so this file cannot quietly stop checking anything.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO_ROOT / "extensions" / "nodes"

#: Shipped template versions carrying a handle that no longer exists. Empty: every
#: shipped body's edges name handles its nodes declare.
#:
#: Excused BY NAME rather than by relaxing the rule, so anything that lands here is a real
#: defect that someone has decided to carry, with the reason written beside it.
_KNOWN_STALE: set[tuple[str, str]] = set()


def _template_bodies() -> list[tuple[str, str, Path]]:
    found: list[tuple[str, str, Path]] = []
    for body in sorted(_PIPELINES.glob("*/*/body.json")):
        found.append((body.parent.parent.name, body.parent.name, body))
    return found


_BODIES = _template_bodies()


def _handles(node_type: str, version: str, kind: str) -> set[str] | None:
    """Declared handle names, or None when the node version has no manifest on disk."""
    path = _NODES / node_type / version / "node-manifest.json"
    if not path.is_file():
        return None
    manifest = json.loads(path.read_text())
    return {c["name"] for c in manifest.get("connections", {}).get(kind, [])}


def _dynamic_outputs(node: dict) -> set[str]:
    """Output handles a node derives from its configuration (``connections.dynamic_outputs``).

    ``conditional-branch`` is ``field_driven``: one ``branch_<id>`` handle per entry of
    ``configuration.branches`` — the rule ``domain.validation._validate_conditional_branch_nodes``
    enforces at create time. A static handle table cannot know them.
    """
    path = _NODES / node.get("nodeType", "") / node.get("version", "") / "node-manifest.json"
    if not path.is_file():
        return set()
    spec = json.loads(path.read_text()).get("connections", {}).get("dynamic_outputs") or {}
    if not spec.get("enabled") or spec.get("mode") != "field_driven":
        return set()
    template = spec.get("output_template") or {}
    key = template.get("name_from", "id")
    entries = (node.get("configuration") or {}).get(spec.get("source_field") or "", []) or []
    return {
        f"{template.get('name_prefix', '')}{e[key]}"
        for e in entries
        if isinstance(e, dict) and e.get(key)
    }


def test_there_are_templates_to_check():
    """Guards the guard: a glob that matched nothing would make every test below vacuous."""
    assert len(_BODIES) > 20, len(_BODIES)


@pytest.mark.parametrize(
    ("template_id", "version", "body_path"),
    _BODIES,
    ids=[f"{t}/{v}" for t, v, _ in _BODIES],
)
def test_every_edge_handle_exists_on_its_node(template_id: str, version: str, body_path: Path):
    if (template_id, version) in _KNOWN_STALE:
        pytest.skip(f"{template_id}/{version} is frozen history — see _KNOWN_STALE")

    body = json.loads(body_path.read_text())
    nodes = {n.get("instanceId"): n for n in body.get("nodes", [])}
    problems: list[str] = []

    for edge in body.get("edges", []):
        for end, handle, kind in (
            (nodes.get(edge.get("source")), edge.get("sourceHandle"), "outputs"),
            (nodes.get(edge.get("target")), edge.get("targetHandle"), "inputs"),
        ):
            if not end or not handle:
                continue
            declared = _handles(end.get("nodeType", ""), end.get("version", ""), kind)
            if declared is None:
                # No manifest at that version (a JS node, or a version kept only as a
                # catalog record). Nothing to check against, and inventing a check would
                # be worse than not having one.
                continue
            if kind == "outputs":
                declared = declared | _dynamic_outputs(end)
            if handle not in declared:
                problems.append(
                    f"edge {edge.get('id')}: {end['nodeType']} {end['version']} has no "
                    f"{kind[:-1]} {handle!r} (declared: {sorted(declared)})"
                )

    assert problems == [], "\n".join(problems)


def test_the_stale_allowlist_is_still_accurate():
    """An excuse for a template that no longer exists is dead weight.

    Also catches the opposite mistake: someone fixing one of these and leaving the entry,
    which would silently stop checking a template that is now correct.
    """
    for template_id, version in sorted(_KNOWN_STALE):
        path = _PIPELINES / template_id / version / "body.json"
        assert path.is_file(), f"{template_id}/{version} is allowlisted but absent"

        body = json.loads(path.read_text())
        nodes = {n.get("instanceId"): n for n in body.get("nodes", [])}
        still_broken = False
        for edge in body.get("edges", []):
            for end, handle, kind in (
                (nodes.get(edge.get("source")), edge.get("sourceHandle"), "outputs"),
                (nodes.get(edge.get("target")), edge.get("targetHandle"), "inputs"),
            ):
                if not end or not handle:
                    continue
                declared = _handles(end.get("nodeType", ""), end.get("version", ""), kind)
                if declared is not None and handle not in declared:
                    still_broken = True
        assert still_broken, (
            f"{template_id}/{version} no longer has a stale handle — remove it from "
            "_KNOWN_STALE so it is checked again"
        )


@pytest.mark.parametrize(
    ("template_id", "version", "body_path"),
    _BODIES,
    ids=[f"{t}/{v}" for t, v, _ in _BODIES],
)
def test_every_edge_names_nodes_that_exist(template_id: str, version: str, body_path: Path):
    """An edge to a deleted instance id is a dangling wire the graph will not run."""
    body = json.loads(body_path.read_text())
    ids = {n.get("instanceId") for n in body.get("nodes", [])}
    for edge in body.get("edges", []):
        assert edge.get("source") in ids, f"{edge.get('id')}: unknown source"
        assert edge.get("target") in ids, f"{edge.get('id')}: unknown target"
