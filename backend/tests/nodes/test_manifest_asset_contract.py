"""Every node manifest's asset contract must be valid and match its handler.

Two drifts this catches, both found by hand first:

1. A manifest declaring a purpose the resolver has never heard of. It deploys
   clean and fails at the node's first resolve, which is the worst place to learn
   it — four manifests carried flat pre-registry spellings (``viewing_proxy``)
   after the registry moved to ``type/subtype``.
2. A handler that resolves the subject while its manifest declares nothing, or the
   reverse. ``representation-register`` resolved ``source/original`` in both its
   modes with no declaration, so the middleware never pre-resolved for it and the
   deploy-time reachability gate could not see that it needed a subject.

The purposes are validated against the REAL registry in ``assets/domain/purposes``,
not a copy. A copy is how the two lists drift.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from nodes.domain.asset_contract import NodeConsumes, NodeProduces

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES_DIR = _REPO_ROOT / "extensions" / "nodes"

_MANIFESTS = sorted(_NODES_DIR.glob("*/*/node-manifest.json"))

#: Handler idioms that mean "this node resolves the run's subject".
#:
#: ``ctx.subject`` is here because a node consuming the MIDDLEWARE-resolved subject —
#: the whole point of the declaration — need never call ``resolve_subject`` itself.
#: ``ctx.subject_asset_ids`` and ``ctx.subject_inputs`` are not here: they are the launch
#: subject's plain ids, which a node may read with no representation resolved for it.
_RESOLVE_MARKERS = ("resolve_subject(", "SOURCE_ACCEPTS", "DEFAULT_ACCEPTS")
_SUBJECT_ATTRIBUTE = re.compile(r"ctx\.subject\b(?!_)")

#: Nodes that resolve the subject THEMSELVES, on one path only, because the middleware's
#: pre-resolve would make an asset read on the path that must not make one. Each entry
#: carries its reason; the list is reviewed, not grown casually.
_LAZY_RESOLVERS: dict[str, str] = {
    # A live source's window is staged through the connector's read route from the
    # fields the MediaWindowReady event carries (live-source-read-efficiency R9: no asset
    # read per window); only a file-backed range resolves the file. Declaring
    # `consumes.subject: optional` would have the middleware resolve on every window.
    "stage-media-range": "resolves only a file-backed range; a live window reads no asset",
}


def _node_name(manifest: Path) -> str:
    return f"{manifest.parent.parent.name}/{manifest.parent.name}"


def _ids(paths: list[Path]) -> list[str]:
    return [_node_name(p) for p in paths]


def test_manifests_were_found() -> None:
    """Guard the glob itself — an empty parametrize would pass every test below."""
    assert len(_MANIFESTS) > 50, f"only found {len(_MANIFESTS)} node manifests; glob is wrong"


@pytest.mark.parametrize("manifest", _MANIFESTS, ids=_ids(_MANIFESTS))
class TestManifestContract:
    def test_consumes_block_validates(self, manifest: Path) -> None:
        declared = json.loads(manifest.read_text()).get("consumes")
        if declared is None:
            pytest.skip("declares no consumes")
        NodeConsumes.model_validate(declared)

    def test_produces_block_validates(self, manifest: Path) -> None:
        declared = json.loads(manifest.read_text()).get("produces")
        if declared is None:
            pytest.skip("declares no produces")
        NodeProduces.model_validate(declared)

    def test_declared_purposes_are_in_the_real_registry(self, manifest: Path) -> None:
        """A bare TYPE is allowed as a wildcard; a subtype must be registered.

        ``NodeConsumes`` validates SHAPE only — it lives in a different Lambda
        package from the registry and cannot import it. So the membership check has
        to happen somewhere, and nowhere else was doing it.
        """
        from assets.domain.purposes import Purpose, PurposeType

        declared = json.loads(manifest.read_text()).get("consumes")
        if declared is None:
            pytest.skip("declares no consumes")

        for purpose in NodeConsumes.model_validate(declared).accepts:
            if "/" not in purpose:
                assert purpose in {t.value for t in PurposeType}, (
                    f"{purpose!r} is not a registered purpose TYPE"
                )
                continue
            Purpose.parse(purpose)  # raises for an unregistered type/subtype


@pytest.mark.parametrize("manifest", _MANIFESTS, ids=_ids(_MANIFESTS))
def test_field_defaults_and_default_values_agree_on_purposes(manifest: Path) -> None:
    """A manifest states some defaults TWICE; the two copies must not disagree.

    Every manifest can carry both ``fields[].default_value`` and a separate
    top-level ``default_values`` block. Remapping purposes to ``type/subtype``
    touched the first and missed the second on four ``mediaconvert-submit``
    versions, leaving the field default at ``source/original`` while
    ``default_values.input.asset_rendition`` still said ``original`` — a value the
    resolver rejects. A node deployed on its defaults would have failed at its first
    resolve, and nothing compared the two copies.
    """
    from assets.domain.purposes import Purpose, PurposeType

    data = json.loads(manifest.read_text())
    defaults = data.get("default_values")
    if not isinstance(defaults, dict) or not defaults:
        pytest.skip("no default_values block")

    def field_defaults(node: Any, found: dict[str, Any] | None = None) -> dict[str, Any]:
        found = {} if found is None else found
        if isinstance(node, dict):
            name = node.get("name")
            if isinstance(name, str) and "default_value" in node:
                found.setdefault(name, node["default_value"])
            for value in node.values():
                field_defaults(value, found)
        elif isinstance(node, list):
            for value in node:
                field_defaults(value, found)
        return found

    def flatten(node: Any, out: dict[str, Any] | None = None) -> dict[str, Any]:
        out = {} if out is None else out
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, dict | list):
                    flatten(value, out)
                else:
                    out.setdefault(key, value)
        elif isinstance(node, list):
            for value in node:
                flatten(value, out)
        return out

    declared = field_defaults(data.get("fields", []))
    effective = flatten(defaults)

    registered_types = {t.value for t in PurposeType}
    for name, default in declared.items():
        if name not in effective or not isinstance(default, str) or "/" not in default:
            continue
        # Only compare where the field default IS a registered purpose, so a
        # slash-bearing MIME type or model id is not dragged in.
        try:
            Purpose.parse(default)
        except Exception:
            if default.split("/", 1)[0] not in registered_types:
                continue
        assert effective[name] == default, (
            f"{manifest.parent.parent.name}/{manifest.parent.name}: field {name!r} defaults to "
            f"{default!r} but default_values says {effective[name]!r}. A node deployed on its "
            "defaults would use the second value, which the resolver rejects."
        )


@pytest.mark.parametrize("manifest", _MANIFESTS, ids=_ids(_MANIFESTS))
def test_handler_and_manifest_agree_on_needing_a_subject(manifest: Path) -> None:
    """A node that resolves the subject must declare it, and vice versa.

    Without the declaration the middleware does not pre-resolve and the deploy-time
    reachability gate cannot tell that the node needs an asset — so the node is left
    resolving for itself, which is the pattern this whole refactor removes.
    """
    handler = manifest.parent / "src" / "handler.py"
    if not handler.exists():
        pytest.skip("no python handler (trigger node, JS node, or eventbridge pattern)")

    # The WHOLE src/ tree, not just handler.py. Where a node keeps its source
    # resolution is a file-layout choice: `mediaconvert-submit` puts it in
    # `source_resolver.py`, and scanning only handler.py reported it as "resolves
    # nothing" — so the check would have demanded the declaration be dropped from the
    # one node whose missing declaration caused every trigger-fed video pipeline to
    # fail. The premise is "does this node use the subject", which is a property of the
    # node, not of one file in it.
    source = "\n".join(path.read_text() for path in sorted((manifest.parent / "src").rglob("*.py")))
    resolves = any(marker in source for marker in _RESOLVE_MARKERS) or bool(
        _SUBJECT_ATTRIBUTE.search(source)
    )
    declared = json.loads(manifest.read_text()).get("consumes")
    # A non-dict `consumes` is a malformed contract, not a declaration. Calling .get()
    # on it raised AttributeError and the test reported a crash instead of the
    # violation it exists to name.
    consumes = declared if isinstance(declared, dict) else {}
    assert declared is None or isinstance(declared, dict), (
        f"{_node_name(manifest)}: consumes must be an object, got {type(declared).__name__}"
    )
    declares = bool(consumes) and str(consumes.get("subject") or "none") != "none"

    node = _node_name(manifest)
    if manifest.parents[1].name in _LAZY_RESOLVERS:
        assert resolves and not declares, (
            f"{node} is listed as a lazy resolver but no longer fits: it must resolve the "
            "subject itself and declare no consumes.subject — or leave _LAZY_RESOLVERS"
        )
        return
    if resolves and not declares:
        pytest.fail(
            f"{node} resolves the subject in its handler but its manifest declares "
            "no consumes.subject; add the declaration so the middleware pre-resolves "
            "and the deploy gate can see the requirement"
        )
    if declares and not resolves:
        pytest.fail(
            f"{node} declares consumes.subject but its handler never uses the subject "
            "(no resolve_subject / SOURCE_ACCEPTS). Either use ctx.subject or drop the "
            "declaration — a declaration nothing reads makes the deploy gate refuse "
            "graphs for no reason"
        )
