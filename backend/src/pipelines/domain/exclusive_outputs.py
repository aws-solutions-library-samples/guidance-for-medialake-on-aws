"""Nodes whose outputs are alternative outcomes — pure domain logic, no AWS imports.

Most nodes produce all of their outputs together: ``subtitle-parse`` emits segments
*and* a summary, and every step wired to either runs. An **exclusive** node instead
returns exactly one ``routing_key`` per successful run naming the one output that
happened (``send-webhook``: ``delivered`` or ``rejected``; ``tmdb-lookup``: ``match`` or
``no_match``; ``http-request``: ``success``, ``client_error`` or ``server_error``). The ASL compiler routes such a node with a Choice on its ``routed_to``
so only the steps on that output run.

Why a registry and not a manifest field: released node versions are immutable,
and the first exclusive nodes were already released, so a
new manifest field could not reach them; later ones are listed here too, so there is
one source. ``tests/pipelines/domain/
test_exclusive_outputs.py`` derives the routing keys each node's handler actually
emits and fails if this table drifts from them or from the manifests' output names.
``conditional-branch`` routes too but is not listed: its outputs are generated per
configured branch and it has its own compile path.

An exclusive output with no step wired to it ends the run successfully on that
outcome ("continue only on match"). A later version may add outcomes: the entry is the
union over versions, and an earlier version routes on a subset of it (its pipelines
never wire the outcomes it does not have).

**Timeout outcomes.** A waiting (task-token) node cannot return a ``routing_key``: its
Lambda returns before the outcome is known. ``TIMEOUT_OUTPUTS`` lists the waiting
nodes that declare a timeout output (``wait-for-callback`` 1.1.0+: ``result`` when the
callback arrived, ``timed_out`` when the wait ran out). Such a node routes only when a
step is wired to its timeout output, so earlier versions and pipelines that leave it
unwired compile as before: the success result routes ``result`` and the state's
``States.Timeout`` Catch routes the timeout (``infra.sfn_generator``).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: node type → the output handles one of which each successful run routes to.
EXCLUSIVE_OUTPUTS: dict[str, frozenset[str]] = {
    # The live-hour incremental pipeline's speaker steps: voiceprint the new stretch or
    # not (plan), and the turns step writes or skips the speaker-turns lane. Assign and
    # match return on ``output`` (not an outcome, so they never route).
    "assign-hour-speakers": frozenset({"voice", "direct", "write", "skip"}),
    # Lookup nodes: something was found, or nothing was.
    "find-assets": frozenset({"found", "not_found"}),
    "get-entity": frozenset({"entity", "not_found"}),
    "http-request": frozenset({"success", "client_error", "server_error"}),
    # The live-hour incremental pipeline's classify and prepare steps: work, or none;
    # from 1.1.0 also the finalize sweep's re-drive list and the model-free close; from
    # 1.3.0 stories, the stories-only run of a source with no open hour; from 1.4.0
    # post_close, the spawned run that seals a closed hour's faces and validates it;
    # from 1.5.0 apply, the spawned run that applies an hour's actions in its own group;
    # from 1.7.0 window, a window run with ``windowRoute`` set that skips the coverage wait.
    "live-hour-advance-prepare": frozenset(
        {"go", "skip", "sweep", "close", "stories", "post_close", "apply", "window"}
    ),
    # Its reconcile step (shadow / live / a no-op) and acknowledgement (finalized / done;
    # from 1.2.0 closed, a close that is sealed without validation; from 1.5.0 stories,
    # the stories-only decide; from 1.7.0 apply, a finalizing hour's ack that hands the
    # unapplied summaries to the story trio before it commits final).
    "reconcile-live-partition": frozenset(
        {"shadow", "live", "skip", "finalized", "done", "closed", "stories", "apply"}
    ),
    # A team was read, or none of the asked teams exists.
    "resolve-team-members": frozenset({"members", "not_found"}),
    "send-webhook": frozenset({"delivered", "rejected"}),
    # A connector sync: started, one already running, or refused as the run's own source.
    "start-connector-sync": frozenset({"sync", "already_running", "refused"}),
    # Once per state group (pipeline): the conditional put won or lost.
    "state-once": frozenset({"first", "duplicate"}),
    "tmdb-lookup": frozenset({"match", "no_match"}),
}


#: node type → plain (non-outcome) output handles some steps of it return on with no
#: routing key. A wire on one never makes the node a router: ``routed_exclusive_ids``
#: routes a node only when a wired handle is an outcome.
PASSTHROUGH_OUTPUTS: dict[str, frozenset[str]] = {
    # 1.3.0: assign, match and relabel return on ``output`` (parallel-branch friendly).
    "assign-hour-speakers": frozenset({"output"}),
    # 1.7.0: the pending step claims the outbox and passes its input through.
    "reconcile-live-partition": frozenset({"output"}),
}


#: waiting node type → (the handle the callback routes to, the timeout handle).
TIMEOUT_OUTPUTS: dict[str, tuple[str, str]] = {
    "wait-for-callback": ("result", "timed_out"),
}


def exclusive_handles(node_type: str) -> frozenset[str]:
    """The alternative outcome handles of ``node_type`` (empty for ordinary nodes)."""
    return EXCLUSIVE_OUTPUTS.get(node_type, frozenset())


def timeout_handles(node_type: str) -> tuple[str, str] | None:
    """``(result, timed_out)`` for a waiting node with a timeout output, else ``None``."""
    return TIMEOUT_OUTPUTS.get(node_type)


def outcome_handles(node_type: str, wired: Iterable[str]) -> frozenset[str]:
    """The handles ``node_type`` routes on, given the handles wired from it.

    An exclusive node always routes on its outcomes. A waiting node with a timeout
    output routes on ``result`` and ``timed_out`` only once ``timed_out`` is wired;
    otherwise it is an ordinary step whose outputs all run together.
    """
    handles = exclusive_handles(node_type)
    if handles:
        return handles
    pair = timeout_handles(node_type)
    if pair and pair[1] in set(wired):
        return frozenset(pair)
    return frozenset()


def routed_exclusive_ids(nodes: Iterable[Any], edges: Iterable[Any]) -> set[str]:
    """Instance ids of exclusive nodes with at least one step wired to an outcome.

    An exclusive node with nothing wired to its outcomes compiles like any other
    step: there is nothing to route.
    """
    by_id = {str(n.instance_id): n for n in nodes}
    wired: dict[str, set[str]] = {}
    for edge in edges:
        node = by_id.get(str(edge.source))
        if node is None or str(edge.target) not in by_id:
            continue
        wired.setdefault(str(edge.source), set()).add(edge.source_handle or "")
    return {
        nid
        for nid, handles in wired.items()
        if handles & outcome_handles(by_id[nid].node_type, handles)
    }
