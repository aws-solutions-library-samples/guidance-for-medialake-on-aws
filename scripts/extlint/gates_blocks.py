"""G17: shipped blocks are coherent against the node catalog.

A block is a saved subgraph (``backend/src/nodes/domain/blocks.py``). The model
can check what is internal to the block — two or more members, unique aliases,
no edge that leaves it. What it cannot see is the catalog, and that is where a
block actually breaks:

1. a member names a node version that does not ship — the block drops as an
   error on every canvas;
2. an edge names a handle the node does not have — React Flow silently drops
   the edge, and the block arrives disconnected;
3. an edge joins two handles whose kinds cannot connect — the same check the
   canvas makes when a user drags, applied to what we ship;
4. a `{{nodes.<member>.output.<path>}}` reference inside the block names a path
   the producing member never declared — the same rule G15 applies to
   pipeline bodies, applied here because the block IS a pipeline fragment;
5. a block preset references a node preset that does not ship for that
   member's node version, or pins a version that preset never had;
6. a block preset overlays a key that is not a parameter of the member's node —
   a typo that would silently set nothing.

References to aliases outside the block are what the block expects upstream
and are reported as a note, never a finding.
"""

from __future__ import annotations

import re
from typing import Any

from . import common
from .gates_release import Context, GateResult

_REFERENCE = re.compile(
    r"\{\{\s*nodes\.([A-Za-z0-9_-]+)\.output\.([A-Za-z0-9_.\[\]-]+?)\s*\}\}"
)


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def gate_g17_blocks(ctx: Context) -> GateResult:
    result = GateResult(
        "G17",
        "shipped blocks resolve every member, edge handle and internal reference against the catalog",
    )
    common.ensure_shared_utilities_on_path()
    handles_mod = common.nodes_handles()
    handle_model = handles_mod["Handle"]
    handles_compatible = handles_mod["handles_compatible"]

    # (node_id, version) → parsed node manifest
    nodes: dict[tuple[str, str], dict[str, Any]] = {}
    for version in ctx.versions:
        if version.family == "node" and version.manifest.is_file():
            try:
                nodes[(version.artifact_id, version.version)] = common.load_json(
                    version.manifest
                )
            except Exception:  # noqa: BLE001 — G1 owns unreadable manifests
                continue

    external_total = 0
    for version in ctx.versions:
        if version.family != "block" or not version.manifest.is_file():
            continue
        result.checked += 1
        try:
            block = common.load_json(version.manifest)
        except Exception:  # noqa: BLE001 — G1
            continue

        members = {m["member_id"]: m for m in block.get("members", [])}
        by_alias = {m["alias"]: m for m in members.values()}

        # 1. every member resolves
        resolved: dict[str, dict[str, Any]] = {}
        for mid, m in members.items():
            key = (m["node_type"], m["version"])
            node = nodes.get(key)
            if node is None:
                result.add(
                    version.manifest,
                    f"member {mid!r} pins {key[0]}@{key[1]}, which does not ship",
                )
                continue
            resolved[mid] = node

        def handle(
            mid: str,
            name: str,
            io: str,
            _resolved: dict[str, dict[str, Any]] = resolved,
        ) -> dict[str, Any] | None:
            node = _resolved.get(mid)
            if node is None:
                return None
            for h in (node.get("connections") or {}).get(io) or []:
                if h.get("name") == name:
                    return h
            return None

        # 2 + 3. edges name real handles, and the handles can connect
        for e in block.get("edges", []):
            src = handle(e["source"], e["source_handle"], "outputs")
            tgt = handle(e["target"], e["target_handle"], "inputs")
            where = f"edge {e['source']}.{e['source_handle']} → {e['target']}.{e['target_handle']}"
            if e["source"] in resolved and src is None:
                result.add(
                    version.manifest,
                    f"{where}: source handle does not exist on the node",
                )
            if e["target"] in resolved and tgt is None:
                result.add(
                    version.manifest,
                    f"{where}: target handle does not exist on the node",
                )
            if src is not None and tgt is not None:
                ok = handles_compatible(
                    handle_model.model_validate(src), handle_model.model_validate(tgt)
                )
                if not ok:
                    result.add(
                        version.manifest,
                        f"{where}: {src.get('kinds')} cannot connect to {tgt.get('kinds')}",
                    )

        # 4. internal references resolve against declared output fields
        for mid, m in members.items():
            for text in _strings(m.get("configuration") or {}):
                for alias, path in _REFERENCE.findall(text):
                    producer = by_alias.get(alias)
                    if producer is None:
                        external_total += 1
                        continue
                    node = resolved.get(producer["member_id"])
                    if node is None:
                        continue  # already reported as unresolvable
                    declared: set[str] = set()
                    for out in (node.get("connections") or {}).get("outputs") or []:
                        for f in out.get("output_schema") or []:
                            declared.add(f["path"])
                    if not declared:
                        continue  # producer has no schema yet — G15 counts these
                    head = path.split("[")[0]
                    if head not in declared and not any(
                        d.startswith(head + ".") for d in declared
                    ):
                        result.add(
                            version.manifest,
                            f"member {mid!r} reads {{{{nodes.{alias}.output.{path}}}}} but "
                            f"{producer['node_type']} declares no such field",
                        )

        # 5 + 6. presets
        for preset in block.get("presets") or []:
            pid = preset.get("preset_id", "?")
            for mid, entry in (preset.get("members") or {}).items():
                m = members.get(mid)
                node = resolved.get(mid)
                if m is None or node is None:
                    continue  # the model / check 1 already reports these
                ref = entry.get("node_preset")
                if ref:
                    pdir = (
                        version.dir.parents[2]
                        / "nodes"
                        / m["node_type"]
                        / m["version"]
                        / "presets"
                    )
                    target = pdir / f"{ref['preset_id']}.json"
                    if not target.is_file():
                        result.add(
                            version.manifest,
                            f"preset {pid!r} member {mid!r} references node preset "
                            f"{ref['preset_id']!r}, which {m['node_type']}@{m['version']} does not ship",
                        )
                    elif ref.get("version"):
                        shipped = common.load_json(target).get("version")
                        if shipped != ref["version"]:
                            result.add(
                                version.manifest,
                                f"preset {pid!r} member {mid!r} pins {ref['preset_id']}@{ref['version']}; "
                                f"the shipped version is {shipped}",
                            )
                params = {p.get("name") for p in node.get("parameters") or []}
                unknown = sorted(
                    k for k in (entry.get("configuration") or {}) if k not in params
                )
                if unknown:
                    result.add(
                        version.manifest,
                        f"preset {pid!r} member {mid!r} sets {unknown}, not parameters of "
                        f"{m['node_type']}@{m['version']}",
                    )

    result.note = (
        f"external upstream references (expected, not findings): {external_total}"
    )
    return result
