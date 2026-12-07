"""Compiler manifest — immutable compiled-state → authored-node mapping.

Deploy persists this manifest with every published pipeline version so
Playback enrichment can translate a compiled SFN state name into authored-node
identity WITHOUT recompiling historical definitions at read time. **Deploy
fails when the manifest cannot be built** — enrichment never guesses.

Pure domain module: no AWS imports, no I/O. The walk works over the compiled
ASL itself, so the manifest describes what actually shipped — every state in
the definition (including states nested in Parallel branches and Map item
processors) receives an entry, and a naming-plan entry that never materialised
in the ASL is a hard error (mirror drift caught at deploy time, not render
time).

State kinds:

* ``node`` — a state that IS an authored node (Task, Map, Choice, Wait, …).
* ``router`` — a synthetic Choice emitted alongside an authored node
  (condition evaluator router, approval decision router); carries the owning
  node's identity.
* ``wave`` — a synthetic ``Wave_{i}`` Parallel container (topological
  fan-out); owns no node.
* ``synthetic`` — any other compiler-emitted state (choice defaults, Fail
  states, Map item stubs); attributed to an owning authored state by name
  prefix when derivable.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "COMPILER_MANIFEST_VERSION",
    "CompilerManifestError",
    "build_compiler_manifest",
    "walk_asl_states",
]

COMPILER_MANIFEST_VERSION = 1


class CompilerManifestError(Exception):
    """The compiled ASL and the naming plan disagree — the deploy must fail."""


def walk_asl_states(asl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Flatten every state in an ASL definition, at any nesting depth.

    Returns ``{state_name: state_dict}`` covering top-level states, Parallel
    ``Branches``, and Map ``ItemProcessor``/``Iterator`` states. State names in
    SFN are unique per containing ``States`` map, not globally — on the rare
    same-name collision across containers the FIRST occurrence wins, which is
    stable because the walk order is deterministic (dict order = emission
    order).
    """
    collected: dict[str, dict[str, Any]] = {}

    def _walk(states: dict[str, Any]) -> None:
        for name, state in states.items():
            if not isinstance(state, dict):
                continue
            collected.setdefault(name, state)
            for branch in state.get("Branches", []) or []:
                if isinstance(branch, dict):
                    _walk(branch.get("States", {}) or {})
            for processor_key in ("ItemProcessor", "Iterator"):
                processor = state.get(processor_key)
                if isinstance(processor, dict):
                    _walk(processor.get("States", {}) or {})

    _walk(asl.get("States", {}) or {})
    return collected


def build_compiler_manifest(
    asl: dict[str, Any],
    *,
    state_names: dict[str, str],
    choice_state_names: dict[str, str],
    approval_choice_names: dict[str, str],
    nodes_by_id: dict[str, dict[str, Any]],
    pipeline_id: str,
    pipeline_version: int,
    sfn_definition_hash: str,
    generated_at: str,
) -> dict[str, Any]:
    """Build the immutable compiler manifest for one compiled definition.

    Args:
        asl: The compiled ASL definition (what actually ships).
        state_names: instance_id → compiled state name (the compiler's plan).
        choice_state_names: instance_id → condition Choice-router name.
        approval_choice_names: instance_id → approval decision-router name.
        nodes_by_id: instance_id → ``{node_type, node_version, alias}``.
        pipeline_id / pipeline_version / sfn_definition_hash / generated_at:
            identity of the definition this manifest describes.

    Raises:
        CompilerManifestError: an authored node's planned state name is absent
            from the compiled ASL (naming-plan drift), or a router name never
            materialised. Deploy MUST fail on this — an enrichment gap would
            otherwise be discovered at render time.
    """
    walked = walk_asl_states(asl)

    node_by_state = {name: iid for iid, name in state_names.items()}
    router_by_state: dict[str, str] = {}
    for iid, name in choice_state_names.items():
        router_by_state[name] = iid
    for iid, name in approval_choice_names.items():
        router_by_state[name] = iid

    # Drift check FIRST: every planned state must exist in the shipped ASL.
    missing_nodes = sorted(name for name in node_by_state if name not in walked)
    missing_routers = sorted(name for name in router_by_state if name not in walked)
    if missing_nodes or missing_routers:
        raise CompilerManifestError(
            "Naming plan does not match compiled ASL — "
            f"missing node states: {missing_nodes}; missing routers: {missing_routers}"
        )

    # Longest-first known names so prefix attribution picks the most specific
    # owner (a synthetic 'transcode_default' belongs to 'transcode', not 't').
    known_names = sorted(node_by_state, key=len, reverse=True)

    states: dict[str, dict[str, Any]] = {}
    for name, state in walked.items():
        sfn_type = str(state.get("Type", ""))
        if name in node_by_state:
            iid = node_by_state[name]
            node = nodes_by_id.get(iid, {})
            states[name] = {
                "state_kind": "node",
                "sfn_type": sfn_type,
                "node_instance_id": iid,
                "node_type": node.get("node_type", ""),
                "node_version": node.get("node_version") or None,
                "alias": node.get("alias", ""),
            }
        elif name in router_by_state:
            iid = router_by_state[name]
            node = nodes_by_id.get(iid, {})
            states[name] = {
                "state_kind": "router",
                "sfn_type": sfn_type,
                "node_instance_id": iid,
                "node_type": node.get("node_type", ""),
                "alias": node.get("alias", ""),
            }
        elif sfn_type == "Parallel" and name.startswith("Wave_"):
            members = []
            for branch in state.get("Branches", []) or []:
                if isinstance(branch, dict):
                    members.extend((branch.get("States", {}) or {}).keys())
            states[name] = {
                "state_kind": "wave",
                "sfn_type": sfn_type,
                "members": members,
            }
        else:
            entry: dict[str, Any] = {"state_kind": "synthetic", "sfn_type": sfn_type}
            owner = next(
                (
                    known
                    for known in known_names
                    if name.startswith(f"{known}_") or name.startswith(f"{known}__")
                ),
                None,
            )
            if owner is not None:
                entry["node_instance_id"] = node_by_state[owner]
                entry["owner_state"] = owner
            else:
                # Per-node error handlers are named by INSTANCE id, not state
                # name (``Handle_{instance_id}_Error``) — attribute those too.
                owner_iid = next(
                    (
                        iid
                        for iid in state_names
                        if name == f"Handle_{iid}_Error" or name.startswith(f"Handle_{iid}_")
                    ),
                    None,
                )
                if owner_iid is not None:
                    entry["node_instance_id"] = owner_iid
                    entry["owner_state"] = state_names[owner_iid]
            states[name] = entry

    return {
        "manifest_version": COMPILER_MANIFEST_VERSION,
        "pipeline_id": pipeline_id,
        "pipeline_version": int(pipeline_version),
        "sfn_definition_hash": sfn_definition_hash,
        "generated_at": generated_at,
        "start_at": asl.get("StartAt", ""),
        "states": states,
    }
