"""Pipeline domain validation — pure Python, no AWS imports.

Validates pipeline graph structure, node connections, naming, and constraints.
Error codes:
    PIPE_001 — Trigger node has incoming edges
    PIPE_003 — Duplicate pipeline name
    PIPE_004 — Invalid pipeline name
    PIPE_006 — Cycle detected in graph
    PIPE_007 — Incompatible node connection types
    PIPE_009 — Required input not connected
    PIPE_010 — Max connections exceeded
    PIPE_011 — Unknown connection handle
    PIPE_012 — conditional-branch mandatory default/branch handle not connected
    PIPE_013 — conditional-branch duplicate branch label or id
    PIPE_014 — node type unknown to the Nodes catalog
    PIPE_015 — new placement of a deprecated node type
    PIPE_016 — sub-pipeline composition cycle / unresolvable child
    PIPE_017 — duplicate node alias
    PIPE_018 — human-review output that does not match its Wait for Completion mode
    PIPE_023 — node alias outside ``[a-z0-9_]{1,32}``
    PIPE_024 — a ``{{nodes.*}}`` / ``{{prev.*}}`` reference that can never resolve
    PIPE_025 — (advisory) a reference to a node that is not upstream of the reader
    PIPE_026 — Delay until a date and time that cannot be read (see wait_until)
    PIPE_027 — a join policy the compiler cannot honour (see join_policies)
    PIPE_028 — a Transform expression that does not parse or calls a blocked function
    PIPE_029 — continue-after-failure the compiler cannot honour
    PIPE_031 — failure output the ASL compiler cannot route (see failure_routes) —
               new or edited edges only
    PIPE_032 — parallel steps a branching pipeline cannot order (see sequential_plan),
               or a routing outcome wired to more than one step
    PIPE_033 — Fail Execution placed where it would strand later steps
    PIPE_034 — a manual trigger's trigger_form[] declaration is malformed (see trigger_form)
    PIPE_035 — a node setting its catalog config schema refuses (see node_settings; checked
               on create, update and validate, for every node)
    PIPE_036 — a node pinned to a retired version (extensions/nodes/retired.yaml); names
               the replacement. Existing instances too: a retired version calls an API
               the platform no longer serves, so it cannot run.
    PIPE_037 — a step setting outside its bounds (see step_settings; every step)
    PIPE_038 — ``state_documents`` names an undeclared slot or an invalid name
    PIPE_039 — a link from an output port whose fires_when is false for the step's
               settings (see port_firing; every edge, exclusive outcomes excepted)
    PIPE_040 — (advisory) a state node whose catalog record allows step reuse
    PIPE_041 — a ``requeue-self`` node without a schedule trigger, with a
               ``requireOrigin`` other than ``schedule``, or a literal ``runOrigin``
    PIPE_048 — event params declared off a trigger, outside the limits, or
               conflicting across triggers (was PIPE_035 on the live-source line; main
               published 035 and 036 first, and 042 - 047 are the pipeline-state
               exports' reserved codes)
    PIPE_049 — ``settings.state`` invalid, or a ``groupKey`` that does not parse
               (was PIPE_036 on the live-source line)
    PIPE_050 — a node declares a state scope the pipeline does not enable (was
               PIPE_037 on the live-source line; main published 037 and 039 first)
    PIPE_051 — (advisory) two nodes write the same pipeline document (was PIPE_039
               on the live-source line)
    PIPE_052 — a lane writer with an ``itemsSourcePath`` and more than one upstream step
               that does not name exactly one of them as its primary source
    (PIPE_019 / PIPE_020 are the prompt-binding codes in ``prompt_bindings``.)

Catalog contract (catalog-driven deploy): this module never talks
to the catalog itself (domain layer = zero AWS imports). Callers resolve
node definitions through ``infra.catalog_client`` and inject them here via
``node_definitions`` / ``known_node_types`` parameters.
"""

from __future__ import annotations

import dataclasses
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import SimpleNamespace
from typing import Literal

from .exclusive_outputs import outcome_handles
from .failure_routes import (
    ON_FAILURE_KEY,
    continue_mode_problems,
    end_branch_problems,
    ends_branch_on_failure,
    is_failure_edge,
    is_plain_lambda_task,
    plan_failure_routes,
)
from .join_policies import JOIN_POLICY_KEY, JoinPolicy, join_policy_of, plan_joins
from .models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig, PipelineStateSettings
from .native_controls import is_native_control
from .pipeline_name import (  # noqa: F401 — re-exported: routes import them from here
    NAME_MAX_LENGTH,
    NAME_MIN_LENGTH,
    normalize_pipeline_name,
    pipeline_name_errors,
)
from .sequential_plan import START as SEQUENTIAL_START
from .sequential_plan import plan_sequential
from .transform_expressions import TRANSFORM_NODE_TYPE, expression_problem
from .trigger_form import validate_trigger_form_declaration
from .wait_until import WAIT_MODE_UNTIL, parse_until_reference, wait_until_problem

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_NODES = 100
MAX_EDGES = 200

#: What a node alias may be. ``{{nodes.<alias>.output.*}}`` is matched by both
#: middlewares with ``[a-zA-Z0-9_]+``, so an alias with any other character can
#: never be referenced; and the canvas generates exactly this shape
#: (``pipelineSerializer.generateAlias``). Lower-case only so two aliases cannot
#: differ by case alone.
ALIAS_PATTERN = re.compile(r"^[a-z0-9_]{1,32}$")

# Compatible data type pairs for edge connections.
# "any" is universally compatible; otherwise types must match exactly.
COMPATIBLE_DATA_TYPES: frozenset[str] = frozenset(
    {"video", "audio", "image", "document", "data", "any"}
)


# ---------------------------------------------------------------------------
# DataType enum — canonical data types for node connections
# ---------------------------------------------------------------------------


class DataType(StrEnum):
    """Canonical data types for node connections."""

    ANY = "any"
    TRIGGER = "trigger"
    ERROR = "error"
    MEDIA = "media"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    FILE = "file"
    TEXT = "text"
    JSON = "json"
    DATA = "data"
    VECTOR = "vector"


# Supertype map: a type is compatible with its supertypes.
# e.g., "image" is compatible with "media" and "any".
_SUPERTYPE_MAP: dict[str, set[str]] = {
    DataType.ANY: set(),
    DataType.TRIGGER: {DataType.ANY},
    DataType.ERROR: {DataType.ANY},
    DataType.MEDIA: {DataType.ANY},
    DataType.IMAGE: {DataType.MEDIA, DataType.ANY},
    DataType.VIDEO: {DataType.MEDIA, DataType.ANY},
    DataType.AUDIO: {DataType.MEDIA, DataType.ANY},
    DataType.FILE: {DataType.ANY},
    DataType.TEXT: {DataType.ANY},
    DataType.JSON: {DataType.DATA, DataType.ANY},
    DataType.DATA: {DataType.ANY},
    DataType.VECTOR: {DataType.DATA, DataType.ANY},
}


def _types_compatible(
    source_node: NodeConfig,
    target_node: NodeConfig,
    edge_data_type: str,
) -> bool:
    """Check if a connection between two nodes is type-compatible.

    Rules:
    - "any" data type is compatible with all node categories.
    - Otherwise the edge data_type must be a recognised media type.
    - Trigger nodes can only have outgoing edges (checked separately).
    """
    if edge_data_type == "any":
        return True
    # Both nodes must accept the declared data type.  For now the
    # compatibility check is symmetric: the edge declares the channel
    # type and both endpoints must support it.  A node implicitly
    # supports "any" if its category is flow, condition, or transform.
    universal_categories = {
        NodeCategory.FLOW,
        NodeCategory.TRIGGER,
        NodeCategory.DATA_TRANSFORMATION,
    }
    source_ok = (
        source_node.category in universal_categories or edge_data_type in COMPATIBLE_DATA_TYPES
    )
    target_ok = (
        target_node.category in universal_categories or edge_data_type in COMPATIBLE_DATA_TYPES
    )
    return source_ok and target_ok


# ---------------------------------------------------------------------------
# Validation result
# ---------------------------------------------------------------------------


@dataclass
class ValidationError:
    """A single validation error with code and message.

    ``instance_id`` names the node the error is about, when there is exactly one.
    The message already names it by alias for a human; the id is for the canvas,
    which uses it to point at the node instead of leaving the user to find it.
    Graph-wide errors (a cycle, a bad name) leave it unset.

    ``field`` names the setting it is about, dotted for a group child
    (``processor.duration``), and ``field_scope`` says whether that is a node
    ``parameter`` or a ``step`` setting (``compute.timeoutSeconds``), so the panel
    puts the error on the right box. ``params`` carries the values
    the message names (alias, field, bound), so the client can word it in the
    reader's language and keep ``message`` as the English fallback.
    """

    code: str
    message: str
    instance_id: str | None = None
    field: str | None = None
    field_scope: Literal["parameter", "step"] | None = None
    # ``dataclasses.field``: the attribute above shadows the bare name in this body.
    params: dict[str, str | int] = dataclasses.field(default_factory=dict)


@dataclass
class ValidationResult:
    """Aggregated validation outcome."""

    errors: list[ValidationError] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def add(
        self,
        code: str,
        message: str,
        instance_id: str | None = None,
        field: str | None = None,
        field_scope: Literal["parameter", "step"] | None = None,
        params: dict[str, str | int] | None = None,
    ) -> None:
        self.errors.append(
            ValidationError(
                code=code,
                message=message,
                instance_id=instance_id,
                field=field,
                field_scope=field_scope,
                params=dict(params or {}),
            )
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_pipeline_name(name: str) -> ValidationResult:
    """Validate a pipeline display name (PIPE_004). The rule lives in
    :mod:`.pipeline_name`; see :func:`.pipeline_name.pipeline_name_errors`."""
    result = ValidationResult()
    for message in pipeline_name_errors(name):
        result.add("PIPE_004", message)
    return result


def validate_graph(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    *,
    parallel_branches: bool = False,
) -> ValidationResult:
    """Validate the pipeline graph is a valid DAG with compatible connections.

    Checks performed (in order):
    1. Max 100 nodes / 200 edges enforcement
    2. Alias uniqueness (PIPE_017)
    3. Trigger nodes must not have incoming edges (PIPE_001)
    4. DAG cycle detection via Kahn's algorithm (PIPE_006)
    5. Connection type compatibility (PIPE_007)
    """
    result = ValidationResult()

    # --- Size constraints ---------------------------------------------------
    if len(nodes) > MAX_NODES:
        result.add(
            "PIPE_005",
            f"Pipeline exceeds maximum of {MAX_NODES} nodes (has {len(nodes)}).",
        )
    if len(edges) > MAX_EDGES:
        result.add(
            "PIPE_005",
            f"Pipeline exceeds maximum of {MAX_EDGES} edges (has {len(edges)}).",
        )

    if not nodes:
        return result

    node_map: dict[str, NodeConfig] = {n.instance_id: n for n in nodes}

    # --- Alias uniqueness (PIPE_017) ----------------------------------------
    # An alias is what `{{nodes.<alias>.output.*}}` resolves THROUGH, and two
    # places build alias-keyed symbol tables that assume it identifies one node:
    # `infra/sfn_generator.py`'s `_full_alias_map` (last writer wins) and the ARN
    # table `domain/incremental.py` hands to the ASL hash. With a duplicate, both
    # depend on node ORDER — so a pipeline could deploy and then read the WRONG
    # node's output, with no error raised anywhere.
    #
    # Nothing validated this. It surfaced as a Hypothesis property in
    # `tests/pipelines/properties/test_resource_diff_properties.py` asserting that
    # shuffling the node list cannot change the computed diff: the strategy
    # generated colliding aliases and the property failed on some seeds —
    # correctly, because with a duplicate alias the shuffled diff genuinely
    # differs. That strategy was fixed to honour uniqueness; this is the other half.
    #
    # Empty aliases are skipped rather than grouped: an alias-less node resolves
    # through nothing, so several of them are not ambiguous the way a shared name is.
    aliases_seen: dict[str, list[str]] = {}
    for node in nodes:
        alias = getattr(node, "alias", "") or ""
        if alias:
            aliases_seen.setdefault(alias, []).append(node.instance_id)
            # --- Alias format (PIPE_023) ---
            if not ALIAS_PATTERN.fullmatch(alias):
                result.add(
                    "PIPE_023",
                    f"Node alias '{alias}' ({node.instance_id}) must be 1-32 characters of "
                    "lower-case letters, digits and underscores. '{{nodes.<alias>.output.*}}' "
                    "references only match that shape, so any other alias could never be "
                    "referenced.",
                    instance_id=node.instance_id,
                    field="alias",
                    field_scope="step",
                    params={"alias": alias},
                )
    for alias, instance_ids in sorted(aliases_seen.items()):
        if len(instance_ids) > 1:
            result.add(
                "PIPE_017",
                f"Duplicate node alias '{alias}' on {len(instance_ids)} nodes "
                f"({', '.join(sorted(instance_ids))}). An alias must identify exactly "
                f"one node, because '{{{{nodes.{alias}.output.*}}}}' references resolve "
                f"through it and would otherwise pick whichever node the deploy kept.",
                params={"alias": alias, "count": len(instance_ids)},
            )

    # --- Trigger incoming-edge check (PIPE_001) -----------------------------
    trigger_ids: set[str] = {n.instance_id for n in nodes if n.category == NodeCategory.TRIGGER}
    for edge in edges:
        if edge.target in trigger_ids:
            target_alias = node_map[edge.target].alias
            result.add(
                "PIPE_001",
                f"Trigger node '{target_alias}' cannot have incoming edges.",
                instance_id=edge.target,
            )

    # --- DAG cycle detection via Kahn's algorithm (PIPE_006) ----------------
    in_degree: dict[str, int] = {n.instance_id: 0 for n in nodes}
    adjacency: dict[str, list[str]] = {n.instance_id: [] for n in nodes}

    for edge in edges:
        if edge.source in adjacency and edge.target in in_degree:
            adjacency[edge.source].append(edge.target)
            in_degree[edge.target] += 1

    queue: deque[str] = deque(nid for nid, deg in in_degree.items() if deg == 0)
    sorted_count = 0
    while queue:
        node_id = queue.popleft()
        sorted_count += 1
        for neighbor in adjacency[node_id]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if sorted_count != len(nodes):
        cycle_nodes = [node_map[nid].alias for nid, deg in in_degree.items() if deg > 0]
        result.add(
            "PIPE_006",
            f"Cyclic dependency detected involving nodes: {cycle_nodes}",
        )

    # --- Connection type compatibility (PIPE_007) ---------------------------
    for edge in edges:
        source_node = node_map.get(edge.source)
        target_node = node_map.get(edge.target)
        if (
            source_node
            and target_node
            and not _types_compatible(source_node, target_node, edge.data_type)
        ):
            result.add(
                "PIPE_007",
                f"Incompatible connection type '{edge.data_type}' between "
                f"'{source_node.alias}' and '{target_node.alias}'.",
                instance_id=target_node.instance_id,
            )

    # --- conditional-branch rules (PIPE_012, PIPE_013) ----------------------
    _validate_conditional_branch_nodes(nodes, edges, result)

    # --- human-review output / wait-mode match (PIPE_018) -------------------
    _validate_human_review_outputs(nodes, edges, result)
    # --- event params (PIPE_048) ----------------------------------------------
    _validate_event_params(nodes, result)

    # --- branching pipeline shapes the compiler would orphan (PIPE_032) -----
    _validate_branching_shape(nodes, edges, result, parallel=parallel_branches)

    # --- Fail Execution placement (PIPE_033) ---------------------------------
    _validate_stop_steps(nodes, edges, result, parallel=parallel_branches)

    # --- Delay until a date and time (PIPE_026) ------------------------------
    _validate_wait_until(nodes, result, edges=edges)

    # --- Trigger-form declarations (PIPE_034) ---------------------------------
    _validate_trigger_forms(nodes, result)

    # --- requeue-self loop bound (PIPE_041) -----------------------------------
    _validate_requeue_self(nodes, result)

    # --- Lane writer rows come from one upstream step (PIPE_052) ----------------
    _validate_lane_writer_items_source(nodes, edges, result)

    # --- Join policies (PIPE_027) ----------------------------------------------
    _validate_join_policies(nodes, edges, result, parallel=parallel_branches)

    # --- Transform expressions (PIPE_028) --------------------------------------
    for node in nodes:
        if node.node_type == TRANSFORM_NODE_TYPE:
            problem = expression_problem((node.configuration or {}).get("expression"))
            if problem:
                result.add("PIPE_028", f"'{node.alias}' {problem}", instance_id=node.instance_id)

    # --- {{nodes.*}} / {{prev.*}} references (PIPE_024) ---------------------
    _validate_references(nodes, edges, result)

    return result


# ---------------------------------------------------------------------------
# Config references (PIPE_024 / PIPE_025)
# ---------------------------------------------------------------------------
#: What both middlewares substitute (``node_variable_resolver``), widened to the
#: characters an alias could be MIS-written with, so a malformed alias is reported
#: instead of silently left as literal text.
_NODES_REFERENCE = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_\-]+)\.")
_PREV_REFERENCE = re.compile(r"\{\{\s*prev\.[^}]*\}\}")
_MAP_NODE_TYPE = "map-items"


def _config_strings(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _config_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _config_strings(item)


def reference_advisories(nodes: list[NodeConfig], edges: list[EdgeConfig]) -> ValidationResult:
    """References that may resolve, but only because of run order (PIPE_025).

    A reference to a node that is not an ancestor of the reader resolves only when
    that node happens to have finished earlier — an earlier wave, or the same branch
    of a conditional. Shipped templates rely on this (default-video's scrub track
    reads ``proxy_finalize``), so it is advice, not an error.
    """
    return _reference_checks(nodes, edges, advisory=True)


def _validate_references(
    nodes: list[NodeConfig], edges: list[EdgeConfig], result: ValidationResult
) -> None:
    result.errors.extend(_reference_checks(nodes, edges, advisory=False).errors)


def _reference_checks(
    nodes: list[NodeConfig], edges: list[EdgeConfig], *, advisory: bool
) -> ValidationResult:
    """Every ``{{nodes.<alias>.*}}`` / ``{{prev.*}}`` in a node's config, checked
    against the graph.

    Errors (PIPE_024) are references that can NEVER resolve, so the run would fail
    on them every time — both middlewares refuse an unresolved reference:

    * ``{{prev.*}}`` — retired; the middlewares refuse it.
    * an alias no node in the graph has.
    * a node reading its own output, or a descendant's (it has not run yet when the
      reader runs — the reader is upstream of it).
    * a Map processor's output from outside its Map: a processor writes per chunk
      under the map run, never ``nodes/<id>/output.json``.
    """
    result = ValidationResult()
    by_id = {n.instance_id: n for n in nodes}
    by_alias = {n.alias: n.instance_id for n in nodes if n.alias}
    succ: dict[str, set[str]] = {n.instance_id: set() for n in nodes}
    pred: dict[str, set[str]] = {n.instance_id: set() for n in nodes}
    for edge in edges:
        if edge.source in succ and edge.target in pred:
            succ[edge.source].add(edge.target)
            pred[edge.target].add(edge.source)

    def closure(start: str, graph: dict[str, set[str]]) -> set[str]:
        seen: set[str] = set()
        stack = list(graph.get(start, ()))
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(graph.get(current, ()))
        return seen

    # A Map processor runs inside its Map: it can read what the Map can read.
    processor_of: dict[str, str] = {}
    for node in nodes:
        if node.node_type == _MAP_NODE_TYPE:
            processor = (node.configuration or {}).get("processor") or {}
            target = processor.get("node_instance_id") if isinstance(processor, dict) else None
            if isinstance(target, str) and target in by_id:
                processor_of[target] = node.instance_id

    for node in nodes:
        reader = processor_of.get(node.instance_id, node.instance_id)
        ancestors = closure(reader, pred)
        descendants = closure(reader, succ)
        seen_here: set[tuple[str, str]] = set()
        for text in _config_strings(node.configuration or {}):
            if not advisory:
                for match in _PREV_REFERENCE.finditer(text):
                    key = ("prev", match.group(0))
                    if key in seen_here:
                        continue
                    seen_here.add(key)
                    result.add(
                        "PIPE_024",
                        f"Node '{node.alias}' uses {match.group(0)}: the 'prev' namespace is no "
                        "longer supported (it named whichever inbound edge the compiler ordered "
                        "first). Reference the upstream node by alias: "
                        "{{nodes.<alias>.output.<path>}}.",
                        instance_id=node.instance_id,
                        params={"alias": str(node.alias), "reference": match.group(0)},
                    )
            for match in _NODES_REFERENCE.finditer(text):
                alias = match.group(1)
                if (alias, "nodes") in seen_here:
                    continue
                seen_here.add((alias, "nodes"))
                target = by_alias.get(alias)
                problem = None
                if target is None:
                    problem = f"no node in this pipeline has alias '{alias}'"
                elif target == node.instance_id:
                    problem = "a node cannot read its own output"
                elif target in processor_of:
                    problem = (
                        f"'{alias}' is a Map processor: it writes per chunk under its Map, "
                        f"never a node output — reference the Map node "
                        f"('{by_id[processor_of[target]].alias}') instead"
                    )
                elif target in descendants:
                    problem = f"'{alias}' runs after '{node.alias}' (it is downstream of it)"
                if problem is not None:
                    if not advisory:
                        result.add(
                            "PIPE_024",
                            f"Node '{node.alias}' references {{{{nodes.{alias}.*}}}}, which can "
                            f"never resolve: {problem}.",
                            instance_id=node.instance_id,
                            params={"alias": str(node.alias), "target": alias},
                        )
                    continue
                if (
                    advisory
                    and target not in ancestors
                    and target != processor_of.get(node.instance_id)
                ):
                    result.add(
                        "PIPE_025",
                        f"Node '{node.alias}' reads {{{{nodes.{alias}.*}}}}, but '{alias}' is not "
                        f"upstream of it. It resolves only if '{alias}' has finished first (an "
                        "earlier wave or the same branch); connect it, or reference an upstream "
                        "node, to make the order explicit.",
                        instance_id=node.instance_id,
                        params={"alias": str(node.alias), "target": alias},
                    )
    return result


# ---------------------------------------------------------------------------
# Branching-pipeline shape validation (PIPE_032)
# ---------------------------------------------------------------------------

#: human-review output handles that make the ASL compiler build a decision router.
#: Mirrors ``infra.sfn_generator._APPROVAL_DECISION_HANDLES`` minus the handles that
#: keep the linear path (``default`` and 1.0.x's single ``decision`` output).
_APPROVAL_ROUTING_HANDLES = frozenset(
    {
        "approve",
        "approved",
        "reject",
        "rejected",
        "changes",
        "changes_requested",
        "request_changes",
        "timeout",
        "timed_out",
        "partially_approved",
    }
)

#: Mirrors ``infra.sfn_generator._MAP_ITEMS_NODE_TYPE``.
_MAP_ITEMS_NODE_TYPE = "map-items"


def _routing_handles(node: NodeConfig, outgoing_handles: set[str]) -> set[str]:
    """The wired handles a router routes on (empty when ``node`` is not a router).

    Mirrors the ASL compiler: a conditional-branch routes on every handle; a waiting
    human-review on its decision handles; an exclusive node
    (``domain.exclusive_outputs``) on its outcome handles.
    """
    if node.node_type == _CONDITIONAL_BRANCH_NODE_TYPE:
        return set(outgoing_handles)
    if node.execution_pattern == ExecutionPattern.HUMAN_APPROVAL:
        waits = bool((node.configuration or {}).get("waitForCompletion", True))
        return outgoing_handles & _APPROVAL_ROUTING_HANDLES if waits else set()
    return set(outgoing_handles & outcome_handles(node.node_type, outgoing_handles))


def _is_router(node: NodeConfig, outgoing_handles: set[str]) -> bool:
    """True for a node the compiler emits as an XOR Choice router."""
    return bool(_routing_handles(node, outgoing_handles))


def _validate_branching_shape(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
    *,
    parallel: bool = False,
) -> None:
    """Refuse parallel steps a branching pipeline cannot run (PIPE_032).

    A pipeline with an XOR router (a conditional-branch, or a waiting
    human-review wired by decision) compiles in sequential mode, one ``Next``
    per state. :func:`.sequential_plan.plan_sequential` orders parallel steps
    one after another where that keeps every step's meaning; the compiler uses
    the same plan, so this refuses exactly the fan-outs it would reject with
    ``ASL_005``: two or more successors that each reach a branch or join the
    rest of the pipeline. Trigger nodes are not compiled, so they are ignored
    here; nor are ``map-items`` processors, which sit unconnected on the canvas
    and compile inside their Map's ItemProcessor. ``parallel`` is the pipeline's
    ``parallelBranches`` setting, which lets the plan run a fan-out as
    ``Parallel`` stages.
    """
    processors = {
        str(((n.configuration or {}).get("processor") or {}).get("node_instance_id") or "")
        for n in nodes
        if n.node_type == _MAP_ITEMS_NODE_TYPE
    }
    body = {
        n.instance_id: n
        for n in nodes
        if n.category != NodeCategory.TRIGGER and n.instance_id not in processors
    }
    if not body:
        return

    outgoing_handles: dict[str, set[str]] = {}
    handle_targets: dict[tuple[str, str], set[str]] = {}
    for edge in edges:
        if edge.source in body and edge.target in body:
            handle = (edge.source_handle or "").lower()
            outgoing_handles.setdefault(edge.source, set()).add(handle)
            handle_targets.setdefault((edge.source, handle), set()).add(edge.target)
    routers = {
        nid for nid, node in body.items() if _is_router(node, outgoing_handles.get(nid, set()))
    }
    if not routers:
        return

    # A Choice rule has one Next, so a routing handle wired to several steps
    # cannot run them all (the compiler refuses it with ASL_003, or for a
    # human-review used to keep one silently).
    for nid in sorted(routers):
        node = body[nid]
        for handle in sorted(_routing_handles(node, outgoing_handles.get(nid, set()))):
            targets = handle_targets.get((nid, handle), set())
            if len(targets) > 1:
                names = ", ".join(sorted(body[t].alias for t in targets))
                result.add(
                    "PIPE_032",
                    f"'{node.alias}' routes its {handle or 'default'} outcome to "
                    f"{len(targets)} steps ({names}), but an outcome can lead to one step. "
                    "Connect one, and connect the others after it.",
                    instance_id=nid,
                )

    plan = plan_sequential(
        list(body), [(e.source, e.target) for e in edges], routers, parallel=parallel
    )
    for split in plan.unsupported:
        targets = ", ".join(body[t].alias for t in split.targets)
        if split.source == SEQUENTIAL_START:
            result.add(
                "PIPE_032",
                f"This pipeline branches and starts at several steps ({targets}) that each "
                "lead to a branch or join the rest of the pipeline. A branching pipeline can "
                "run independent starting steps first only when they end on their own. "
                "Connect these one after another.",
            )
            continue
        node = body[split.source]
        result.add(
            "PIPE_032",
            f"'{node.alias}' runs steps in parallel ({targets}) that each lead to a branch "
            "or join the rest of the pipeline, and this pipeline also branches. Connect "
            "them one after another, or move the branch into a sub-pipeline.",
            instance_id=node.instance_id,
        )


# ---------------------------------------------------------------------------
# Join policies (PIPE_027)
# ---------------------------------------------------------------------------

_JOIN_REASONS = {
    "unknown_policy": (
        "'{alias}' has an unknown join policy. Use all_success, all_done, one_success or "
        "none_failed_min_one_success."
    ),
    "no_inputs": "'{alias}' has a join policy but no inputs; connect at least one.",
    "join_kind": "'{alias}' (Map Items) cannot wait for at least one input to succeed.",
    "input_kind": (
        "'{alias}' runs even when an input fails, but {names} cannot continue after failing "
        "(a branch, a review, a container or a control step). Put a plain step in between."
    ),
    "input_has_failure_output": (
        "'{alias}' runs even when an input fails, but {names} already routes its failure to a "
        "failure output. Use one or the other."
    ),
    "input_feeds_others": (
        "'{alias}' runs even when an input fails, but that input also feeds {names}, which "
        "needs it to succeed. Give {names} a tolerant join policy too, or connect it "
        "differently."
    ),
    "failure_output": "'{alias}' runs on a failure output, where a join policy has no effect.",
}


#: PIPE_029 messages by ``domain.failure_routes.ContinueProblem.reason``.
_CONTINUE_REASONS = {
    "unknown_value": (
        "'{alias}' has an unknown 'if this step fails' setting; use fail, continue or end_branch."
    ),
    "end_branch_failure_output": (
        "'{alias}' ends its branch when it fails, but its failure output is also connected. "
        "Use continue with a failure output, or end_branch without one."
    ),
    "end_branch_kind": (
        "'{alias}' cannot end its branch when it fails (a branch, a review, a container or a "
        "control step). Only a plain step can."
    ),
    "end_branch_not_in_branch": (
        "'{alias}' ends its branch when it fails, but it does not run in a parallel branch. "
        "Turn on parallel branches and run it beside other steps, or use fail."
    ),
    "end_branch_feeds": (
        "'{alias}' ends its branch when it fails, but {names} reads that branch's output and "
        "would run without it. Connect {names} by an ordering-only edge."
    ),
    "no_failure_output": (
        "'{alias}' continues after failing, but nothing is connected to its failure output. "
        "Connect a step there, or use a join policy on the steps it feeds."
    ),
    "routed": (
        "'{alias}' routes on its outcome, and a failed run has none, so it cannot continue "
        "after failing."
    ),
    "strict_successor": (
        "'{alias}' continues after failing, but {names} would then run without its output. "
        "Set {names} to run when every input finished, or when at least one succeeded."
    ),
}


def _validate_join_policies(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
    *,
    parallel: bool = False,
) -> None:
    """Refuse a join policy or continue mode the compiler cannot honour.

    Join policies are ``domain.join_policies`` (PIPE_027); continue-after-failure is
    ``domain.failure_routes.continue_mode_problems`` (PIPE_029). Both read the same
    failure plan the compiler builds.
    """
    if not any(
        (n.configuration or {}).get(JOIN_POLICY_KEY) or (n.configuration or {}).get(ON_FAILURE_KEY)
        for n in nodes
    ):
        return
    processors = {
        str(((n.configuration or {}).get("processor") or {}).get("node_instance_id") or "")
        for n in nodes
        if n.node_type == _MAP_ITEMS_NODE_TYPE
    }
    body = {
        n.instance_id: n
        for n in nodes
        if n.category != NodeCategory.TRIGGER and n.instance_id not in processors
    }
    body_edges = [e for e in edges if e.source in body and e.target in body]
    outgoing_handles: dict[str, set[str]] = {}
    for edge in body_edges:
        outgoing_handles.setdefault(edge.source, set()).add((edge.source_handle or "").lower())
    routers = {
        nid for nid, node in body.items() if _is_router(node, outgoing_handles.get(nid, set()))
    }
    failure_plan = plan_failure_routes(
        list(body),
        [(e.source, e.source_handle or "", e.target) for e in body_edges],
        routers,
        unroutable={nid for nid, n in body.items() if not is_plain_lambda_task(n)},
        multi_state={nid for nid, n in body.items() if n.node_type == _MAP_ITEMS_NODE_TYPE},
    )
    handlers = failure_plan.handler_ids
    problems = continue_mode_problems(
        body,
        [(e.source, e.source_handle or "", e.target) for e in body_edges],
        failure_plan,
        routers,
    )
    ending = {
        nid: n
        for nid, n in body.items()
        if ends_branch_on_failure(n) and nid not in {p.source for p in problems}
    }
    if ending:
        # Where each end_branch step runs: the compiler's plan of the success graph.
        success = {nid: n for nid, n in body.items() if nid not in handlers}
        success_edges = [
            e
            for e in body_edges
            if not is_failure_edge(e.source_handle) and e.source in success and e.target in success
        ]
        success_routers = routers - handlers
        regions = (
            plan_sequential(
                list(success),
                [(e.source, e.target) for e in success_edges],
                success_routers,
                parallel=True,
            ).regions
            if parallel and success_routers
            else ()
        )
        problems += [
            p
            for p in end_branch_problems(
                success, [(e.source, e.target, e.is_primary) for e in success_edges], regions
            )
            if p.source in ending
        ]
    for problem in problems:
        names = ", ".join(f"'{body[n].alias}'" for n in problem.nodes if n in body)
        result.add(
            "PIPE_029",
            _CONTINUE_REASONS[problem.reason].format(alias=body[problem.source].alias, names=names),
            instance_id=problem.source,
        )
    for nid in sorted(handlers):
        if join_policy_of(body[nid]) is not JoinPolicy.ALL_SUCCESS:
            result.add(
                "PIPE_027",
                _JOIN_REASONS["failure_output"].format(alias=body[nid].alias),
                instance_id=nid,
            )
    plan = plan_joins(
        [n for nid, n in body.items() if nid not in handlers],
        [(e.source, e.source_handle or "", e.target) for e in body_edges],
        routers - handlers,
    )
    for problem in plan.unsupported:
        names = ", ".join(f"'{body[n].alias}'" for n in problem.nodes if n in body)
        result.add(
            "PIPE_027",
            _JOIN_REASONS[problem.reason].format(alias=body[problem.join].alias, names=names),
            instance_id=problem.join,
        )


# ---------------------------------------------------------------------------
# Trigger-form declarations (PIPE_034)
# ---------------------------------------------------------------------------


def _validate_trigger_forms(nodes: list[NodeConfig], result: ValidationResult) -> None:
    """Refuse a trigger whose ``trigger_form[]`` the Bin could not render or validate.

    The Bin builds its launch form from this declaration and the run-group API
    validates values against it; a field with no name, an unknown type, a select
    without options or a default outside its options would fail every launch of
    the pipeline, so it is refused when the pipeline is saved.
    """
    for node in nodes:
        if node.category != "trigger":
            continue
        declaration = (node.configuration or {}).get("trigger_form")
        if declaration in (None, []):
            continue
        for problem in validate_trigger_form_declaration(declaration):
            result.add(
                "PIPE_034",
                f"'{node.alias}': {problem}",
                instance_id=node.instance_id,
            )


# ---------------------------------------------------------------------------
# Delay until a date and time (PIPE_026)
# ---------------------------------------------------------------------------


def _validate_wait_until(
    nodes: list[NodeConfig],
    result: ValidationResult,
    now: datetime | None = None,
    edges: list[EdgeConfig] | None = None,
) -> None:
    """Refuse a ``delay`` in ``until`` mode whose time Step Functions cannot wait for.

    A fixed timestamp must be RFC 3339 and at most a year away. A reference
    (``delay`` 1.2.0, ``domain.wait_until.parse_until_reference``) must name a step that
    writes an output and runs before this one, or the trigger; its value is checked
    when the run reaches it.
    """
    by_alias = {n.alias: n for n in nodes}
    preds: dict[str, set[str]] = {}
    for edge in edges or []:
        if not is_failure_edge(edge.source_handle):
            preds.setdefault(edge.target, set()).add(edge.source)

    def upstream_of(nid: str) -> set[str]:
        seen: set[str] = set()
        stack = list(preds.get(nid, ()))
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(preds.get(cur, ()))
        return seen

    for node in nodes:
        if node.node_type != "delay":
            continue
        configuration = node.configuration or {}
        if configuration.get("mode") != WAIT_MODE_UNTIL:
            continue
        until = configuration.get("until")
        if not str(until or "").strip():
            result.add(
                "PIPE_026",
                f"'{node.alias}' waits until a date and time, but none is set.",
                instance_id=node.instance_id,
            )
            continue
        reference = parse_until_reference(until)
        if reference is None and "{{" in str(until):
            result.add(
                "PIPE_026",
                f"'{node.alias}' waits until a time from another step, but '{until}' is not "
                "one reference {{nodes.<step>.output.<path>}} (no ?? default, and no index "
                "counted from the end).",
                instance_id=node.instance_id,
            )
            continue
        if reference is not None:
            source = by_alias.get(reference.alias)
            if source is None:
                problem = f"waits until a time from '{reference.alias}', which is not a step here"
            elif source.category == NodeCategory.TRIGGER:
                problem = None
            elif is_native_control(source):
                problem = (
                    f"waits until a time from '{reference.alias}', which writes no output "
                    "(it is a control step)"
                )
            elif source.instance_id not in upstream_of(node.instance_id):
                problem = (
                    f"waits until a time from '{reference.alias}', which does not run before "
                    "it. Connect it upstream."
                )
            else:
                problem = None
            if problem:
                result.add("PIPE_026", f"'{node.alias}' {problem}.", instance_id=node.instance_id)
            continue
        problem = wait_until_problem(until, now)
        if problem:
            result.add("PIPE_026", f"'{node.alias}': {problem}.", instance_id=node.instance_id)


# ---------------------------------------------------------------------------
# Fail Execution placement (PIPE_033)
# ---------------------------------------------------------------------------
_STOP_NODE_TYPE = "fail-execution"


def _validate_stop_steps(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
    *,
    parallel: bool = False,
) -> None:
    """Refuse a Fail Execution step the run would always hit, or that strands others.

    ``fail-execution`` compiles to a Step Functions ``Fail`` state, which ends the
    run and has no ``Next``. So:

    * it may not lead anywhere;
    * it must be conditional: reached only through a routed outcome (a branch,
      an exclusive outcome, a review decision) or a failure output. Otherwise
      every run stops there;
    * it must be the last step the compiler schedules on its path. A branching
      pipeline runs parallel steps one after another
      (:func:`.sequential_plan.plan_sequential`), and a failure output runs its
      steps in order (:func:`.failure_routes.plan_failure_routes`); a step placed
      after the Fail state would never run and the deploy would fail.

    The plans are the compiler's, built from the same edges, so this refuses
    exactly what would compile to an unreachable state.
    """
    processors = {
        str(((n.configuration or {}).get("processor") or {}).get("node_instance_id") or "")
        for n in nodes
        if n.node_type == _MAP_ITEMS_NODE_TYPE
    }
    body = {
        n.instance_id: n
        for n in nodes
        if n.category != NodeCategory.TRIGGER and n.instance_id not in processors
    }
    stops = [nid for nid, n in body.items() if n.node_type == _STOP_NODE_TYPE]
    if not stops:
        return
    body_edges = [e for e in edges if e.source in body and e.target in body]

    outgoing_handles: dict[str, set[str]] = {}
    for edge in body_edges:
        outgoing_handles.setdefault(edge.source, set()).add((edge.source_handle or "").lower())
    routing = {
        nid: _routing_handles(node, outgoing_handles.get(nid, set())) for nid, node in body.items()
    }
    routers = {nid for nid, handles in routing.items() if handles}

    def refuse(nid: str, message: str) -> None:
        result.add("PIPE_033", message.format(alias=body[nid].alias), instance_id=nid)

    flagged: set[str] = set()
    for nid in stops:
        if any(e.source == nid for e in body_edges):
            refuse(nid, "'{alias}' ends the run, so it cannot lead to another step.")
            flagged.add(nid)

    # Conditional: unreachable from an entry step over unrouted, non-failure edges.
    plain: dict[str, set[str]] = {}
    for edge in body_edges:
        handle = (edge.source_handle or "").lower()
        if is_failure_edge(edge.source_handle) or handle in routing[edge.source]:
            continue
        plain.setdefault(edge.source, set()).add(edge.target)
    entered = {e.target for e in body_edges}
    stack = [nid for nid in body if nid not in entered]
    reached: set[str] = set()
    while stack:
        nid = stack.pop()
        if nid in reached:
            continue
        reached.add(nid)
        stack.extend(plain.get(nid, ()))
    for nid in stops:
        if nid in reached and nid not in flagged:
            refuse(
                nid,
                "Every run would stop at '{alias}'. Put it on a branch, an outcome or a "
                "failure output, so it runs only when that path is taken.",
            )
            flagged.add(nid)

    failure_plan = plan_failure_routes(
        list(body),
        [(e.source, e.source_handle or "", e.target) for e in body_edges],
        routers,
        unroutable={nid for nid, n in body.items() if not is_plain_lambda_task(n)},
        multi_state={nid for nid, n in body.items() if n.node_type == _MAP_ITEMS_NODE_TYPE},
    )
    for chain in failure_plan.chains.values():
        for nid in chain[:-1]:
            if nid in stops and nid not in flagged:
                later = ", ".join(body[n].alias for n in chain[chain.index(nid) + 1 :])
                refuse(
                    nid,
                    "'{alias}' ends the run, but the failure output would run "
                    f"{later} after it. Make '{{alias}}' the last step of the failure output.",
                )
                flagged.add(nid)

    if not routers:
        return
    handlers = failure_plan.handler_ids
    plan = plan_sequential(
        [nid for nid in body if nid not in handlers],
        [
            (e.source, e.target)
            for e in body_edges
            if not is_failure_edge(e.source_handle)
            and e.source not in handlers
            and e.target not in handlers
        ],
        routers - handlers,
        parallel=parallel,
    )
    for nid in stops:
        following = plan.next_of.get(nid)
        if following is not None and nid not in flagged and following in body:
            refuse(
                nid,
                "'{alias}' ends the run, but this branching pipeline runs its steps one "
                f"after another and would run '{body[following].alias}' after it, so "
                f"'{body[following].alias}' would never run. Connect '{{alias}}' after "
                "the last step on its path.",
            )


# ---------------------------------------------------------------------------
# human-review output validation (PIPE_018)
# ---------------------------------------------------------------------------
_HUMAN_REVIEW_NODE_TYPE = "human-review"
#: Outputs that only fire once a reviewer (or the timeout) has decided.
_HUMAN_REVIEW_DECISION_HANDLES = frozenset(
    {"approved", "rejected", "changes_requested", "timed_out"}
)
#: Output that fires as soon as the review exists, without waiting for a decision.
_HUMAN_REVIEW_CREATED_HANDLE = "review_created"


def _validate_human_review_outputs(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
) -> None:
    """Refuse a human-review output that cannot fire in the node's wait mode.

    With ``waitForCompletion`` on (the default) the run pauses for a decision and
    routes on it, so ``review_created`` would never fire. With it off the run
    continues as soon as the review is created, before anyone decides, so a decision
    output would fire on a decision nobody made. Both are refused rather than
    compiled into a pipeline that quietly does something else.

    1.0.x nodes carry the single ``decision`` output and are not affected.
    """
    outgoing: dict[str, set[str]] = {}
    for edge in edges:
        outgoing.setdefault(edge.source, set()).add((edge.source_handle or "").lower())

    for node in nodes:
        if node.node_type != _HUMAN_REVIEW_NODE_TYPE:
            continue
        handles = outgoing.get(node.instance_id, set())
        waits = bool((node.configuration or {}).get("waitForCompletion", True))
        if waits and _HUMAN_REVIEW_CREATED_HANDLE in handles:
            result.add(
                "PIPE_018",
                f"Human Review '{node.alias}' waits for a decision, so its Review created "
                "output never runs. Wire Approved, Rejected, Changes requested or Timed out "
                "instead, or turn Wait for Completion off.",
                instance_id=node.instance_id,
            )
        wired_decisions = sorted(handles & _HUMAN_REVIEW_DECISION_HANDLES)
        if not waits and wired_decisions:
            result.add(
                "PIPE_018",
                f"Human Review '{node.alias}' does not wait for a decision, so its "
                f"{', '.join(wired_decisions)} output(s) would run before anyone decides. "
                "Wire Review created instead, or turn Wait for Completion on.",
                instance_id=node.instance_id,
            )


# ---------------------------------------------------------------------------
# Event params (PIPE_048 — rev 3.3)
# ---------------------------------------------------------------------------


def _validate_event_params(nodes: list[NodeConfig], result: ValidationResult) -> None:
    """Refuse an ``event_params`` declaration the trigger worker could not honour.

    Copied once per run by the trigger worker, so only a trigger node
    may declare them, and the pipeline's declaration is the union over its triggers.
    """
    from .event_params import EventParamsError, merge_event_params, validate_event_params
    from .trigger_provisioner import is_trigger_node

    trigger_declarations: list[tuple[str, dict[str, str]]] = []
    for node in nodes:
        declared = getattr(node, "event_params", None)
        if not declared:
            continue
        if not is_trigger_node(node):
            result.add(
                "PIPE_048",
                f"Node '{node.alias}' declares event params, but only a trigger node "
                "can: they are copied once per run, from the event that started it.",
                instance_id=node.instance_id,
            )
            continue
        try:
            trigger_declarations.append((node.alias, validate_event_params(declared)))
        except EventParamsError as exc:
            result.add("PIPE_048", f"Trigger '{node.alias}': {exc}", instance_id=node.instance_id)
    try:
        merge_event_params(trigger_declarations)
    except EventParamsError as exc:
        result.add("PIPE_048", str(exc))


# ---------------------------------------------------------------------------
# conditional-branch node validation (PIPE_012, PIPE_013)
# ---------------------------------------------------------------------------

#: Node type identifier for the conditional-branch node.
_CONDITIONAL_BRANCH_NODE_TYPE = "conditional-branch"

#: Operators that do NOT require a comparison value.
_CB_VALUE_OPTIONAL_OPERATORS: frozenset[str] = frozenset({"exists", "notExists"})

#: Numeric comparison operators — value must be numeric (or value_type=="number"
#: with a numeric-coercible string).
_CB_NUMERIC_OPERATORS: frozenset[str] = frozenset({"gt", "gte", "lt", "lte"})


def _validate_conditional_branch_nodes(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
) -> None:
    """Validate all ``conditional-branch`` nodes in the graph.

    Rules applied per node:
    - PIPE_012: The mandatory ``default`` output handle must have at least one
      outgoing edge (``source_handle == "default"``).
    - PIPE_012: Every defined branch (handle ``branch_{rule.id}``) must also
      have at least one outgoing edge (orphaned branches).
    - PIPE_013: Duplicate branch ``label`` values within the same node.
    - PIPE_013: Duplicate branch ``id`` values within the same node.
    - Operator/value compatibility:
        * value is REQUIRED unless operator ∈ {exists, notExists}.
        * Numeric operators {gt, gte, lt, lte} require a numeric value or
          a numeric-coercible value with value_type == "number".
        * ``regex`` operator's value must compile as a Python regex.
        * ``in`` operator requires a list value.
    """
    import re as _re

    # Build a fast lookup: source node id → set of source_handle values
    outgoing_handles: dict[str, set[str]] = {}
    for edge in edges:
        outgoing_handles.setdefault(edge.source, set()).add(edge.source_handle)

    for node in nodes:
        if node.node_type != _CONDITIONAL_BRANCH_NODE_TYPE:
            continue

        cfg_raw = node.configuration
        branches = cfg_raw.get("branches", []) if cfg_raw else []
        if not branches:
            # No configuration, or an empty branches list, means there is
            # nothing to route on — treat it the same as missing → PIPE_012.
            result.add(
                "PIPE_012",
                f"conditional-branch node '{node.alias}' has no branches configured.",
                instance_id=node.instance_id,
            )
            continue

        node_handles = outgoing_handles.get(node.instance_id, set())

        # PIPE_012: default handle must be connected
        if "default" not in node_handles:
            result.add(
                "PIPE_012",
                f"conditional-branch node '{node.alias}' is missing a connected "
                f"outgoing edge on the mandatory 'default' output handle.",
                instance_id=node.instance_id,
            )

        # Collect ids/labels for duplicate checks
        seen_ids: dict[str, int] = {}
        seen_labels: dict[str, int] = {}

        for branch in branches:
            branch_id: str = (
                branch.get("id", "") if isinstance(branch, dict) else getattr(branch, "id", "")
            )
            label: str = (
                branch.get("label", "")
                if isinstance(branch, dict)
                else getattr(branch, "label", "")
            )
            operator: str = (
                branch.get("operator", "")
                if isinstance(branch, dict)
                else getattr(branch, "operator", "")
            )
            value = (
                branch.get("value") if isinstance(branch, dict) else getattr(branch, "value", None)
            )
            value_type: str | None = (
                branch.get("value_type")
                if isinstance(branch, dict)
                else getattr(branch, "value_type", None)
            )

            # PIPE_013: duplicate IDs
            if branch_id in seen_ids:
                result.add(
                    "PIPE_013",
                    f"conditional-branch node '{node.alias}' has duplicate branch id "
                    f"'{branch_id}'.",
                    instance_id=node.instance_id,
                )
            seen_ids[branch_id] = seen_ids.get(branch_id, 0) + 1

            # PIPE_013: duplicate labels
            if label in seen_labels:
                result.add(
                    "PIPE_013",
                    f"conditional-branch node '{node.alias}' has duplicate branch label '{label}'.",
                    instance_id=node.instance_id,
                )
            seen_labels[label] = seen_labels.get(label, 0) + 1

            # PIPE_012: orphaned branch — handle must be connected
            handle_name = f"branch_{branch_id}"
            if handle_name not in node_handles:
                result.add(
                    "PIPE_012",
                    f"conditional-branch node '{node.alias}' branch '{branch_id}' "
                    f"(handle '{handle_name}') has no connected outgoing edge.",
                    instance_id=node.instance_id,
                )

            # --- Operator / value compatibility --------------------------------

            # value is required unless operator is exists/notExists
            if operator not in _CB_VALUE_OPTIONAL_OPERATORS and value is None:
                result.add(
                    "PIPE_012",
                    f"conditional-branch node '{node.alias}' branch '{branch_id}': "
                    f"operator '{operator}' requires a value but none was provided.",
                    instance_id=node.instance_id,
                )
                continue

            if operator in _CB_NUMERIC_OPERATORS and value is not None:
                # Numeric check: value must be int/float, OR a numeric-coercible
                # string when value_type == "number".
                is_numeric = isinstance(value, int | float) and not isinstance(value, bool)
                if not is_numeric and value_type == "number":
                    try:
                        float(value)
                        is_numeric = True
                    except (TypeError, ValueError):
                        pass
                if not is_numeric:
                    result.add(
                        "PIPE_012",
                        f"conditional-branch node '{node.alias}' branch '{branch_id}': "
                        f"operator '{operator}' requires a numeric value, "
                        f"got {type(value).__name__!r} ({value!r}).",
                        instance_id=node.instance_id,
                    )

            elif operator == "regex" and value is not None:
                # Mirror the runtime evaluator, which calls ``re.compile`` on the
                # raw ``rule_value`` (not ``str(value)``).  Compiling the coerced
                # string here would let non-string patterns pass validation yet
                # fail at execution time.  A non-string value raises ``TypeError``
                # from ``re.compile``, so catch it alongside ``re.error``.
                try:
                    _re.compile(value)
                except (_re.error, TypeError) as exc:
                    result.add(
                        "PIPE_012",
                        f"conditional-branch node '{node.alias}' branch '{branch_id}': "
                        f"operator 'regex' value does not compile as a Python regex: {exc}.",
                        instance_id=node.instance_id,
                    )

            elif operator == "in" and value is not None:
                if not isinstance(value, list):
                    result.add(
                        "PIPE_012",
                        f"conditional-branch node '{node.alias}' branch '{branch_id}': "
                        f"operator 'in' requires a list value, "
                        f"got {type(value).__name__!r}.",
                        instance_id=node.instance_id,
                    )


def validate_node_types_known(
    nodes: list[NodeConfig],
    known_node_types: set[str],
) -> ValidationResult:
    """Validate that every node's ``node_type`` exists in the Nodes catalog.

    ``known_node_types`` is the set of node IDs resolved from the live
    catalog by the caller (via ``infra.catalog_client``). Unknown types
    produce PIPE_014 errors so save/validate fails closed on nodes that
    the catalog does not know about.
    """
    result = ValidationResult()
    for node in nodes:
        if node.node_type not in known_node_types:
            result.add(
                "PIPE_014",
                f"Node type '{node.node_type}' (node '{node.alias}') is not "
                f"registered in the Nodes catalog.",
                instance_id=node.instance_id,
            )
    return result


def validate_no_new_deprecated_placements(
    nodes: list[NodeConfig],
    node_definitions: dict[str, object],
    existing_instance_ids: set[str],
) -> ValidationResult:
    """Reject NEW placements of deprecated node types.

    Deprecation is forward-looking only: a node instance whose
    ``instance_id`` already exists in the stored pipeline keeps working —
    only instances absent from ``existing_instance_ids`` (new placements)
    are blocked with PIPE_015. The error names the replacement version
    where the catalog declares one (``latest_version`` newer than the
    placed version) and carries the admin's ``deprecation_message``.

    ``node_definitions`` values are catalog records (dict-like, snake_case
    keys) resolved through ``infra.catalog_client``.
    """
    result = ValidationResult()
    for node in nodes:
        if node.instance_id in existing_instance_ids:
            continue  # existing instance — deprecation never breaks it
        definition = node_definitions.get(node.node_type)
        if definition is None:
            continue  # unknown type — PIPE_014 owns that error
        get = getattr(definition, "get", None)
        if get is None:
            continue
        if not get("deprecated", False):
            continue
        if get("replaced_by"):
            continue  # a retired version — PIPE_036 owns that error
        message = (
            f"Node type '{node.node_type}' (node '{node.alias}') is deprecated "
            f"and cannot be newly placed."
        )
        deprecation_message = get("deprecation_message") or ""
        if deprecation_message:
            message = f"{message} {deprecation_message}"
        latest_version = get("latest_version") or ""
        if latest_version and node.version and latest_version != node.version:
            message = f"{message} Replacement: version {latest_version}."
        result.add("PIPE_015", message)
    return result


# ---------------------------------------------------------------------------
# requeue-self (PIPE_041, spec pipeline-state-live-entities)
# ---------------------------------------------------------------------------

REQUEUE_SELF_NODE_TYPE = "requeue-self"
SCHEDULE_TRIGGER_NODE_TYPE = "schedule-trigger"
#: The only origin a requeue-self node may re-queue from.
REQUEUE_REQUIRED_ORIGIN = "schedule"
_ORIGIN_KIND_REFERENCE = re.compile(
    r"^\{\{\s*nodes\.([a-z0-9_]{1,32})\.output\.origin\.kind\s*\}\}$"
)


#: The node type that writes a timeline lane from rows an upstream step built.
LANE_WRITER_NODE_TYPE = "update-asset-metadata"


def _validate_lane_writer_items_source(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    result: ValidationResult,
) -> None:
    """PIPE_052: a lane writer's rows come from exactly one upstream step.

    ``update-asset-metadata`` in the segments grain reads its rows at ``itemsSourcePath``
    in ``inputs.data``, and ``inputs.data`` is the output of the node's PRIMARY source
    (``sfn_generator._build_input_sources_map``: primary edges first, then the
    topological order of the source; ``node_middleware.decorator`` keeps the first). With
    one upstream step that is the step. With two, the rows came from whichever sorted
    first, and the other step's rows (a richer ``payload``) were dropped without an error,
    so a lane was written label-only while the step built to feed it ran and was ignored.

    A writer with more than one upstream step must mark exactly one of them primary. The
    others are ordering-only edges. Several edges from one step are one source.
    """
    names = {n.instance_id: n.alias or n.instance_id for n in nodes}
    for node in nodes:
        if node.node_type != LANE_WRITER_NODE_TYPE:
            continue
        if not (node.configuration or {}).get("itemsSourcePath"):
            continue
        sources: dict[str, bool] = {}
        for edge in edges:
            if edge.target == node.instance_id and edge.source in names:
                sources[edge.source] = sources.get(edge.source, False) or bool(edge.is_primary)
        if len(sources) < 2:
            continue
        primary = sorted(source for source, is_primary in sources.items() if is_primary)
        if len(primary) == 1:
            continue
        listed = ", ".join(f"'{names[s]}'" for s in sorted(sources))
        result.add(
            "PIPE_052",
            f"Lane writer '{node.alias or node.instance_id}' reads its rows at "
            f"'{(node.configuration or {})['itemsSourcePath']}' from one upstream step, "
            f"but is fed by {len(sources)} ({listed}) and "
            + ("none is marked primary" if not primary else f"{len(primary)} are marked primary")
            + ". Mark the step that builds the rows as the primary source and make the "
            "others ordering-only, or remove the edge the writer does not read.",
            instance_id=node.instance_id,
            field="itemsSourcePath",
            field_scope="step",
            params={"sources": sorted(sources), "primary": primary},
        )


def _validate_requeue_self(nodes: list[NodeConfig], result: ValidationResult) -> None:
    """PIPE_041: a ``requeue-self`` node's self-recursion must stay bounded at one.

    The node re-starts its own pipeline with ``spawned`` starts, and refuses unless
    the run's origin (``runOrigin``) equals ``requireOrigin``. Three shapes defeat
    that guard and are refused: no ``schedule-trigger`` (the node could never pass
    its own guard), a ``requireOrigin`` other than ``schedule`` (event-driven runs
    could re-queue themselves), and a ``runOrigin`` that is not a reference to a
    trigger node's ``output.origin.kind`` (a literal would always pass). The node
    is not a composition edge, so ``validate_composition_cycles`` (PIPE_016) does
    not see it.
    """
    requeue = [n for n in nodes if n.node_type == REQUEUE_SELF_NODE_TYPE]
    if not requeue:
        return
    has_schedule = any(n.node_type == SCHEDULE_TRIGGER_NODE_TYPE for n in nodes)
    trigger_aliases = {
        n.alias for n in nodes if n.category == NodeCategory.TRIGGER and getattr(n, "alias", "")
    }
    for node in requeue:
        config = node.configuration or {}
        name = node.alias or node.instance_id
        if not has_schedule:
            result.add(
                "PIPE_041",
                f"'{name}' re-queues this pipeline, which has no schedule-trigger: it "
                "only runs for scheduled starts, so add a schedule-trigger (the hourly "
                "sweep that finds the work to re-queue).",
                instance_id=node.instance_id,
            )
        require = config.get("requireOrigin", REQUEUE_REQUIRED_ORIGIN)
        if require != REQUEUE_REQUIRED_ORIGIN:
            result.add(
                "PIPE_041",
                f"'{name}' requireOrigin must be '{REQUEUE_REQUIRED_ORIGIN}' (got "
                f"{require!r}): any other origin would let event-driven runs re-queue "
                "themselves.",
                instance_id=node.instance_id,
            )
        run_origin = config.get("runOrigin")
        match = _ORIGIN_KIND_REFERENCE.match(run_origin) if isinstance(run_origin, str) else None
        if match is None or match.group(1) not in trigger_aliases:
            result.add(
                "PIPE_041",
                f"'{name}' runOrigin must be a reference to a trigger node's origin, "
                "{{nodes.<trigger alias>.output.origin.kind}}, never a literal: a literal "
                "would pass the node's origin guard on every run.",
                instance_id=node.instance_id,
            )


# ---------------------------------------------------------------------------
# Pipeline state (PIPE_038, PIPE_040, PIPE_049-051; pipeline-state-live-entities)
# ---------------------------------------------------------------------------

#: The node configuration key that maps a node's pipeline-state slots to documents.
STATE_DOCUMENTS_KEY = "state_documents"
_STATE_DOCUMENT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def node_state_declaration(definition: object | None) -> dict:
    """The manifest ``state`` block of a catalog definition (``{}`` = keeps no state)."""
    get = getattr(definition, "get", None)
    if get is None:
        return {}
    state = get("state")
    return state if isinstance(state, dict) else {}


def required_pipeline_slots(declaration: dict) -> list[dict]:
    """The ``state.pipeline`` slots a node cannot run without (not ``optional``)."""
    return [
        slot
        for slot in declaration.get("pipeline") or []
        if isinstance(slot, dict) and slot.get("slot") and not slot.get("optional")
    ]


def state_document_names(node: NodeConfig, declaration: dict) -> dict[str, str]:
    """``slot -> document name`` for one node: its ``state_documents``, else the slot."""
    mapping = (node.configuration or {}).get(STATE_DOCUMENTS_KEY) or {}
    mapping = mapping if isinstance(mapping, dict) else {}
    return {
        str(slot["slot"]): str(mapping.get(slot["slot"]) or slot["slot"])
        for slot in declaration.get("pipeline") or []
        if isinstance(slot, dict) and slot.get("slot")
    }


def validate_state_settings(
    raw_state: object,
    *,
    data_expiration_days: int,
    deployed_epoch: int = 0,
    deployed_partitions: int = 0,
) -> tuple[ValidationResult, PipelineStateSettings | None]:
    """PIPE_049 for ``settings.state``; returns the parsed settings when valid.

    ``deployed_epoch`` / ``deployed_partitions`` (from the resource manifest, 0 when
    the deployed version had no state) refuse lowering the epoch and changing the
    shard count without an epoch raise.
    """
    from .state_settings import parse_state_settings, upgrade_problems  # noqa: PLC0415

    result = ValidationResult()
    parsed, problems = parse_state_settings(raw_state, data_expiration_days=data_expiration_days)
    problems += upgrade_problems(
        parsed, deployed_epoch=deployed_epoch, deployed_partitions=deployed_partitions
    )
    for problem in problems:
        result.add("PIPE_049", problem)
    return result, (parsed if result.is_valid else None)


def validate_state_declarations(
    nodes: list[NodeConfig],
    state: PipelineStateSettings | None,
    node_definitions: dict[str, object],
) -> ValidationResult:
    """PIPE_050 (undeclared scope) and PIPE_038 (bad slot mapping).

    ``optional`` pipeline slots raise no PIPE_050: without the pipeline scope the
    compiler leaves them out and the node runs without them.
    """
    result = ValidationResult()
    for node in nodes:
        declaration = node_state_declaration(node_definitions.get(node.node_type))
        mapping = (node.configuration or {}).get(STATE_DOCUMENTS_KEY)
        if not declaration:
            if mapping:
                result.add(
                    "PIPE_038",
                    f"'{node.alias}' maps state documents but its node declares no state slots.",
                    instance_id=node.instance_id,
                )
            continue
        # A scope the node cannot run without; an ``optional`` pipeline slot is used
        # only when the pipeline keeps that scope, so it never demands it.
        declared_scopes = [
            scope
            for scope in ("pipeline", "step", "execution", "trigger")
            if (
                required_pipeline_slots(declaration)
                if scope == "pipeline"
                else declaration.get(scope)
            )
        ]
        if state is None:
            if declared_scopes:
                result.add(
                    "PIPE_050",
                    f"'{node.alias}' keeps pipeline state ({', '.join(declared_scopes)}) but "
                    "the pipeline has no settings.state. Enable state in the pipeline settings.",
                    instance_id=node.instance_id,
                )
        else:
            missing = [
                scope
                for scope in declared_scopes
                if scope != "trigger" and scope not in state.scopes
            ]
            if missing:
                result.add(
                    "PIPE_050",
                    f"'{node.alias}' uses the {', '.join(missing)} state scope(s), which "
                    "settings.state.scopes does not enable.",
                    instance_id=node.instance_id,
                )
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            result.add(
                "PIPE_038",
                f"'{node.alias}' state_documents must map slot names to document names.",
                instance_id=node.instance_id,
            )
            continue
        slots = {
            str(slot.get("slot"))
            for slot in declaration.get("pipeline") or []
            if isinstance(slot, dict)
        }
        for slot, name in mapping.items():
            if slot not in slots:
                result.add(
                    "PIPE_038",
                    f"'{node.alias}' state_documents names slot '{slot}', which its node does "
                    f"not declare (it declares {sorted(slots) or 'none'}).",
                    instance_id=node.instance_id,
                )
            elif not isinstance(name, str) or not _STATE_DOCUMENT_NAME.fullmatch(name):
                result.add(
                    "PIPE_038",
                    f"'{node.alias}' maps slot '{slot}' to {name!r}, which is not a document "
                    "name (1-64 of a-z, 0-9, '_' and '-', starting with a letter or digit).",
                    instance_id=node.instance_id,
                )
    return result


def state_advisories(
    nodes: list[NodeConfig],
    node_definitions: dict[str, object],
) -> ValidationResult:
    """PIPE_051 (shared writable document) and PIPE_040 (reuse switched off)."""
    result = ValidationResult()
    writers: dict[str, list[str]] = {}
    for node in nodes:
        definition = node_definitions.get(node.node_type)
        declaration = node_state_declaration(definition)
        if not declaration:
            continue
        names = state_document_names(node, declaration)
        for slot in declaration.get("pipeline") or []:
            if isinstance(slot, dict) and slot.get("access") == "read_write":
                writers.setdefault(names.get(str(slot.get("slot")), ""), []).append(node.alias)
        get = getattr(definition, "get", None)
        reuse = get("reuse") if get else None
        allow_reuse = bool(get and get("allow_reuse")) or bool(
            isinstance(reuse, dict) and reuse.get("allow_reuse")
        )
        if allow_reuse:
            result.add(
                "PIPE_040",
                f"'{node.alias}' keeps pipeline state, so step reuse is switched off for it: "
                "a reused step would skip its state writes.",
                instance_id=node.instance_id,
            )
    for name, aliases in sorted(writers.items()):
        if name and len(aliases) > 1:
            result.add(
                "PIPE_051",
                f"Steps {', '.join(sorted(aliases))} all write the pipeline document '{name}'. "
                "Their writes conflict, so each must use update (read, change, conditional "
                "write) rather than a blind put.",
            )
    return result


def retired_pin_message(
    node_type: str,
    version: str,
    replaced_by: str,
    deprecation_message: str = "",
    alias: str = "",
) -> str:
    """The PIPE_036 text, shared by save/validate and the deploy worker."""
    who = f" (node '{alias}')" if alias else ""
    message = (
        f"Node type '{node_type}'{who} is pinned to version {version}, which is retired. "
        f"Change it to {replaced_by} or later."
    )
    if deprecation_message:
        message = f"{message} {deprecation_message}"
    return message


def validate_no_retired_pins(
    nodes: list[NodeConfig],
    node_definitions: dict[str, object],
) -> ValidationResult:
    """Refuse every node pinned to a retired version (PIPE_036), naming its replacement.

    Unlike PIPE_015 this covers existing instances: a retired version calls an API the
    platform no longer serves, so a pipeline pinned to it would fail at run time. A
    version range that admits the replacement never reaches here, because range
    resolution already moved the pin; this catches exact pins. One error per node type.
    """
    result = ValidationResult()
    seen: set[str] = set()
    for node in nodes:
        if node.node_type in seen:
            continue
        definition = node_definitions.get(node.node_type)
        get = getattr(definition, "get", None)
        if get is None:
            continue
        replaced_by = get("replaced_by") or ""
        if not (get("deprecated", False) and replaced_by):
            continue
        version = node.version or get("version") or ""
        if version and version == replaced_by:
            continue
        seen.add(node.node_type)
        result.add(
            "PIPE_036",
            retired_pin_message(
                node.node_type,
                version,
                replaced_by,
                get("deprecation_message") or "",
                node.alias,
            ),
            instance_id=node.instance_id,
        )
    return result


def validate_pipeline_configuration(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    name: str,
    *,
    node_definitions: dict[str, object] | None = None,
    known_node_types: set[str] | None = None,
    existing_instance_ids: set[str] | None = None,
    existing_edges: set[tuple[str, str, str]] | None = None,
    state_settings: object = None,
    data_expiration_days: int = 90,
    deployed_state: tuple[int, int] = (0, 0),
    parallel_branches: bool = False,
) -> ValidationResult:
    """Run all pipeline validations: name + graph (+ catalog checks).

    Convenience wrapper combining name and graph validation. When the
    caller supplies catalog data (resolved through ``infra.catalog_client``),
    additional validation passes run:

    * ``known_node_types`` → PIPE_014 for node types absent from the catalog.
    * ``node_definitions`` → handle-level connection validation
      (PIPE_007 / PIPE_009 / PIPE_010 / PIPE_011) via
      :func:`validate_connections`, plus PIPE_015 for **new** placements of
      deprecated node types (existing instances — those whose
      ``instance_id`` is in ``existing_instance_ids`` — keep validating),
      plus PIPE_031 for **new or edited** output routes the compiler cannot
      honour yet (edges in ``existing_edges`` — ``(source, source_handle,
      target)`` keys of the stored pipeline — keep validating).
    * ``state_settings`` → PIPE_049 for the raw ``settings.state`` block (against
      the deployed ``(epoch, partitions)`` in ``deployed_state``), and with
      ``node_definitions`` PIPE_050 / PIPE_038 for the nodes' state declarations.
      Every caller passes the pipeline's own block (``None`` when it has none),
      so a node that declares state in a pipeline without it is refused.

    ``parallel_branches`` is the pipeline's ``settings.parallelBranches``: PIPE_032
    and PIPE_033 then plan fan-outs exactly as the compiler does.
    """
    result = validate_pipeline_name(name)
    graph_result = validate_graph(nodes, edges, parallel_branches=parallel_branches)
    result.errors.extend(graph_result.errors)
    if known_node_types is not None:
        catalog_result = validate_node_types_known(nodes, known_node_types)
        result.errors.extend(catalog_result.errors)
    if node_definitions is not None:
        conn_result = validate_connections(nodes, edges, node_definitions)
        result.errors.extend(conn_result.errors)
        deprecated_result = validate_no_new_deprecated_placements(
            nodes, node_definitions, existing_instance_ids or set()
        )
        result.errors.extend(deprecated_result.errors)
        result.errors.extend(validate_no_retired_pins(nodes, node_definitions).errors)
        routes_result = validate_output_routes(
            nodes, edges, node_definitions, existing_edges or set()
        )
        result.errors.extend(routes_result.errors)
    # Pipeline state (PIPE_049, PIPE_050, PIPE_038). ``state_settings`` is the raw block;
    # ``deployed_state`` is ``(epoch, partitions)`` of the deployed version.
    state_result, state = validate_state_settings(
        state_settings,
        data_expiration_days=data_expiration_days,
        deployed_epoch=deployed_state[0],
        deployed_partitions=deployed_state[1],
    )
    result.errors.extend(state_result.errors)
    if node_definitions is not None and state_result.is_valid:
        result.errors.extend(validate_state_declarations(nodes, state, node_definitions).errors)
    return result


# ---------------------------------------------------------------------------
# Output routes the ASL compiler cannot honour yet (PIPE_031)
# ---------------------------------------------------------------------------


def edge_route_key(edge: EdgeConfig) -> tuple[str, str, str]:
    """The identity PIPE_031 grandfathers an edge by: ``(source, source_handle, target)``."""
    return (edge.source, edge.source_handle or "", edge.target)


def validate_output_routes(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    node_definitions: dict[str, object],
    existing_edges: set[tuple[str, str, str]],
) -> ValidationResult:
    """Refuse failure outputs the ASL compiler cannot route (PIPE_031).

    A wired ``failure`` output runs its steps when the node fails, then fails the
    run with the node's own error (``domain.failure_routes``). The compiler
    refuses (``ASL_006``) a failure path it cannot express; this reports the same
    plan at save, naming the reason. Edges already on the stored pipeline
    (``existing_edges``) are not refused here, so a saved pipeline keeps saving;
    the deploy still refuses it, and fleet re-validation (which passes none)
    reports it.
    """
    result = ValidationResult()
    processors = {
        str(((n.configuration or {}).get("processor") or {}).get("node_instance_id") or "")
        for n in nodes
        if n.node_type == _MAP_ITEMS_NODE_TYPE
    }
    body = {
        n.instance_id: n
        for n in nodes
        if n.category != NodeCategory.TRIGGER and n.instance_id not in processors
    }
    failure_edges = [e for e in edges if is_failure_edge(e.source_handle) and e.source in body]
    if not failure_edges:
        return result

    def pattern(node: NodeConfig) -> str:
        definition = node_definitions.get(node.node_type)
        raw = definition.get("execution_pattern") if isinstance(definition, dict) else None
        raw = raw or getattr(definition, "execution_pattern", None) or node.execution_pattern
        return str(getattr(raw, "value", raw) or "")

    outgoing_handles: dict[str, set[str]] = {}
    for edge in edges:
        if edge.source in body and edge.target in body:
            outgoing_handles.setdefault(edge.source, set()).add((edge.source_handle or "").lower())
    routers = {
        nid for nid, node in body.items() if _is_router(node, outgoing_handles.get(nid, set()))
    }
    as_compiled = {
        nid: SimpleNamespace(
            node_type=node.node_type,
            category=node.category,
            execution_pattern=pattern(node),
            configuration=node.configuration,
        )
        for nid, node in body.items()
    }
    plan = plan_failure_routes(
        list(body),
        [(e.source, e.source_handle or "", e.target) for e in edges],
        routers,
        unroutable={nid for nid, n in as_compiled.items() if not is_plain_lambda_task(n)},
        multi_state={nid for nid, n in body.items() if n.node_type == _MAP_ITEMS_NODE_TYPE},
    )
    new_sources = {e.source for e in failure_edges if edge_route_key(e) not in existing_edges}
    for problem in plan.unsupported:
        if problem.source not in new_sources:
            continue
        source = body[problem.source]
        names = ", ".join(body[n].alias for n in problem.nodes)
        reason = _FAILURE_ROUTE_REASONS[problem.reason].format(alias=source.alias, names=names)
        result.add("PIPE_031", reason, instance_id=source.instance_id)
    return result


#: PIPE_031 messages by ``domain.failure_routes.UnsupportedFailureRoute.reason``.
_FAILURE_ROUTE_REASONS = {
    "source_kind": (
        "'{alias}' runs as a container, waits for a callback or a review, or maps items, "
        "and its Failure output cannot be connected yet. Remove the connection; to react "
        "to a failed run, start a pipeline from a Pipeline Event Trigger on failure."
    ),
    "router": (
        "The steps after '{alias}''s Failure output include a branch ({names}). A failure "
        "path cannot branch yet; move the branch into a sub-pipeline."
    ),
    "handler_kind": (
        "The steps after '{alias}''s Failure output include Map Items ({names}), which "
        "cannot run on a failure path."
    ),
    "joins_success": (
        "{names} after '{alias}''s Failure output also take input from steps that run on "
        "success. A failure path must only lead to steps that run on failure."
    ),
    "shared": (
        "{names} follow the Failure outputs of more than one step, including '{alias}'. "
        "Give each Failure output its own steps."
    ),
    "fails_itself": (
        "{names} on '{alias}''s failure path have their own Failure output connected. A "
        "failure path cannot have failure outputs of its own yet."
    ),
}


# ---------------------------------------------------------------------------
# Sub-pipeline composition validation (PIPE_016)
# ---------------------------------------------------------------------------

#: Node type identifier for the invoke-pipeline (sub-pipeline) node.
INVOKE_PIPELINE_NODE_TYPE = "invoke-pipeline"


def extract_sub_pipeline_targets(nodes: list[NodeConfig]) -> list[str]:
    """Return the child pipeline ids referenced by invoke-pipeline nodes."""
    targets: list[str] = []
    for node in nodes:
        if node.node_type != INVOKE_PIPELINE_NODE_TYPE:
            continue
        target = str((node.configuration or {}).get("target_pipeline_id") or "")
        if target:
            targets.append(target)
    return targets


def validate_composition_cycles(
    pipeline_id: str,
    nodes: list[NodeConfig],
    get_pipeline_targets,
) -> ValidationResult:
    """Reject direct and transitive sub-pipeline cycles (PIPE_016).

    For every ``invoke-pipeline`` node, walks the child-reference graph
    across stored definitions via ``get_pipeline_targets(pipeline_id) →
    list[child_ids]`` (injected by the caller — the domain layer never
    touches storage). A cycle (A→B→A, A→B→C→A, or self-invocation) fails
    validation with an error naming the full cycle path.

    Fail-closed: when a child's definition cannot be resolved,
    ``get_pipeline_targets`` should RAISE — the failure is reported as a
    distinct PIPE_016 "unresolvable child" error rather than silently
    passing (the resolver's subtree is treated as opaque).
    """
    from .sub_pipeline import detect_composition_cycles

    result = ValidationResult()

    for node in nodes:
        if node.node_type != INVOKE_PIPELINE_NODE_TYPE:
            continue
        target = str((node.configuration or {}).get("target_pipeline_id") or "")
        if not target:
            result.add(
                "PIPE_016",
                f"Sub-pipeline node '{node.alias}' has no target_pipeline_id configured.",
                instance_id=node.instance_id,
            )
            continue

        unresolved: list[str] = []

        def _resolver(pid: str, _sink=unresolved):
            try:
                return get_pipeline_targets(pid)
            except Exception:
                # Fail-closed: record the unresolvable child; the traversal
                # treats its subtree as opaque (detect_composition_cycles
                # swallows resolver errors per-node).
                _sink.append(pid)
                raise

        cycle = detect_composition_cycles(pipeline_id, target, _resolver)
        if cycle:
            path = " -> ".join(cycle)
            result.add(
                "PIPE_016",
                f"Sub-pipeline composition cycle detected via node '{node.alias}': {path}",
                instance_id=node.instance_id,
            )
        if unresolved:
            result.add(
                "PIPE_016",
                f"Sub-pipeline node '{node.alias}': child pipeline definition(s) "
                f"could not be resolved (fail-closed): {sorted(set(unresolved))}",
                instance_id=node.instance_id,
            )
    return result


# ---------------------------------------------------------------------------
# EventBridge event pattern validation
# ---------------------------------------------------------------------------

# Valid top-level EventBridge event pattern fields
VALID_EVENT_PATTERN_FIELDS: frozenset[str] = frozenset(
    {
        "source",
        "detail-type",
        "detail",
        "id",
        "account",
        "time",
        "region",
        "resources",
        "version",
    }
)

# Valid comparison operators for content-based filtering
VALID_CONTENT_OPERATORS: frozenset[str] = frozenset(
    {
        "prefix",
        "suffix",
        "anything-but",
        "numeric",
        "cidr",
        "exists",
        "equals-ignore-case",
        "wildcard",
    }
)


def validate_event_pattern(pattern: dict) -> ValidationResult:
    """Validate an EventBridge event pattern.

    Checks:
    1. Pattern is a non-empty dict
    2. Top-level keys are valid EventBridge fields
    3. Values are arrays (of strings/numbers/dicts) or nested objects (for ``detail``)
    4. Content filter objects use valid operators

    Error code: PIPE_008 for all event pattern validation failures.
    """
    result = ValidationResult()

    if not isinstance(pattern, dict):
        result.add("PIPE_008", "Event pattern must be a JSON object.")
        return result

    if not pattern:
        result.add("PIPE_008", "Event pattern must not be empty.")
        return result

    for key, value in pattern.items():
        if key not in VALID_EVENT_PATTERN_FIELDS:
            result.add(
                "PIPE_008",
                f"Invalid event pattern field '{key}'. "
                f"Valid fields: {sorted(VALID_EVENT_PATTERN_FIELDS)}",
            )
            continue

        # "detail" can be a nested object with sub-fields
        if key == "detail":
            if not isinstance(value, dict):
                result.add(
                    "PIPE_008",
                    "Event pattern 'detail' must be a JSON object.",
                )
            else:
                _validate_detail_pattern(value, "detail", result)
            continue

        # All other top-level fields must be arrays
        if not isinstance(value, list):
            result.add(
                "PIPE_008",
                f"Event pattern field '{key}' must be an array.",
            )
            continue

        _validate_pattern_values(value, key, result)

    return result


def _validate_detail_pattern(
    detail: dict,
    path: str,
    result: ValidationResult,
) -> None:
    """Recursively validate a ``detail`` pattern object.

    ``$or`` is EventBridge's OR matching: a non-empty array of sub-patterns, each
    validated like any other pattern object at this level.
    """
    for key, value in detail.items():
        current_path = f"{path}.{key}"
        if key == "$or":
            if not isinstance(value, list) or len(value) < 2:
                result.add(
                    "PIPE_008",
                    f"Event pattern field '{current_path}' must be an array of at least "
                    "two pattern objects.",
                )
                continue
            for index, branch in enumerate(value):
                if isinstance(branch, dict) and branch:
                    _validate_detail_pattern(branch, f"{current_path}[{index}]", result)
                else:
                    result.add(
                        "PIPE_008",
                        f"Event pattern field '{current_path}[{index}]' must be a "
                        "non-empty object.",
                    )
            continue
        if isinstance(value, dict):
            _validate_detail_pattern(value, current_path, result)
        elif isinstance(value, list):
            _validate_pattern_values(value, current_path, result)
        else:
            result.add(
                "PIPE_008",
                f"Event pattern field '{current_path}' must be an array or object.",
            )


def _validate_pattern_values(
    values: list,
    field_path: str,
    result: ValidationResult,
) -> None:
    """Validate the values array in an event pattern field.

    EventBridge matches strings, numbers, booleans and ``null`` exactly, and content
    filter objects by operator. A boolean was refused here, which failed the deploy of
    every live-source pipeline whose trigger filters on a flag (``first_window: [true]``,
    ``derived: [true]``) with PIPE_008, though EventBridge accepts and matches it
    (``TestEventPattern``: true matches true, not false or "true").
    """
    for item in values:
        if item is None or isinstance(item, bool | str | int | float):
            continue
        if isinstance(item, dict):
            # Content filter object — validate operator keys
            for op_key in item:
                if op_key not in VALID_CONTENT_OPERATORS:
                    result.add(
                        "PIPE_008",
                        f"Invalid content filter operator '{op_key}' in field '{field_path}'.",
                    )
            continue
        result.add(
            "PIPE_008",
            f"Invalid value type in event pattern field '{field_path}'. "
            "Values must be strings, numbers, booleans, null, or content filter objects.",
        )


# ---------------------------------------------------------------------------
# Connection-level validation (handle-aware)
# ---------------------------------------------------------------------------

#: Types that only connect to themselves or ``any`` — control-flow channels,
#: never data payloads.
RESTRICTED_TYPES: frozenset[str] = frozenset({DataType.TRIGGER.value, DataType.ERROR.value})


def _pair_compatible(source_type: str, target_type: str) -> bool:
    """Check a single source/target type pair for compatibility.

    Rules:
    - ``any`` on either side is universally compatible.
    - Exact match is always compatible (reflexivity).
    - Restricted types (:data:`RESTRICTED_TYPES`) reject everything else.
    - Otherwise a pair is compatible when one side is a supertype of the
      other per ``_SUPERTYPE_MAP``.
    """
    if source_type == DataType.ANY or target_type == DataType.ANY:
        return True
    if source_type == target_type:
        return True
    if source_type in RESTRICTED_TYPES or target_type in RESTRICTED_TYPES:
        return False
    if target_type in _SUPERTYPE_MAP.get(source_type, set()):
        return True
    return source_type in _SUPERTYPE_MAP.get(target_type, set())


def are_types_compatible(source_types: list[str], target_types: list[str]) -> bool:
    """Check if any source type is compatible with any target type.

    The public handle-level compatibility predicate: a connection is valid
    when at least one (source, target) pair is compatible per
    :func:`_pair_compatible`. An empty list is treated as ``["any"]`` for
    backward compatibility with manifests that omit handle types.
    """
    effective_source = source_types or [DataType.ANY.value]
    effective_target = target_types or [DataType.ANY.value]
    return any(_pair_compatible(s, t) for s in effective_source for t in effective_target)


def _connection_types_compatible(source_types: list[str], target_types: list[str]) -> bool:
    """Check if source output types are compatible with target input types.

    Compatibility rules:
    - "any" on either side is universally compatible.
    - A source type is compatible with a target type if they match exactly
      or the source type is a subtype of the target type (via supertype map).
    """
    for s_type in source_types:
        if s_type == DataType.ANY:
            return True
        for t_type in target_types:
            if t_type == DataType.ANY:
                return True
            if s_type == t_type:
                return True
            # Check if s_type is a subtype of t_type
            if t_type in _SUPERTYPE_MAP.get(s_type, set()):
                return True
            # Check if t_type is a supertype that accepts s_type
            if s_type in _SUPERTYPE_MAP.get(t_type, set()):
                return True
    return False


def _resolve_dynamic_output_handle(source_connections: object, handle_name: str) -> object | None:
    """Resolve ``handle_name`` against a node's dynamic-output spec.

    Nodes such as ``conditional-branch`` declare a ``dynamic_outputs`` spec
    instead of enumerating every runtime handle: outputs are generated per
    configured branch/item and share a ``name_prefix`` (e.g. ``branch_``).
    A handle that is not among the static outputs is still valid when the
    dynamic spec is enabled and the handle name starts with that prefix.

    Returns a lightweight object exposing ``.name`` and ``.types`` (matching
    the static-handle shape the caller expects) when resolved, else ``None``.
    """
    spec = getattr(source_connections, "dynamic_outputs", None)
    if not spec or not getattr(spec, "enabled", False):
        return None

    # A handle explicitly listed as a static output of the dynamic spec.
    static_outputs = getattr(spec, "static_outputs", []) or []
    template = getattr(spec, "output_template", None)
    types = list(getattr(template, "types", ["any"])) if template else ["any"]

    if handle_name in static_outputs:
        return SimpleNamespace(name=handle_name, types=types)

    name_prefix = getattr(template, "name_prefix", None) if template else None
    if name_prefix and handle_name.startswith(name_prefix):
        return SimpleNamespace(name=handle_name, types=types)

    return None


def validate_connections(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    node_definitions: dict[str, object] | None = None,
) -> ValidationResult:
    """Validate pipeline connections at the handle level.

    Performs handle-aware validation when node_definitions are provided:
    - PIPE_007: Incompatible connection types between handles
    - PIPE_009: Required inputs that have no incoming edges
    - PIPE_010: Connections exceeding max_connections limit
    - PIPE_011: Unknown connection handle referenced by edge

    Args:
        nodes: List of node instances in the pipeline.
        edges: List of edges connecting nodes.
        node_definitions: Mapping of node_type → definition object with a
            ``connections`` attribute containing ``inputs`` and ``outputs``
            lists of connection handles (each with ``name``, ``types``,
            ``required``, ``max_connections``).

    Returns:
        ValidationResult with any connection-level errors.
    """
    result = ValidationResult()

    if not node_definitions or not nodes:
        return result

    node_map: dict[str, NodeConfig] = {n.instance_id: n for n in nodes}

    # Track connection counts per handle: (node_instance_id, handle_name) → count
    input_connection_counts: dict[tuple[str, str], int] = {}
    output_connection_counts: dict[tuple[str, str], int] = {}

    for edge in edges:
        source_node = node_map.get(edge.source)
        target_node = node_map.get(edge.target)
        if not source_node or not target_node:
            continue

        # Look up node definitions
        source_def = node_definitions.get(source_node.node_type)
        target_def = node_definitions.get(target_node.node_type)
        if not source_def or not target_def:
            continue

        # Get connections from definitions
        source_connections = getattr(source_def, "connections", None)
        target_connections = getattr(target_def, "connections", None)
        if not source_connections or not target_connections:
            continue

        source_outputs = getattr(source_connections, "outputs", [])
        target_inputs = getattr(target_connections, "inputs", [])

        # Resolve source output handle
        source_handle_name = getattr(edge, "source_handle", None) or "output"
        target_handle_name = getattr(edge, "target_handle", None) or "input"

        source_handle = next((h for h in source_outputs if h.name == source_handle_name), None)
        target_handle = next((h for h in target_inputs if h.name == target_handle_name), None)

        # A source handle absent from the static outputs may still be a valid
        # DYNAMIC output (e.g. a conditional-branch node's ``branch_*`` handles
        # generated per configured branch). Resolve it against the node's
        # dynamic_outputs spec via ``name_prefix`` before flagging PIPE_011.
        if not source_handle:
            source_handle = _resolve_dynamic_output_handle(source_connections, source_handle_name)

        # PIPE_011: Unknown handle
        if not source_handle:
            result.add(
                "PIPE_011",
                f"Unknown output handle '{source_handle_name}' on node "
                f"'{source_node.alias}' (type: {source_node.node_type}).",
                instance_id=source_node.instance_id,
            )
            continue
        if not target_handle:
            result.add(
                "PIPE_011",
                f"Unknown input handle '{target_handle_name}' on node "
                f"'{target_node.alias}' (type: {target_node.node_type}).",
                instance_id=target_node.instance_id,
            )
            continue

        # PIPE_007: Type compatibility at handle level
        if not _connection_types_compatible(source_handle.types, target_handle.types):
            result.add(
                "PIPE_007",
                f"Incompatible connection types between "
                f"'{source_node.alias}.{source_handle_name}' "
                f"(types: {source_handle.types}) and "
                f"'{target_node.alias}.{target_handle_name}' "
                f"(types: {target_handle.types}).",
                instance_id=target_node.instance_id,
            )

        # Track connection counts
        out_key = (edge.source, source_handle_name)
        output_connection_counts[out_key] = output_connection_counts.get(out_key, 0) + 1

        in_key = (edge.target, target_handle_name)
        input_connection_counts[in_key] = input_connection_counts.get(in_key, 0) + 1

    # PIPE_010: Check max_connections for all handles
    for node in nodes:
        node_def = node_definitions.get(node.node_type)
        if not node_def:
            continue
        connections = getattr(node_def, "connections", None)
        if not connections:
            continue

        for inp in getattr(connections, "inputs", []):
            max_conn = getattr(inp, "max_connections", -1)
            if max_conn > 0:
                count = input_connection_counts.get((node.instance_id, inp.name), 0)
                if count > max_conn:
                    result.add(
                        "PIPE_010",
                        f"Input '{inp.name}' on node '{node.alias}' exceeds "
                        f"max_connections ({count} > {max_conn}).",
                        instance_id=node.instance_id,
                    )

        for out in getattr(connections, "outputs", []):
            max_conn = getattr(out, "max_connections", -1)
            if max_conn > 0:
                count = output_connection_counts.get((node.instance_id, out.name), 0)
                if count > max_conn:
                    result.add(
                        "PIPE_010",
                        f"Output '{out.name}' on node '{node.alias}' exceeds "
                        f"max_connections ({count} > {max_conn}).",
                        instance_id=node.instance_id,
                    )

    # PIPE_009: Check required inputs have at least one connection
    #
    # A node referenced as a map-items PROCESSOR sits on the canvas with no
    # inbound edge by design — the compiled Map chain feeds it one immutable
    # chunk document per iteration, so its required
    # inputs are satisfied by the map, not by edges.
    map_processor_ids = {
        str(processor.get("node_instance_id"))
        for n in nodes
        if n.node_type == "map-items"
        for processor in [n.configuration.get("processor") or {}]
        if isinstance(processor, dict) and processor.get("node_instance_id")
    }
    for node in nodes:
        node_def = node_definitions.get(node.node_type)
        if not node_def:
            continue
        connections = getattr(node_def, "connections", None)
        if not connections:
            continue

        # Skip trigger nodes — they have no incoming edges by design
        if node.category == NodeCategory.TRIGGER:
            continue

        # Skip map processors — fed by the Map iteration, never by an edge.
        if node.instance_id in map_processor_ids:
            continue

        for inp in getattr(connections, "inputs", []):
            required = getattr(inp, "required", True)
            if required:
                count = input_connection_counts.get((node.instance_id, inp.name), 0)
                if count == 0:
                    result.add(
                        "PIPE_009",
                        f"Required input '{inp.name}' on node '{node.alias}' "
                        f"has no incoming connections.",
                        instance_id=node.instance_id,
                    )

    return result
