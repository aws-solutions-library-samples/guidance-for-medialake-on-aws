"""Correlation view — one story's executions as a graph, and its cost.

A correlation id says which STORY a run belongs to (a producer, the consumers it
started, the consumers those started). The graph here is built from that set
with one rule that everything else follows from:

    AN EDGE IS DRAWN ONLY FROM A RESOLVED CAUSE. NEVER INFERRED.

``cause_resolution`` is stamped per execution by the trigger worker and projected
into the search document (see ``domain.models.derive_cause_resolution``). A run
whose cause is ``unresolved`` (event-started, no execution named) or ``none`` gets
no incoming edge — the view shows it as a root and says how many such edges it
could not draw (``unresolved_edges``), rather than guessing from adjacency that
"the producer must have started it". A resolved cause whose execution is NOT in
the set (archived, filtered, or another story) is ``dangling``: counted, named,
not drawn as an edge to a phantom node.

``graph_complete`` is therefore a claim with three parts: nothing was truncated,
no cause was unresolved, and no resolved cause pointed outside the set.

COST follows the same honesty rules as the per-execution route: one authority
per category (step meters via the price book, model spend via the ledger), a
lower bound is labelled as one, and an execution whose rows could not be read
is counted as missing rather than as free.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

#: Hard cap on executions fetched for one correlation. Above this the graph is
#: ``truncated`` and says so; a correlation this large is not a view, it is a
#: report.
CORRELATION_MAX_NODES = 1000

_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "timed_out", "aborted", "cached"})

#: Node fields lifted from an execution summary — enough to draw and label a node
#: and to open the existing execution detail on click, nothing more.
_NODE_FIELDS = (
    "execution_id",
    "pipeline_id",
    "pipeline_name",
    "pipeline_version",
    "status",
    "status_category",
    "start_time",
    "end_time",
    "duration_seconds",
    "error_type",
    "trigger_source",
    "trigger_detail_type",
    "correlation_quality",
    "cause_resolution",
    "cause_execution_id",
    "cause_node_run_id",
    "trigger_depth",
    "root_execution_id",
    "parent_execution_id",
    "environment_slug",
    "is_test",
    # The file the run worked on, so a chain's cards can be told apart by it.
    "subject_name",
)


def snapshot_revision(executions: list[dict[str, Any]]) -> str:
    """A token that changes whenever any node's observable state changes.

    Hash of the sorted (execution_id, status, end_time, cause_execution_id) tuples —
    order-independent, so two reads of the same state agree. The realtime channel
    sends the current value; a client whose copy differs refetches. It is NOT a
    version counter: two different states can only collide by hash, and the
    consequence of a collision is one missed refresh, not a wrong graph.
    """
    material = sorted(
        (
            str(e.get("execution_id") or ""),
            str(e.get("status") or ""),
            str(e.get("end_time") or ""),
            str(e.get("cause_execution_id") or ""),
        )
        for e in executions
    )
    digest = hashlib.sha1(json.dumps(material).encode("utf-8"), usedforsecurity=False)
    return digest.hexdigest()[:16]


def build_correlation_graph(
    correlation_id: str,
    executions: list[dict[str, Any]],
    *,
    truncated: bool = False,
) -> dict[str, Any]:
    """Nodes, explicit edges and the completeness verdict for one correlation.

    ``executions`` are execution summaries as dicts (the search document shape).
    Two edge kinds, both explicit facts and never inferred:

    - ``cause``: ``cause_resolution == "resolved"`` and the causing execution is in
      the set. Carries ``via_node_run_id`` when the cause named the node run.
    - ``spawn``: ``parent_execution_id`` (a sub-pipeline started by a parent
      execution's node), when the parent is in the set.
    """
    by_id = {str(e["execution_id"]): e for e in executions if e.get("execution_id")}
    nodes = [{field: e.get(field) for field in _NODE_FIELDS} for e in by_id.values()]
    for node in nodes:
        # Absent on documents projected before the cause vocabulary existed.
        node["cause_resolution"] = node.get("cause_resolution") or "none"

    edges: list[dict[str, Any]] = []
    unresolved = 0
    dangling: list[dict[str, str]] = []
    roots: list[str] = []
    for node in nodes:
        execution_id = node["execution_id"]
        resolution = node["cause_resolution"]
        cause_id = node.get("cause_execution_id")
        has_incoming = False
        if resolution == "resolved" and cause_id:
            if cause_id in by_id and cause_id != execution_id:
                edges.append(
                    {
                        "from_execution_id": cause_id,
                        "to_execution_id": execution_id,
                        "kind": "cause",
                        "via_node_run_id": node.get("cause_node_run_id"),
                        "trigger_detail_type": node.get("trigger_detail_type"),
                    }
                )
                has_incoming = True
            else:
                dangling.append({"execution_id": execution_id, "cause_execution_id": str(cause_id)})
        elif resolution == "unresolved":
            unresolved += 1
        parent_id = node.get("parent_execution_id")
        if parent_id and parent_id in by_id and parent_id != execution_id:
            edges.append(
                {
                    "from_execution_id": parent_id,
                    "to_execution_id": execution_id,
                    "kind": "spawn",
                    "via_node_run_id": None,
                    "trigger_detail_type": None,
                }
            )
            has_incoming = True
        if not has_incoming:
            roots.append(execution_id)

    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    terminal = 0
    for node in nodes:
        status = str(node.get("status") or "")
        by_status[status] = by_status.get(status, 0) + 1
        category = str(node.get("status_category") or "")
        by_category[category] = by_category.get(category, 0) + 1
        if status in _TERMINAL_STATUSES:
            terminal += 1

    return {
        "correlation_id": correlation_id,
        "snapshot_revision": snapshot_revision(list(by_id.values())),
        "nodes": nodes,
        "edges": edges,
        "roots": roots,
        "counts": {
            "executions": len(nodes),
            "edges": len(edges),
            "terminal": terminal,
            "by_status": by_status,
            "by_status_category": by_category,
        },
        # Edges the view knows exist but could not draw: event-started runs whose
        # event named no execution, plus resolved causes pointing outside the set.
        "unresolved_edges": unresolved + len(dangling),
        "dangling_causes": dangling,
        "truncated": truncated,
        "graph_complete": not truncated and unresolved == 0 and not dangling,
        # Every run terminal — the graph will not grow or change status on its own.
        "final": terminal == len(nodes),
    }


def summarize_asset_correlations(
    asset_id: str,
    executions: list[dict[str, Any]],
    *,
    truncated: bool = False,
) -> dict[str, Any]:
    """The stories an asset took part in, one summary line per correlation.

    Built for the asset page, which used to group one 100-row page client-side and
    therefore could not say whether a story was whole. Each line carries the
    counts and the two verdicts (``graph_complete``, ``final``) of the graph built
    from the executions the ASSET was involved in — which is the honest scope: a
    story may include runs on other assets that this asset's lens cannot see, and
    those show up as ``dangling_causes`` / ``unresolved_edges`` rather than being
    pretended into the picture. Runs with no correlation id are counted, not
    grouped.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    uncorrelated = 0
    for execution in executions:
        correlation_id = execution.get("correlation_id")
        if not correlation_id:
            uncorrelated += 1
            continue
        groups.setdefault(str(correlation_id), []).append(execution)

    lines: list[dict[str, Any]] = []
    for correlation_id, members in groups.items():
        graph = build_correlation_graph(correlation_id, members)
        start_times = [m.get("start_time") for m in members if m.get("start_time") is not None]
        end_times = [m.get("end_time") for m in members if m.get("end_time") is not None]
        lines.append(
            {
                "correlation_id": correlation_id,
                "snapshot_revision": graph["snapshot_revision"],
                "execution_count": graph["counts"]["executions"],
                "by_status": graph["counts"]["by_status"],
                "by_status_category": graph["counts"]["by_status_category"],
                "terminal_count": graph["counts"]["terminal"],
                "pipeline_names": sorted(
                    {str(n.get("pipeline_name") or "") for n in graph["nodes"]} - {""}
                ),
                "root_execution_ids": graph["roots"],
                "first_start_time": min(start_times) if start_times else None,
                "last_end_time": max(end_times) if end_times else None,
                "unresolved_edges": graph["unresolved_edges"],
                "graph_complete": graph["graph_complete"],
                "final": graph["final"],
            }
        )
    # Newest story first — the one the reader most likely came for; unknown last.
    lines.sort(
        key=lambda line: (line["first_start_time"] is not None, line["first_start_time"] or 0),
        reverse=True,
    )

    return {
        "asset_id": asset_id,
        "correlations": lines,
        "correlation_count": len(lines),
        "uncorrelated_execution_count": uncorrelated,
        "execution_count": len(executions),
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# Cost
# ---------------------------------------------------------------------------


def aggregate_correlation_cost(
    per_execution: list[dict[str, Any]],
    *,
    missing_execution_ids: list[str],
    truncated: bool,
) -> dict[str, Any]:
    """Roll per-execution cost figures up to the correlation without blurring
    the two authorities or hiding a gap.

    Each ``per_execution`` entry is a combined rollup as produced by the
    per-execution cost route (``step_cost_usd``, ``model_cost_usd``,
    ``total_cost_usd``, ``metered``, ``complete``, ``model_invocation_count``,
    ``model_unpriced_count``) plus ``execution_id``, ``status``,
    ``has_ledger_service_meters`` and ``unpriced_services``.

    - ``metered_any``: OR — something, somewhere, was metered.
    - ``complete``: AND across executions AND authorities, AND nothing missing
      or truncated. False ⇒ ``amount_is_lower_bound``.
    - ``model_coverage``: ``pending`` while any execution is still running (its
      invocations may not have been projected yet), ``ledger_gap`` when a step
      saw a model call (a ledger-service meter) but the ledger has no row for
      that execution, else ``complete``.
    - ``final``: every execution terminal and coverage complete — the figure will
      not move.
    """
    step_total = Decimal("0")
    model_total = Decimal("0")
    step_any = False
    model_any = False
    complete = True
    unpriced: dict[tuple[str, str, str], dict[str, str]] = {}
    model_invocations = 0
    model_unpriced = 0
    pending = False
    ledger_gap = False
    for entry in per_execution:
        # ``step_cost_usd`` is None exactly when no step reported units (a metered
        # but wholly unpriced step still yields 0.0 — see ``aggregate_costs``).
        if entry.get("step_cost_usd") is not None:
            step_total += Decimal(str(entry["step_cost_usd"]))
            step_any = True
        if entry.get("model_cost_usd") is not None:
            model_total += Decimal(str(entry["model_cost_usd"]))
            model_any = True
        model_invocations += int(entry.get("model_invocation_count") or 0)
        model_unpriced += int(entry.get("model_unpriced_count") or 0)
        if not entry.get("complete", True):
            complete = False
        for gap in entry.get("unpriced_services") or []:
            key = (gap.get("service", ""), gap.get("unit", ""), gap.get("resource", "") or "")
            unpriced.setdefault(key, gap)
        if str(entry.get("status") or "") not in _TERMINAL_STATUSES:
            pending = True
        if entry.get("has_ledger_service_meters") and not entry.get("model_invocation_count"):
            ledger_gap = True

    if missing_execution_ids or truncated:
        complete = False

    if pending:
        model_coverage = "pending"
    elif ledger_gap:
        model_coverage = "ledger_gap"
    else:
        model_coverage = "complete"

    metered_any = step_any or model_any
    total = float(step_total + model_total) if metered_any else None

    return {
        "total_cost_usd": total,
        "step_cost_usd": float(step_total) if step_any else None,
        "model_cost_usd": float(model_total) if model_any else None,
        "metered_any": metered_any,
        "complete": complete,
        "amount_is_lower_bound": metered_any and not complete,
        "unpriced_services": sorted(
            unpriced.values(), key=lambda item: (item.get("service", ""), item.get("unit", ""))
        ),
        "model_invocation_count": model_invocations,
        "model_unpriced_count": model_unpriced,
        "model_coverage": model_coverage,
        "execution_count": len(per_execution) + len(missing_execution_ids),
        "missing_execution_count": len(missing_execution_ids),
        "missing_execution_ids": list(missing_execution_ids),
        "truncated": truncated,
        "final": not pending and model_coverage == "complete" and not truncated,
    }
