"""Every node version a shipped pipeline pins must be in the node BUILD manifest.

Four things have to agree for a template to be instantiable, and nothing was checking the
join:

0. A body's node actually PINS a ``nodeType`` and a ``version``. Checked last and added
   last, because the other three all key off those two fields — so a node missing them was
   skipped by every one of them. See ``_KNOWN_UNPINNED``.
1. ``extensions/nodes/<id>/<version>/`` exists on disk — the node's source.
2. Its manifest carries a ``build`` block — the derived build set
   (``layers/build_config/node_registry.py``) is what the CodeBuild ZIP/image build
   iterates, and therefore what publishes the artifact SSM parameters.
3. A shipped template's ``body.json`` pins ``nodeType`` + ``version``.

A version that satisfies (1) and (3) but not (2) is never built, so no artifact parameter
exists, so the catalog seeder SKIPS it with a warning — and every template pinning it then
fails to create with ``PIPE_014 Node type '<id>' is not registered in the Nodes catalog``.

That is not hypothetical. ``update-asset-metadata`` 2.0.0 was written for the
``itemsSourceUri`` contract, pinned by NINE shipped template versions — the whole
PersonaIdentity surface plus the voice pipeline — and never added to the build manifest.
Every one of those templates was uninstantiable, and the only symptom was a seeder log line
reading "has the build run yet?". Found by importing one against a live deployment.

The companion check runs the other way: every build-manifest entry must have a source on
disk, resolved through its declared ``source_path``. That path is the authority and is NOT
always ``extensions/nodes/<node_id>/<version>`` — ``source-media-info`` builds from
``video-media-info/1.0.0/src``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._support.node_manifests import build_manifest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES = _REPO_ROOT / "extensions" / "nodes"
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
# The build set is derived from the manifests (R5); see tests._support.node_manifests.


#: Node types that never carry an artifact: their manifests declare no ``build`` block
#: (buildability is declared by the block, not by execution pattern). They are
#: resolved by the compiler (triggers, task-token waits, AgentCore hand-offs), so the
#: seeder needs no artifact for them. Derived, not listed, so a new buildless node
#: cannot fail this test for the wrong reason.
def _buildless_node_types() -> frozenset[str]:
    out: set[str] = set()
    for path in _NODES.glob("*/*/node-manifest.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("build") is None:
            out.add(data["node_id"])
    return frozenset(out)


_NATIVE_FLOW_NODES = _buildless_node_types()


def _built_versions() -> set[tuple[str, str]]:
    manifest = build_manifest()
    return {(n["node_id"], n["version"]) for n in manifest["nodes"]}


def _pinned_versions() -> dict[tuple[str, str], list[str]]:
    """Every (node_type, version) a shipped pipeline body pins, with who pins it."""
    pinned: dict[tuple[str, str], list[str]] = {}
    for body_path in sorted(_PIPELINES.rglob("body.json")):
        body = json.loads(body_path.read_text(encoding="utf-8"))
        who = f"{body_path.parent.parent.name}/{body_path.parent.name}"
        for node in body.get("nodes", []):
            node_type = node.get("nodeType")
            version = node.get("version")
            if not node_type or not version:
                continue  # unpinned — checked by its own test below, not silently dropped
            pinned.setdefault((node_type, version), []).append(who)
    return pinned


_PINNED = _pinned_versions()


#: Shipped bodies whose nodes pin NOTHING — no ``nodeType``, no ``version``. Empty: every
#: shipped body pins each node.
#:
#: Excused BY NAME rather than by relaxing the rule, so anything that lands here is a real
#: defect that someone has decided to carry, with the reason written beside it.
_KNOWN_UNPINNED: set[tuple[str, str]] = set()


def _unpinned_nodes() -> dict[tuple[str, str], list[str]]:
    """(resource, version) -> labels of nodes that pin no ``nodeType`` + ``version``."""
    unpinned: dict[tuple[str, str], list[str]] = {}
    for body_path in sorted(_PIPELINES.rglob("body.json")):
        body = json.loads(body_path.read_text(encoding="utf-8"))
        key = (body_path.parent.parent.name, body_path.parent.name)
        for node in body.get("nodes", []):
            if node.get("nodeType") and node.get("version"):
                continue
            label = node.get("instanceId") or node.get("alias") or node.get("id") or "?"
            unpinned.setdefault(key, []).append(str(label))
    return unpinned


def test_every_shipped_node_pins_a_type_and_version() -> None:
    """A node pinning neither is invisible to every other check in this file.

    The skip that used to swallow these was keyed on the very fields whose absence is the
    defect, which is the same shape of hole as excusing a template by relaxing a rule: the
    check reports green on content it never looked at.
    """
    offenders = {k: v for k, v in _unpinned_nodes().items() if k not in _KNOWN_UNPINNED}
    assert not offenders, (
        "shipped bodies contain nodes that pin no nodeType+version, so no deploy can "
        f"resolve them and no check in this file sees them: {offenders}"
    )


def test_the_unpinned_allowlist_is_still_accurate() -> None:
    """An excuse for a body that is now well-formed silently stops checking it.

    Also catches the excuse outliving the body it names.
    """
    unpinned = _unpinned_nodes()
    for resource, version in sorted(_KNOWN_UNPINNED):
        path = _PIPELINES / resource / version / "body.json"
        assert path.is_file(), f"{resource}/{version} is allowlisted but absent"
        assert (resource, version) in unpinned, (
            f"{resource}/{version} now pins every node — remove it from _KNOWN_UNPINNED "
            "so it is checked like everything else"
        )


@pytest.mark.parametrize(
    ("node_type", "version"),
    sorted(k for k in _PINNED if k[0] not in _NATIVE_FLOW_NODES),
    ids=lambda v: v,
)
def test_a_pinned_node_version_is_in_the_build_manifest(node_type: str, version: str) -> None:
    """Absent here, the node is never built and every template pinning it fails PIPE_014."""
    assert (node_type, version) in _built_versions(), (
        f"{node_type}@{version} is pinned by {sorted(set(_PINNED[(node_type, version)]))} "
        "but its manifest declares no `build` block, so it is never built "
        "and the catalog seeder skips it — those templates cannot be instantiated."
    )


def test_every_build_manifest_entry_has_a_source_on_disk() -> None:
    """The inverse: a manifest entry with no source fails the BUILD, not the import.

    Resolved through each entry's declared ``source_path`` rather than a
    ``extensions/nodes/<node_id>/<version>`` convention, because the two legitimately
    differ — ``source-media-info`` is built from ``video-media-info/1.0.0/src``. Asserting
    the convention instead would fail a node that builds perfectly well, which is a worse
    test than none.
    """
    manifest = build_manifest()
    missing = [
        f"{n['node_id']}@{n['version']} -> {n['source_path']}"
        for n in manifest["nodes"]
        if not (_REPO_ROOT / n["source_path"]).is_dir()
    ]
    assert not missing, f"build manifest declares sources that do not exist: {missing}"
