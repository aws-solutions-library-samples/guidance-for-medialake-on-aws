"""Guardrail: every JavaScript pipeline node must record step evidence.

## The defect this prevents recurring

Per-step evidence — the Output / Resolved config / Metadata / artifact tabs in
the step inspector, and the cost attribution behind them — reaches a step row
*only* through the ``NodeRunStarted`` / ``NodeRunCompleted`` lineage events that
``pipeline-step-io-ingest`` consumes.

Python nodes get those events for free from the ``@node_handler`` decorator. The
``nodejs`` nodes do not use a wrapper: each re-implements the Node Execution
Contract inline, because the JS ``nodeHandler`` returns a payload-bearing
response while the generated ASL's ``ResultSelector`` reads
``$.Payload.payload_uri``. Every one of them wrote ``output.json`` and
``metadata.json`` to S3 and published **nothing**, so the step-evidence API
reported 0 documents and 0 metered units for every JS node and the inspector
rendered an empty step.

That is a silent failure in every direction: the node returns success, the
documents really do exist in S3, the step row is present with a status, and no
log line complains. Nothing failed — the evidence was simply never claimed.

So this guardrail asserts on the SOURCE: a nodejs node must route through the
shared evidence recorder (``beginStepEvidence``) or the wrapper
(``nodeHandler``). A sixth JS node cannot quietly ship without evidence.

Deliberately a source-level check rather than a behavioural one: these handlers
need sharp/mediainfo native binaries and a Lambda-shaped event to execute, so a
runtime assertion here would be far more fragile than the thing it guards. The
recorder's own behaviour is covered by
``layers/node-middleware-js/nodejs/node_middleware/step_evidence.test.mjs``
(including validation against the real contracts schemas).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES_DIR = _REPO_ROOT / "extensions" / "nodes"

#: The single supported entry point. There is deliberately only one: a parallel
#: "record evidence yourself" API existed briefly and immediately created a
#: second contract to keep in step.
_WRAPPER_MARKER = "nodeHandler"

#: Boilerplate the wrapper owns. A per-node copy of any of it is how the two
#: runtimes drifted apart in the first place.
_REIMPLEMENTATION_MARKERS = (
    "export const parseS3Uri",
    "export const readInputJson",
    "export const resolveNodeInput",
    "export const writeJson",
    "PutObjectCommand",
)


def _js_node_dirs() -> list[Path]:
    """Every node version directory whose manifest declares a nodejs runtime."""
    found: list[Path] = []
    for manifest_path in sorted(_NODES_DIR.glob("*/*/node-manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, json.JSONDecodeError):  # pragma: no cover - malformed manifest
            continue
        # ``runtime`` is a top-level manifest field. Read the nested
        # ``identity.runtime`` too, so a manifest-shape change surfaces as a
        # discovery miss (caught by test_js_nodes_are_discovered) rather than
        # silently skipping every node.
        runtime = str(manifest.get("runtime") or manifest.get("identity", {}).get("runtime") or "")
        if runtime.startswith("nodejs"):
            found.append(manifest_path.parent)
    return found


JS_NODE_DIRS = _js_node_dirs()


def _node_id(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def test_js_nodes_are_discovered() -> None:
    """The discovery itself must find something.

    Without this, a glob that silently matches nothing would make every
    parametrised test below vacuously pass — the guardrail would guard nothing
    while reporting green.
    """
    assert JS_NODE_DIRS, (
        "no nodejs node manifests found under extensions/nodes — the discovery "
        "glob or the manifest runtime field has changed, and this guardrail is "
        "no longer checking anything"
    )


@pytest.mark.parametrize("node_dir", JS_NODE_DIRS, ids=_node_id)
def test_js_node_runs_inside_the_middleware_wrapper(node_dir: Path) -> None:
    """A nodejs node must run inside ``nodeHandler``.

    The wrapper is what publishes the ``NodeRun*`` events. A node outside it
    reports 0 documents and 0 metered units, and its step inspector is empty
    even though its output.json really is in S3.
    """
    handler = node_dir / "src" / "handler.ts"
    assert handler.is_file(), f"{_node_id(node_dir)} has no src/handler.ts"

    source = handler.read_text()
    assert _WRAPPER_MARKER in source, (
        f"{_node_id(node_dir)} does not use {_WRAPPER_MARKER}, so it publishes no "
        "NodeRunCompleted event: the step-evidence API will report 0 documents "
        "and 0 metered units for it and the step inspector will render an empty "
        "step. Wrap the handler — see "
        "layers/node-middleware-js/nodejs/node_middleware/index.ts."
    )
    assert "node_middleware/index" in source, (
        f"{_node_id(node_dir)} must import the wrapper from the middleware's "
        "index so it gets the whole contract, not a subset of modules"
    )


@pytest.mark.parametrize("node_dir", JS_NODE_DIRS, ids=_node_id)
def test_js_node_does_not_reimplement_the_contract(node_dir: Path) -> None:
    """The wrapper owns I/O; a per-node copy is how the runtimes drifted.

    Each of these nodes used to carry its own ``parseS3Uri`` /
    ``readInputJson`` / ``resolveNodeInput`` / ``writeJson`` and its own
    try/except, which is precisely why none of them published lineage events:
    there was no single place that knew the full contract.
    """
    source = (node_dir / "src" / "handler.ts").read_text()
    found = [marker for marker in _REIMPLEMENTATION_MARKERS if marker in source]
    assert not found, (
        f"{_node_id(node_dir)} re-implements middleware behaviour ({', '.join(found)}). "
        "Use ctx.s3 / the NodeOutput artifact map instead so there is one "
        "implementation of the contract, not one per node."
    )


# That every bundling node declares each package the middleware imports is checked by
# layers/build_config/tests/test_node_bundles_resolve_layer_imports.py, which derives the
# list from the layer source. A hand-kept list here stopped at six packages while the
# layer grew, so it stayed green when the sharp 0.35.5 node versions dropped three.


@pytest.mark.parametrize("node_dir", JS_NODE_DIRS, ids=_node_id)
def test_js_node_lockfile_covers_its_declared_dependencies(node_dir: Path) -> None:
    """A stale lockfile silently installs a different tree than declared."""
    package_json = node_dir / "src" / "package.json"
    lockfile = node_dir / "src" / "package-lock.json"
    if not lockfile.is_file():
        pytest.skip("no lockfile checked in for this node")

    declared = set(json.loads(package_json.read_text()).get("dependencies", {}))
    lock_text = lockfile.read_text()
    missing = sorted(dep for dep in declared if f'"{dep}"' not in lock_text)
    assert not missing, (
        f"{_node_id(node_dir)}'s package-lock.json does not mention "
        f"{', '.join(missing)}. Run `npm install --package-lock-only` in "
        f"{node_dir.name}/src so the lockfile matches what the node declares."
    )
