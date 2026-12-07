"""A `map-items` node must iterate something its upstream node actually emits.

`items_path` is a DOT PATH INTO THE UPSTREAM OUTPUT — the parameter's own description says
so, and `map-items`' prepare phase is literally::

    items = _resolve_path(inputs.data, str(config.get("items_path", "")))
    if items is None or not isinstance(items, list):
        raise NodeContractError(f"items_path {…!r} did not resolve to a list …")

So the pair (`items_path`, the primary in-edge's source handle) is a contract between two
nodes, and nothing checked it. The episodic scene pipeline shipped four versions in which
`n_scene_items` read `scene_records` from `n_write_scenes`, an `update-asset-metadata`
whose `metadata_updated` handle emits `asset_id`, `grain`, `*_updated` and
`segments_written` — and nothing else. Only `assemble-scenes` emits `scene_records`. The
deployed run reached the last state of the pipeline and died there::

    items_path 'scene_records' did not resolve to a list in the upstream output

after extracting 2,876 frames, detecting 188 shots and paying for 26 vision calls. The
other three Maps in that same body were always consistent, which is what makes this worth
a static check rather than a code read: the mistake is invisible beside three correct
neighbours.

WHAT THIS CAN DECIDE, AND WHAT IT CANNOT. An upstream handle that declares no
`output_schema` cannot be checked at all, and most do not yet — G15 reports the backlog
("91 declared, 140 to author"). Measured:

* over the whole tree, every version: 150 `map-items` instances, 24 decidable, of which
  **4 were wrong** — the four episodic versions above, and nothing else in the repository.
* over the newest version of each artifact, which is what this module binds: 28 instances,
  4 decidable, 0 wrong.

The undecidable ones are SKIPPED, not assumed good, and the skip is counted and asserted
below so the suite cannot quietly become vacuous. The module gets stronger for free as the
output-schema backlog shrinks.

Scoped to the NEWEST version of each artifact, following G10's rule: a published version
is immutable history, and the rule binds what a new import would pick. The superseded
episodic bodies are the fixture that proves the check works.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_NODES = _REPO_ROOT / "extensions" / "nodes"

_MAP_ITEMS = "map-items"


def _newest(artifact: Path) -> Path | None:
    versions = sorted(
        (p for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda p: [int(x) for x in p.name.split(".")],
    )
    return versions[-1] if versions else None


def _declared_output_roots() -> dict[str, dict[str, set[str]]]:
    """``{node_type: {handle: {root path segment, …}}}`` from the newest node manifests.

    Roots only. `items_path` may be nested (``analysis.segments``), but the first segment
    is what decides whether the upstream emits the thing at all, and a declared schema
    lists the intermediate path too.
    """
    out: dict[str, dict[str, set[str]]] = {}
    for artifact in sorted(_NODES.iterdir()):
        if not artifact.is_dir():
            continue
        version = _newest(artifact)
        if version is None:
            continue
        manifest_path = version / "node-manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        handles: dict[str, set[str]] = {}
        for output in (manifest.get("connections") or {}).get("outputs") or []:
            handles[str(output.get("name"))] = {
                str(field["path"]).split(".")[0].split("[")[0]
                for field in output.get("output_schema") or []
                if field.get("path")
            }
        out[str(manifest.get("node_id"))] = handles
    return out


_DECLARED = _declared_output_roots()


class Finding(NamedTuple):
    instance: str
    verdict: str
    detail: str


def check_map_sources(body: dict[str, Any]) -> list[Finding]:
    """One Finding per `map-items` instance: ``ok``, ``skipped`` or ``mismatch``."""
    nodes = {str(n.get("instanceId") or n.get("instance_id")): n for n in body.get("nodes") or []}
    edges = body.get("edges") or []
    findings: list[Finding] = []

    for instance, node in nodes.items():
        node_type = node.get("nodeType") or node.get("node_type")
        if node_type != _MAP_ITEMS:
            continue
        config = node.get("configuration") or {}
        items_path = str(config.get("items_path") or config.get("itemsPath") or "")

        inbound = [e for e in edges if e.get("target") == instance]
        primary = [e for e in inbound if e.get("isPrimary") or e.get("is_primary")] or inbound
        if not primary:
            findings.append(
                Finding(
                    instance,
                    "mismatch",
                    "has no inbound edge, so items_path resolves against nothing",
                )
            )
            continue
        edge = primary[0]
        source_instance = str(edge.get("source") or "")
        handle = str(edge.get("sourceHandle") or edge.get("source_handle") or "")
        source = nodes.get(source_instance)
        if source is None:
            findings.append(
                Finding(
                    instance,
                    "mismatch",
                    f"names source {source_instance!r}, which is not a node in this body",
                )
            )
            continue
        source_type = str(source.get("nodeType") or source.get("node_type") or "")
        roots = (_DECLARED.get(source_type) or {}).get(handle)
        if roots is None:
            findings.append(
                Finding(instance, "skipped", f"{source_type} declares no handle {handle!r}")
            )
            continue
        if not roots:
            findings.append(
                Finding(instance, "skipped", f"{source_type}.{handle} declares no output_schema")
            )
            continue
        root = items_path.split(".")[0].split("[")[0]
        if root in roots:
            findings.append(Finding(instance, "ok", f"{source_type}.{handle} emits {root!r}"))
            continue
        findings.append(
            Finding(
                instance,
                "mismatch",
                f"items_path {items_path!r} resolves against {source_instance} "
                f"({source_type}.{handle}), which emits {sorted(roots)}. map-items resolves "
                "items_path against the UPSTREAM output, so this fails in the prepare "
                "phase with 'did not resolve to a list'.",
            )
        )
    return findings


def _newest_bodies() -> list[tuple[str, dict[str, Any]]]:
    out = []
    for family in sorted(_RESOURCES.iterdir()):
        if not family.is_dir():
            continue
        for artifact in sorted(family.iterdir()):
            if not artifact.is_dir():
                continue
            version = _newest(artifact)
            if version is None:
                continue
            manifest_path = version / "manifest.yaml"
            if not manifest_path.is_file():
                continue
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            body_rel = ((manifest.get("spec") or {}).get("body") or {}).get("path")
            if not body_rel:
                continue
            body_path = version / body_rel
            if not body_path.is_file():
                continue
            try:
                body = json.loads(body_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if not any(
                (n.get("nodeType") or n.get("node_type")) == _MAP_ITEMS
                for n in body.get("nodes") or []
            ):
                continue
            out.append((f"{artifact.name}/{version.name}", body))
    return out


_CASES = _newest_bodies()


def test_there_are_shipped_maps_to_check() -> None:
    assert _CASES, "no shipped body fans out with map-items — the walk is wrong"


@pytest.mark.parametrize(("label", "body"), _CASES, ids=[case[0] for case in _CASES])
def test_every_map_iterates_something_its_source_emits(label: str, body: dict[str, Any]) -> None:
    bad = [f for f in check_map_sources(body) if f.verdict == "mismatch"]
    assert not bad, f"[{label}]\n  " + "\n  ".join(f"{f.instance}: {f.detail}" for f in bad)


def test_the_check_is_not_vacuous() -> None:
    """At least some instances must be genuinely DECIDED, not all skipped.

    Without this the suite would stay green by checking nothing the day the output-schema
    backlog or a manifest rename made every handle unresolvable.
    """
    verdicts = [f.verdict for _, body in _CASES for f in check_map_sources(body)]
    decided = verdicts.count("ok") + verdicts.count("mismatch")
    assert verdicts, "no map-items instances were examined"
    assert decided >= 4, (
        f"only {decided} of {len(verdicts)} map-items instances could be decided; the rest "
        "have an upstream handle with no declared output_schema. 4 of 28 were decidable "
        "when this was written — a drop means a node manifest or an edge handle was "
        "renamed, and this guard went quiet rather than failing."
    )


class TestItReproducesTheLiveFailure:
    """1.0.3 is the failing body; 1.0.4 is the fix. Both are on disk and immutable."""

    #: The historical bodies moved to fixtures/episodic-history/ when the episodic
    #: suite, pipeline and prompt were consolidated to a single 1.0.0 for main. They are
    #: the artifacts that actually shipped the defect, kept verbatim so this still proves
    #: the guard would have caught the real thing and not just a synthetic lookalike.
    def _body(self, version: str) -> dict[str, Any]:
        path = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "episodic-history"
            / "pipeline"
            / version
            / "body.json"
        )
        return json.loads(path.read_text(encoding="utf-8"))

    @pytest.mark.parametrize("version", ["1.0.0", "1.0.1", "1.0.2", "1.0.3"])
    def test_every_version_that_shipped_the_defect_is_flagged(self, version: str) -> None:
        bad = [f for f in check_map_sources(self._body(version)) if f.verdict == "mismatch"]
        assert len(bad) == 1
        assert bad[0].instance == "n_scene_items"
        assert "update-asset-metadata" in bad[0].detail

    def test_the_fix_is_clean_and_was_actually_checked(self) -> None:
        findings = {f.instance: f for f in check_map_sources(self._body("1.0.4"))}
        assert not [f for f in findings.values() if f.verdict == "mismatch"]
        # Decided, not skipped — otherwise this proves nothing about the fix.
        assert findings["n_scene_items"].verdict == "ok"
        assert "assemble-scenes.scenes" in findings["n_scene_items"].detail

    def test_a_map_with_no_inbound_edge_is_flagged(self) -> None:
        body = {
            "nodes": [
                {
                    "instanceId": "n_map",
                    "nodeType": "map-items",
                    "configuration": {"items_path": "items"},
                }
            ],
            "edges": [],
        }
        bad = [f for f in check_map_sources(body) if f.verdict == "mismatch"]
        assert len(bad) == 1
        assert "no inbound edge" in bad[0].detail
