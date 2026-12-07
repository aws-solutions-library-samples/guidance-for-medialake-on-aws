"""Every shipped resource that uses `{{ref:}}` imports on its own, and resolves.

A resource names the resources its body points at in its own manifest: each
`dependencies` entry carries `ref`, the logical id the body writes in `{{ref:<ref>}}`.
A standalone import pulls those resources in under those names
(`infra/plan_loader.expand_dependencies`), so the reference resolves to their runtime ids
whether the job creates them or adopts the tenant's copy.

These rows plan every shipped standalone resource that makes a reference through the real
loader and planner, over a catalog read off the shipped manifests, and assert the three
facts an import depends on: every reference is declared, every reference is in the plan,
and every referenced resource is created before the resource that references it. A
fourth row holds the resource and every package that ships it to one name per
dependency, which is the package publish gate's rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from templates.domain.import_plan import build_plan
from templates.domain.models import StandaloneResourceRecord, StandaloneResourceRoot
from templates.domain.resource_refs import resource_ref_names
from templates.infra.plan_loader import PLANE_RESOURCE, load_plan_source

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_PACKAGES = _REPO_ROOT / "extensions" / "templates" / "packages"


def _manifests() -> dict[str, tuple[dict[str, Any], Path]]:
    """``{standalone_resource_id: (manifest, version_dir)}`` for every shipped resource."""
    out: dict[str, tuple[dict[str, Any], Path]] = {}
    for path in sorted(_RESOURCES.glob("*/*/*/manifest.yaml")):
        manifest = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        resource_id = (manifest.get("metadata") or {}).get("standalone_resource_id")
        if resource_id:
            out[str(resource_id)] = (manifest, path.parent)
    return out


_MANIFESTS = _manifests()


def _body(manifest: dict[str, Any], version_dir: Path) -> Any:
    rel = ((manifest.get("spec") or {}).get("body") or {}).get("path")
    if not rel:
        return None
    raw = (version_dir / rel).read_text(encoding="utf-8")
    return json.loads(raw) if rel.endswith(".json") else yaml.safe_load(raw)


class _ShippedCatalog:
    """The catalog reads the plan loader makes, answered from the shipped manifests."""

    def _record(self, resource_id: str) -> StandaloneResourceRecord | None:
        found = _MANIFESTS.get(resource_id)
        if found is None:
            return None
        manifest, _dir = found
        spec = manifest.get("spec") or {}
        meta = manifest.get("metadata") or {}
        return StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version=str(spec.get("declared_version")),
            name=str(meta.get("name") or resource_id),
            kind=str(meta.get("kind")),
            variant=meta.get("variant"),
            variables=spec.get("variables") or [],
            dependency_targets=[
                {
                    "target": dep.get("target"),
                    "type": dep.get("type"),
                    "version_range": dep.get("version_range"),
                    "ref": dep.get("ref"),
                }
                for dep in spec.get("dependencies") or []
            ],
        )

    def get_standalone_root(self, resource_id: str) -> StandaloneResourceRoot | None:
        record = self._record(resource_id)
        if record is None:
            return None
        return StandaloneResourceRoot(
            standalone_resource_id=resource_id, name=record.name, kind=record.kind
        )

    def get_standalone_release(self, resource_id: str, version: str):
        record = self._record(resource_id)
        return record if record is not None and record.resource_version == version else None

    def list_standalone_releases(self, resource_id: str):
        record = self._record(resource_id)
        return [record] if record is not None else []


def _with_refs() -> list[tuple[str, set[str]]]:
    out = []
    for resource_id, (manifest, version_dir) in sorted(_MANIFESTS.items()):
        refs = resource_ref_names(_body(manifest, version_dir))
        if refs:
            out.append((resource_id, refs))
    return out


_WITH_REFS = _with_refs()
_IDS = [resource_id for resource_id, _ in _WITH_REFS]


def test_there_are_resources_with_refs_to_check() -> None:
    """Guards the module: a bad walk would make every row below vacuous."""
    assert len(_WITH_REFS) >= 10, _IDS


@pytest.mark.parametrize(("resource_id", "refs"), _WITH_REFS, ids=_IDS)
def test_every_ref_is_declared_by_the_resources_own_dependency(
    resource_id: str, refs: set[str]
) -> None:
    """The standalone publish gate's rule, read off the source."""
    manifest, _dir = _MANIFESTS[resource_id]
    declared = {
        dep.get("ref")
        for dep in (manifest.get("spec") or {}).get("dependencies") or []
        if dep.get("ref")
    }
    assert refs <= declared, (
        f"{resource_id} references {sorted(refs - declared)} without a dependency that "
        "declares `ref:` for it"
    )


@pytest.mark.parametrize(("resource_id", "refs"), _WITH_REFS, ids=_IDS)
def test_a_standalone_import_plans_and_orders_every_ref(resource_id: str, refs: set[str]) -> None:
    manifest, _dir = _MANIFESTS[resource_id]
    version = str((manifest.get("spec") or {}).get("declared_version"))
    loaded = load_plan_source(
        _ShippedCatalog(),
        plane=PLANE_RESOURCE,
        entry_id=resource_id,
        version=version,
        tenant_id="t-1",
    )
    plan = build_plan(loaded.source, {})
    level = {r.resource_logical_id: r.level for r in plan.resources}
    missing = sorted(refs - set(level))
    assert not missing, f"{resource_id}: the plan holds no resource named {missing}"
    late = sorted(ref for ref in refs if level[ref] >= level[resource_id])
    assert not late, f"{resource_id}: {late} would be created after the resource naming them"


_ORDERING = ("depends_on", "references")
_WITH_DEPENDENCIES = sorted(
    resource_id
    for resource_id, (manifest, _dir) in _MANIFESTS.items()
    if any(
        dep.get("type") in _ORDERING
        for dep in (manifest.get("spec") or {}).get("dependencies") or []
    )
)


@pytest.mark.parametrize("resource_id", _WITH_DEPENDENCIES)
def test_every_resource_with_dependencies_plans_on_its_own(resource_id: str) -> None:
    """A standalone import pulls in what a resource declares it depends on.

    Every declared target must be published, one logical id must name one resource, and
    no two planned resources may share a display-name variable — the loader refuses each
    of these, so a row failing here is a resource whose import would be refused.
    """
    manifest, _dir = _MANIFESTS[resource_id]
    loaded = load_plan_source(
        _ShippedCatalog(),
        plane=PLANE_RESOURCE,
        entry_id=resource_id,
        version=str((manifest.get("spec") or {}).get("declared_version")),
        tenant_id="t-1",
    )
    targets = {
        dep["target"]
        for dep in (manifest.get("spec") or {}).get("dependencies") or []
        if dep.get("type") in _ORDERING
    }
    planned = {r.source_resource_id for r in build_plan(loaded.source, {}).resources}
    assert targets <= planned, sorted(targets - planned)


def _package_entries() -> list[tuple[str, dict[str, str]]]:
    out = []
    for path in sorted(_PACKAGES.glob("*/*/manifest.yaml")):
        manifest = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        mapping = {
            str(r["resource_ref"]): str(r["logical_id"])
            for r in (manifest.get("spec") or {}).get("resources") or []
            if r.get("logical_id") and r.get("resource_ref")
        }
        out.append((str((manifest.get("metadata") or {}).get("package_id")), mapping))
    return out


_PACKAGE_MAPS = _package_entries()


@pytest.mark.parametrize(
    ("package", "logical_by_ref"), _PACKAGE_MAPS, ids=[p for p, _ in _PACKAGE_MAPS]
)
def test_a_package_and_its_resources_name_each_dependency_alike(
    package: str, logical_by_ref: dict[str, str]
) -> None:
    """A member's `ref` for another member is the package's logical id for it.

    Otherwise the member's body would name an id the package's import never creates —
    the package publish gate refuses it, so a mismatch here is a package that cannot ship.
    """
    mismatched = []
    for member in logical_by_ref:
        manifest, _dir = _MANIFESTS[member]
        for dep in (manifest.get("spec") or {}).get("dependencies") or []:
            target, ref = dep.get("target"), dep.get("ref")
            if ref and target in logical_by_ref and logical_by_ref[target] != ref:
                mismatched.append((member, target, ref, logical_by_ref[target]))
    assert not mismatched, mismatched
