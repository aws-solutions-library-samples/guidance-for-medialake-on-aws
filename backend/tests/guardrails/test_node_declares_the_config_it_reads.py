"""Guardrail: a node must DECLARE every configuration key its handler reads.

WHY THIS IS A GUARDRAIL AND NOT A CONVENTION
--------------------------------------------
A node manifest's declared configuration is the whole contract between the canvas, the
seeder and the handler. ``shared_utilities.parameters`` (the shared layer) derives the JSON Schema
from ``parameters``, and its own module docstring records why that consolidation happened:
a node used to declare each parameter up to three times (``fields``, ``config_schema``,
``default_values``) and "fifteen manifests disagreed between the first two".

A key the handler reads but never declares is the same disagreement wearing a different
hat, and it fails silently in every direction:

* the canvas renders no control, so an operator cannot set it at all;
* ``parameter_defaults`` supplies no default, so the handler's inline fallback becomes the
  only value the node will ever see;
* the derived schema carries no property for it, so nothing schema-driven knows it exists;
* the manifest stops describing the node, which is what the next reader trusts.

``input_mode`` is the reason this is now a well-posed question rather than a judgement call.
A key that arrives on the payload rather than from the form is declared with
``input_mode: wired`` — the model's docstring is explicit that "every parameter, whatever
its mode, is part of the configuration contract and so appears in the generated schema".
So "it is wired, not configured" is no longer a reason to leave it undeclared.

WHAT IT CHECKS
--------------
For every ``extensions/nodes/<id>/<version>/node-manifest.json``, every configuration key
read anywhere under that version's ``src/`` must be declared — in ``parameters`` (the
current model) or in ``config_schema.properties`` (the eight manifests on this branch not
yet migrated).

Reads are found by AST, and deliberately only where the receiver is PROVABLY the node's
configuration: ``ctx.config``, or a local name assigned from it (``config = ctx.config``).
Matching every local called ``config``/``cfg`` instead reports 27 nodes rather than 15 —
``pipeline-usage-tracking`` builds its own ``configs[arn] = {"memory_mb": ...}`` from
``get_function_configuration`` and reads ``memory_mb`` back off that, which has nothing to
do with node configuration. A guardrail that cries wolf gets an exemption written for the
wolf, so the narrower, provable rule is the one worth enforcing.

EXEMPTIONS
----------
:data:`EXEMPTIONS` is keyed by ``(node_id, version, key)``. It follows the ceiling
convention used by ``scripts/ci/backend-domain-tests.sh``: an entry may be REMOVED once the
gap closes, but adding one is a decision to justify in review. Every entry here is drift
that predates this guardrail; the accuracy test below fails if one is fixed and its excuse
left behind, so the list can only shrink.
"""

from __future__ import annotations

import ast
import json
import pathlib

import pytest

# backend/tests/guardrails/<this file> -> parents[3] is the repo root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "extensions" / "nodes"

#: Instance-level chrome the compiler and canvas own, not part of a node's own contract.
#: Mirrors the exclusion ``scripts/release/bump-node-deps.py`` makes when it decides whether
#: a candidate version drops an input in use ("Instance metadata (label, note, description)
#: is not an input").
UNIVERSAL = frozenset(
    {"label", "note", "description", "processor", "retryPolicy", "node_id", "version"}
)

EXEMPTIONS: dict[tuple[str, str, str], str] = {
    ("diarize-segment", "1.0.0", "frameDurationSec"): (
        "Honoured as the fallback frame stride when the segmentation image reports none. "
        "Published; next version."
    ),
}


def _config_aliases(tree: ast.AST) -> set[str]:
    """Local names provably bound from a config attribute (``config = ctx.config``)."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "config"
        ):
            aliases.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return aliases


def _config_keys_read(tree: ast.AST) -> set[str]:
    """Literal keys read off the node's configuration in one module."""
    aliases = _config_aliases(tree)
    found: set[str] = set()

    def is_config(node: ast.expr) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "config":
            return True  # ctx.config.get("x")
        return isinstance(node, ast.Name) and node.id in aliases

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and is_config(node.func.value)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.add(node.args[0].value)
        if (
            isinstance(node, ast.Subscript)
            and is_config(node.value)
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            found.add(node.slice.value)
    return found


def _declared(manifest: dict) -> set[str]:
    """The node's declared configuration keys, under either manifest model."""
    if "parameters" in manifest:
        return {str(p.get("name")) for p in manifest["parameters"]}
    return set(((manifest.get("config_schema") or {}).get("properties") or {}).keys())


def _nodes() -> list[tuple[str, str, set[str], set[str]]]:
    """(node_id, version, declared, read) for every shipped node version.

    ``node_id`` is the manifest's DECLARED id, not the folder:
    ``extensions/nodes/video-media-info/*/`` declares ``node_id: source-media-info``,
    and the declared id is what the
    build set and every template body reference.
    """
    out: list[tuple[str, str, set[str], set[str]]] = []
    for manifest_path in sorted(NODES.glob("*/*/node-manifest.json")):
        version_dir = manifest_path.parent
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        read: set[str] = set()
        for source in sorted((version_dir / "src").rglob("*.py")):
            try:
                tree = ast.parse(source.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:  # pragma: no cover — a node that cannot parse fails elsewhere
                continue
            read |= _config_keys_read(tree)
        out.append(
            (
                str(manifest.get("node_id") or version_dir.parent.name),
                str(manifest.get("version") or version_dir.name),
                _declared(manifest),
                read,
            )
        )
    return out


_NODES = _nodes()


def test_the_scan_found_nodes_and_reads() -> None:
    """Guard the guard: a broken glob or a renamed attribute makes this file vacuous."""
    assert len(_NODES) >= 100, f"only {len(_NODES)} node manifests found — glob broken?"
    with_reads = [n for n in _NODES if n[3]]
    # One shipped version per node: 43 of 158 read config at the time of writing.
    assert len(with_reads) >= 40, (
        f"only {len(with_reads)} nodes appear to read any config — is `ctx.config` still "
        "the accessor the handlers use?"
    )


@pytest.mark.parametrize(
    ("node_id", "version", "declared", "read"),
    _NODES,
    ids=[f"{n}@{v}" for n, v, _d, _r in _NODES],
)
def test_a_node_declares_every_config_key_it_reads(
    node_id: str, version: str, declared: set[str], read: set[str]
) -> None:
    undeclared = sorted(
        key for key in read - declared - UNIVERSAL if (node_id, version, key) not in EXEMPTIONS
    )
    assert not undeclared, (
        f"{node_id}@{version} reads {undeclared} off its configuration but declares "
        "neither a `parameters` entry nor a `config_schema` property for it — so the canvas "
        "renders no control, no default is supplied, and the manifest no longer describes "
        "the node. Declare it (`input_mode: wired` if it arrives on the payload), or record "
        "why not in EXEMPTIONS."
    )


def test_the_exemptions_are_still_accurate() -> None:
    """An excuse for drift that no longer exists silently stops checking a node."""
    by_version = {(n, v): (d, r) for n, v, d, r in _NODES}
    for (node_id, version, key), reason in sorted(EXEMPTIONS.items()):
        assert reason.strip(), f"{node_id}@{version}.{key} is exempt with no reason"
        assert (node_id, version) in by_version, (
            f"{node_id}@{version} is exempt but is no longer a shipped node version"
        )
        declared, read = by_version[(node_id, version)]
        assert key in read, f"{node_id}@{version} no longer reads {key!r} — remove the excuse"
        assert key not in declared, (
            f"{node_id}@{version} now declares {key!r} — remove the exemption so the node is "
            "checked like everything else"
        )
