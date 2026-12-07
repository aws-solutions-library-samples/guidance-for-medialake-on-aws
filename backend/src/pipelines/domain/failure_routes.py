"""Failure outputs — which steps run when a node fails. Pure domain logic, no AWS imports.

Most nodes declare a ``failure`` output: "where a run goes when the node fails"
(frontend user guide, chapter 4). The ASL compiler routes a wired failure output
from the failed node's ``Catch``:

1. the node's error (``{failed_step, failed_instance_id, error, cause}``) is
   written as the output of a synthetic upstream, :func:`failure_source_id`, so a
   handler reads it like any input — ``inputs.data`` and
   ``{{nodes.<failed alias>.output.error}}`` — with no middleware change in any
   runtime;
2. the handler steps run, one after another in dependency order;
3. the run then fails with the **original** error ("handle then fail"), so
   failed-run alarms, the step dead-letter queue and its class-based routing all
   still see it — unless the failing node says ``on_failure: continue``
   (:func:`continue_mode_problems`): then the run carries on where the node would
   have gone, and a ``StepFailureHandled`` event records the failure instead.

This module decides which steps belong to each failure path (the *region*: the
targets of a node's failure edges and everything downstream of them) and refuses
regions the compiler cannot express. Validation (PIPE_031) and the compiler
(ASL_006) both use it.

Every error-kind output in the catalog is named ``failure``; two released
manifests mis-declare their ``failure`` output as ``data`` / ``any`` but raise on
failure like every other. The compiler has no catalog, so it recognises a
failure edge by this handle name. ``tests/pipelines/domain/
test_failure_routes.py`` pins that every ``failure`` output is a failure path.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: The output handle every failure path uses.
FAILURE_HANDLE = "failure"

#: Suffix of the synthetic instance whose output carries a failed node's error.
_FAILURE_SOURCE_SUFFIX = "__failure"


def failure_source_id(instance_id: str) -> str:
    """The synthetic instance id whose ``output.json`` holds ``instance_id``'s error."""
    return f"{instance_id}{_FAILURE_SOURCE_SUFFIX}"


def is_failure_edge(source_handle: str | None) -> bool:
    """True when an edge leaves a node's failure output."""
    return (source_handle or "") == FAILURE_HANDLE


@dataclass(frozen=True)
class UnsupportedFailureRoute:
    """A failure path the compiler cannot express, and why (a short reason code)."""

    source: str
    reason: str
    nodes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FailurePlan:
    """The failure paths of a pipeline.

    ``chains`` maps a failing node to its handler steps in run order. ``region_of``
    maps every handler step to the node whose failure path it is on. Nodes in a
    region run only on that path, so the success graph excludes them.
    """

    chains: dict[str, tuple[str, ...]] = field(default_factory=dict)
    region_of: dict[str, str] = field(default_factory=dict)
    unsupported: tuple[UnsupportedFailureRoute, ...] = ()

    @property
    def is_supported(self) -> bool:
        return not self.unsupported

    @property
    def handler_ids(self) -> frozenset[str]:
        return frozenset(self.region_of)


def plan_failure_routes(
    node_ids: list[str],
    edges: list[tuple[str, str, str]],
    routers: set[str],
    unroutable: set[str] | None = None,
    multi_state: set[str] | None = None,
) -> FailurePlan:
    """Plan every node's failure path.

    Args:
        node_ids: Compiled node ids; their order breaks ties (pass topological order).
        edges: ``(source, source_handle, target)`` triples; others' ids are ignored.
        routers: Nodes compiled as XOR routers (not allowed on a failure path).
        unroutable: Nodes whose failure cannot be routed (container, task-token,
            approval and map nodes have Catch shapes of their own).
        multi_state: Nodes that compile to several states (``map-items``), which
            cannot run as a handler step.

    Returns:
        The :class:`FailurePlan`. A route is unsupported when:

        * ``source_kind`` — the failing node is in ``unroutable``;
        * ``router`` — a step on the path routes (a branch inside a handler);
        * ``handler_kind`` — a step on the path compiles to several states;
        * ``joins_success`` — a step on the path also has an input from the
          success graph, so it is not only a failure step;
        * ``shared`` — a step is on the failure paths of two nodes;
        * ``fails_itself`` — a step on the path has its own failure output wired.
    """
    order = list(dict.fromkeys(node_ids))
    known = set(order)
    rank = {n: i for i, n in enumerate(order)}
    unroutable = unroutable or set()
    multi_state = multi_state or set()

    succ: dict[str, set[str]] = {n: set() for n in order}
    pred: dict[str, set[str]] = {n: set() for n in order}
    failure_targets: dict[str, set[str]] = {}
    for source, handle, target in edges:
        if source not in known or target not in known or source == target:
            continue
        if is_failure_edge(handle):
            failure_targets.setdefault(source, set()).add(target)
            continue
        succ[source].add(target)
        pred[target].add(source)

    def closure(starts: set[str]) -> set[str]:
        seen: set[str] = set()
        stack = list(starts)
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(succ[n])
        return seen

    chains: dict[str, tuple[str, ...]] = {}
    region_of: dict[str, str] = {}
    unsupported: list[UnsupportedFailureRoute] = []
    regions = {s: closure(t) for s, t in failure_targets.items()}

    claimed: dict[str, list[str]] = {}
    for source, region in regions.items():
        for n in region:
            claimed.setdefault(n, []).append(source)

    for source in sorted(regions, key=lambda s: rank[s]):
        region = regions[source]
        problem: UnsupportedFailureRoute | None = None
        if source in unroutable:
            problem = UnsupportedFailureRoute(source, "source_kind")
        elif bad := sorted(region & routers, key=rank.__getitem__):
            problem = UnsupportedFailureRoute(source, "router", tuple(bad))
        elif bad := sorted(region & multi_state, key=rank.__getitem__):
            problem = UnsupportedFailureRoute(source, "handler_kind", tuple(bad))
        elif bad := sorted((n for n in region if len(claimed[n]) > 1), key=rank.__getitem__):
            problem = UnsupportedFailureRoute(source, "shared", tuple(bad))
        elif bad := sorted((n for n in region if n in failure_targets), key=rank.__getitem__):
            problem = UnsupportedFailureRoute(source, "fails_itself", tuple(bad))
        else:
            # Every success-path input of a region step must come from the region.
            # A step also fed by the failing node's success output would run on
            # success too, so it is not a failure-only step.
            outsiders = sorted(
                (n for n in region if pred[n] - region),
                key=rank.__getitem__,
            )
            if outsiders:
                problem = UnsupportedFailureRoute(source, "joins_success", tuple(outsiders))
        if problem:
            unsupported.append(problem)
            continue
        chain = _topological(sorted(region, key=rank.__getitem__), succ, region)
        chains[source] = tuple(chain)
        for n in chain:
            region_of[n] = source

    return FailurePlan(chains=chains, region_of=region_of, unsupported=tuple(unsupported))


def _topological(ordered: list[str], succ: dict[str, set[str]], region: set[str]) -> list[str]:
    """Kahn over ``region`` with ties broken by ``ordered``."""
    rank = {n: i for i, n in enumerate(ordered)}
    indeg = dict.fromkeys(ordered, 0)
    for n in ordered:
        for s in succ[n] & region:
            indeg[s] += 1
    ready = [n for n in ordered if indeg[n] == 0]
    out: list[str] = []
    while ready:
        ready.sort(key=rank.__getitem__)
        n = ready.pop(0)
        out.append(n)
        for s in succ[n] & region:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
    return out


# ---------------------------------------------------------------------------
# Which nodes can be a failing source (mirrors infra.sfn_generator._state_kind)
# ---------------------------------------------------------------------------

#: Execution patterns that compile to a Catch shape other than a plain Lambda Task.
_NON_TASK_PATTERNS = frozenset(
    {"human_approval", "task_token", "agentcore", "ecs_fargate", "aws_batch"}
)
_ROUTING_NODE_TYPES = frozenset({"conditional-branch", "map-items"})


def is_plain_lambda_task(node: object) -> bool:
    """True when ``node`` compiles to a single Lambda Task state.

    Only those can route their failure: their ``Catch`` is the plain one. Mirrors
    ``infra.sfn_generator._state_kind(node) == "task"``.
    """
    from .native_controls import is_native_control  # noqa: PLC0415 — sibling module

    pattern = getattr(node, "execution_pattern", None)
    pattern = str(getattr(pattern, "value", pattern) or "")
    if pattern == "human_approval":
        # A review that does not wait compiles to a plain Lambda Task.
        configuration = getattr(node, "configuration", None) or {}
        return not bool(configuration.get("waitForCompletion", True))
    if pattern in _NON_TASK_PATTERNS:
        return False
    if getattr(node, "node_type", "") in _ROUTING_NODE_TYPES:
        return False
    return not is_native_control(node)


# ---------------------------------------------------------------------------
# Continue mode: the run carries on after a handled failure
# ---------------------------------------------------------------------------

#: ``configuration`` key on the FAILING node: ``"fail"`` (default), ``"continue"`` or
#: ``"end_branch"``.
ON_FAILURE_KEY = "on_failure"
ON_FAILURE_CONTINUE = "continue"
#: In a ``parallelBranches`` stage, a failure (after the step's retries) ends the step's
#: branch: the rest of the branch is skipped, a ``StepFailureHandled`` event
#: (``handling: join_tolerated``) records it, and the run carries on at the stage join.
#: For work that may lag a run (an apply step whose claims the next run re-makes) and
#: must not stop the steps after the stage. See :func:`end_branch_problems`.
ON_FAILURE_END_BRANCH = "end_branch"
#: Join policies under which a step may run without one of its inputs' output
#: (``domain.join_policies.TOLERANT``; spelled here to keep this module dependency-free).
_TOLERANT_JOINS = frozenset({"all_done", "one_success"})


def continues_after_failure(node: object) -> bool:
    configuration = getattr(node, "configuration", None) or {}
    return configuration.get(ON_FAILURE_KEY) == ON_FAILURE_CONTINUE


def ends_branch_on_failure(node: object) -> bool:
    configuration = getattr(node, "configuration", None) or {}
    return configuration.get(ON_FAILURE_KEY) == ON_FAILURE_END_BRANCH


@dataclass(frozen=True)
class ContinueProblem:
    """Why ``source``'s ``on_failure: continue`` cannot compile.

    ``reason``: ``no_failure_output`` (nothing handles the failure), ``routed`` (the
    node routes on its outcome, and a failed run has none), ``strict_successor``
    (``nodes`` run after it on success and need its output: give them a tolerant join
    policy), ``unknown_value``.

    ``end_branch`` reasons: ``end_branch_failure_output`` (the node also has a failure
    output; use ``continue``), ``end_branch_kind`` (not a plain Lambda step),
    ``routed``, ``end_branch_not_in_branch`` (the node is not in a branch of a
    multi-branch parallel stage, so there is no branch to end) and
    ``end_branch_feeds`` (a step after the branch reads the skipped work's output
    through a primary edge, ``nodes``; connect it by an ordering-only edge).
    """

    source: str
    reason: str
    nodes: tuple[str, ...] = ()


def continue_mode_problems(
    nodes: dict[str, object],
    edges: list[tuple[str, str, str]],
    plan: FailurePlan,
    routers: set[str],
) -> list[ContinueProblem]:
    """Check every node that sets ``on_failure``. Shared by validation and the compiler."""
    problems: list[ContinueProblem] = []
    for nid, node in nodes.items():
        configuration = getattr(node, "configuration", None) or {}
        raw = configuration.get(ON_FAILURE_KEY)
        if raw in (None, "", "fail"):
            continue
        if raw == ON_FAILURE_END_BRANCH:
            if nid in plan.chains:
                problems.append(ContinueProblem(nid, "end_branch_failure_output"))
            elif nid in routers:
                problems.append(ContinueProblem(nid, "routed"))
            elif not is_plain_lambda_task(node):
                problems.append(ContinueProblem(nid, "end_branch_kind"))
            continue
        if raw != ON_FAILURE_CONTINUE:
            problems.append(ContinueProblem(nid, "unknown_value"))
            continue
        if nid not in plan.chains:
            problems.append(ContinueProblem(nid, "no_failure_output"))
            continue
        if nid in routers:
            problems.append(ContinueProblem(nid, "routed"))
            continue
        strict = sorted(
            {
                target
                for source, handle, target in edges
                if source == nid
                and not is_failure_edge(handle)
                and target in nodes
                and target not in plan.region_of
                and (getattr(nodes[target], "configuration", None) or {}).get("join_policy")
                not in _TOLERANT_JOINS
            }
        )
        if strict:
            problems.append(ContinueProblem(nid, "strict_successor", tuple(strict)))
    return problems


def end_branch_problems(
    nodes: dict[str, object],
    edges: list[tuple[str, str, bool]],
    regions: tuple[object, ...],
) -> list[ContinueProblem]:
    """Check where each ``on_failure: end_branch`` node sits. Shared by validation and the compiler.

    Args:
        nodes: The compiled nodes by id.
        edges: ``(source, target, is_primary)``.
        regions: The sequential plan's parallel regions
            (``domain.sequential_plan.ParallelRegion``: ``stages`` of branches of ids);
            empty when the pipeline does not run ``parallelBranches``.

    A failure ends the branch, so the node and every node after it in that branch may
    not run; a node outside the branch reached from one of them by a primary edge
    would read a missing ``inputs.data`` (``end_branch_feeds``).
    """
    branch_of: dict[str, tuple[str, ...]] = {}
    for region in regions:
        for stage in getattr(region, "stages", ()):
            if len(stage) < 2:
                continue
            for branch in stage:
                for nid in branch:
                    branch_of[nid] = tuple(branch)
    problems: list[ContinueProblem] = []
    for nid in sorted(nodes):
        if not ends_branch_on_failure(nodes[nid]):
            continue
        branch = branch_of.get(nid)
        if branch is None:
            problems.append(ContinueProblem(nid, "end_branch_not_in_branch"))
            continue
        skipped = set(branch[branch.index(nid) :])
        fed = sorted(
            {
                target
                for source, target, primary in edges
                if primary and source in skipped and target in nodes and target not in branch
            }
        )
        if fed:
            problems.append(ContinueProblem(nid, "end_branch_feeds", tuple(fed)))
    return problems
