"""Every shipped `{{ref:}}` must be declarable AND ordered, or the import fails.

A cross-resource reference has two independent requirements, and until this module nothing
static checked either. Both failures reached a user watching an import fail, on the same
pipeline, one after the other:

* `{{ref:shot-window-enrichment-prompt}}` — the RESOURCE id where a reference names the
  package's LOGICAL id. Nothing resolved it: **TEMPLATE-017**.
* the logical id corrected, `dependencies: []` left alone — the planner had no reason to
  create the prompt first, so the substitution found no runtime id: **TEMPLATE-004**.

Why neither was caught. `validate_resource_refs_declared` is a publish-time gate and is,
by its own docstring, "only meaningful for packages": a standalone resource has no sibling
resources to resolve against, so it reports rather than prevents. G15 checks
`{{nodes.*}}` references against node output schemas and does not look at `{{ref:}}` at
all. And nothing paired a body's reference set with its own declared dependencies.

The failure shape is what makes a static check worth having: an unresolved reference is
NOT a pass-through. A pipeline created with a literal `{{ref:…}}` as a node's promptId
deploys, runs, and fails at execution against a prompt id that is not an id — so the
refusal is right and the only question is how early it happens.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from templates.domain.resource_refs import RESOURCE_REF_PATTERN

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_PACKAGES = _REPO_ROOT / "extensions" / "templates" / "packages"


def _newest(artifact: Path) -> Path | None:
    versions = sorted(
        (p for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda p: [int(x) for x in p.name.split(".")],
    )
    return versions[-1] if versions else None


def _ref_names(body: Any) -> set[str]:
    """Every `{{ref:<logical-id>}}` a body makes. The platform's own reader."""
    from templates.domain.resource_refs import resource_ref_names

    return resource_ref_names(body)


def _bodies_with_refs() -> list[tuple[str, str, Path, set[str], dict[str, Any]]]:
    """Every shipped resource VERSION whose body makes a cross-resource reference."""
    out = []
    for family in sorted(_RESOURCES.iterdir()):
        if not family.is_dir():
            continue
        for artifact in sorted(family.iterdir()):
            if not artifact.is_dir():
                continue
            for version in sorted(artifact.iterdir()):
                if not version.is_dir() or not version.name[0].isdigit():
                    continue
                manifest_path = version / "manifest.yaml"
                if not manifest_path.is_file():
                    continue
                manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
                spec = manifest.get("spec") or {}
                body_rel = (spec.get("body") or {}).get("path")
                if not body_rel:
                    continue
                body_path = version / body_rel
                if not body_path.is_file():
                    continue
                raw = body_path.read_text(encoding="utf-8")
                body = json.loads(raw) if body_path.suffix == ".json" else yaml.safe_load(raw)
                refs = _ref_names(body)
                if refs:
                    out.append((artifact.name, version.name, version, refs, manifest))
    return out


_WITH_REFS = _bodies_with_refs()
_IDS = [f"{a}/{v}" for a, v, _, _, _ in _WITH_REFS]


def _packages_declaring() -> list[tuple[str, dict[str, str]]]:
    """``(package_id, {logical_id: resource_ref})`` for every package's newest version."""
    out = []
    if not _PACKAGES.is_dir():
        return out
    for artifact in sorted(_PACKAGES.iterdir()):
        if not artifact.is_dir():
            continue
        newest = _newest(artifact)
        if newest is None or not (newest / "manifest.yaml").is_file():
            continue
        manifest = yaml.safe_load((newest / "manifest.yaml").read_text(encoding="utf-8")) or {}
        spec = manifest.get("spec") or {}
        mapping = {
            str(r.get("logical_id")): str(r.get("resource_ref"))
            for r in (spec.get("resources") or [])
            if r.get("logical_id")
        }
        out.append(
            (str((manifest.get("metadata") or {}).get("package_id") or artifact.name), mapping)
        )
    return out


_PACKAGE_MAPS = _packages_declaring()


def test_there_are_bodies_with_refs_to_check() -> None:
    """Guards the module: a bad walk would make every case below vacuous."""
    assert len(_WITH_REFS) >= 5, _IDS


#: Anything SHAPED like a reference, however malformed. Deliberately looser than the
#: platform's own pattern so the gap between the two is visible.
_REF_LOOKALIKE = re.compile(r"\{\{\s*ref:\s*([^}]*?)\s*\}\}")

#: Bodies whose ref-shaped tokens the platform pattern does not match, and which are
#: PUBLISHED and SUPERSEDED so they cannot be repaired. CEILING: may shrink, never grow.
#:
#: EMPTIED when the episodic suite, pipeline and prompt were consolidated to a single
#: 1.0.0 for main. The exemption existed because the broken version was published and
#: immutable; it is no longer in the catalog at all, so there is nothing left to exempt.
#: The body itself is kept verbatim under
#: backend/tests/templates/fixtures/episodic-history/, where the guards that reproduce
#: its defects read it. This is a shrink, which the ceiling allows.
UNMATCHED_AND_SUPERSEDED: dict[str, str] = {}


def _all_bodies() -> list[tuple[str, str, Any]]:
    """Every shipped resource version's body, refs or not."""
    out = []
    for family in sorted(_RESOURCES.iterdir()):
        if not family.is_dir():
            continue
        for artifact in sorted(family.iterdir()):
            if not artifact.is_dir():
                continue
            for version in sorted(artifact.iterdir()):
                if not version.is_dir() or not version.name[0].isdigit():
                    continue
                manifest_path = version / "manifest.yaml"
                if not manifest_path.is_file():
                    continue
                manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
                body_rel = ((manifest.get("spec") or {}).get("body") or {}).get("path")
                if not body_rel or not (version / body_rel).is_file():
                    continue
                out.append((artifact.name, version.name, (version / body_rel).read_text("utf-8")))
    return out


_ALL_BODIES = _all_bodies()
_BODY_IDS = [f"{a}/{v}" for a, v, _ in _ALL_BODIES]


@pytest.mark.parametrize(("artifact", "version", "raw"), _ALL_BODIES, ids=_BODY_IDS)
def test_no_ref_shaped_token_escapes_the_platform_pattern(
    artifact: str, version: str, raw: str
) -> None:
    """A ref-shaped token the pattern does not match is a SILENT pass-through.

    `RESOURCE_REF_PATTERN` admits dotted identifier segments only — no hyphens — so
    ``{{ref:shot-window-enrichment-prompt}}`` is not a reference at all. It is not
    rejected either: nothing substitutes it, nothing reports it, and the literal string
    lands in the created resource. A pipeline whose node config holds
    ``"promptId": "{{ref:…}}"`` imports clean, deploys, and fails at execution against a
    prompt id that is not an id.

    This is the one failure in this family with NO error code attached, which is why it
    needs a static check more than the others do.
    """
    key = f"{artifact}/{version}"
    looks = {m.group(1) for m in _REF_LOOKALIKE.finditer(raw)}
    if not looks:
        return
    matched = {m.group(1) for m in RESOURCE_REF_PATTERN.finditer(raw)}
    unmatched = sorted(looks - matched)
    if key in UNMATCHED_AND_SUPERSEDED:
        assert unmatched, (
            f"{key} no longer carries an unmatched ref-shaped token — remove it from "
            "UNMATCHED_AND_SUPERSEDED so it is checked like everything else."
        )
        pytest.skip(UNMATCHED_AND_SUPERSEDED[key])
    assert not unmatched, (
        f"{key} carries ref-shaped token(s) {unmatched} that RESOURCE_REF_PATTERN does "
        "not match (it admits dotted identifiers only — no hyphens). They are not "
        "substituted and not reported: the literal text lands in the created resource."
    )


@pytest.mark.parametrize(("artifact", "version", "_d", "refs", "_m"), _WITH_REFS, ids=_IDS)
def test_every_ref_is_a_logical_id_some_package_declares(
    artifact: str, version: str, _d: Path, refs: set[str], _m: dict[str, Any]
) -> None:
    """A reference names a logical id, never a resource id.

    This is the TEMPLATE-017 case. A reference resolves to the plan resource with that
    logical id: the package's logical id for the resource, or the ``ref`` the resource's
    own dependency gives it on a standalone import
    (``test_shipped_refs_resolve_standalone``). Naming the resource id directly resolves
    against nothing.
    """
    declared: set[str] = set()
    resource_ids: set[str] = set()
    for _pkg, mapping in _PACKAGE_MAPS:
        declared |= set(mapping)
        resource_ids |= set(mapping.values())
    for ref in sorted(refs):
        if ref in declared:
            continue
        hint = ""
        if ref in resource_ids:
            logical = sorted(lid for _p, m in _PACKAGE_MAPS for lid, rid in m.items() if rid == ref)
            hint = (
                f" It is a RESOURCE id; the logical id for it is {logical}. A body names "
                "the logical id, a dependency target names the resource id."
            )
        pytest.fail(
            f"{artifact}/{version} body references {{{{ref:{ref}}}}}, which no package "
            f"declares as a logical_id.{hint} An unresolved reference is refused at "
            "import (TEMPLATE-017), not passed through."
        )


def _package_entries() -> list[tuple[str, str, str, dict[str, Any], set[str]]]:
    """``(package_id, pkg_version, logical_id, entry, declared_logical_ids)`` per entry.

    Every package version, not only the newest: a published package version is immutable
    and remains importable, so an older one with no ordering is a live defect.
    """
    out = []
    if not _PACKAGES.is_dir():
        return out
    for artifact in sorted(_PACKAGES.iterdir()):
        if not artifact.is_dir():
            continue
        for version in sorted(artifact.iterdir()):
            if not version.is_dir() or not version.name[0].isdigit():
                continue
            path = version / "manifest.yaml"
            if not path.is_file():
                continue
            manifest = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            spec = manifest.get("spec") or {}
            entries = [r for r in (spec.get("resources") or []) if r.get("logical_id")]
            declared = {str(r["logical_id"]) for r in entries}
            pkg = str((manifest.get("metadata") or {}).get("package_id") or artifact.name)
            for entry in entries:
                out.append((pkg, version.name, str(entry["logical_id"]), entry, declared))
    return out


_ENTRIES = _package_entries()
_ENTRY_IDS = [f"{p}/{v}:{lid}" for p, v, lid, _, _ in _ENTRIES]

#: The body a package entry installs, keyed by `resource_ref` + the range's floor. Built
#: once: every entry needs the refs of the version it actually pins.
_BODY_REFS: dict[str, set[str]] = {}
for _a, _v, _dir, _refs, _m in _WITH_REFS:
    _BODY_REFS[f"{_a}/{_v}"] = _refs


def _refs_of_pinned(entry: dict[str, Any]) -> set[str]:
    """Union of the refs made by every shipped version the entry's range could resolve.

    A range rather than a point, so this cannot pass by pinning a range whose floor is
    clean while a later satisfying version adds a reference.
    """
    ref_name = str(entry.get("resource_ref") or "")
    rng = str(entry.get("version_range") or "")
    floor = rng.lstrip("^~>=< ").strip() or "0.0.0"

    def tup(s: str) -> list[int]:
        try:
            return [int(x) for x in s.split(".")]
        except ValueError:
            return [0]

    out: set[str] = set()
    for key, refs in _BODY_REFS.items():
        name, _, ver = key.rpartition("/")
        if name == ref_name and tup(ver) >= tup(floor):
            out |= refs
    return out


#: Package entries that are BROKEN, PUBLISHED and SUPERSEDED. A published version is
#: immutable — the seeder never overwrites one — so a fix is a new version and the broken
#: one stays on record forever. Exempting it is the only alternative to deleting history.
#:
#: This is a CEILING: it may shrink, never grow. Each entry is held to still existing AND
#: still failing by the two tests below, so it cannot quietly rot into a pass.
#:
#: EMPTIED when the episodic suite, pipeline and prompt were consolidated to a single
#: 1.0.0 for main. The exemption existed because the broken version was published and
#: immutable; it is no longer in the catalog at all, so there is nothing left to exempt.
#: The body itself is kept verbatim under
#: backend/tests/templates/fixtures/episodic-history/, where the guards that reproduce
#: its defects read it. This is a shrink, which the ceiling allows.
SUPERSEDED_AND_BROKEN: dict[tuple[str, str, str], str] = {}


def test_there_are_package_entries_to_check() -> None:
    assert len(_ENTRIES) >= 20, len(_ENTRIES)


def test_an_exempt_entry_still_exists() -> None:
    """An exemption naming an entry that is gone is dead weight, not coverage.

    Looped, not parametrized: the exemption dict is legitimately empty, and an empty
    parameter set made pytest skip the test.
    """
    for exempt in sorted(SUPERSEDED_AND_BROKEN):
        assert any((pkg, ver, lid) == exempt for pkg, ver, lid, _, _ in _ENTRIES), (
            f"{exempt} is exempted but no such package entry exists"
        )


def test_an_exempt_entry_is_still_broken() -> None:
    """When an exempt entry starts passing, this fails and forces its removal.

    Without it the ceiling only ever grows: an entry fixed by some unrelated change would
    sit here claiming a defect that no longer exists.
    """
    for exempt in sorted(SUPERSEDED_AND_BROKEN):
        _assert_exempt_entry_is_still_broken(exempt)


def _assert_exempt_entry_is_still_broken(exempt: tuple[str, str, str]) -> None:
    entry = next(e for pkg, ver, lid, e, _ in _ENTRIES if (pkg, ver, lid) == exempt)
    declared = next(d for pkg, ver, lid, _, d in _ENTRIES if (pkg, ver, lid) == exempt)
    targets = {
        str(d.get("target"))
        for d in (entry.get("dependencies") or [])
        if d.get("type") in ("references", "depends_on", "composes")
    }
    missing = [r for r in _refs_of_pinned(entry) if r in declared and r not in targets]
    assert missing, (
        f"{exempt} now orders every reference it makes — remove it from "
        "SUPERSEDED_AND_BROKEN so it is checked like everything else."
    )


@pytest.mark.parametrize(
    ("package", "pkg_version", "logical_id", "entry", "declared"), _ENTRIES, ids=_ENTRY_IDS
)
def test_a_package_entry_orders_every_ref_its_body_makes(
    package: str,
    pkg_version: str,
    logical_id: str,
    entry: dict[str, Any],
    declared: set[str],
) -> None:
    """The TEMPLATE-004 case, checked where the planner actually reads.

    `import_plan._collect_edges` builds an edge only when a dependency ``target`` is a
    LOGICAL id present in the plan. A package entry's own ``dependencies`` give that
    ordering, and so does the resource's own manifest (the plan loader maps its targets to
    the members' logical ids). Declaration order in the ``resources`` list gives none.
    Every shipped package also states its ordering on the entry, which this row keeps true.
    """
    if (package, pkg_version, logical_id) in SUPERSEDED_AND_BROKEN:
        pytest.skip(SUPERSEDED_AND_BROKEN[(package, pkg_version, logical_id)])
    refs = _refs_of_pinned(entry)
    if not refs:
        return
    targets = {
        str(d.get("target"))
        for d in (entry.get("dependencies") or [])
        if d.get("type") in ("references", "depends_on", "composes")
    }
    missing = sorted(r for r in refs if r in declared and r not in targets)
    assert not missing, (
        f"{package}/{pkg_version} entry {logical_id!r} installs a body that references "
        f"{missing}, but declares no references/depends_on dependency on them. The "
        "planner orders a referenced resource first only via THIS block (targeting a "
        "logical id), so the substitution finds no runtime id and the import fails with "
        "TEMPLATE-004."
    )
