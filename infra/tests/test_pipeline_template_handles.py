"""Consistency gate: every pipeline-template edge must name handles that exist.

A shipped pipeline template wires its graph by HANDLE NAME
(``sourceHandle`` / ``targetHandle``), and the pipelines API validates those
names against the live Nodes catalog at create time. A template naming a handle
its node does not declare is therefore not a cosmetic error: it is a resource
that **cannot be installed at all**, failing the import with ``PIPE_011``
("Unknown input handle …") after the catalog has already published it as
available.

WHY THIS GATE DID NOT EXIST, AND WHAT IT COSTS TO OMIT IT
========================================================
Nothing validated the two sides against each other.
``test_pipeline_node_manifest_consistency.py`` checks the *build* manifest —
runtimes, architectures, build hints — and the templates suites validate the
template documents on their own terms. Both were green while four shipped
diarization pipelines each carried two unwireable edges (a ``sentences`` input
that is really ``labels``, and an ``output`` output that is really ``stored``).
The mismatch was only discovered by attempting an install in a real account.

This is a pure static cross-check over files already in the tree, so it costs a
few milliseconds and closes that gap for every template, not just the ones
someone thought to try.

WHY VERSION RESOLUTION MATTERS HERE
===================================
A template node pins ``version``, and handles change between node versions —
``store-embeddings`` 1.0.0 and 2.0.0 declare different inputs. Comparing against
the union of all versions would accept an edge that is valid for *some other*
version than the one pinned, which is exactly the class of bug this gate exists
to catch. So a pinned version is matched exactly; only an unpinned node falls
back to the union.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._app_synth import shared_app_assembly

_REPO_ROOT = Path(__file__).resolve().parents[2]
_NODES_DIR = _REPO_ROOT / "extensions" / "nodes"

#: Both the authored templates and the synth-generated seeder bundle.
#:
#: The second path is NOT a second source of truth — ``PlatformTemplateSeeder``
#: regenerates it from the first on every synth, and it is gitignored. It is
#: included anyway because it is the copy the deploy actually hydrates from, so a
#: stale or mis-rendered bundle is worth catching here too. This module runs the
#: shared app synth before collecting (see below), so the folder always exists.
_TEMPLATE_DIRS = (
    _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines",
    _REPO_ROOT / "infra" / "custom_resources" / "seed_platform_templates" / "catalog" / "resources",
)

#: Edges whose handle mismatch predates this gate and is owned elsewhere.
#:
#: Recorded rather than fixed so the gate can be introduced without editing
#: another workstream's template. Keyed by (template, VERSION, edge, role,
#: handle): the version is part of the key because a template ships many
#: versions side by side — ``default-video-pipeline`` has 19 — and exempting by
#: name alone would blanket-exempt that edge in all of them, including the 18
#: that are correct and any future one that regresses.
_KNOWN_MISMATCHES: frozenset[tuple[str, str, str, str, str]] = frozenset()


def _node_handles() -> dict[str, dict[str, tuple[frozenset[str], frozenset[str]]]]:
    """``{node_id: {version: (inputs, outputs)}}`` from every node manifest."""
    table: dict[str, dict[str, tuple[frozenset[str], frozenset[str]]]] = {}
    for manifest_path in _NODES_DIR.glob("*/*/node-manifest.json"):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        connections = manifest.get("connections") or {}
        inputs = frozenset(
            c["name"] for c in connections.get("inputs", []) if isinstance(c, dict) and "name" in c
        )
        outputs = frozenset(
            c["name"] for c in connections.get("outputs", []) if isinstance(c, dict) and "name" in c
        )
        table.setdefault(manifest["node_id"], {})[str(manifest["version"])] = (inputs, outputs)
    return table


def _resolve(
    table: dict[str, dict[str, tuple[frozenset[str], frozenset[str]]]],
    node_type: str,
    version: str | None,
) -> tuple[frozenset[str], frozenset[str]] | None:
    """Handles for a node type at a version, or ``None`` for an unknown type."""
    versions = table.get(node_type)
    if not versions:
        return None
    if version is not None and str(version) in versions:
        return versions[str(version)]
    # Unpinned: any shipped version could be selected, so accept the union.
    inputs: frozenset[str] = frozenset()
    outputs: frozenset[str] = frozenset()
    for node_inputs, node_outputs in versions.values():
        inputs |= node_inputs
        outputs |= node_outputs
    return inputs, outputs


def _dynamic_outputs(node: dict) -> frozenset[str]:
    """Output handles a node derives from its own configuration (``dynamic_outputs``).

    ``conditional-branch`` declares ``mode: field_driven`` — one handle per entry of
    ``configuration[source_field]``, named ``name_prefix + entry[name_from]`` (``branch_<id>``),
    the rule ``pipelines.domain.validation._validate_conditional_branch_nodes`` enforces. A
    static handle table cannot know them, so they are derived here from the same manifest block.
    """
    manifest_path = (
        _REPO_ROOT
        / "extensions"
        / "nodes"
        / node["nodeType"]
        / str(node.get("version"))
        / "node-manifest.json"
    )
    if not manifest_path.is_file():
        return frozenset()
    manifest = json.loads(manifest_path.read_text())
    spec = (
        (manifest.get("connections") or {}).get("dynamic_outputs")
        or manifest.get("dynamic_outputs")
        or {}
    )
    if not spec.get("enabled") or spec.get("mode") != "field_driven":
        return frozenset()
    template = spec.get("output_template") or {}
    entries = (node.get("configuration") or {}).get(spec.get("source_field") or "", []) or []
    return frozenset(
        f"{template.get('name_prefix', '')}{entry.get(template.get('name_from', 'id'))}"
        for entry in entries
        if isinstance(entry, dict) and entry.get(template.get("name_from", "id"))
    )


def _template_bodies() -> list[tuple[str, str, Path, dict]]:
    """Every template body that actually declares a node graph.

    Returns ``(resource_name, version, path, body)``. The same resource appears
    under both roots (the catalog tree is a mirror), so the path is carried
    through to keep the failure message unambiguous about which copy is wrong.
    """
    found: list[tuple[str, str, Path, dict]] = []
    for root in _TEMPLATE_DIRS:
        if not root.is_dir():
            continue
        for body_path in sorted(root.glob("*/*/body.json")):
            body = json.loads(body_path.read_text(encoding="utf-8"))
            nodes = body.get("nodes")
            if not isinstance(nodes, list) or not nodes:
                continue
            # Some resources under these roots are not pipelines and carry a
            # differently shaped `nodes` member; a pipeline graph is identified by
            # its instance ids.
            if not any(isinstance(n, dict) and "instanceId" in n for n in nodes):
                continue
            found.append((body_path.parts[-3], body_path.parts[-2], body_path, body))
    return found


# The catalog mirror is written by the app synth, and the parametrization below is
# fixed at collection time. Without this call the case count depended on whether some
# other suite had synthesized earlier (85 cases on a clean checkout, 167 after a synth).
# The synth is shared per run (``tests/_app_synth.py``), so the cost is paid once for
# the whole suite, and the count is the same on every run.
shared_app_assembly()

_BODIES = _template_bodies()
_IDS = [f"{name}@{version}:{path.parts[-4]}" for name, version, path, _ in _BODIES]


def test_templates_were_discovered():
    """A refactor that moves the template tree must not silently disable this gate."""
    assert _BODIES, f"no pipeline template bodies found under {[str(d) for d in _TEMPLATE_DIRS]}"


def test_node_manifests_were_discovered():
    table = _node_handles()
    assert table, f"no node manifests found under {_NODES_DIR}"


@pytest.mark.parametrize("name,version,path,body", _BODIES, ids=_IDS)
def test_every_edge_handle_exists_on_its_node(name: str, version: str, path: Path, body: dict):
    table = _node_handles()
    by_instance = {
        n["instanceId"]: n
        for n in body["nodes"]
        if isinstance(n, dict) and "instanceId" in n and "nodeType" in n
    }
    problems: list[str] = []

    for edge in body.get("edges", []):
        if not isinstance(edge, dict):
            continue
        edge_id = edge.get("id", "<unnamed>")
        for role, endpoint_key, handle_key, index in (
            ("source", "source", "sourceHandle", 1),
            ("target", "target", "targetHandle", 0),
        ):
            node = by_instance.get(edge.get(endpoint_key))
            if node is None:
                # NOT skipped. A `source`/`target` naming an instanceId no node declares
                # is a dangling edge: the pipelines API rejects the template, and if it
                # did not, the node on the other end would never be reached. Continuing
                # here is what let this gate pass a typo in an ENDPOINT while catching one
                # in a HANDLE — the same class of mistake, one keystroke apart, and this
                # branch added seven edges by hand.
                #
                # Templates in a different schema entirely cannot reach this: only bodies
                # whose nodes carry `instanceId` are collected (see `_template_bodies`).
                problems.append(
                    f"{edge_id}: {role} {edge.get(endpoint_key)!r} is not an instanceId "
                    f"in this template; declared: {sorted(by_instance)}"
                )
                continue
            handle = edge.get(handle_key)
            if not handle:
                # An unnamed handle means "the node's default", which every node has.
                continue
            if (name, version, edge_id, role, handle) in _KNOWN_MISMATCHES:
                continue
            resolved = _resolve(table, node["nodeType"], node.get("version"))
            if resolved is None:
                problems.append(
                    f"{edge_id}: {role} node type {node['nodeType']!r} has no node manifest"
                )
                continue
            declared = resolved[index]
            if index == 1:
                declared = declared | _dynamic_outputs(node)
            if handle not in declared:
                problems.append(
                    f"{edge_id}: {handle_key} {handle!r} is not "
                    f"{'an input' if index == 0 else 'an output'} of "
                    f"{node['nodeType']}@{node.get('version') or 'unpinned'} "
                    f"(alias {node.get('alias')!r}); declared: {sorted(declared)}"
                )

    assert not problems, (
        f"{path.relative_to(_REPO_ROOT)} wires handles that do not exist — the "
        f"pipelines API will refuse this template with PIPE_011:\n  " + "\n  ".join(problems)
    )


def test_the_known_mismatch_list_has_not_gone_stale():
    """An exemption that is no longer needed must be removed, not left to rot.

    Otherwise the list quietly grows into a permanent hole: a fixed template stays
    exempt, and the next real mismatch on that same edge is never reported.
    """
    table = _node_handles()
    still_needed: set[tuple[str, str, str, str, str]] = set()

    for name, version, _path, body in _BODIES:
        by_instance = {
            n["instanceId"]: n
            for n in body["nodes"]
            if isinstance(n, dict) and "instanceId" in n and "nodeType" in n
        }
        for edge in body.get("edges", []):
            if not isinstance(edge, dict):
                continue
            edge_id = edge.get("id", "<unnamed>")
            for role, endpoint_key, handle_key, index in (
                ("source", "source", "sourceHandle", 1),
                ("target", "target", "targetHandle", 0),
            ):
                key = (name, version, edge_id, role, edge.get(handle_key))
                if key not in _KNOWN_MISMATCHES:
                    continue
                node = by_instance.get(edge.get(endpoint_key))
                if node is None:
                    continue
                resolved = _resolve(table, node["nodeType"], node.get("version"))
                if resolved is None or edge[handle_key] not in resolved[index]:
                    still_needed.add(key)  # type: ignore[arg-type]

    stale = _KNOWN_MISMATCHES - still_needed
    assert not stale, (
        "these entries in _KNOWN_MISMATCHES no longer mismatch and must be deleted "
        f"so the gate protects them again: {sorted(stale)}"
    )
