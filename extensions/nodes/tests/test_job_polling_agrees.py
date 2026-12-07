"""``polling.py`` exists twice — both fan-out workers must wait identically.

``transcribe-window`` and ``segment-window`` each submit their own async Models job and poll it
to a terminal state, because ``map-items``' processor is a single Lambda-backed node and the
sanctioned ``wait-for-async-job`` cannot be one (see the module's own docstring). Neither node
can import the other: a node is packaged as its own Lambda zip from its own ``src/``, so the
file is duplicated.

**Why a drift here is invisible rather than loud.** Both copies would still poll and still
return; they would just disagree about the budget, about which statuses are terminal, or about
which failures are worth another attempt. A transcribe fan-out that retries a clock skew while
a VAD fan-out treats the same skew as fatal is a pipeline that fails intermittently on one
stage and not the other, with nothing in either output saying why. The transient markers in
particular were derived from a measured fault — this deployment intermittently signs requests
minutes in the future — and are the difference between a run that recovers and one that does
not.

So this compares the two files BYTE FOR BYTE. Anything narrower would let the budget arithmetic
or the failure-detail extraction diverge while the constants still matched, and the extraction
is the half that decides whether a failure is classifiable at all.

"""

from __future__ import annotations

import ast
from pathlib import Path

_NODES_ROOT = Path(__file__).resolve().parent.parent


def _newest_version_dir(node: str) -> Path:
    """The highest-semver release of ``node`` — the copy a new pipeline would deploy."""
    versions = [
        child
        for child in (_NODES_ROOT / node).iterdir()
        if child.is_dir() and all(part.isdigit() for part in child.name.split("."))
    ]
    assert versions, f"no version directories under {_NODES_ROOT / node}"
    return max(versions, key=lambda child: tuple(int(part) for part in child.name.split(".")))


_TRANSCRIBE = _newest_version_dir("transcribe-window") / "src/polling.py"
_SEGMENT = _newest_version_dir("segment-window") / "src/polling.py"


def test_both_copies_exist() -> None:
    """Guard the paths — a rename would otherwise make every assertion below vacuous."""
    assert _TRANSCRIBE.is_file(), f"missing {_TRANSCRIBE}"
    assert _SEGMENT.is_file(), f"missing {_SEGMENT}"


def test_the_two_copies_are_identical() -> None:
    transcribe = _TRANSCRIBE.read_text(encoding="utf-8")
    segment = _SEGMENT.read_text(encoding="utf-8")
    assert transcribe == segment, (
        "transcribe-window and segment-window carry different copies of polling.py. The two "
        "fan-outs would then wait on their jobs differently — a different budget, a different "
        "terminal-status vocabulary, or a different view of which failures are retryable — so "
        "one stage would recover from a transient fault the other treats as fatal, with "
        "nothing in either output saying why. Copy the file rather than editing one side, or "
        "move it into the node-middleware layer and import it in both."
    )


def _module_constants(path: Path) -> dict[str, object]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, object] = {}
    for node in tree.body:
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
        if target and target.isupper() and node.value is not None:
            try:
                found[target] = ast.literal_eval(node.value)
            except ValueError:
                continue
    return found


def test_the_measured_constants_are_the_measured_values() -> None:
    """A second, narrower assertion so a failure says WHICH number moved.

    The byte comparison catches everything, but its message cannot tell you that the wait
    budget went from 780 to 900 — and that is the change most likely to be made on purpose, by
    someone who has not read that it sits under the node's 870 s timeout so that THIS refusal
    is what an operator sees rather than a SIGALRM.
    """
    constants = _module_constants(_TRANSCRIBE)

    assert constants["DEFAULT_MAX_WAIT_SECONDS"] == 780.0
    assert constants["DEFAULT_POLL_INTERVAL_SECONDS"] == 10.0
    assert "signature not yet current" in constants["TRANSIENT_FAILURE_MARKERS"]
    assert "throttl" in constants["TRANSIENT_FAILURE_MARKERS"]


def test_the_wait_budget_stays_under_both_nodes_timeouts() -> None:
    """The budget only works if the node outlives it, and both nodes are 870 s.

    A node timeout lowered without lowering the budget turns a diagnosable refusal — which
    names the outstanding jobs and their statuses — into a SIGALRM that names nothing.
    """
    import json

    budget = _module_constants(_TRANSCRIBE)["DEFAULT_MAX_WAIT_SECONDS"]
    for node in ("transcribe-window", "segment-window"):
        manifest = json.loads(
            (_newest_version_dir(node) / "node-manifest.json").read_text(encoding="utf-8")
        )
        timeout = manifest["compute"]["timeout_seconds"]
        assert timeout > budget, (
            f"{node}'s timeout is {timeout}s against polling.py's {budget}s wait budget. The "
            "budget must expire first, or the node is killed mid-wait and the failure says "
            "nothing about which job was outstanding."
        )
