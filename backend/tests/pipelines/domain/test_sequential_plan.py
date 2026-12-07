"""Unit tests for :func:`domain.sequential_plan.plan_sequential`.

The compiled behaviour (every path through the generated state machine) is checked in
``tests/pipelines/infra/test_sfn_routing_characterization.py``; these pin the plan
itself on small graphs.
"""

from __future__ import annotations

from domain.sequential_plan import START, plan_sequential


def _plan(ids: str, edges: str, routers: str = ""):
    pairs = [tuple(e.split(">")) for e in edges.split()] if edges else []
    return plan_sequential(ids.split(), pairs, set(routers.split()))


def test_linear_chain_needs_no_overrides() -> None:
    plan = _plan("a b c", "a>b b>c", routers="b")
    assert plan.is_supported
    assert plan.start == "a"
    assert plan.next_of == {}


def test_fan_out_to_a_join_is_ordered_then_joins() -> None:
    plan = _plan("cb a p q j d", "cb>a cb>d a>p a>q p>j q>j d>j", routers="cb")
    assert plan.is_supported
    assert plan.next_of == {"a": "p", "p": "q", "q": "j"}


def test_fan_out_of_leaves_ends_the_run() -> None:
    plan = _plan("cb a p q d", "cb>a cb>d a>p a>q", routers="cb")
    assert plan.next_of == {"a": "p", "p": "q", "q": None}


def test_nested_fan_out_is_ordered_topologically() -> None:
    plan = _plan("cb a b c d e j z", "cb>a cb>z a>b a>c b>d b>e d>j e>j c>j", routers="cb")
    assert plan.is_supported
    order = ["a"]
    while plan.next_of.get(order[-1]):
        order.append(plan.next_of[order[-1]])
    assert order[0] == "a" and order[-1] == "j"
    assert set(order) == {"a", "b", "c", "d", "e", "j"}
    for before, after in [("b", "d"), ("b", "e"), ("d", "j"), ("e", "j"), ("c", "j")]:
        assert order.index(before) < order.index(after)


def test_side_chain_runs_before_the_branch() -> None:
    plan = _plan("src s1 s2 cb x y", "src>s1 s1>s2 src>cb cb>x cb>y", routers="cb")
    assert plan.next_of == {"src": "s1", "s1": "s2", "s2": "cb"}


def test_independent_entry_runs_first() -> None:
    plan = _plan("r1 r2 cb x y", "r1>cb cb>x cb>y", routers="cb")
    assert plan.start == "r2"
    assert plan.next_of == {"r2": "r1"}


def test_entries_that_join_before_the_branch() -> None:
    plan = _plan("a b cb x y", "a>cb b>cb cb>x cb>y", routers="cb")
    assert plan.start == "a"
    assert plan.next_of == {"a": "b", "b": "cb"}


def test_transitive_edge_is_one_branch() -> None:
    # src→a→b plus src→b: b post-dominates src, so the region is {a}.
    plan = _plan("cb src a b z", "cb>src cb>z src>a a>b src>b", routers="cb")
    assert plan.is_supported
    assert plan.next_of == {"src": "a", "a": "b"}


def test_two_routers_in_parallel_are_unsupported() -> None:
    plan = _plan("src c1 c2 x1 y1 x2 y2", "src>c1 src>c2 c1>x1 c1>y1 c2>x2 c2>y2", "c1 c2")
    assert not plan.is_supported
    assert [(u.source, u.targets) for u in plan.unsupported] == [("src", ("c1", "c2"))]


def test_side_chain_entered_from_a_branch_is_unsupported() -> None:
    plan = _plan("src a cb x j", "src>a src>cb a>j cb>x cb>j", routers="cb")
    assert [u.source for u in plan.unsupported] == ["src"]


def test_two_entries_that_each_reach_a_router_are_unsupported() -> None:
    plan = _plan("r1 r2 c1 c2 x y z w", "r1>c1 r2>c2 c1>x c1>y c2>z c2>w", routers="c1 c2")
    assert [u.source for u in plan.unsupported] == [START]


def test_router_fan_out_is_left_to_the_choice() -> None:
    plan = _plan("cb x y z", "cb>x cb>y cb>z", routers="cb")
    assert plan.is_supported and plan.next_of == {}


def test_empty_graph() -> None:
    plan = plan_sequential([], [], set())
    assert plan.start is None and plan.is_supported


# ---------------------------------------------------------------------------
# Parallel regions (settings.parallelBranches)
# ---------------------------------------------------------------------------


def _parallel(ids: str, edges: str, routers: str = ""):
    pairs = [tuple(e.split(">")) for e in edges.split()] if edges else []
    return plan_sequential(ids.split(), pairs, set(routers.split()), parallel=True)


def test_flag_off_keeps_the_serial_plan() -> None:
    ids, edges = "cb a p q j d", "cb>a cb>d a>p a>q p>j q>j d>j"
    serial = _plan(ids, edges, routers="cb")
    assert serial.regions == ()
    assert serial.next_of == {"a": "p", "p": "q", "q": "j"}


def test_fan_out_becomes_one_parallel_stage() -> None:
    plan = _parallel("cb a p q j d", "cb>a cb>d a>p a>q p>j q>j d>j", routers="cb")
    assert plan.is_supported
    (region,) = plan.regions
    assert (region.fork, region.join) == ("a", "j")
    assert region.stages == ((("p",), ("q",)),)
    assert "p" not in plan.next_of and "q" not in plan.next_of


def test_a_router_and_its_diamond_stay_in_one_branch() -> None:
    plan = _parallel(
        "f r x y m z j",
        "f>r f>z r>x r>m x>y y>m m>j z>j",
        routers="r",
    )
    (region,) = plan.regions
    assert region.stages == ((("r", "x", "y", "m"), ("z",)),)


def test_transitive_edges_add_no_stage() -> None:
    # a>c beside a>b>c is ordering only: the chain is one branch.
    plan = _parallel("cb f a b c z j", "cb>f f>a f>z a>b b>c a>c c>j z>j", routers="cb")
    (region,) = plan.regions
    assert region.stages == ((("a", "b", "c"), ("z",)),)


def test_stages_follow_the_longest_path() -> None:
    # s feeds p and q; t waits on q and on u (a direct child of f).
    plan = _parallel(
        "cb f s u p q t j",
        "cb>f f>s f>u s>p s>q q>t u>t p>j t>j",
        routers="cb",
    )
    (region,) = plan.regions
    assert region.stages == (
        (("s",), ("u",)),
        (("p",), ("q",)),
        (("t",),),
    )


def test_a_diamond_entered_from_outside_is_not_parallelised() -> None:
    # x sits inside r's diamond but a also feeds it: no unit, so no region,
    # and the serial rules report the fan-out as before.
    plan = _parallel("cb f r a x j", "cb>f f>r f>a r>x r>j a>x x>j", routers="cb r")
    assert plan.regions == ()
    assert not plan.is_supported


def test_no_node_is_in_two_branches() -> None:
    plan = _parallel(
        "cb f a b c d e j",
        "cb>f f>a f>b a>c b>c a>d d>e c>j e>j",
        routers="cb",
    )
    (region,) = plan.regions
    seen = [n for stage in region.stages for branch in stage for n in branch]
    assert len(seen) == len(set(seen)) == 5
