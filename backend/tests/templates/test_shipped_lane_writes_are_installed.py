"""A package whose pipeline writes a segment lane must install that lane's schema.

The segment plane REQUIRES a namespace record. `assets.api.routes.manage_segments.
_resolve_namespace_or_respond` raises an authoritative 404 when the resolver finds none::

    Namespace 'structure.scenes' has no record; the segment plane requires one
    (create it or use a seeded segment namespace)

Only five lanes are seeded for every tenant — the segment-plane blocks of the catalog's
`blocks.json` (`schema/domain/catalog/blocks.json`, the one seeded catalog since the legacy
namespace seeder was deleted) rather than hardcoded here, because the
docstring in `assets.domain.namespace_eligibility` still says FOUR and predates
`text.subtitles`. Every OTHER lane becomes writable by IMPORTING its schema: the import
POSTs `/schemas/blocks`, which claims the namespace, then seeds and publishes version 1.
The schema seeder states the contract in the comment that withdrew the music lanes from
the seeded set — "governance and writability arrive together, with no seeded namespace
record needed (`structure.chapters` has always worked this way)".

So a package shipping a pipeline that writes a lane has to install that lane's schema in
the SAME package, and nothing checked it. `episodic-scene-extraction-suite` installed the
Scene ENTITY type and both relationship types and omitted `scene-segment-schema`, which is
the resource that claims `structure.scenes`. The cost was the last state of an otherwise
complete run: 2,876 frames extracted, 188 shots detected, the `video.shots` lane written,
all 12 analysis windows read, 16 scenes assembled with no gaps, all 16 Scene entities
materialised in the graph — and then `Segment write failed with status 404`.

`video.shots` succeeded in that same run because it IS seeded, which is what made the
failure look like a platform problem rather than a missing resource.

A lane row and a graph endpoint are different things. The package shipped the type an edge
can point at and not the schema a lane row is validated against, and both were needed.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATES = _REPO_ROOT / "extensions" / "templates"
_RESOURCES = _TEMPLATES / "resources"
_PACKAGES = _TEMPLATES / "packages"
_BLOCKS_MANIFEST = _REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog" / "blocks.json"

#: The reframe crop lanes ride their own reframe packages, so they are not counted here.
_REFRAME_PREFIX = "reframe.crop."


def _versions(artifact: Path) -> list[str]:
    return sorted(
        (p.name for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda n: [int(x) for x in n.split(".")],
    )


def seeded_lanes() -> set[str]:
    """The lanes every tenant gets, read from the catalog rather than restated."""
    blocks = json.loads(_BLOCKS_MANIFEST.read_text(encoding="utf-8"))["blocks"]
    lanes = {b["namespace"] for b in blocks if b["plane"] == "segment"}
    assert lanes, "segment_lanes not found in the schema catalog"
    return {ns for ns in lanes if not ns.startswith(_REFRAME_PREFIX)}


def schema_claims() -> dict[str, set[str]]:
    """``{schema_resource_id: {namespace it claims, …}}`` over every shipped version.

    Every version, not just the newest: a package may legitimately pin an older schema
    release, and the namespace a schema claims is part of its identity rather than
    something that moves between versions.
    """
    out: dict[str, set[str]] = collections.defaultdict(set)
    family = _RESOURCES / "schemas"
    if not family.is_dir():
        return out
    for artifact in sorted(family.iterdir()):
        if not artifact.is_dir():
            continue
        for version in _versions(artifact):
            body_path = artifact / version / "body.json"
            if not body_path.is_file():
                continue
            try:
                body = json.loads(body_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if body.get("plane") == "segment" and body.get("namespace"):
                out[artifact.name].add(str(body["namespace"]))
    return out


def pipeline_lane_writes() -> dict[str, set[str]]:
    """``{pipeline_resource_id: {namespace its NEWEST body writes, …}}``.

    A `${variable}` namespace is skipped: what it resolves to is a tenant's choice at
    import, so no static check can name the lane. None are variable today.
    """
    out: dict[str, set[str]] = collections.defaultdict(set)
    family = _RESOURCES / "pipelines"
    if not family.is_dir():
        return out
    for artifact in sorted(family.iterdir()):
        if not artifact.is_dir():
            continue
        versions = _versions(artifact)
        if not versions:
            continue
        body_path = artifact / versions[-1] / "body.json"
        if not body_path.is_file():
            continue
        try:
            body = json.loads(body_path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for node in body.get("nodes") or []:
            config = node.get("configuration") or {}
            if not isinstance(config, dict):
                continue
            namespace = config.get("segmentsNamespace") or config.get("segments_namespace")
            if namespace and not str(namespace).startswith("${"):
                out[artifact.name].add(str(namespace))
    return out


_SEEDED = seeded_lanes()
_CLAIMS = schema_claims()
_WRITES = pipeline_lane_writes()


class Case(NamedTuple):
    label: str
    entries: list[dict[str, Any]]


def check_lane_coverage(entries: list[dict[str, Any]]) -> list[str]:
    """Lanes this package's pipelines write that nothing makes writable."""
    installed: set[str] = set()
    needed: set[str] = set()
    for entry in entries:
        ref = str(entry.get("resource_ref") or "")
        kind = str(entry.get("kind") or "")
        if kind == "schema":
            installed |= _CLAIMS.get(ref, set())
        elif kind == "pipeline":
            needed |= _WRITES.get(ref, set())
    missing = sorted(needed - _SEEDED - installed)
    if not missing:
        return []
    return [
        f"writes the segment lane {ns!r}, which is neither seeded "
        f"({sorted(_SEEDED)}) nor claimed by any schema this package installs. The "
        "segment plane requires a namespace record, so the write fails with an "
        "authoritative 404 at the END of the run. Add the schema resource that declares "
        f"`plane: segment, namespace: {ns}` — importing it claims the namespace."
        for ns in missing
    ]


def _package_cases() -> list[Case]:
    out = []
    for artifact in sorted(_PACKAGES.iterdir()):
        if not artifact.is_dir():
            continue
        versions = _versions(artifact)
        if not versions:
            continue
        manifest_path = artifact / versions[-1] / "manifest.yaml"
        if not manifest_path.is_file():
            continue
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        entries = (manifest.get("spec") or {}).get("resources") or []
        out.append(Case(f"{artifact.name}/{versions[-1]}", entries))
    return out


_CASES = _package_cases()


def test_the_seeded_set_was_read() -> None:
    """Read from the seeder, so this cannot pass by believing nothing is seeded — nor by
    believing everything is."""
    expected = {
        "audio.transcript",
        "audio.speaker-turns",
        "appearances.people",
        "video.shots",
        "text.subtitles",
    }
    # `expected ==` rather than `_SEEDED ==`: ruff reads the module-level name as the
    # constant and flags the other order as a Yoda condition (SIM300).
    assert expected == _SEEDED, f"the seeded lane set changed: {sorted(_SEEDED)}"


def test_the_inputs_are_populated() -> None:
    assert _CASES, "no shipped packages were found — the walk is wrong"
    assert _CLAIMS, "no schema resource claims a segment namespace — the walk is wrong"
    assert _WRITES, "no shipped pipeline writes a segment lane — the walk is wrong"


def test_some_package_actually_writes_a_lane() -> None:
    """Otherwise every case below is vacuously clean."""
    exercised = [c.label for c in _CASES if check_lane_coverage(c.entries) is not None]
    writing = [
        c.label
        for c in _CASES
        if any(
            _WRITES.get(str(e.get("resource_ref")), set())
            for e in c.entries
            if e.get("kind") == "pipeline"
        )
    ]
    assert exercised
    assert len(writing) >= 3, (
        f"only {len(writing)} shipped packages write a segment lane; the mapping from a "
        "pipeline entry to its namespaces has probably broken"
    )


@pytest.mark.parametrize("case", _CASES, ids=[c.label for c in _CASES])
def test_every_lane_a_package_writes_is_installed_or_seeded(case: Case) -> None:
    problems = check_lane_coverage(case.entries)
    assert not problems, f"[{case.label}]\n  " + "\n  ".join(problems)


class TestItReproducesTheLiveFailure:
    """The superseded episodic package releases are the fixture.

    All four of 1.0.0–1.0.3 shipped the pipeline without the lane's schema; 1.0.4 adds it.
    Both are on disk and immutable, so the guard has to separate them.
    """

    def _entries(self, version: str) -> list[dict[str, Any]]:
        manifest = yaml.safe_load(
            (
                Path(__file__).resolve().parent
                / "fixtures"
                / "episodic-history"
                / "suite"
                / version
                / "manifest.yaml"
            ).read_text(encoding="utf-8")
        )
        return manifest["spec"]["resources"]

    @pytest.mark.parametrize("version", ["1.0.0", "1.0.1", "1.0.2", "1.0.3"])
    def test_every_release_that_shipped_the_gap_is_flagged(self, version: str) -> None:
        problems = check_lane_coverage(self._entries(version))
        assert len(problems) == 1
        assert "structure.scenes" in problems[0]
        assert "authoritative 404" in problems[0]

    def test_the_fix_is_clean(self) -> None:
        assert check_lane_coverage(self._entries("1.0.4")) == []

    def test_the_scene_lane_is_not_seeded(self) -> None:
        """The premise. `video.shots` IS seeded, which is why it succeeded in the same run
        and made the failure look like a platform problem."""
        assert "structure.scenes" not in _SEEDED
        assert "video.shots" in _SEEDED

    def test_the_schema_that_claims_the_lane_is_the_segment_one(self) -> None:
        """Not the entity type: a lane row and a graph endpoint are different things, and
        the package shipped the second without the first."""
        assert _CLAIMS.get("scene-segment-schema") == {"structure.scenes"}
        assert "scene-entity-type" not in _CLAIMS

    def test_a_seeded_lane_needs_no_schema_entry(self) -> None:
        """The pipeline writes BOTH `video.shots` and `structure.scenes` and this package
        entry installs no schema at all, so exactly one lane may be reported.

        `appearances.people` briefly joined this set in pipeline 1.11.0 and left again in
        1.12.1: the `write_people` node that wrote it failed segment validation on its
        first real execution and was withdrawn. It is worth recording that this guard
        stayed GREEN throughout — correctly. The lane is seeded, so no schema entry was
        ever owed, and the node's failure was about the row PAYLOAD (`face-name` writes
        no `personId`), which is a different question from whether the namespace exists.
        A check of lane coverage cannot catch a bad row shape, and should not be made to
        look as though it could.
        """
        entries = [{"kind": "pipeline", "resource_ref": "episodic-scene-extraction-pipeline"}]
        assert _WRITES["episodic-scene-extraction-pipeline"] == {
            "video.shots",
            "structure.scenes",
        }
        problems = check_lane_coverage(entries)
        # One finding, and it is about the unseeded lane. Asserted on the REPORTED
        # namespace rather than on the message text, which also names the seeded set.
        assert len(problems) == 1
        assert problems[0].startswith("writes the segment lane 'structure.scenes'")
