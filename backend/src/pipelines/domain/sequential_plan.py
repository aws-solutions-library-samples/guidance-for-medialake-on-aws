"""Execution order for a pipeline that branches — pure domain logic, no AWS imports.

A pipeline with an XOR router (a conditional-branch, or a waiting human-review
wired by decision) compiles in *sequential* mode: every Step Functions state has
exactly one ``Next``. A router's Choice picks one successor; every other node
must continue to all of its successors. Before this module the compiler kept
only the first successor and linked only the first entry node, so the rest
became unreachable states and the deploy failed.

This module plans an order that runs every node, for the shapes where a single
``Next`` per state can express it. It serializes a group of parallel steps
when all of them run exactly when their parent runs:

1. **Region.** A fan-out node ``F`` (or the virtual start, when the pipeline has
   several entry nodes) and the first node ``J`` every path from ``F`` reaches
   (its immediate post-dominator; the end of the run when the paths never
   rejoin). When nothing between ``F`` and ``J`` is a router and nothing enters
   that region from outside, the region's nodes run one after another in
   topological order, then ``J``.
2. **Side chains.** When the region does contain a router, every successor
   whose whole downstream closure is router-free and entered only from ``F``
   is a side chain that ends the run without joining anything. Side chains run
   first; then the single remaining successor continues as authored.

Everything else — two or more successors that each reach a router or join the
rest of the graph — needs a real ``Parallel`` around the branch and is reported
as unsupported. The compiler and validation (PIPE_032) both use this plan, so a
pipeline is refused exactly when the compiler cannot run it.

Serializing loses concurrency inside a branching pipeline; it never changes
which nodes run or their dependency order. Nodes read their inputs from S3 by
inbound edge, so the order does not change what any node reads.

**Parallel regions (opt-in).** With ``parallel=True`` (the pipeline setting
``parallelBranches``) a fan-out ``F`` whose region up to ``J = ipdom(F)`` is
entered only from ``F`` becomes a :class:`ParallelRegion` instead: the region's
nodes are grouped into *units* (a router with the diamond it routes into, so
every route stays inside the unit or leaves it forward), linear runs of units
become *branches*, and each branch goes in the stage given by its longest path
from ``F``. The compiler emits a stage with several branches as a ``Parallel``
state; every edge goes from an earlier stage to a later one or to ``J``, so the
stage barriers keep every dependency. Scheduling works on the transitive
reduction of the non-router edges (an ordering-only edge ``a→c`` beside
``a→b→c`` adds no constraint); data still flows by every edge.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

#: Pseudo-ids for the virtual start and end of the run. They cannot collide with
#: a real instance id (``n_`` + hex) or an alias.
START = "\x00start"
END = "\x00end"


@dataclass(frozen=True)
class UnsupportedSplit:
    """A fan-out the sequential compiler cannot run.

    ``source`` is the fan-out node, or :data:`START` for several entry nodes.
    ``targets`` are its successors (or the entry nodes) that cannot be ordered.
    """

    source: str
    targets: tuple[str, ...]


@dataclass(frozen=True)
class ParallelRegion:
    """A fan-out the compiler runs as stages of concurrent branches.

    ``fork`` is the fan-out node and ``join`` the node every path from it
    reaches (:data:`END` when the paths never rejoin). ``stages`` is ordered;
    each stage is a tuple of branches and each branch is a tuple of node ids in
    topological order. A stage with one branch runs inline.
    """

    fork: str
    join: str
    stages: tuple[tuple[tuple[str, ...], ...], ...]

    @property
    def nodes(self) -> frozenset[str]:
        return frozenset(n for stage in self.stages for branch in stage for n in branch)


@dataclass(frozen=True)
class SequentialPlan:
    """How sequential emission links the states.

    ``start`` is the entry node ``StartAt`` points at. ``next_of`` overrides the
    compiler's default single successor for a non-router node: the node to run
    next, or ``None`` to end the run. Nodes absent from ``next_of`` keep their
    only (or first) successor. ``unsupported`` lists fan-outs left unresolved.
    ``regions`` (parallel mode only) are fan-outs run as concurrent stages; a
    fork's ``next_of`` is its region's first stage entry, and a node inside a
    region is not in ``next_of`` (the compiler links it from its branch).
    """

    start: str | None
    next_of: dict[str, str | None] = field(default_factory=dict)
    unsupported: tuple[UnsupportedSplit, ...] = ()
    regions: tuple[ParallelRegion, ...] = ()

    @property
    def is_supported(self) -> bool:
        return not self.unsupported


def _topological(
    order: list[str], succ: dict[str, list[str]], pred_count: dict[str, int]
) -> list[str]:
    """Kahn's algorithm, ties broken by the caller's ``order`` (deterministic)."""
    rank = {nid: i for i, nid in enumerate(order)}
    remaining = dict(pred_count)
    ready = sorted((n for n in order if remaining[n] == 0), key=rank.__getitem__)
    out: list[str] = []
    while ready:
        node = ready.pop(0)
        out.append(node)
        for nxt in succ[node]:
            remaining[nxt] -= 1
            if remaining[nxt] == 0:
                ready.append(nxt)
                ready.sort(key=rank.__getitem__)
    # A cycle (PIPE_006) leaves nodes unsorted; append them so the plan stays total.
    out.extend(n for n in order if n not in set(out))
    return out


def plan_sequential(
    node_ids: list[str],
    edges: list[tuple[str, str]],
    routers: set[str],
    *,
    parallel: bool = False,
) -> SequentialPlan:
    """Plan sequential emission for a branching pipeline.

    Args:
        node_ids: The compiled (non-trigger, non-map-processor) node ids. Their
            order breaks ties, so pass the compiler's topological order.
        edges: ``(source, target)`` pairs; pairs touching other ids are ignored.
        routers: Node ids compiled as XOR Choice routers.
        parallel: Run eligible fan-outs as :class:`ParallelRegion` stages (the
            ``parallelBranches`` setting). ``False`` keeps the serial plan.

    Returns:
        The :class:`SequentialPlan`. With no nodes, ``start`` is ``None``.
    """
    ids = list(dict.fromkeys(node_ids))
    if not ids:
        return SequentialPlan(start=None)
    known = set(ids)

    succ: dict[str, list[str]] = {n: [] for n in ids}
    pred: dict[str, set[str]] = {n: set() for n in ids}
    for source, target in edges:
        if source in known and target in known and source != target:
            if target not in succ[source]:
                succ[source].append(target)
            pred[target].add(source)

    topo = _topological(ids, succ, {n: len(pred[n]) for n in ids})
    if parallel:
        succ, pred = _reduce(topo, succ, routers)
    rank = {n: i for i, n in enumerate(topo)}
    rank[END] = len(topo)
    for n in ids:
        succ[n].sort(key=rank.__getitem__)

    entries = [n for n in topo if not pred[n]]

    # Descendants (exclusive), bottom-up over the DAG.
    desc: dict[str, frozenset[str]] = {}
    for n in reversed(topo):
        acc: set[str] = set()
        for s in succ[n]:
            acc.add(s)
            acc |= desc[s]
        desc[n] = frozenset(acc)

    # Post-dominators with a virtual END below every sink.
    pdom: dict[str, frozenset[str]] = {END: frozenset({END})}
    for n in reversed(topo):
        children = succ[n] or [END]
        common = frozenset.intersection(*(pdom[c] for c in children))
        pdom[n] = common | {n}
    start_children = entries or [END]
    pdom[START] = frozenset.intersection(*(pdom[c] for c in start_children)) | {START}

    def ipdom(node: str) -> str:
        return min(pdom[node] - {node}, key=rank.__getitem__)

    def children_of(node: str) -> list[str]:
        return entries if node == START else succ[node]

    def closure(node: str) -> frozenset[str]:
        return desc[node] | {node}

    def entered_only_from(region: frozenset[str], source: str) -> bool:
        allowed = region | ({source} if source != START else set())
        return all(pred[r] <= allowed for r in region)

    def chain(region: frozenset[str]) -> list[str]:
        return sorted(region, key=rank.__getitem__)

    next_of: dict[str, str | None] = {}
    start: str = entries[0] if entries else topo[0]
    unsupported: list[UnsupportedSplit] = []
    covered: set[str] = set()

    def link(source: str, first: str) -> None:
        nonlocal start
        if source == START:
            start = first
        else:
            next_of[source] = first

    splits = ([START] if len(entries) > 1 else []) + [
        n for n in topo if n not in routers and len(succ[n]) > 1
    ]
    regions: list[ParallelRegion] = []
    for split in splits:
        if split in covered:
            continue
        if parallel and split != START:
            found = _parallel_region(split, ipdom(split), succ, pred, routers, rank, desc, ipdom)
            if found is not None:
                regions.append(found)
                first = found.stages[0]
                next_of[split] = first[0][0] if len(first) == 1 else _stage_key(found, 0)
                covered |= found.nodes
                continue
        # A transitive edge (F→a→b plus F→b) needs no special case: b is F's
        # post-dominator, so the region is {a} and the plan runs F, a, b.
        branches = list(children_of(split))

        join = ipdom(split)
        reach: set[str] = set()
        for b in branches:
            reach |= closure(b)
        region = frozenset(reach - ({join} | (desc[join] if join != END else set())))
        if region and not (region & routers) and entered_only_from(region, split):
            order = chain(region)
            link(split, order[0])
            for here, there in zip(order, order[1:], strict=False):
                next_of[here] = there
            next_of[order[-1]] = None if join == END else join
            covered |= region
            continue

        side = [
            b
            for b in branches
            if not (closure(b) & routers) and entered_only_from(closure(b), split)
        ]
        rest = [b for b in branches if b not in side]
        if side and len(rest) <= 1:
            side_nodes: set[str] = set()
            for b in side:
                side_nodes |= closure(b)
            order = chain(frozenset(side_nodes))
            link(split, order[0])
            for here, there in zip(order, order[1:], strict=False):
                next_of[here] = there
            next_of[order[-1]] = rest[0] if rest else None
            covered |= side_nodes
            continue

        unsupported.append(UnsupportedSplit(source=split, targets=tuple(rest or branches)))

    if parallel:
        # The compiler's default successor reads every edge, so an ordering-only
        # edge could pick a transitive target. Pin every plain node outside a
        # region to its single reduced successor.
        in_region = {n for r in regions for n in r.nodes}
        for n in topo:
            if n in routers or n in in_region or n in next_of or len(succ[n]) > 1:
                continue
            next_of[n] = succ[n][0] if succ[n] else None
    return SequentialPlan(
        start=start, next_of=next_of, unsupported=tuple(unsupported), regions=tuple(regions)
    )


def _stage_key(region: ParallelRegion, index: int) -> str:
    """Placeholder ``next_of`` target for a multi-branch stage; the compiler names it.

    It cannot collide with a node id, so a caller reading ``next_of`` as node ids
    (validation's stop check) sees "not a step" and the compiler resolves it from
    ``regions``.
    """
    return f"\x00stage:{region.fork}:{index}"


def _reduce(
    topo: list[str],
    succ: dict[str, list[str]],
    routers: set[str],
) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    """Transitive reduction of the non-router edges (router routes are kept)."""
    reach: dict[str, set[str]] = {}
    for n in reversed(topo):
        acc: set[str] = set()
        for s in succ[n]:
            acc.add(s)
            acc |= reach[s]
        reach[n] = acc
    new_succ: dict[str, list[str]] = {}
    for n in topo:
        if n in routers:
            new_succ[n] = list(succ[n])
            continue
        new_succ[n] = [t for t in succ[n] if not any(t in reach[o] for o in succ[n] if o != t)]
    new_pred: dict[str, set[str]] = {n: set() for n in topo}
    for n, targets in new_succ.items():
        for t in targets:
            new_pred[t].add(n)
    return new_succ, new_pred


def _parallel_region(
    fork: str,
    join: str,
    succ: dict[str, list[str]],
    pred: dict[str, set[str]],
    routers: set[str],
    rank: dict[str, int],
    desc: dict[str, frozenset[str]],
    ipdom: Callable[[str], str],
) -> ParallelRegion | None:
    """Plan ``fork``'s region as concurrent stages, or ``None`` when it does not fit."""
    beyond = ({join} | set(desc[join])) if join != END else set()
    region: set[str] = set()
    for b in succ[fork]:
        region |= {b} | set(desc[b])
    region -= beyond
    if not region:
        return None
    allowed = region | {fork}
    if any(not pred[n] <= allowed for n in region):
        return None

    # Units: each router with its diamond (merged when diamonds overlap).
    parent = {n: n for n in region}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb, key=rank.__getitem__)] = min(ra, rb, key=rank.__getitem__)

    for r in sorted(region & routers, key=rank.__getitem__):
        exit_node = ipdom(r)
        if exit_node != join and exit_node not in region:
            return None
        stop = ({exit_node} | set(desc[exit_node])) if exit_node != END else set()
        diamond = ({r} | set(desc[r])) - stop
        if not diamond <= region:
            return None
        if any(not pred[n] <= diamond for n in diamond if n != r):
            return None
        for n in diamond:
            union(r, n)

    groups: dict[str, list[str]] = {}
    for n in sorted(region, key=rank.__getitem__):
        groups.setdefault(find(n), []).append(n)

    # A plain fan-out inside a unit (a diamond) cannot run as one branch.
    for members in groups.values():
        inside = set(members)
        for n in members:
            if n not in routers and len([t for t in succ[n] if t in inside]) > 1:
                return None

    unit_succ: dict[str, set[str]] = {u: set() for u in groups}
    unit_pred: dict[str, set[str]] = {u: set() for u in groups}
    to_join: set[str] = set()
    for u, members in groups.items():
        for n in members:
            for t in succ[n]:
                if t in region:
                    tu = find(t)
                    if tu != u:
                        unit_succ[u].add(tu)
                        unit_pred[tu].add(u)
                else:
                    to_join.add(u)
    from_fork = {find(t) for t in succ[fork] if t in region}

    # Contract linear chains of units into branches.
    head_of: dict[str, str] = {}
    branches: dict[str, list[str]] = {}
    order = sorted(groups, key=rank.__getitem__)
    for u in order:
        if u in head_of:
            continue
        chain = [u]
        head_of[u] = u
        cur = u
        while (
            len(unit_succ[cur]) == 1
            and cur not in to_join
            and next(iter(unit_succ[cur])) not in from_fork
            and unit_pred[next(iter(unit_succ[cur]))] == {cur}
        ):
            cur = next(iter(unit_succ[cur]))
            if cur in head_of:
                break
            chain.append(cur)
            head_of[cur] = u
        branches[u] = chain

    branch_succ = {
        h: {head_of[t] for t in unit_succ[chain[-1]]} - {h} for h, chain in branches.items()
    }
    branch_preds: dict[str, set[str]] = {h: set() for h in branches}
    for h, targets in branch_succ.items():
        for t in targets:
            branch_preds[t].add(h)

    stage_of: dict[str, int] = {}
    for h in sorted(branches, key=rank.__getitem__):
        stage_of[h] = 1 + max((stage_of[p] for p in branch_preds[h]), default=-1)
    count = 1 + max(stage_of.values())
    stages: list[list[tuple[str, ...]]] = [[] for _ in range(count)]
    for h in sorted(branches, key=rank.__getitem__):
        nodes = sorted((n for u in branches[h] for n in groups[u]), key=rank.__getitem__)
        stages[stage_of[h]].append(tuple(nodes))
    return ParallelRegion(fork=fork, join=join, stages=tuple(tuple(stage) for stage in stages))
