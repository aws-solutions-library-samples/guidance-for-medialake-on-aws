"""LayerBuildStack must deploy after CoreStack, or a greenfield deploy dies at stack 2.

Found by deploying to a fresh account, twice, by two people independently — and by
nothing else.

`LayerBuildStack` owns `LayerStorage/LayerArtifactBucket`. `ServerAccessLoggingAspect`
points every bucket's S3 server access logs at the CENTRALIZED logs bucket that
`CoreStack` creates, and it resolves that bucket by **deterministic name** (the naming
convention / SSM lookup) rather than by CloudFormation reference. That is a deliberate
convention — the repo avoids cross-stack exports — but it means **CDK cannot see the
dependency**, so `cdk deploy --all --concurrency N` is free to schedule the two stacks
in parallel.

On an account that already holds the logs bucket, nothing happens; that is why this hid
for so long, since every long-lived environment predates access logging. On a FRESH
account the bucket create fails with *"The target bucket for logging does not exist"*,
`LayerBuildStack` rolls back, and `cdk deploy` abandons the 40+ stacks queued behind it.
The whole deploy is lost to an ordering CDK was never told about, and **nothing alarms** —
the failure looks like an S3 problem, not a graph problem.

It was fixed twice, on the same day, by two people who each hit it (`31929206f` and
`e4546d79a`), leaving a duplicated `add_dependency` call and zero tests. The duplication
is now consolidated, which is exactly why this file exists: the edge is invisible to CDK
and to `cdk synth`, so a future reader tidying "a redundant line" removes the only thing
standing between a fresh account and a 40-stack failure.

This is an ordering property, so it is asserted on the DEPENDENCY GRAPH rather than a
synthesized template — a template assertion cannot see "these two stacks may run
concurrently", which is precisely the defect. Parsed out of `app.py` rather than by
synthesizing: a full synth of 45 stacks takes minutes and needs AWS context, while the
property under test is a single statement in that file. Same approach, and the same class
of bug, as `test_seeder_consumer_ordering.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_APP = _INFRA / "app.py"


def _dependency_graph() -> dict[str, set[str]]:
    """`{stack_variable: {stacks it depends on}}`, read from ``app.py``."""
    source = _APP.read_text(encoding="utf-8")
    graph: dict[str, set[str]] = {}
    for match in re.finditer(r"(\w+_stack)\.add_dependency\((\w+_stack)\)", source):
        graph.setdefault(match.group(1), set()).add(match.group(2))
    return graph


def _reaches(graph: dict[str, set[str]], start: str, target: str) -> bool:
    """Whether ``start`` depends on ``target``, directly or transitively."""
    seen: set[str] = set()

    def walk(node: str) -> bool:
        if node in seen:
            return False
        seen.add(node)
        return any(dep == target or walk(dep) for dep in graph.get(node, ()))

    return walk(start)


@pytest.fixture(scope="module")
def graph() -> dict[str, set[str]]:
    parsed = _dependency_graph()
    # Anti-vacuity: a regex that stopped matching would make every row below pass.
    assert len(parsed) > 10, f"only parsed {len(parsed)} stacks from app.py — regex drifted"
    return parsed


class TestTheLoggingDestinationExistsFirst:
    def test_layer_build_depends_on_core(self, graph):
        assert _reaches(graph, "layer_build_stack", "core_stack"), (
            "LayerBuildStack must depend on CoreStack. Its artifact bucket logs to the "
            "centralized logs bucket CoreStack creates, resolved BY NAME — so CDK sees "
            "no edge, schedules them concurrently, and on a fresh account the bucket "
            'create fails with "The target bucket for logging does not exist", rolling '
            "back LayerBuildStack and abandoning every stack queued behind it."
        )

    def test_the_edge_is_declared_exactly_once(self):
        """Two independent fixes for the same outage both landed (31929206f,
        e4546d79a), leaving a duplicate call. `add_dependency` is idempotent so it was
        harmless, but a reader cannot tell a deliberate duplicate from merge debris —
        and 'cleaning up' the wrong one of two identical lines is how the edge gets
        deleted entirely."""
        source = _APP.read_text(encoding="utf-8")
        count = source.count("layer_build_stack.add_dependency(core_stack)")
        assert count == 1, (
            f"found {count} `layer_build_stack.add_dependency(core_stack)` statements; "
            "expected exactly 1. Consolidate rather than deleting — removing the edge "
            "breaks every greenfield deploy."
        )

    def test_the_dependency_graph_stays_acyclic_across_this_edge(self, graph):
        """The fix is only available because CoreStack does not reach LayerBuildStack.
        An edge that closes the loop must fail here, not at `cdk synth`."""
        assert not _reaches(graph, "core_stack", "layer_build_stack"), (
            "CoreStack now reaches LayerBuildStack, which makes the logging-ordering "
            "dependency a CYCLE. Break one of the two paths."
        )

    def test_no_stack_depends_on_itself(self, graph):
        for stack in graph:
            assert not _reaches(graph, stack, stack), f"{stack} is in a dependency cycle"


class TestTheFixsAssumptionsStillHold:
    """If the bucket or the aspect moves, the dependency above protects nothing."""

    def test_the_centralized_logs_bucket_is_created_in_core(self):
        core = (_INFRA / "stacks" / "core_stack.py").read_text(encoding="utf-8")
        assert "CentralizedLogsBucket" in core, (
            "The centralized logs bucket is no longer created in CoreStack, so ordering "
            "LayerBuildStack after CoreStack no longer guarantees the destination exists."
        )

    def test_layer_build_still_owns_the_logged_bucket(self):
        """The bucket that actually failed the greenfield deploy was
        `LayerStorage/LayerArtifactBucket` — declared in the LayerStorage CONSTRUCT and
        wired into LayerBuildStack, not inline in the stack. Assert both halves, because
        the dependency protects a bucket in a stack and either half can move."""
        construct = (_INFRA / "constructs" / "compute" / "layer_storage.py").read_text(
            encoding="utf-8"
        )
        assert "LayerArtifactBucket" in construct, (
            "LayerArtifactBucket is no longer declared in constructs/compute/layer_storage.py "
            "— re-derive which construct owns the first centrally-logged bucket."
        )
        stack = (_INFRA / "stacks" / "layer_build_stack.py").read_text(encoding="utf-8")
        assert "LayerStorageConstruct" in stack, (
            "LayerBuildStack no longer instantiates LayerStorageConstruct, so ordering it "
            "after CoreStack no longer protects that bucket. Point this test at whichever "
            "stack now owns it."
        )

    def test_the_aspect_resolves_the_destination_by_name_not_by_reference(self):
        """This is WHY the edge has to be declared by hand. If the aspect ever takes a
        real bucket reference, CDK infers the edge itself and this whole file (plus the
        manual dependency) becomes redundant — which is worth noticing deliberately
        rather than leaving two mechanisms in place."""
        aspect = (_INFRA / "constructs" / "access_logging.py").read_text(encoding="utf-8")
        assert "destination_bucket_name" in aspect, (
            "ServerAccessLoggingAspect no longer sets destination_bucket_name. If it now "
            "passes a bucket REFERENCE, CDK derives the ordering itself and the manual "
            "add_dependency in app.py can be retired — verify, then update both."
        )
