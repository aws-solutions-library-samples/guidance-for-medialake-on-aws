"""A synchronous CodeBuild waiter is a deploy that can abort on a slow build.

``CodeBuildTriggerConstruct`` has two modes. ``timeout_minutes`` polls inside the
trigger Lambda, so its wait is capped at Lambda's 900-second ceiling — the construct
refuses anything above 15 at synth. ``wait_timeout_minutes`` waits through the
Provider framework's state machine instead, bounded by an hour.

**Why this file exists.** ``PipelineNodeBuildTrigger`` was synchronous at
``timeout_minutes=15`` while its own project was allowed ``build_timeout_minutes=30``
— a waiter that could not outlast the build it was waiting for. The node catalog grew
(Rust/Java echo nodes plus a second architecture's image build), the zip build reached
**15m04s**, and the waiter gave up **23 seconds before the build succeeded**. The
stack rolled back over a build that worked.

That would be merely annoying if it were self-contained. It is not: the aborted deploy
left ApiStack having already published a Lambda version, and the *next* deploy
deadlocked on ``AlreadyExists`` because Lambda de-duplicates ``PublishVersion`` on code
and description. One slow build cost two stacks and a manual alias/version repair. So
the cost of a sync waiter is not "one stack retries", it is "an aborted deploy can
poison an unrelated stack".

**What this asserts.** Every ``CodeBuildTriggerConstruct`` call site either waits
asynchronously or appears in :data:`_SYNC_WAITERS` with a reason. That does not force a
migration — it makes each remaining synchronous waiter a recorded decision rather than a
default nobody revisited, and it fails when a new one is added silently.

Source-level rather than template-level on purpose: the mode is chosen by which keyword
the call site passes, and both modes render a working custom resource, so a synthesized
template cannot distinguish "waits 15 minutes" from "waits an hour".
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_INFRA_ROOT = pathlib.Path(__file__).resolve().parents[1]

#: Call sites still waiting synchronously, each with why that is acceptable.
#:
#: Acceptable means one of: the build is bounded by something other than its own work
#: (a layer's dependency set, a single container), or it has never approached the
#: ceiling AND its project timeout is inside it. A build whose project timeout exceeds
#: 15 minutes does NOT belong here — that pairing is the exact contradiction that
#: produced the incident above.
_SYNC_WAITERS: dict[str, str] = {
    # Layer builds: pip-installing one layer's dependency set. Historically minutes,
    # and each is a single independent project rather than a catalog that grows with
    # the node count.
    "layer_build_stack.py": "one layer's pip install per project; measured in minutes",
    "connector_build_stack.py": (
        "connector layer + per-version connector builds, all on Lambda compute, which "
        "caps a build at 15 minutes itself"
    ),
    "node_build_stack.py": "one project, TimeoutInMinutes = NodeLambdaBuild.BUILD_TIMEOUT_MINUTES (15)",
    "automated_ui_deployment.py": "one UI build, project TimeoutInMinutes 15",
    # NOTE — four entries left this list when the async conversions landed, and
    # `test_the_allowlist_has_no_stale_entries` is what required their removal:
    #
    # * `onnx_runtime_stack.py` and `audio_models_stack.py` — both call sites passed
    #   `wait_timeout_minutes`; a cold account's artifact staging crossed the synchronous
    #   ceiling and took the downstream stacks down with it. `audio_models_stack.py` and
    #   its audio artifact build trigger are gone since task 1.9 (runtime-models-
    #   huggingface); SageMaker bundles are staged by the runtime build path.
    # * `pipeline_node_build_stack.py` — all four of its call sites are async now. The
    #   entry survived on the reasoning that `PipelineTriggerBuildTrigger` was still
    #   synchronous, and that one moved too.
    # * `agents_service.py` — no longer constructs a `CodeBuildTriggerConstruct` at all,
    #   so there was nothing left for the allowlist to describe.
}


def _call_sites() -> list[tuple[pathlib.Path, ast.Call]]:
    """Every ``CodeBuildTriggerConstruct(...)`` call in the infra tree."""
    found: list[tuple[pathlib.Path, ast.Call]] = []
    for path in sorted(_INFRA_ROOT.rglob("*.py")):
        if "/tests/" in str(path) or "/.venv/" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a broken file fails elsewhere
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "id", None) or getattr(func, "attr", None)
            if name == "CodeBuildTriggerConstruct":
                found.append((path, node))
    return found


def _props_call(node: ast.Call) -> ast.Call | None:
    """The ``CodeBuildTriggerProps(...)`` passed as ``props=``."""
    for kw in node.keywords:
        if kw.arg == "props" and isinstance(kw.value, ast.Call):
            return kw.value
    return None


def test_every_trigger_call_site_was_found() -> None:
    """A source scan that finds nothing passes forever."""
    sites = _call_sites()
    assert len(sites) >= 10, f"expected the known trigger call sites, found {len(sites)}"


@pytest.mark.parametrize("path,node", _call_sites(), ids=lambda v: getattr(v, "name", ""))
def test_a_synchronous_waiter_is_declared(path: pathlib.Path, node: ast.Call) -> None:
    props = _props_call(node)
    if props is None:
        pytest.skip("not a keyword `props=` call site; nothing to classify")

    kwargs = {kw.arg for kw in props.keywords if kw.arg}
    if "wait_timeout_minutes" in kwargs:
        return  # asynchronous: bounded by the state machine, not by Lambda.

    assert "timeout_minutes" in kwargs, (
        f"{path.name}:{node.lineno} passes neither waiter mode; the construct would "
        "default to a synchronous 15-minute wait without saying so"
    )
    assert path.name in _SYNC_WAITERS, (
        f"{path.name}:{node.lineno} waits SYNCHRONOUSLY, capped at Lambda's 15-minute "
        "ceiling. A build that outgrows that budget does not just fail its own stack — "
        "it aborts the deploy, and an abort after a Lambda version has been published "
        "deadlocks the NEXT deploy on `AlreadyExists`. Either pass "
        "`wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES`, or add this file to "
        "`_SYNC_WAITERS` with the reason its build cannot approach 15 minutes."
    )


def test_the_allowlist_has_no_stale_entries() -> None:
    """An allowlist that outlives its call sites stops describing the code."""
    files_with_sync = set()
    for path, node in _call_sites():
        props = _props_call(node)
        if props is None:
            continue
        kwargs = {kw.arg for kw in props.keywords if kw.arg}
        if "wait_timeout_minutes" not in kwargs:
            files_with_sync.add(path.name)

    stale = set(_SYNC_WAITERS) - files_with_sync
    assert not stale, (
        f"these files no longer wait synchronously and should leave _SYNC_WAITERS: {sorted(stale)}"
    )
