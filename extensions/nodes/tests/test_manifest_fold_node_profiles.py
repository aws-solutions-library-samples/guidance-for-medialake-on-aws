"""A node that folds a map manifest does N items' work in ONE invocation.

`identity-apply` was authored one-decision-per-invocation and given the `API` profile —
35 seconds, which is generous for three governed HTTP calls. It also has a FAN-OUT mode
that reads a `map-items` manifest and applies EVERY decision the fan-out produced, and
that mode was left on the same budget.

The mismatch was unobservable until the callbacks reached it. Before that fix the fold
found no decisions in any chunk, skipped all of them, and returned in under a second — so
the 35 seconds was never tested against the work the mode actually does. With decisions
flowing, 33 reviews at roughly a second each (mint, promote, verify) ran 28 of them and
was killed with "Node approaching Lambda timeout (< 8s remaining)". 26 identities were
fully named and 2 were left promoted-but-unverified: a torn write across a Lambda
boundary, which is the shape of failure a too-small budget produces on a node that loops.

`BACKGROUND` (5 minutes) is what the sibling fold node `appearance-identify` already uses,
and it covers the fan-out ceiling: `max_reviews_per_run` maxes at 200, which at the
measured ~1s per decision is ~200s.

Kept as a standing check rather than a one-line manifest edit, because "this node loops
over a manifest" is a property of several nodes and the budget is easy to inherit from
whichever sibling was copied.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

NODES_ROOT = Path(__file__).resolve().parents[1]

#: Profiles and the wall-clock they allow, from `infra/constructs/compute/lambda_profiles`.
PROFILE_TIMEOUT_SECONDS = {
    "API": 35,
    "API_PARALLEL": 35,
    "BACKGROUND": 300,
    "HEAVY": 900,
}

#: Nodes whose handler reads a `map-items` manifest and processes every chunk in one go.
FOLD_NODES = ["identity-apply", "appearance-identify"]

#: The shortest budget a fold node may hold. An API profile is for ONE unit of work.
MIN_FOLD_TIMEOUT_SECONDS = PROFILE_TIMEOUT_SECONDS["BACKGROUND"]


def _manifest(node: str) -> dict:
    path = NODES_ROOT / node / "1.0.0" / "node-manifest.json"
    assert path.exists(), f"no manifest for {node}"
    return json.loads(path.read_text(encoding="utf-8"))


def _handler_source(node: str) -> str:
    path = NODES_ROOT / node / "1.0.0" / "src" / "handler.py"
    assert path.exists(), f"no handler for {node}"
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("node", FOLD_NODES)
def test_the_node_really_does_fold_a_manifest(node: str) -> None:
    """Keeps the list honest: if a node stops folding, this test should be told to stop
    demanding a long budget for it rather than silently guarding nothing."""
    assert "mapManifestUri" in _handler_source(node)


@pytest.mark.parametrize("node", FOLD_NODES)
def test_a_fold_node_is_not_on_an_api_budget(node: str) -> None:
    profile = _manifest(node)["compute"]["profile"]
    assert profile not in {"API", "API_PARALLEL"}, (
        f"{node} applies every item of a map fan-out in one invocation; on {profile} "
        "(35s) it processed 28 of 33 decisions and was killed mid-loop, leaving "
        "identities promoted but unverified"
    )


@pytest.mark.parametrize("node", FOLD_NODES)
def test_a_fold_node_has_room_for_the_whole_fan_out(node: str) -> None:
    profile = _manifest(node)["compute"]["profile"]
    assert PROFILE_TIMEOUT_SECONDS[profile] >= MIN_FOLD_TIMEOUT_SECONDS


@pytest.mark.parametrize("node", FOLD_NODES)
def test_the_declared_timeout_matches_the_profile(node: str) -> None:
    """A manifest timeout above the profile's ceiling is silently capped, and one below it
    leaves budget unused — either way the declared number stops being the real one."""
    manifest = _manifest(node)
    assert (
        manifest["compute"]["timeout_seconds"]
        == PROFILE_TIMEOUT_SECONDS[manifest["compute"]["profile"]]
    )


def test_the_blocking_review_fan_out_fits_the_budget_it_now_has() -> None:
    """The ceiling is a published template variable, so the arithmetic can be checked
    rather than asserted by eye: 200 reviews at ~1s of governed calls each must fit.
    """
    ceiling = 200  # `max_reviews_per_run` maximum, person-identity-review-pipeline 1.1.0
    seconds_per_decision = 1.0  # measured: 28 decisions inside a 35s budget
    budget = PROFILE_TIMEOUT_SECONDS[_manifest("identity-apply")["compute"]["profile"]]
    assert ceiling * seconds_per_decision <= budget
