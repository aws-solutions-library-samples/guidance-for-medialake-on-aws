"""Join policies — when a step with several inputs runs. Pure domain logic, no AWS.

By default a step runs only when every input succeeded (``all_success``): a failed
input fails the run before the step is reached. A node's ``configuration.join_policy``
can say otherwise (Airflow's trigger rules, the plan's item 8):

``all_success``
    Every input succeeded. The default; compiles to nothing extra.
``all_done``
    Every input finished, succeeded or failed. Its inputs CONTINUE ON FAILURE.
``one_success``
    At least one input succeeded. Its inputs continue on failure, and the step is
    preceded by a check that at least one of them wrote its output.
``none_failed_min_one_success``
    No input failed and at least one ran: the rejoin after a branch, where the
    untaken branch never ran. Failures still fail the run; only the check is added.

"Continue on failure" is a property of the INPUT step, so it is allowed only when
every step that input feeds tolerates its failure; otherwise the failure would leave a
non-tolerant step without data it requires. A tolerated failure leaves no
``output.json``: the joining step's inputs simply lack it, and a ``{{nodes.<it>…}}``
reference needs a ``?? default``.

The check reads S3 (``ListObjectsV2`` on the input's ``output.json`` key, under the
pipeline role's tenant-scoped ``s3:ListBucket``), so it works for every node runtime and
needs no middleware change. The compiler (``infra.sfn_generator._attach_joins``) and
validation (``PIPE_027``) both use :func:`plan_joins`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .failure_routes import continues_after_failure, is_failure_edge, is_plain_lambda_task
from .native_controls import is_native_control

__all__ = [
    "JOIN_POLICY_KEY",
    "JoinPlan",
    "JoinPolicy",
    "UnsupportedJoin",
    "join_policy_of",
    "plan_joins",
]

JOIN_POLICY_KEY = "join_policy"


class JoinPolicy(StrEnum):
    ALL_SUCCESS = "all_success"
    ALL_DONE = "all_done"
    ONE_SUCCESS = "one_success"
    NONE_FAILED_MIN_ONE_SUCCESS = "none_failed_min_one_success"


#: Policies whose inputs continue on failure.
TOLERANT = frozenset({JoinPolicy.ALL_DONE, JoinPolicy.ONE_SUCCESS})
#: Policies that check, before the step, that at least one input wrote its output.
CHECKED = frozenset({JoinPolicy.ONE_SUCCESS, JoinPolicy.NONE_FAILED_MIN_ONE_SUCCESS})

_MAP_ITEMS = "map-items"


def join_policy_of(node: Any) -> JoinPolicy | None:
    """The node's policy; ``ALL_SUCCESS`` when unset; ``None`` for an unknown value."""
    raw = (getattr(node, "configuration", None) or {}).get(JOIN_POLICY_KEY)
    if raw in (None, ""):
        return JoinPolicy.ALL_SUCCESS
    try:
        return JoinPolicy(str(raw))
    except ValueError:
        return None


@dataclass(frozen=True)
class UnsupportedJoin:
    """Why a join policy cannot compile. ``nodes`` are the inputs at fault, if any."""

    join: str
    reason: str
    nodes: tuple[str, ...] = ()


@dataclass(frozen=True)
class JoinPlan:
    #: join id → the input ids whose output the check looks for, in edge order.
    checks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Input ids compiled to continue on failure.
    continue_on_failure: frozenset[str] = frozenset()
    unsupported: tuple[UnsupportedJoin, ...] = ()


def plan_joins(
    nodes: list[Any],
    edges: list[tuple[str, str, str]],
    routers: set[str],
) -> JoinPlan:
    """Plan every non-default join.

    Args:
        nodes: The compiled nodes (no triggers, no map processors).
        edges: ``(source, source_handle, target)``, failure edges included (their
            targets may lie outside ``nodes``); other edges outside ``nodes`` are ignored.
        routers: Ids compiled as Choice routers.

    Unsupported (``UnsupportedJoin.reason``):

    * ``unknown_policy`` — not one of :class:`JoinPolicy`;
    * ``no_inputs`` — a checked or tolerant policy on a step nothing feeds;
    * ``join_kind`` — a ``map-items`` step (several states) cannot be preceded by a check;
    * ``input_kind`` — a tolerant join's input is not a plain Lambda step (a router, a
      review, a container, a control) and cannot continue on failure;
    * ``input_has_failure_output`` — that input routes its failure to a failure output;
    * ``input_feeds_others`` — that input also feeds a step that needs it to succeed.
    """
    by_id = {str(n.instance_id): n for n in nodes}
    policies = {nid: join_policy_of(n) for nid, n in by_id.items()}
    inbound: dict[str, list[str]] = {nid: [] for nid in by_id}
    targets: dict[str, set[str]] = {nid: set() for nid in by_id}
    failure_sources: set[str] = set()
    for source, handle, target in edges:
        # A failure edge's target is a failure-output step, not in ``nodes``.
        if is_failure_edge(handle):
            if source in by_id:
                failure_sources.add(source)
            continue
        if source not in by_id or target not in by_id:
            continue
        if source not in inbound[target]:
            inbound[target].append(source)
        targets[source].add(target)

    def resolved_inputs(nid: str, trail: frozenset[str] = frozenset()) -> list[str]:
        out: list[str] = []
        for up in inbound[nid]:
            if is_native_control(by_id[up]) and up not in trail:
                out.extend(u for u in resolved_inputs(up, trail | {up}) if u not in out)
            elif up not in out:
                out.append(up)
        return out

    checks: dict[str, tuple[str, ...]] = {}
    continuing: set[str] = set()
    problems: list[UnsupportedJoin] = []
    for nid in by_id:
        policy = policies[nid]
        if policy is None:
            problems.append(UnsupportedJoin(nid, "unknown_policy"))
            continue
        if policy is JoinPolicy.ALL_SUCCESS:
            continue
        if not inbound[nid]:
            problems.append(UnsupportedJoin(nid, "no_inputs"))
            continue
        if policy in CHECKED and by_id[nid].node_type == _MAP_ITEMS:
            problems.append(UnsupportedJoin(nid, "join_kind"))
            continue
        if policy in TOLERANT:
            direct = inbound[nid]
            bad_kind = [u for u in direct if not is_plain_lambda_task(by_id[u]) or u in routers]
            if bad_kind:
                problems.append(UnsupportedJoin(nid, "input_kind", tuple(bad_kind)))
                continue
            # An input whose failure output CONTINUES (domain.failure_routes) already
            # carries on after failing; its failure path, not a join Catch, owns that.
            routed = [
                u for u in direct if u in failure_sources and not continues_after_failure(by_id[u])
            ]
            if routed:
                problems.append(UnsupportedJoin(nid, "input_has_failure_output", tuple(routed)))
                continue
            strict = sorted(
                {t for u in direct for t in targets[u] if policies.get(t) not in TOLERANT}
            )
            if strict:
                problems.append(UnsupportedJoin(nid, "input_feeds_others", tuple(strict)))
                continue
            continuing.update(u for u in direct if u not in failure_sources)
        if policy in CHECKED:
            ups = resolved_inputs(nid)
            if ups:
                checks[nid] = tuple(ups)
    return JoinPlan(
        checks=checks, continue_on_failure=frozenset(continuing), unsupported=tuple(problems)
    )
